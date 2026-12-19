#!/usr/bin/env python3
"""Crashlytics MCP for Release Intelligence (FastMCP) — sole RI MCP entry.

Also wraps BigQuery + custom Jira tools in-process (register_*). Teammates
install only this server in mcp.json.

Auth Crashlytics: Firebase CLI login (`npx firebase-tools login` →
      ~/.config/configstore/firebase-tools.json). Optional FIREBASE_TOKEN.
      Crashlytics does not use service accounts for Firebase APIs.
Auth BigQuery (optional): GOOGLE_APPLICATION_CREDENTIALS on the same process.
Auth Jira (optional): JIRA_URL, JIRA_USERNAME, JIRA_API_TOKEN (same names as mcp-atlassian).
Config: CRASHLYTICS_CONFIG path to config root (defaults: repo config/).
Catalog: config/apps.yml (prod) + config/apps-internal.yml (internal).
Official Firebase MCP is not used.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

import anyio
import httpx
import yaml
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.fastmcp.server import Context

CRASHLYTICS_BASE = "https://firebasecrashlytics.googleapis.com/v1alpha"
FIREBASE_MGMT_BASE = "https://firebase.googleapis.com/v1beta1"
OPEN_STATES = {"OPEN"}
INTERNAL_ISSUE_STATES = ("OPEN", "CLOSED")
EXCLUDED_STATES = {"MUTED", "ACKNOWLEDGED"}
PROD_ISSUE_STATES = ("OPEN",)
DEFAULT_DEVICE_OS_TOP = 5
DEFAULT_TOP_AFFECTED_DEVICES = 5
# Internal reports: fetch all FATAL device·OS rows (paginated); prod keeps top 5.
INTERNAL_DEVICE_OS_PAGE = 100
INTERNAL_TOP_AFFECTED_DEVICES = 500
DEFAULT_ISSUE_PAGE_FATAL = 10
DEFAULT_ISSUE_PAGE_ANR = 5
INTERNAL_ISSUE_PAGE_FATAL = 100
INTERNAL_ISSUE_PAGE_ANR = 100
INTERNAL_ISSUE_BUILD_PAGE = 50
# Per-build FATAL attribution (all version builds, parallel workers).
BUILD_ATTR_WORKERS = int(os.environ.get("CRASHLYTICS_BUILD_ATTR_WORKERS", "4") or "4")
PROD_ISSUE_PANEL_LIMIT = 3
RATE_LIMIT_PAUSE_SEC = 20
RATE_LIMIT_RETRIES = 5
RATE_LIMIT_MAX_PAUSE_SEC = 90
# Pace multi-cell bundles to stay under Crashlytics quota (still one MCP tool call).
CELL_PACE_SEC = float(os.environ.get("CRASHLYTICS_CELL_PACE_SEC", "1") or "1")
NATCO_WAVE_PAUSE_SEC = float(
    os.environ.get("CRASHLYTICS_NATCO_WAVE_PAUSE_SEC", "3") or "3"
)

# Per-process cache for Firebase list-apps within one tool call (cleared each entry).
_app_list_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}

# Public Firebase CLI OAuth client (Installed App — not a secret); matches firebase-tools.
_FIREBASE_CLI_CLIENT_ID = (
    "563584335869-fgrhgmd47bqnekij5i8b5pr03ho849e6.apps.googleusercontent.com"
)
_FIREBASE_CLI_CLIENT_SECRET = "j9iVZfS8kkCEFUPaAeJV0sAi"
_FIREBASE_TOOLS_CONFIG = Path.home() / ".config" / "configstore" / "firebase-tools.json"
_TOKEN_SKEW_SEC = 60

_AUTH_HELP = (
    "Crashlytics tools require firebase login. Run: "
    "npx -y firebase-tools@latest login. "
    "GOOGLE_APPLICATION_CREDENTIALS is ignored for Crashlytics (used only by "
    "wrapped BigQuery tools on this same MCP). "
    "Official Firebase MCP is not used for this project."
)


def _firebase_tools_config_path() -> Path:
    override = (os.environ.get("FIREBASE_TOOLS_CONFIG") or "").strip()
    return Path(override) if override else _FIREBASE_TOOLS_CONFIG


def _read_firebase_tools_tokens() -> dict[str, Any] | None:
    path = _firebase_tools_config_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except Exception:
        return None
    tokens = data.get("tokens")
    return tokens if isinstance(tokens, dict) else None


def _write_firebase_access_token(access_token: str, expires_at_ms: int, expires_in: int) -> None:
    """Update cached access token in firebase-tools.json (same as Firebase CLI). Never log values."""
    path = _firebase_tools_config_path()
    try:
        data = json.loads(path.read_text())
        tokens = data.get("tokens")
        if not isinstance(tokens, dict):
            return
        tokens["access_token"] = access_token
        tokens["expires_at"] = expires_at_ms
        tokens["expires_in"] = expires_in
        path.write_text(json.dumps(data, indent=2) + "\n")
    except Exception:
        return


def _refresh_firebase_cli_token(refresh_token: str) -> str | None:
    body = urlencode(
        {
            "client_id": _FIREBASE_CLI_CLIENT_ID,
            "client_secret": _FIREBASE_CLI_CLIENT_SECRET,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode()
    req = Request(
        "https://oauth2.googleapis.com/token",
        data=body,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode())
    except Exception:
        return None
    access = payload.get("access_token")
    if not isinstance(access, str) or not access:
        return None
    expires_in = int(payload.get("expires_in") or 3600)
    expires_at_ms = int(time.time() * 1000) + expires_in * 1000
    _write_firebase_access_token(access, expires_at_ms, expires_in)
    return access


def _firebase_cli_token() -> str | None:
    """Access token from firebase login (or FIREBASE_TOKEN refresh).

    GOOGLE_APPLICATION_CREDENTIALS may be set for wrapped BigQuery tools on
    the same process — it is ignored here; Crashlytics still uses firebase login.
    """
    env_token = (os.environ.get("FIREBASE_TOKEN") or "").strip()
    if env_token:
        # firebase login:ci refresh tokens — try as refresh first.
        refreshed = _refresh_firebase_cli_token(env_token)
        return refreshed or env_token

    tokens = _read_firebase_tools_tokens()
    if not tokens:
        return None

    access = tokens.get("access_token")
    expires_at = tokens.get("expires_at")
    now_ms = int(time.time() * 1000)
    if (
        isinstance(access, str)
        and access
        and isinstance(expires_at, (int, float))
        and expires_at > now_ms + _TOKEN_SKEW_SEC * 1000
    ):
        return access

    refresh = tokens.get("refresh_token")
    if isinstance(refresh, str) and refresh:
        return _refresh_firebase_cli_token(refresh)
    return access if isinstance(access, str) and access else None


mcp = FastMCP(
    "crashlytics",
    json_response=True,
    instructions=(
        "Sole Release Intelligence MCP: Crashlytics + wrapped BigQuery + custom Jira. "
        "Install only this server in mcp.json — BQ and Jira tools run in-process. "
        "Crashlytics primary: crashlytics_stability_bundle. "
        "Internal versions: crashlytics_select_versions. "
        "Fresh 3d: crashlytics_list_new_issues_3d. "
        "BigQuery: bigquery_* (needs GOOGLE_APPLICATION_CREDENTIALS + BIGQUERY_CONFIG). "
        "Jira RI: jira_search, jira_get_issue, jira_create_issue "
        "(needs JIRA_URL, JIRA_USERNAME, JIRA_API_TOKEN). "
        "Auth Crashlytics: firebase login. Official Firebase MCP not used. "
        "mcp-atlassian is not required for RI defect logging."
    ),
)


def _register_wrapped_tools() -> None:
    """BigQuery + Jira tools on this same FastMCP (single mcp.json install)."""
    from bigquery_server import register_bigquery_tools
    from jira_server import register_jira_tools

    register_bigquery_tools(mcp)
    register_jira_tools(mcp)


_register_wrapped_tools()


@dataclass
class ResolvedApp:
    catalog: str
    natco: str
    platform: str
    env_tier: str | None
    project_id: str
    app_id: str
    package: str
    app_name: str
    alias: str | None
    resolution_source: str = "catalog"
    # Internal: debug package/name first, then non-debug fallbacks.
    package_candidates: tuple[str, ...] = ()
    app_name_candidates: tuple[str, ...] = ()


class _FetchStats:
    def __init__(self) -> None:
        self.api_calls = 0
        self.cells_ok = 0
        self.cells_failed = 0
        self.rate_limit_waits = 0
        self.pace_waits = 0
        self.started = time.monotonic()

    def to_dict(self) -> dict[str, Any]:
        return {
            "api_calls": self.api_calls,
            "cells_ok": self.cells_ok,
            "cells_failed": self.cells_failed,
            "rate_limit_waits": self.rate_limit_waits,
            "pace_waits": self.pace_waits,
            "duration_ms": int((time.monotonic() - self.started) * 1000),
        }


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _config_dir() -> Path:
    override = os.environ.get("CRASHLYTICS_CONFIG")
    if override:
        path = Path(override).expanduser()
        return path if path.is_dir() else path.parent
    return _repo_root() / "config"


def _load_yaml(name: str) -> dict[str, Any]:
    path = _config_dir() / name
    if not path.exists():
        raise ToolError(f"Config not found: {path}")
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data if isinstance(data, dict) else {}


_internal_cache: dict[str, Any] | None = None
_prod_cache: dict[str, Any] | None = None
_bq_cache: dict[str, Any] | None = None


def _internal_catalog() -> dict[str, Any]:
    global _internal_cache
    if _internal_cache is None:
        _internal_cache = _load_yaml("apps-internal.yml")
    return _internal_cache


def _prod_catalog() -> dict[str, Any]:
    global _prod_cache
    if _prod_cache is None:
        _prod_cache = _load_yaml("apps.yml")
    return _prod_cache


def _bigquery_catalog() -> dict[str, Any]:
    global _bq_cache
    if _bq_cache is None:
        path = _config_dir() / "bigquery.yml"
        if path.exists():
            with path.open(encoding="utf-8") as f:
                _bq_cache = yaml.safe_load(f) or {}
        else:
            _bq_cache = {}
    return _bq_cache


def _bq_enabled(alias: str | None) -> bool:
    if not alias:
        return False
    apps = _bigquery_catalog().get("apps", {})
    entry = apps.get(alias.lower())
    return bool(entry and entry.get("enabled"))


def _normalize_natco(natco: str) -> str:
    return natco.strip().upper()


def _normalize_platform(platform: str) -> str:
    p = platform.strip().lower()
    if p not in ("android", "ios"):
        raise ToolError(f"Unsupported platform '{platform}'. Use android or ios.")
    return p


def _normalize_env_tier(env_tier: str) -> str:
    et = env_tier.strip()
    mapping = {
        "qa": "QA",
        "preprod": "Preprod",
        "pre-prod": "Preprod",
        "prod": "Prod",
        "production": "Prod",
    }
    key = et.lower().replace("_", "-")
    if key in mapping:
        return mapping[key]
    if et in ("QA", "Preprod", "Prod"):
        return et
    raise ToolError(f"Unknown env_tier '{env_tier}'. Use QA, Preprod, or Prod.")


def _package_from_tier(tier: dict[str, Any]) -> str:
    return tier.get("package") or tier.get("bundle_id") or ""


def _auto_debug_packages(package: str) -> list[str]:
    """Derive likely debug packageIds from a non-debug Android package."""
    pkg = (package or "").strip()
    if not pkg:
        return []
    if "debug" in pkg.lower():
        return [pkg]
    if pkg.endswith(".prod"):
        return [f"{pkg}Debug"]  # e.g. …at.prod → …at.prodDebug
    if pkg.endswith((".preprod", ".test", ".qa", ".production")):
        return []
    return [f"{pkg}Debug"]


def _auto_debug_app_names(app_name: str) -> list[str]:
    """OTV-Prod-AT → OTV-Prod-D-AT (skip names that already include -D-)."""
    name = (app_name or "").strip()
    if not name or "-D-" in name or name.endswith("-D"):
        return []
    if "Prod" not in name:
        return []
    parts = name.rsplit("-", 1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return []
    return [f"{parts[0]}-D-{parts[1]}"]


def _internal_package_candidates(tier: dict[str, Any]) -> tuple[str, ...]:
    """Prefer debug packages, then non-debug (catalog package / fallback)."""
    primary = _package_from_tier(tier).strip()
    debug_explicit = str(
        tier.get("package_debug") or tier.get("bundle_id_debug") or ""
    ).strip()
    fallback = str(tier.get("package_fallback") or "").strip()
    ordered: list[str] = []
    for p in (debug_explicit, *_auto_debug_packages(primary), primary, fallback):
        if p and p not in ordered:
            ordered.append(p)
    return tuple(ordered)


def _internal_app_name_candidates(tier: dict[str, Any]) -> tuple[str, ...]:
    """Prefer debug display names, then non-debug catalog app_name."""
    base = str(tier.get("app_name") or "").strip()
    debug_explicit = str(tier.get("app_name_debug") or "").strip()
    ordered: list[str] = []
    for n in (debug_explicit, *_auto_debug_app_names(base), base):
        if n and n not in ordered:
            ordered.append(n)
    return tuple(ordered)


def _resolve_internal_app(
    natco: str, platform: str, env_tier: str
) -> ResolvedApp:
    catalog = _internal_catalog()
    natco_key = _normalize_natco(natco)
    platform_key = _normalize_platform(platform)
    env_key = _normalize_env_tier(env_tier)

    support = catalog.get("platform_support", {}).get(natco_key, [])
    if platform_key not in support:
        raise ToolError(
            f"Internal {platform_key} is not registered for NatCo {natco_key}. "
            f"Supported: {support or 'none'}."
        )

    natco_entry = catalog.get("natcos", {}).get(natco_key, {})
    plat_entry = natco_entry.get(platform_key)
    if not plat_entry:
        raise ToolError(f"No internal catalog entry for {natco_key} {platform_key}.")

    tiers = plat_entry.get("tiers", {})
    tier = tiers.get(env_key)
    if not tier:
        raise ToolError(
            f"No internal app for {natco_key} {platform_key} env_tier={env_key}."
        )

    package_candidates = _internal_package_candidates(tier)
    name_candidates = _internal_app_name_candidates(tier)
    preferred_pkg = (
        package_candidates[0] if package_candidates else _package_from_tier(tier)
    )
    preferred_name = (
        name_candidates[0] if name_candidates else str(tier.get("app_name") or "")
    )

    # YAML app_id ignored — live resolve overwrites before use.
    return ResolvedApp(
        catalog="internal",
        natco=natco_key,
        platform=platform_key,
        env_tier=env_key,
        project_id=plat_entry["project_id"],
        app_id=str(tier.get("app_id") or ""),
        package=preferred_pkg,
        app_name=preferred_name,
        alias=f"{natco_key.lower()}-{env_key.lower()}-{platform_key}",
        resolution_source="catalog_map",
        package_candidates=package_candidates,
        app_name_candidates=name_candidates,
    )


def _prod_platform_entry(natco: str, platform: str) -> dict[str, Any]:
    """Resolve Live External row from natcos.{NATCO}.{platform} (apps.yml style)."""
    natco_key = _normalize_natco(natco)
    platform_key = _normalize_platform(platform)
    catalog = _prod_catalog()
    natcos = catalog.get("natcos") or {}
    block = natcos.get(natco_key) or natcos.get(natco_key.lower())
    if not isinstance(block, dict):
        raise ToolError(
            f"No Live External prod app for NatCo {natco_key} {platform_key} in apps.yml."
        )
    entry = block.get(platform_key)
    if not isinstance(entry, dict) or not entry.get("project_id"):
        raise ToolError(
            f"No Live External prod app for NatCo {natco_key} {platform_key} in apps.yml."
        )
    return entry


def _resolve_prod_app(natco: str, platform: str) -> ResolvedApp:
    natco_key = _normalize_natco(natco)
    platform_key = _normalize_platform(platform)
    entry = _prod_platform_entry(natco_key, platform_key)
    package = (
        entry.get("package")
        or entry.get("bundle_id")
        or ""
    )
    alias = entry.get("alias") or f"{natco_key.lower()}-live-{platform_key}"
    # YAML app_id ignored — live resolve overwrites before use.
    return ResolvedApp(
        catalog="prod",
        natco=natco_key,
        platform=platform_key,
        env_tier=None,
        project_id=entry["project_id"],
        app_id=str(entry.get("app_id") or ""),
        package=str(package),
        app_name=str(entry.get("app_name") or ""),
        alias=str(alias) if alias else None,
        resolution_source="catalog_map",
    )


def _clear_app_list_cache() -> None:
    _app_list_cache.clear()


def _stderr_heartbeat(msg: str) -> None:
    """Keep Cursor MCP stdio alive during multi-minute tool runs."""
    print(f"[crashlytics] {msg}", file=sys.stderr, flush=True)


def _sleep_with_heartbeat(total_sec: float, reason: str) -> None:
    if total_sec <= 0:
        return
    remaining = float(total_sec)
    chunk = min(5.0, remaining)
    while remaining > 0:
        step = min(chunk, remaining)
        _stderr_heartbeat(f"pacing {reason} (sleep={step:.1f}s, left={remaining:.1f}s)")
        time.sleep(step)
        remaining -= step


def _json_get(
    base: str,
    path: str,
    params: dict[str, Any] | list[tuple[str, str]] | None = None,
    *,
    stats: _FetchStats | None = None,
    retries: int = RATE_LIMIT_RETRIES,
    timeout: float = 60.0,
    api_label: str = "API",
) -> dict[str, Any]:
    """Shared GET with 429 exponential backoff for Management + Crashlytics APIs."""
    url = f"{base}/{path.lstrip('/')}"
    query: dict[str, Any] | list[tuple[str, str]] = params or {}
    short_path = path if len(path) <= 96 else path[:93] + "..."
    for attempt in range(retries + 1):
        if stats:
            stats.api_calls += 1
            n = stats.api_calls
        else:
            n = attempt + 1
        _stderr_heartbeat(f"api #{n} {api_label} GET {short_path}")
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.get(url, headers=_auth_headers(), params=query)
        except httpx.HTTPError as exc:
            raise ToolError(f"{api_label} HTTP error: {exc}") from exc

        if resp.status_code == 429 and attempt < retries:
            if stats:
                stats.rate_limit_waits += 1
            retry_after = (resp.headers.get("Retry-After") or "").strip()
            if retry_after.isdigit():
                pause = float(retry_after)
            else:
                pause = float(RATE_LIMIT_PAUSE_SEC * (2**attempt))
            pause = min(max(pause, RATE_LIMIT_PAUSE_SEC), RATE_LIMIT_MAX_PAUSE_SEC)
            _sleep_with_heartbeat(pause, f"429-backoff {api_label}")
            continue
        if resp.status_code >= 400:
            body = resp.text[:500]
            raise ToolError(f"{api_label} {resp.status_code} for {path}: {body}")
        return resp.json()
    raise ToolError(f"{api_label} rate-limited after retries.")


def _pace_before_cell(
    *,
    cell_index: int,
    natco: str,
    prev_natco: str | None,
    multi_natco: bool,
    stats: _FetchStats,
) -> None:
    """Sleep between cells / NatCo waves so one bundle stays under API quota."""
    if cell_index <= 0:
        return

    if multi_natco and prev_natco is not None and natco != prev_natco:
        stats.pace_waits += 1
        _sleep_with_heartbeat(
            NATCO_WAVE_PAUSE_SEC,
            f"natco-wave {prev_natco}->{natco} (cell {cell_index + 1})",
        )
        return
    stats.pace_waits += 1
    _sleep_with_heartbeat(CELL_PACE_SEC, f"cell {cell_index + 1} natco={natco}")


class _BundleLiveStatus:
    """Shared state for MCP keepalive while a cell runs in a worker thread."""

    __slots__ = ("cell_index", "total_cells", "stats", "label")

    def __init__(self, total_cells: int, stats: _FetchStats) -> None:
        self.total_cells = total_cells
        self.stats = stats
        self.cell_index = 0
        self.label = ""


async def _async_pace_before_cell(
    *,
    cell_index: int,
    natco: str,
    prev_natco: str | None,
    multi_natco: bool,
    stats: _FetchStats,
    ctx: Context | None,
) -> None:
    """Async pacing — keeps the MCP event loop free for progress/log messages."""
    if cell_index <= 0:
        return

    async def _sleep_chunked(total_sec: float, reason: str) -> None:
        if total_sec <= 0:
            return
        stats.pace_waits += 1
        remaining = float(total_sec)
        while remaining > 0:
            step = min(5.0, remaining)
            msg = f"pacing {reason} (sleep={step:.1f}s, left={remaining:.1f}s)"
            _stderr_heartbeat(msg)
            if ctx is not None:
                await ctx.info(msg)
            await asyncio.sleep(step)
            remaining -= step

    if multi_natco and prev_natco is not None and natco != prev_natco:
        await _sleep_chunked(
            NATCO_WAVE_PAUSE_SEC,
            f"natco-wave {prev_natco}->{natco} (cell {cell_index + 1})",
        )
        return
    await _sleep_chunked(CELL_PACE_SEC, f"cell {cell_index + 1} natco={natco}")


async def _mcp_keepalive_loop(
    ctx: Context | None,
    status: _BundleLiveStatus,
    stop: asyncio.Event,
) -> None:
    """Send MCP log/progress while sync fetch runs in a thread (stdio keepalive)."""
    if ctx is None:
        await stop.wait()
        return
    interval = 8.0
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
            return
        except TimeoutError:
            pass
        idx = status.cell_index
        total = status.total_cells
        label = status.label or "working"
        msg = (
            f"stability_bundle {label} "
            f"(cell {idx}/{total}, api_calls={status.stats.api_calls})"
        )
        await ctx.info(msg)
        if total > 0:
            await ctx.report_progress(idx, total, message=msg)


async def _mcp_cell_started(
    ctx: Context | None,
    status: _BundleLiveStatus,
    *,
    cell_index: int,
    natco: str,
    env_tier: str | None,
    version: str,
) -> None:
    status.cell_index = cell_index + 1
    status.label = f"natco={natco} env={env_tier or '-'} version={version}"
    msg = f"cell {cell_index + 1}/{status.total_cells} start {status.label}"
    _stderr_heartbeat(msg)
    if ctx is None:
        return
    await ctx.info(msg)
    await ctx.report_progress(cell_index + 1, status.total_cells, message=msg)


def _mgmt_get(
    path: str,
    params: dict[str, Any] | None = None,
    stats: _FetchStats | None = None,
    retries: int = RATE_LIMIT_RETRIES,
) -> dict[str, Any]:
    return _json_get(
        FIREBASE_MGMT_BASE,
        path,
        params,
        stats=stats,
        retries=retries,
        timeout=60.0,
        api_label="Firebase Management API",
    )


def _list_firebase_apps(
    project_id: str,
    platform: str,
    stats: _FetchStats | None = None,
) -> list[dict[str, Any]]:
    """List Android or iOS apps for a Firebase project (cached per tool call)."""
    platform_key = _normalize_platform(platform)
    cache_key = (project_id, platform_key)
    if cache_key in _app_list_cache:
        return _app_list_cache[cache_key]

    resource = "androidApps" if platform_key == "android" else "iosApps"
    apps: list[dict[str, Any]] = []
    page_token: str | None = None
    while True:
        params: dict[str, Any] = {"pageSize": 100}
        if page_token:
            params["pageToken"] = page_token
        payload = _mgmt_get(
            f"projects/{project_id}/{resource}",
            params=params,
            stats=stats,
        )
        apps.extend(payload.get("apps") or [])
        page_token = payload.get("nextPageToken") or None
        if not page_token:
            break

    _app_list_cache[cache_key] = apps
    return apps


def _app_package_key(app: dict[str, Any]) -> str:
    return (
        app.get("packageName")
        or app.get("bundleId")
        or app.get("package")
        or ""
    ).strip().lower()


def _match_live_app(
    apps: list[dict[str, Any]],
    *,
    package: str,
    app_name: str,
) -> dict[str, Any]:
    """Pick one Firebase app by package/bundle (exact), else displayName."""
    pkg = (package or "").strip().lower()
    name = (app_name or "").strip().lower()

    if pkg:
        pkg_hits = [a for a in apps if _app_package_key(a) == pkg]
        if len(pkg_hits) == 1:
            return pkg_hits[0]
        if len(pkg_hits) > 1:
            labels = [
                f"{a.get('appId')} ({_app_package_key(a) or a.get('displayName')})"
                for a in pkg_hits
            ]
            raise ToolError(
                f"Ambiguous live app match for package '{package}': {labels}. "
                "Narrow catalog package/bundle_id."
            )

    if name:
        name_hits = [
            a
            for a in apps
            if (a.get("displayName") or "").strip().lower() == name
        ]
        if len(name_hits) == 1:
            return name_hits[0]
        if len(name_hits) > 1:
            labels = [
                f"{a.get('appId')} ({a.get('displayName')})" for a in name_hits
            ]
            raise ToolError(
                f"Ambiguous live app match for displayName '{app_name}': {labels}."
            )

    candidates = [
        f"{a.get('appId')} pkg={_app_package_key(a) or '-'} name={a.get('displayName') or '-'}"
        for a in apps[:12]
    ]
    raise ToolError(
        f"No live Firebase app matched package='{package}' app_name='{app_name}'. "
        f"Candidates ({len(apps)}): {candidates or 'none'}."
    )


def _match_live_app_candidates(
    apps: list[dict[str, Any]],
    *,
    packages: list[str],
    app_names: list[str],
) -> dict[str, Any]:
    """Try packages in order (debug first), then display names. Prefer package hits."""
    last_err: Exception | None = None
    for pkg in packages:
        if not (pkg or "").strip():
            continue
        try:
            return _match_live_app(apps, package=pkg, app_name="")
        except ToolError as exc:
            if "Ambiguous" in str(exc):
                raise
            last_err = exc
    for name in app_names:
        if not (name or "").strip():
            continue
        try:
            return _match_live_app(apps, package="", app_name=name)
        except ToolError as exc:
            if "Ambiguous" in str(exc):
                raise
            last_err = exc
    if last_err:
        raise last_err
    raise ToolError(
        f"No live Firebase app matched packages={packages} app_names={app_names}."
    )


def _apply_live_app_id(
    app: ResolvedApp,
    stats: _FetchStats | None = None,
) -> ResolvedApp:
    """Overwrite catalog app_id with Firebase Management list-apps result."""
    if not app.project_id:
        raise ToolError("Cannot live-resolve app_id: project_id missing from catalog.")
    packages = [
        p
        for p in (list(app.package_candidates) if app.package_candidates else [app.package])
        if (p or "").strip()
    ]
    names = [
        n
        for n in (
            list(app.app_name_candidates) if app.app_name_candidates else [app.app_name]
        )
        if (n or "").strip()
    ]
    if not packages and not names:
        raise ToolError(
            f"Cannot live-resolve app_id for {app.natco} {app.platform}: "
            "catalog needs package/bundle_id (preferred) or app_name."
        )

    listed = _list_firebase_apps(app.project_id, app.platform, stats=stats)
    if not listed:
        raise ToolError(
            f"Firebase project '{app.project_id}' returned no {app.platform} apps."
        )

    hit = _match_live_app_candidates(listed, packages=packages, app_names=names)
    live_id = (hit.get("appId") or "").strip()
    if not live_id:
        raise ToolError(
            f"Matched Firebase app in '{app.project_id}' but appId was empty."
        )

    display = (hit.get("displayName") or "").strip()
    live_pkg = (
        hit.get("packageName")
        or hit.get("bundleId")
        or hit.get("package")
        or app.package
        or ""
    ).strip()
    return replace(
        app,
        app_id=live_id,
        package=live_pkg,
        app_name=display or app.app_name,
        resolution_source="live",
    )


def resolve_app_record(
    catalog: str,
    natco: str,
    platform: str,
    env_tier: str | None = None,
    *,
    live: bool = True,
    stats: _FetchStats | None = None,
) -> ResolvedApp:
    """Resolve catalog map, then always live-resolve app_id unless live=False."""
    cat = catalog.strip().lower()
    if cat == "internal":
        if not env_tier:
            raise ToolError("env_tier is required for catalog=internal.")
        app = _resolve_internal_app(natco, platform, env_tier)
    elif cat == "prod":
        app = _resolve_prod_app(natco, platform)
    else:
        raise ToolError(f"Unknown catalog '{catalog}'. Use prod or internal.")

    if live:
        return _apply_live_app_id(app, stats=stats)
    return app


def _app_parent(project_id: str, app_id: str) -> str:
    return f"projects/{project_id}/apps/{quote(app_id, safe='')}"


def _auth_headers() -> dict[str, str]:
    token = _firebase_cli_token()
    if not token:
        raise ToolError(_AUTH_HELP)
    return {"Authorization": f"Bearer {token}"}


def _filter_to_query(filt: dict[str, Any] | None) -> list[tuple[str, str]]:
    """Flatten ReportFilters for gRPC-transcoded query params (not JSON filter=)."""
    if not filt:
        return []
    pairs: list[tuple[str, str]] = []
    interval = filt.get("interval") or {}
    if interval.get("startTime"):
        pairs.append(("filter.interval.startTime", interval["startTime"]))
    if interval.get("endTime"):
        pairs.append(("filter.interval.endTime", interval["endTime"]))
    version = filt.get("version") or {}
    for name in version.get("displayNames") or []:
        pairs.append(("filter.version.displayNames", name))
    issue = filt.get("issue") or {}
    if issue.get("id"):
        pairs.append(("filter.issue.id", issue["id"]))
    if issue.get("state"):
        pairs.append(("filter.issue.state", issue["state"]))
    for et in issue.get("errorTypes") or []:
        pairs.append(("filter.issue.errorTypes", et))
    device = filt.get("device") or {}
    for name in device.get("displayNames") or []:
        pairs.append(("filter.device.displayNames", name))
    os_filt = filt.get("operatingSystem") or {}
    for name in os_filt.get("displayNames") or []:
        pairs.append(("filter.operatingSystem.displayNames", name))
    return pairs


def _build_filter(
    interval_start: str | None = None,
    interval_end: str | None = None,
    version_display_names: list[str] | None = None,
    issue_error_types: list[str] | None = None,
    issue_id: str | None = None,
    issue_state: str | None = None,
    device_display_names: list[str] | None = None,
    os_display_names: list[str] | None = None,
) -> dict[str, Any] | None:
    filt: dict[str, Any] = {}
    if interval_start and interval_end:
        filt["interval"] = {"startTime": interval_start, "endTime": interval_end}
    if version_display_names:
        filt["version"] = {"displayNames": version_display_names}
    issue: dict[str, Any] = {}
    if issue_id:
        issue["id"] = issue_id
    if issue_error_types:
        issue["errorTypes"] = issue_error_types
    if issue_state:
        issue["state"] = issue_state
    if issue:
        filt["issue"] = issue
    if device_display_names:
        filt["device"] = {"displayNames": device_display_names}
    if os_display_names:
        filt["operatingSystem"] = {"displayNames": os_display_names}
    return filt or None


def _api_get(
    path: str,
    params: dict[str, Any] | list[tuple[str, str]] | None = None,
    stats: _FetchStats | None = None,
    retries: int = RATE_LIMIT_RETRIES,
) -> dict[str, Any]:
    return _json_get(
        CRASHLYTICS_BASE,
        path,
        params,
        stats=stats,
        retries=retries,
        timeout=120.0,
        api_label="Crashlytics API",
    )


def _get_report(
    app: ResolvedApp,
    report_type: str,
    interval_start: str | None = None,
    interval_end: str | None = None,
    version_display_names: list[str] | None = None,
    issue_error_types: list[str] | None = None,
    issue_state: str | None = None,
    device_display_names: list[str] | None = None,
    os_display_names: list[str] | None = None,
    page_size: int = 10,
    page_token: str | None = None,
    stats: _FetchStats | None = None,
) -> dict[str, Any]:
    parent = _app_parent(app.project_id, app.app_id)
    path = f"{parent}/reports/{report_type}"
    filt = _build_filter(
        interval_start,
        interval_end,
        version_display_names,
        issue_error_types,
        issue_state=issue_state,
        device_display_names=device_display_names,
        os_display_names=os_display_names,
    )
    query: list[tuple[str, str]] = [("pageSize", str(page_size))]
    if page_token:
        query.append(("pageToken", page_token))
    query.extend(_filter_to_query(filt))
    return _api_get(path, query, stats=stats)


def _get_report_groups(
    app: ResolvedApp,
    report_type: str,
    *,
    page_size: int,
    max_groups: int | None = None,
    stats: _FetchStats | None = None,
    **report_kwargs: Any,
) -> list[dict[str, Any]]:
    """Paginate a Crashlytics report until exhausted or ``max_groups`` reached."""
    groups: list[dict[str, Any]] = []
    page_token: str | None = None
    while True:
        payload = _get_report(
            app,
            report_type,
            page_size=page_size,
            page_token=page_token,
            stats=stats,
            **report_kwargs,
        )
        batch = payload.get("groups") or []
        if not isinstance(batch, list):
            batch = []
        groups.extend(batch)
        if max_groups is not None and len(groups) >= max_groups:
            return groups[:max_groups]
        page_token = payload.get("nextPageToken") or None
        if not page_token or not batch:
            break
    return groups


def _fetch_device_os_crashlytics(
    app: ResolvedApp,
    version_display_names: list[str],
    interval_start: str,
    interval_end: str,
    top_devices: int | None = DEFAULT_DEVICE_OS_TOP,
    stats: _FetchStats | None = None,
) -> list[dict[str, Any]]:
    """Device · OS breakdown for FATAL events.

    ``top_devices=None`` → all devices (internal). Otherwise truncate to top N (prod).
    """
    if not version_display_names:
        return []
    device_report = (
        "topAndroidDevices" if app.platform == "android" else "topAppleDevices"
    )
    page_size = (
        top_devices if top_devices is not None else INTERNAL_DEVICE_OS_PAGE
    )
    device_groups = _get_report_groups(
        app,
        device_report,
        page_size=max(page_size, 1),
        max_groups=top_devices,
        stats=stats,
        interval_start=interval_start,
        interval_end=interval_end,
        version_display_names=version_display_names,
        issue_error_types=["FATAL"],
    )
    # Reuse existing parser shape
    devices_payload = {"groups": device_groups}
    devices = _parse_device_groups(devices_payload)
    rows: list[dict[str, Any]] = []
    os_page = 10 if top_devices is not None else INTERNAL_DEVICE_OS_PAGE
    for device in devices:
        os_groups = _get_report_groups(
            app,
            "topOperatingSystems",
            page_size=os_page,
            max_groups=None if top_devices is None else 10,
            stats=stats,
            interval_start=interval_start,
            interval_end=interval_end,
            version_display_names=version_display_names,
            issue_error_types=["FATAL"],
            device_display_names=[device["displayName"]],
        )
        for os_row in _parse_os_groups({"groups": os_groups}):
            rows.append(
                {
                    "device": _format_device_label(
                        device["displayName"], device.get("marketingName", "")
                    ),
                    "os": _format_os_label(os_row["displayName"]),
                    "events": os_row["eventsCount"],
                }
            )
    rows.sort(key=lambda r: r["events"], reverse=True)
    if top_devices is not None:
        return rows[:top_devices]
    return rows


def _fetch_device_os_bigquery(
    app: ResolvedApp,
    version_display: str,
    interval_start: str,
    interval_end: str,
    stats: _FetchStats | None = None,
    limit: int | None = DEFAULT_TOP_AFFECTED_DEVICES,
) -> list[dict[str, Any]]:
    """BigQuery-only Top affected devices (impacted users · events · issues)."""
    if not app.alias or not _bq_enabled(app.alias):
        return []
    try:
        import bigquery_server as bq
    except ImportError as exc:
        raise ToolError(f"BigQuery helper unavailable: {exc}") from exc

    if stats:
        stats.api_calls += 1
    bq_limit = (
        INTERNAL_TOP_AFFECTED_DEVICES if limit is None else limit
    )
    return bq.fetch_top_affected_devices(
        app_alias=app.alias,
        version=version_display,
        interval_start=interval_start,
        interval_end=interval_end,
        limit=bq_limit,
        platform=app.platform,
    )


def _group_metric(group: dict[str, Any], field: str = "eventsCount") -> int:
    metrics = group.get("metrics", {})
    if isinstance(metrics, list):
        if not metrics:
            return 0
        metrics = metrics[0]
    if not isinstance(metrics, dict):
        return 0
    if field in metrics:
        return int(metrics[field])
    for key in ("eventsCount", "impactedUsersCount", "sessionsCount"):
        if key in metrics:
            return int(metrics[key])
    return 0


def _parse_named_groups(
    payload: dict[str, Any],
    group_key: str,
    *,
    extra_fields: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Parse Crashlytics report groups keyed by version/device/operatingSystem."""
    rows: list[dict[str, Any]] = []
    for group in payload.get("groups", []):
        obj = group.get(group_key, {}) or {}
        display = obj.get("displayName") or obj.get("display_name")
        if not display:
            continue
        row: dict[str, Any] = {
            "displayName": display,
            "eventsCount": _group_metric(group),
        }
        for field in extra_fields:
            row[field] = obj.get(field, "")
        rows.append(row)
    return rows


def _parse_version_groups(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return _parse_named_groups(payload, "version")


def _console_time_slug(interval_start: str, interval_end: str) -> str:
    """Map report window to a Crashlytics console relative time (``90d``, ``7d``, …)."""
    try:
        start = _parse_iso_utc(interval_start)
        end = _parse_iso_utc(interval_end)
    except Exception:
        return "90d"
    days = max((end - start).total_seconds() / 86400.0, 0.0)
    if days <= 1.5:
        return "24h"
    if days <= 3.5:
        return "3d"
    if days <= 8:
        return "7d"
    if days <= 35:
        return "30d"
    return "90d"


def _console_app_key(platform: str, package: str) -> str:
    """``android:com.foo`` / ``ios:com.foo`` — matches dashboard deep links."""
    pkg = (package or "").strip()
    if not pkg:
        return ""
    plat = (platform or "android").strip().lower()
    if plat == "ios":
        return f"ios:{pkg}"
    return f"android:{pkg}"


def _issue_preferred_version_display(issue: dict[str, Any]) -> str | None:
    """Single build for console ``versions=`` — never the full family list."""
    builds = issue.get("builds") or []
    if isinstance(builds, list) and builds:
        top = builds[0]
        if isinstance(top, dict):
            display = (top.get("display") or "").strip()
            if display:
                return display
    return None


def console_friendly_issue_uri(
    *,
    project_id: str,
    platform: str,
    package: str,
    issue_id: str,
    time_slug: str,
    version_display: str | None = None,
    error_type: str = "FATAL",
) -> str:
    """Build a dashboard-style issue URL that loads charts/events reliably.

    API ``issue.uri`` uses ``/v1/appid/…/1:…:android:…``, absolute ``time=ms:ms``,
    and every family build in ``versions`` — the console often shows empty data.
    Dashboard links use package app key, relative ``time=90d``, ``types=crash|anr``,
    and at most one version.
    """
    pid = (project_id or "").strip()
    iid = (issue_id or "").strip()
    app_key = _console_app_key(platform, package)
    if not pid or not iid or not app_key:
        return ""
    types = "anr" if (error_type or "").upper() == "ANR" else "crash"
    parts = [f"types={types}", f"time={quote(time_slug or '90d', safe='')}"]
    ver = (version_display or "").strip()
    if ver:
        # Console keeps parentheses literal: versions=2.0.1450%20(15528)
        parts.append(f"versions={quote(ver, safe='()')}")
    return (
        f"https://console.firebase.google.com/project/{pid}/crashlytics/app/"
        f"{app_key}/issues/{iid}?{'&'.join(parts)}"
    )


def _rewrite_issue_console_uris(
    issues: list[dict[str, Any]],
    app: ResolvedApp,
    interval_start: str,
    interval_end: str,
    *,
    error_type: str = "FATAL",
    time_slug: str | None = None,
    fallback_version: str | None = None,
) -> None:
    """Replace API deep links with console-friendly URLs (in place)."""
    if not issues:
        return
    package = (app.package or "").strip()
    if not package or not app.project_id:
        return
    slug = time_slug or _console_time_slug(interval_start, interval_end)
    # Only pin a version when we have exactly one unambiguous display name.
    family_fallback = (fallback_version or "").strip() or None
    for issue in issues:
        iid = issue.get("id")
        if not iid:
            continue
        preferred = _issue_preferred_version_display(issue) or family_fallback
        rewritten = console_friendly_issue_uri(
            project_id=app.project_id,
            platform=app.platform,
            package=package,
            issue_id=str(iid),
            time_slug=slug,
            version_display=preferred,
            error_type=error_type,
        )
        if rewritten:
            issue["uri"] = rewritten


def _parse_issue_groups(
    payload: dict[str, Any],
    *,
    allowed_states: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Parse topIssues groups. allowed_states=None keeps OPEN only (prod default)."""
    allow = allowed_states if allowed_states is not None else OPEN_STATES
    rows = []
    for group in payload.get("groups", []):
        issue = group.get("issue", {})
        if not issue:
            continue
        state = (issue.get("state") or "OPEN").upper()
        if state in EXCLUDED_STATES:
            continue
        if allow and state not in allow:
            continue
        signals = []
        for sig in issue.get("signals", []) or []:
            if isinstance(sig, dict):
                signals.append(sig.get("signal") or sig.get("type"))
            else:
                signals.append(sig)
        rows.append(
            {
                "id": issue.get("id"),
                "title": issue.get("title", ""),
                "subtitle": issue.get("subtitle", ""),
                "state": state,
                "status": state,
                "events": _group_metric(group),
                "users": _group_metric(group, "impactedUsersCount"),
                "uri": issue.get("uri", ""),
                "signals": [s for s in signals if s],
            }
        )
    return rows


def _issue_states_for_catalog(catalog: str) -> tuple[str, ...]:
    if catalog.strip().lower() == "internal":
        return INTERNAL_ISSUE_STATES
    return PROD_ISSUE_STATES


def _merge_issue_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Dedupe by issue id; keep highest events; prefer CLOSED when events tie and both seen."""
    best: dict[str, dict[str, Any]] = {}
    for row in rows:
        iid = row.get("id")
        if not iid:
            continue
        prev = best.get(iid)
        if prev is None:
            best[iid] = row
            continue
        if row["events"] > prev["events"]:
            best[iid] = row
        elif row["events"] == prev["events"] and row.get("state") == "CLOSED":
            best[iid] = row
    merged = list(best.values())
    merged.sort(key=lambda r: r.get("events", 0), reverse=True)
    return merged


def _build_number_from_display(display: str) -> str:
    """``2.0.1470 (15805)`` → ``15805``."""
    m = re.search(r"\((\d+)\)\s*$", (display or "").strip())
    return m.group(1) if m else (display or "").strip()


def _short_version_from_display(display: str) -> str:
    """``2.0.1470 (15805)`` / ``2.0.1470`` → ``1470``."""
    m = re.search(r"2\.0\.(\d+)", display or "")
    if m:
        return m.group(1)
    m2 = re.search(r"\b(\d{3,5})\b", display or "")
    return m2.group(1) if m2 else ""


def _format_builds_label(
    entries: list[dict[str, Any]],
    version_short: str,
) -> str:
    """``1470 · 15544, 15541`` — builds that have the issue; no event counts."""
    if not entries:
        return "—"
    body = ", ".join(str(e["build"]) for e in entries if e.get("build") is not None)
    if not body:
        return "—"
    return f"{version_short} · {body}" if version_short else body


def _attach_issue_build_attribution(
    app: ResolvedApp,
    issues: list[dict[str, Any]],
    version_builds: list[str],
    interval_start: str,
    interval_end: str,
    error_type: str,
    states: tuple[str, ...],
    stats: _FetchStats | None,
) -> None:
    """Add ``builds`` and ``builds_label`` on each issue (internal multi-build scope).

    Attributes FATAL and ANR issues across **all** ``version_builds`` (parallel
    workers). Label lists only builds where the issue appears (no event counts,
    no ``N builds`` / ``+N more`` summaries).
    """
    if not issues:
        return
    version_builds = [b for b in version_builds if (b or "").strip()]
    version_short = (
        _short_version_from_display(version_builds[0]) if version_builds else ""
    )
    if not version_builds:
        for issue in issues:
            issue["builds"] = []
            issue["builds_label"] = "—"
        return
    if len(version_builds) <= 1:
        only = version_builds[0] if version_builds else ""
        build_num = _build_number_from_display(only) if only else "—"
        for issue in issues:
            issue["builds"] = (
                [{"build": build_num, "display": only, "events": issue.get("events", 0)}]
                if only
                else []
            )
            issue["builds_label"] = (
                _format_builds_label(
                    [{"build": build_num, "events": issue.get("events", 0)}],
                    version_short,
                )
                if only
                else "—"
            )
        return

    attribution: dict[str, list[dict[str, Any]]] = defaultdict(list)

    def _one_build(build_display: str) -> tuple[str, list[dict[str, Any]]]:
        build_rows = _fetch_top_issues(
            app,
            interval_start=interval_start,
            interval_end=interval_end,
            version_display_names=[build_display],
            error_type=error_type,
            states=states,
            page_size=INTERNAL_ISSUE_BUILD_PAGE,
            stats=stats,
        )
        build_num = _build_number_from_display(build_display)
        rows = [
            {
                "build": build_num,
                "display": build_display,
                "events": row.get("events", 0),
                "id": row["id"],
            }
            for row in build_rows
            if row.get("id")
        ]
        return build_display, rows

    workers = max(1, min(BUILD_ATTR_WORKERS, len(version_builds)))
    print(
        f"[crashlytics] build-attr {error_type}: {len(version_builds)} builds "
        f"workers={workers}",
        file=sys.stderr,
        flush=True,
    )
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_one_build, b) for b in version_builds]
        for fut in as_completed(futures):
            _build_display, rows = fut.result()
            for row in rows:
                iid = row.pop("id")
                attribution[iid].append(row)

    for issue in issues:
        entries = attribution.get(issue["id"], [])
        entries.sort(key=lambda e: e["events"], reverse=True)
        issue["builds"] = entries
        issue["builds_label"] = _format_builds_label(entries, version_short)


def _is_exact_build_request(version_requested: str) -> bool:
    """True when user pinned a specific build, e.g. ``2.0.1470 (15805)``."""
    return bool(re.search(r"\(\d+\)\s*$", version_requested.strip()))


def _version_filter_names(version_info: dict[str, Any]) -> list[str]:
    """Crashlytics filter displayNames — all builds for internal family, else one."""
    builds = version_info.get("version_builds")
    if isinstance(builds, list) and builds:
        return builds
    resolved = version_info.get("version_resolved")
    return [resolved] if resolved else []


def _fetch_top_issues(
    app: ResolvedApp,
    *,
    interval_start: str,
    interval_end: str,
    version_display_names: list[str],
    error_type: str,
    states: tuple[str, ...],
    page_size: int,
    stats: _FetchStats | None = None,
) -> list[dict[str, Any]]:
    """Fetch topIssues for one or more issue states and merge."""
    if not version_display_names:
        return []
    allow = set(states)
    collected: list[dict[str, Any]] = []
    for state in states:
        payload = _get_report(
            app,
            "topIssues",
            interval_start=interval_start,
            interval_end=interval_end,
            version_display_names=version_display_names,
            issue_error_types=[error_type],
            issue_state=state,
            page_size=page_size,
            stats=stats,
        )
        collected.extend(_parse_issue_groups(payload, allowed_states=allow))
    return _merge_issue_rows(collected)


def _parse_device_groups(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse device rows from Crashlytics device reports.

    Android ``topAndroidDevices`` puts ``device`` on each group. Apple
    ``topAppleDevices`` nests devices under ``subgroups`` (often under an OS
    category group). Flatten both shapes and dedupe by ``displayName``.
    """
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(device_obj: dict[str, Any], events: int) -> None:
        display = (
            device_obj.get("displayName") or device_obj.get("display_name") or ""
        ).strip()
        if not display or display in seen:
            return
        seen.add(display)
        rows.append(
            {
                "displayName": display,
                "eventsCount": int(events),
                "marketingName": device_obj.get("marketingName", "") or "",
            }
        )

    for group in payload.get("groups", []) or []:
        if not isinstance(group, dict):
            continue
        # Apple: devices live in subgroups.
        subgroups = group.get("subgroups")
        if isinstance(subgroups, list) and subgroups:
            for sub in subgroups:
                if not isinstance(sub, dict):
                    continue
                device_obj = sub.get("device") or {}
                if not isinstance(device_obj, dict):
                    continue
                _add(device_obj, _group_metric(sub) or _group_metric(group))
            continue
        # Android / flat: device on the group.
        device_obj = group.get("device") or {}
        if isinstance(device_obj, dict) and (
            device_obj.get("displayName") or device_obj.get("display_name")
        ):
            _add(device_obj, _group_metric(group))

    rows.sort(key=lambda r: r["eventsCount"], reverse=True)
    return rows


def _parse_os_groups(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return _parse_named_groups(payload, "operatingSystem")


def _format_os_label(display_name: str) -> str:
    text = display_name.strip()
    match = re.match(r"^(Android|iOS)\s*\(([^)]+)\)$", text, re.I)
    if match:
        return f"{match.group(1)} {match.group(2)}"
    return text


def _format_device_label(display_name: str, marketing_name: str = "") -> str:
    text = display_name.strip()
    match = re.match(r"^(.+?)\s*\(([^)]+)\)$", text)
    parsed = f"{match.group(1)} {match.group(2)}" if match else text
    mn = (marketing_name or "").strip()
    if mn and mn not in parsed and not (match and mn == match.group(2)):
        return mn
    return parsed


def _version_pattern(version_requested: str) -> str:
    v = version_requested.strip()
    if re.match(r"^\d+\.\d+\.\d+", v):
        return v
    if re.match(r"^\d+$", v):
        return f"2.0.{v}"
    return v


def _version_family(display_name: str) -> str:
    """Strip build suffix: '2.0.1470 (15740)' → '2.0.1470'."""
    text = (display_name or "").strip()
    if not text:
        return ""
    paren = text.find(" (")
    if paren > 0:
        text = text[:paren].strip()
    m = re.match(r"^(\d+\.\d+\.\d+)", text)
    if m:
        return m.group(1)
    if re.match(r"^\d+$", text):
        return f"2.0.{text}"
    return text


def _version_sort_key(family: str) -> tuple[int, ...]:
    """Sort key for version number (higher first when reverse=True)."""
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", (family or "").strip())
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m2 = re.match(r"^(\d+)$", (family or "").strip())
    if m2:
        return (2, 0, int(m2.group(1)))
    return (0, 0, 0)


def _short_version_token(family: str) -> str:
    """Prefer internal shorthand 1470 from 2.0.1470; else keep x.y.z."""
    m = re.match(r"^2\.0\.(\d+)$", (family or "").strip())
    if m:
        return m.group(1)
    return (family or "").strip()


def _traffic_rank(row: dict[str, Any]) -> tuple[int, int, int]:
    return (
        int(row.get("fatalEvents", 0)),
        int(row.get("anrEvents", 0)),
        int(row.get("eventsCount", 0)),
    )


def _collect_version_rows(
    app: ResolvedApp,
    interval_start: str,
    interval_end: str,
    stats: _FetchStats | None = None,
) -> list[dict[str, Any]]:
    """Merge FATAL + ANR topVersions for the window (never widen)."""
    fatal_payload = _get_report(
        app,
        "topVersions",
        interval_start=interval_start,
        interval_end=interval_end,
        issue_error_types=["FATAL"],
        page_size=100,
        stats=stats,
    )
    anr_payload = _get_report(
        app,
        "topVersions",
        interval_start=interval_start,
        interval_end=interval_end,
        issue_error_types=["ANR"],
        page_size=100,
        stats=stats,
    )
    by_name: dict[str, dict[str, Any]] = {}
    for row in _parse_version_groups(fatal_payload):
        by_name[row["displayName"]] = {
            "displayName": row["displayName"],
            "eventsCount": row["eventsCount"],
            "fatalEvents": row["eventsCount"],
            "anrEvents": 0,
        }
    for row in _parse_version_groups(anr_payload):
        name = row["displayName"]
        if name in by_name:
            by_name[name]["anrEvents"] = row["eventsCount"]
        else:
            by_name[name] = {
                "displayName": name,
                "eventsCount": row["eventsCount"],
                "fatalEvents": 0,
                "anrEvents": row["eventsCount"],
            }
    return list(by_name.values())


def select_top_versions_by_number(
    app: ResolvedApp,
    interval_start: str,
    interval_end: str,
    count: int = 3,
    stats: _FetchStats | None = None,
) -> dict[str, Any]:
    """Pick highest version numbers in-window; note highest-traffic build per family."""
    n = max(1, min(int(count), 20))
    all_versions = _collect_version_rows(app, interval_start, interval_end, stats)
    # family → {sort_key, best_build_by_traffic, total_fatals/anrs}
    families: dict[str, dict[str, Any]] = {}
    for row in all_versions:
        family = _version_family(row["displayName"])
        if not family:
            continue
        entry = families.get(family)
        if entry is None:
            families[family] = {
                "family": family,
                "token": _short_version_token(family),
                "sort_key": _version_sort_key(family),
                "best_build": row["displayName"],
                "best_rank": _traffic_rank(row),
                "fatal_events": int(row.get("fatalEvents", 0)),
                "anr_events": int(row.get("anrEvents", 0)),
            }
            continue
        entry["fatal_events"] += int(row.get("fatalEvents", 0))
        entry["anr_events"] += int(row.get("anrEvents", 0))
        rank = _traffic_rank(row)
        if rank > entry["best_rank"]:
            entry["best_rank"] = rank
            entry["best_build"] = row["displayName"]

    ranked = sorted(
        families.values(), key=lambda e: e["sort_key"], reverse=True
    )
    selected = ranked[:n]
    versions = [e["token"] for e in selected]
    details = [
        {
            "version": e["token"],
            "family": e["family"],
            "highest_traffic_build": e["best_build"],
            "fatal_events": e["fatal_events"],
            "anr_events": e["anr_events"],
        }
        for e in selected
    ]
    return {
        "method": "highest_version_number",
        "count_requested": n,
        "versions": versions,
        "details": details,
        "candidates_in_window": len(families),
        "note": (
            "Versions ordered by version number (e.g. 1470 > 1460). "
            "For internal, the bundle aggregates all builds per version family "
            "(not only the highest-traffic build)."
            if versions
            else "No FATAL or ANR version traffic in the requested period."
        ),
    }


def resolve_version_display(
    app: ResolvedApp,
    version_requested: str,
    interval_start: str,
    interval_end: str,
    stats: _FetchStats | None = None,
) -> dict[str, Any]:
    """Resolve version within the requested interval only (never widen the window).

    Prod / ``live``:
    - User version (e.g. 1470 / 2.0.1470): match that family → highest-traffic build
    - Exact displayName with build: match that row → highest traffic among hits
    - ``live`` / ``@live``: highest-traffic build across all versions in the window

    Internal (version family shorthand, not ``live``, not exact build pin):
    - Aggregate **all builds** of the family (e.g. every ``2.0.1470 (…)`` row in-window)
    """
    all_versions = _collect_version_rows(app, interval_start, interval_end, stats)

    if version_requested.strip().lower() in ("live", "@live"):
        if not all_versions:
            return {
                "version_requested": version_requested,
                "version_resolved": None,
                "version_builds": [],
                "fatal_builds": [],
                "anr_builds": [],
                "fatal_events": 0,
                "anr_events": 0,
                "no_events_in_window": True,
                "reason": "No FATAL or ANR events in requested period",
            }
        best = max(all_versions, key=_traffic_rank)
        return {
            "version_requested": version_requested,
            "version_resolved": best["displayName"],
            "version_builds": [best["displayName"]],
            "fatal_builds": [best["displayName"]] if int(best.get("fatalEvents", 0)) > 0 else [],
            "anr_builds": [best["displayName"]] if int(best.get("anrEvents", 0)) > 0 else [],
            "fatal_events": best.get("fatalEvents", 0),
            "anr_events": best.get("anrEvents", 0),
            "eventsCount": best["eventsCount"],
            "resolution": "live_rank1",
        }

    pattern = _version_pattern(version_requested)
    candidates = [row for row in all_versions if pattern in row["displayName"]]
    if not candidates:
        return {
            "version_requested": version_requested,
            "version_resolved": pattern,
            "version_builds": [],
            "fatal_builds": [],
            "anr_builds": [],
            "fatal_events": 0,
            "anr_events": 0,
            "no_events_in_window": True,
            "reason": f"No FATAL or ANR for '{pattern}' in requested period — report zeros",
        }

    internal_all_builds = (
        app.catalog == "internal"
        and not _is_exact_build_request(version_requested)
    )
    if internal_all_builds:
        family = _version_family(candidates[0]["displayName"])
        builds = [row["displayName"] for row in candidates]
        # Highest-traffic first (stable order for builds_label when many builds).
        fatal_ranked = sorted(
            [row for row in candidates if int(row.get("fatalEvents", 0)) > 0],
            key=lambda r: int(r.get("fatalEvents", 0)),
            reverse=True,
        )
        anr_ranked = sorted(
            [row for row in candidates if int(row.get("anrEvents", 0)) > 0],
            key=lambda r: int(r.get("anrEvents", 0)),
            reverse=True,
        )
        fatal_builds = [row["displayName"] for row in fatal_ranked]
        anr_builds = [row["displayName"] for row in anr_ranked]
        fatal_total = sum(int(row.get("fatalEvents", 0)) for row in candidates)
        anr_total = sum(int(row.get("anrEvents", 0)) for row in candidates)
        events_total = sum(int(row.get("eventsCount", 0)) for row in candidates)
        return {
            "version_requested": version_requested,
            "version_resolved": family or pattern,
            "version_builds": builds,
            "fatal_builds": fatal_builds,
            "anr_builds": anr_builds,
            "fatal_events": fatal_total,
            "anr_events": anr_total,
            "eventsCount": events_total,
            "resolution": "internal_all_builds",
        }

    best = max(candidates, key=_traffic_rank)
    return {
        "version_requested": version_requested,
        "version_resolved": best["displayName"],
        "version_builds": [best["displayName"]],
        "fatal_builds": [best["displayName"]] if int(best.get("fatalEvents", 0)) > 0 else [],
        "anr_builds": [best["displayName"]] if int(best.get("anrEvents", 0)) > 0 else [],
        "fatal_events": best.get("fatalEvents", 0),
        "anr_events": best.get("anrEvents", 0),
        "eventsCount": best["eventsCount"],
        "resolution": "pattern_match",
    }


def _zero_traffic_cell(
    app: ResolvedApp,
    version_requested: str,
    version_label: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """No FATAL/ANR in the requested window — zeros, not a failed cell."""
    return {
        "natco": app.natco,
        "env_tier": app.env_tier,
        "platform": app.platform,
        "catalog": app.catalog,
        "app_alias": app.alias,
        "app_id": app.app_id,
        "project_id": app.project_id,
        "resolution_source": app.resolution_source,
        "version_requested": version_requested,
        "version_resolved": version_label,
        "fatals": 0,
        "anrs": 0,
        "share_pct": None,
        "top_issues_fatal": [],
        "top_issues_anr": [],
        "issue_states": list(_issue_states_for_catalog(app.catalog)),
        "device_os": [],
        "device_os_source": "none",
        "bq_enabled": _bq_enabled(app.alias),
        "bq_kpis": None,
        "fresh_3d": [],
        "no_events_in_window": True,
        "data_gaps": [],
        "note": reason
        or "No FATAL or ANR events in the requested period for this version.",
    }


def _fetch_bq_kpis(
    app: ResolvedApp,
    version_display: str,
    interval_start: str,
    interval_end: str,
    stats: _FetchStats | None = None,
) -> dict[str, Any] | None:
    if not app.alias or not _bq_enabled(app.alias):
        return None
    try:
        import bigquery_server as bq
    except ImportError:
        return None
    if stats:
        stats.api_calls += 1
    payload = bq.bigquery_get_report_metrics(
        app_alias=app.alias,
        version=version_display,
        interval_start=interval_start,
        interval_end=interval_end,
    )
    return payload.get("report_kpis")


def _parse_iso_utc(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc)


def _fresh_3d_interval(interval_end: str) -> tuple[str, str]:
    start_dt = _parse_iso_utc(interval_end) - timedelta(days=3)
    return (
        start_dt.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        interval_end,
    )


def _fetch_fresh_3d_new_issues(
    app: ResolvedApp,
    version_display_names: list[str],
    interval_start: str,
    interval_end: str,
    stats: _FetchStats | None = None,
    page_size: int = 10,
    issue_states: tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    """New FATAL issues in the last 3 days for this version.

    Definition: present in the last-3d topIssues window, and absent from the
    prior lookback (main interval_start → fresh_start) for the same version.
    Does not use SIGNAL_FRESH (misses new-but-repetitive issues).

    **FATAL only** — never NON_FATAL, never ANR.
    """
    states = issue_states or _issue_states_for_catalog(app.catalog)
    fresh_start, fresh_end = _fresh_3d_interval(interval_end)
    fresh_start_dt = _parse_iso_utc(fresh_start)
    prior_start_dt = _parse_iso_utc(interval_start)

    # Main period still covering / shorter than 3d → no meaningful prior window.
    if prior_start_dt >= fresh_start_dt:
        return []

    if not version_display_names:
        return []

    fresh_rows = _fetch_top_issues(
        app,
        interval_start=fresh_start,
        interval_end=fresh_end,
        version_display_names=version_display_names,
        error_type="FATAL",
        states=states,
        page_size=page_size,
        stats=stats,
    )
    if not fresh_rows:
        return []

    prior_rows = _fetch_top_issues(
        app,
        interval_start=interval_start,
        interval_end=fresh_start,
        version_display_names=version_display_names,
        error_type="FATAL",
        states=states,
        page_size=max(page_size, 50),
        stats=stats,
    )
    prior_ids = {r["id"] for r in prior_rows if r.get("id")}

    new_rows = [r for r in fresh_rows if r.get("id") and r["id"] not in prior_ids]
    for row in new_rows:
        row["fresh_method"] = "window_diff"
        row["fresh_window"] = {"start": fresh_start, "end": fresh_end}
    return new_rows[:5]


def _fetch_cell(
    app: ResolvedApp,
    version_requested: str,
    interval_start: str,
    interval_end: str,
    include_fresh_3d: bool,
    force_device_os_source: str | None,
    stats: _FetchStats,
) -> dict[str, Any]:
    version_info = resolve_version_display(
        app, version_requested, interval_start, interval_end, stats=stats
    )
    version_resolved = version_info.get("version_resolved")
    version_filter_names = _version_filter_names(version_info)
    if version_info.get("no_events_in_window") or not version_resolved:
        stats.cells_ok += 1
        label = version_resolved or _version_pattern(version_requested)
        return _zero_traffic_cell(
            app,
            version_requested,
            label,
            version_info.get("reason"),
        )

    issue_states = _issue_states_for_catalog(app.catalog)
    is_internal = app.catalog == "internal"
    fatal_page = INTERNAL_ISSUE_PAGE_FATAL if is_internal else DEFAULT_ISSUE_PAGE_FATAL
    anr_page = INTERNAL_ISSUE_PAGE_ANR if is_internal else DEFAULT_ISSUE_PAGE_ANR

    fatal_issues = _fetch_top_issues(
        app,
        interval_start=interval_start,
        interval_end=interval_end,
        version_display_names=version_filter_names,
        error_type="FATAL",
        states=issue_states,
        page_size=fatal_page,
        stats=stats,
    )
    anr_issues = _fetch_top_issues(
        app,
        interval_start=interval_start,
        interval_end=interval_end,
        version_display_names=version_filter_names,
        error_type="ANR",
        states=issue_states,
        page_size=anr_page,
        stats=stats,
    )

    if is_internal:
        fatal_builds = version_info.get("fatal_builds") or version_filter_names
        anr_builds = version_info.get("anr_builds") or version_filter_names
        _attach_issue_build_attribution(
            app,
            fatal_issues,
            fatal_builds,
            interval_start,
            interval_end,
            "FATAL",
            issue_states,
            stats,
        )
        _attach_issue_build_attribution(
            app,
            anr_issues,
            anr_builds,
            interval_start,
            interval_end,
            "ANR",
            issue_states,
            stats,
        )
    # Totals already collected in resolve_version_display — do not re-fetch topVersions.
    fatal_total = int(version_info.get("fatal_events") or 0)
    anr_total = int(version_info.get("anr_events") or 0)

    top_fatal = fatal_issues[0] if fatal_issues else None
    share_pct = None
    if top_fatal and fatal_total > 0:
        share_pct = round(100 * top_fatal["events"] / fatal_total, 1)

    fresh_3d: list[dict[str, Any]] = []
    if include_fresh_3d:
        fresh_3d = _fetch_fresh_3d_new_issues(
            app,
            version_filter_names,
            interval_start,
            interval_end,
            stats=stats,
            issue_states=issue_states,
        )
        if is_internal and fresh_3d:
            fatal_builds = version_info.get("fatal_builds") or version_filter_names
            fresh_start, fresh_end = _fresh_3d_interval(interval_end)
            _attach_issue_build_attribution(
                app,
                fresh_3d,
                fatal_builds,
                fresh_start,
                fresh_end,
                "FATAL",
                issue_states,
                stats,
            )

    bq_on = _bq_enabled(app.alias)
    device_os_source = "crashlytics_nested_filters"
    device_os: list[dict[str, Any]] = []
    bq_kpis = None
    data_gaps: list[str] = []
    # Internal: all FATAL device·OS rows; Live External: top 5.
    device_limit: int | None = None if is_internal else DEFAULT_DEVICE_OS_TOP
    bq_device_limit: int | None = (
        None if is_internal else DEFAULT_TOP_AFFECTED_DEVICES
    )

    use_bq = bq_on and force_device_os_source != "crashlytics"
    if force_device_os_source == "bigquery":
        use_bq = bq_on

    if use_bq:
        try:
            device_os = _fetch_device_os_bigquery(
                app,
                version_resolved,
                interval_start,
                interval_end,
                stats,
                limit=bq_device_limit,
            )
            device_os_source = "bigquery"
        except Exception as exc:
            data_gaps.append(f"BQ top affected devices failed: {exc}")
            device_os = _fetch_device_os_crashlytics(
                app,
                version_filter_names,
                interval_start,
                interval_end,
                top_devices=device_limit,
                stats=stats,
            )
            device_os_source = "crashlytics_fallback"
        try:
            bq_kpis = _fetch_bq_kpis(
                app, version_resolved, interval_start, interval_end, stats
            )
        except Exception as exc:
            data_gaps.append(f"BQ kpis failed: {exc}")
    else:
        # Non-BQ markets: Crashlytics Device · OS fallback (FATAL events only)
        device_os = _fetch_device_os_crashlytics(
            app,
            version_filter_names,
            interval_start,
            interval_end,
            top_devices=device_limit,
            stats=stats,
        )

    fatal_panel = (
        fatal_issues if is_internal else fatal_issues[:PROD_ISSUE_PANEL_LIMIT]
    )
    anr_panel = anr_issues if is_internal else anr_issues[:PROD_ISSUE_PANEL_LIMIT]

    # Console-friendly deep links (API uri often shows empty charts in the UI).
    single_version = (
        version_filter_names[0]
        if len(version_filter_names) == 1
        else None
    )
    time_slug = _console_time_slug(interval_start, interval_end)
    _rewrite_issue_console_uris(
        fatal_panel,
        app,
        interval_start,
        interval_end,
        error_type="FATAL",
        time_slug=time_slug,
        fallback_version=single_version,
    )
    _rewrite_issue_console_uris(
        anr_panel,
        app,
        interval_start,
        interval_end,
        error_type="ANR",
        time_slug=time_slug,
        fallback_version=single_version,
    )
    if fresh_3d:
        _rewrite_issue_console_uris(
            fresh_3d,
            app,
            interval_start,
            interval_end,
            error_type="FATAL",
            time_slug="3d",
            fallback_version=single_version,
        )

    stats.cells_ok += 1
    return {
        "natco": app.natco,
        "env_tier": app.env_tier,
        "platform": app.platform,
        "catalog": app.catalog,
        "app_alias": app.alias,
        "app_id": app.app_id,
        "project_id": app.project_id,
        "package": app.package,
        "resolution_source": app.resolution_source,
        "version_requested": version_requested,
        "version_resolved": version_resolved,
        "version_builds": version_info.get("version_builds") or version_filter_names,
        "version_resolution": version_info.get("resolution"),
        "fatals": fatal_total,
        "anrs": anr_total,
        "share_pct": share_pct,
        "top_issues_fatal": fatal_panel,
        "top_issues_anr": anr_panel,
        "issue_states": list(issue_states),
        "device_os": device_os,
        "device_os_source": device_os_source,
        "bq_enabled": bq_on,
        "bq_kpis": bq_kpis,
        "fresh_3d": fresh_3d,
        "data_gaps": data_gaps,
    }


def _trim_event(event: dict[str, Any], trim_stack: bool) -> dict[str, Any]:
    if not trim_stack:
        return event
    keep = {
        "name",
        "eventId",
        "eventTime",
        "issueTitle",
        "issueSubtitle",
        "platform",
        "version",
        "device",
        "operatingSystem",
        "issue",
    }
    trimmed = {k: event[k] for k in keep if k in event}
    if "issue" in event and isinstance(event["issue"], dict):
        trimmed["issue"] = {
            k: event["issue"][k]
            for k in ("id", "title", "subtitle", "state", "uri")
            if k in event["issue"]
        }
    return trimmed


def _handle_errors(fn):
    if inspect.iscoroutinefunction(fn):

        @wraps(fn)
        async def async_wrapper(*args, **kwargs):
            try:
                return await fn(*args, **kwargs)
            except ToolError:
                raise
            except Exception as exc:
                raise ToolError(str(exc)) from exc

        return async_wrapper

    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(str(exc)) from exc

    return wrapper


@mcp.tool()
@_handle_errors
def crashlytics_resolve_app(
    catalog: str,
    natco: str,
    platform: str,
    env_tier: str | None = None,
) -> dict[str, Any]:
    """Resolve NatCo + platform (+ env_tier for internal) to project/package from
    catalog, then live-resolve app_id via Firebase Management API."""
    _clear_app_list_cache()
    stats = _FetchStats()
    app = resolve_app_record(catalog, natco, platform, env_tier, stats=stats)
    return {
        "catalog": app.catalog,
        "natco": app.natco,
        "platform": app.platform,
        "env_tier": app.env_tier,
        "project_id": app.project_id,
        "app_id": app.app_id,
        "package": app.package,
        "app_name": app.app_name,
        "alias": app.alias,
        "resolution_source": app.resolution_source,
        "bq_enabled": _bq_enabled(app.alias),
        "fetch_stats": stats.to_dict(),
    }


@mcp.tool()
@_handle_errors
def crashlytics_resolve_version(
    catalog: str,
    natco: str,
    platform: str,
    version: str,
    interval_start: str,
    interval_end: str,
    env_tier: str | None = None,
) -> dict[str, Any]:
    """Resolve version shorthand (e.g. 1470) to Crashlytics displayName via topVersions."""
    _clear_app_list_cache()
    stats = _FetchStats()
    app = resolve_app_record(catalog, natco, platform, env_tier, stats=stats)
    result = resolve_version_display(
        app, version, interval_start, interval_end, stats=stats
    )
    result["app_id"] = app.app_id
    result["resolution_source"] = app.resolution_source
    result["fetch_stats"] = stats.to_dict()
    return result


@mcp.tool()
@_handle_errors
def crashlytics_select_versions(
    catalog: str,
    natco: str,
    platform: str,
    interval_start: str,
    interval_end: str,
    env_tier: str | None = None,
    count: int = 3,
) -> dict[str, Any]:
    """Internal catalog only — select highest version numbers (not by traffic).

    **Only** ``catalog=internal``. Reject Live External / prod — those use
    ``versions: ["live"]`` (rank-1 by traffic) via the bundle.

    Uses Crashlytics topVersions in ``interval_start``–``interval_end``. Unique
    version families (e.g. 2.0.1470) are sorted by version number descending
    (1470 > 1460 > 1450) and the top ``count`` are returned as shorthand tokens
    for ``crashlytics_stability_bundle`` ``versions``.

    Per selected version, ``details[].highest_traffic_build`` notes the busiest
    build in-window; the bundle aggregates **all builds** of that version family.

    When the user omits versions on an internal report: call this (default
    count=3, env_tier Prod), then pass ``versions`` into the bundle.
    """
    _clear_app_list_cache()
    stats = _FetchStats()
    cat = catalog.strip().lower()
    if cat != "internal":
        raise ToolError(
            "crashlytics_select_versions is for catalog=internal only. "
            "For Live External / prod use crashlytics_stability_bundle with "
            'versions: ["live"] (highest-traffic build).'
        )
    # Prefer Prod as the version reference for multi-env internal reports.
    tier = env_tier or "Prod"
    app = resolve_app_record(cat, natco, platform, tier, stats=stats)
    selected = select_top_versions_by_number(
        app, interval_start, interval_end, count=count, stats=stats
    )
    return {
        "catalog": app.catalog,
        "natco": app.natco,
        "platform": app.platform,
        "env_tier": app.env_tier,
        "app_id": app.app_id,
        "project_id": app.project_id,
        "package": app.package,
        "app_name": app.app_name,
        "resolution_source": app.resolution_source,
        "interval_start": interval_start,
        "interval_end": interval_end,
        **selected,
        "fetch_stats": stats.to_dict(),
    }


@mcp.tool()
@_handle_errors
def crashlytics_list_new_issues_3d(
    catalog: str,
    natco: str,
    platform: str,
    version: str,
    interval_start: str,
    interval_end: str,
    env_tier: str | None = None,
    page_size: int = 10,
) -> dict[str, Any]:
    """List FATAL issues that are new in the last 3 days for a version (window-diff).

    An issue is "new" when it appears in the last-3d topIssues window for the
    resolved version and does **not** appear in the prior lookback
    (interval_start → 3d-window start). Does **not** use SIGNAL_FRESH.

    **FATAL only** — never NON_FATAL, never ANR.

    Same helper that fills `cells[].fresh_3d` in crashlytics_stability_bundle.
    Requires the main period to be longer than 3 days (otherwise returns []).
    """
    _clear_app_list_cache()
    stats = _FetchStats()
    app = resolve_app_record(catalog, natco, platform, env_tier, stats=stats)
    version_info = resolve_version_display(
        app, version, interval_start, interval_end, stats=stats
    )
    version_resolved = version_info.get("version_resolved")
    fresh_start, fresh_end = _fresh_3d_interval(interval_end)

    if version_info.get("no_events_in_window") or not version_resolved:
        return {
            "catalog": app.catalog,
            "natco": app.natco,
            "platform": app.platform,
            "env_tier": app.env_tier,
            "app_id": app.app_id,
            "project_id": app.project_id,
            "package": app.package,
            "app_name": app.app_name,
            "resolution_source": app.resolution_source,
            "version_requested": version,
            "version_resolved": version_resolved,
            "method": "window_diff",
            "fresh_window": {"start": fresh_start, "end": fresh_end},
            "prior_lookback": {"start": interval_start, "end": fresh_start},
            "issues": [],
            "issue_states": list(_issue_states_for_catalog(app.catalog)),
            "note": version_info.get("reason")
            or "No version traffic in main window — no new issues.",
            "fetch_stats": stats.to_dict(),
        }

    issues = _fetch_fresh_3d_new_issues(
        app,
        _version_filter_names(version_info),
        interval_start,
        interval_end,
        stats=stats,
        page_size=page_size,
    )
    names = _version_filter_names(version_info)
    single = names[0] if len(names) == 1 else None
    _rewrite_issue_console_uris(
        issues,
        app,
        interval_start,
        interval_end,
        error_type="FATAL",
        time_slug="3d",
        fallback_version=single,
    )
    prior_start_dt = _parse_iso_utc(interval_start)
    fresh_start_dt = _parse_iso_utc(fresh_start)
    note = None
    if prior_start_dt >= fresh_start_dt:
        note = (
            "Main period is ≤ 3 days — no prior lookback; window-diff returns []. "
            "Widen interval_start earlier than the last-3d window."
        )

    return {
        "catalog": app.catalog,
        "natco": app.natco,
        "platform": app.platform,
        "env_tier": app.env_tier,
        "app_id": app.app_id,
        "project_id": app.project_id,
        "package": app.package,
        "app_name": app.app_name,
        "resolution_source": app.resolution_source,
        "version_requested": version,
        "version_resolved": version_resolved,
        "method": "window_diff",
        "fresh_window": {"start": fresh_start, "end": fresh_end},
        "prior_lookback": {"start": interval_start, "end": fresh_start},
        "issues": issues,
        "issue_states": list(_issue_states_for_catalog(app.catalog)),
        "note": note,
        "fetch_stats": stats.to_dict(),
    }


@mcp.tool()
@_handle_errors
async def crashlytics_stability_bundle(
    catalog: str,
    platform: str,
    natcos: list[str],
    versions: list[str],
    interval_start: str,
    interval_end: str,
    env_tiers: list[str] | None = None,
    include_fresh_3d: bool = True,
    force_device_os_source: str | None = None,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Fetch full stability report data for NatCo x env x version cells in one call.

    app_id is live-resolved per project at report time (YAML app_id ignored).
    Server paces cells (and NatCo waves when multi-NatCo) and retries 429s with
    exponential backoff — still a single MCP tool call for the report.
    Runs async with per-cell thread offload + MCP progress/log keepalive so Cursor
    does not idle-close long stdio tool calls.
    Returns trimmed JSON for HTML report generation.
    """
    if not natcos:
        raise ToolError("natcos must be a non-empty list.")
    if not versions:
        raise ToolError("versions must be a non-empty list.")

    _clear_app_list_cache()
    cat = catalog.strip().lower()
    platform_key = _normalize_platform(platform)
    tiers = (
        [_normalize_env_tier(t) for t in env_tiers]
        if env_tiers
        else (["QA", "Preprod", "Prod"] if cat == "internal" else [None])
    )

    stats = _FetchStats()
    cells: list[dict[str, Any]] = []
    data_gaps: list[dict[str, Any]] = []
    jobs: list[tuple[str, str | None, str]] = [
        (natco, env_tier, version)
        for natco in natcos
        for env_tier in tiers
        for version in versions
    ]
    multi_natco = len({_normalize_natco(n) for n in natcos}) >= 2
    failed_jobs: list[tuple[str, str | None, str, str]] = []

    def _run_job(natco: str, env_tier: str | None, version: str) -> None:
        app = resolve_app_record(cat, natco, platform_key, env_tier, stats=stats)
        cell = _fetch_cell(
            app,
            version,
            interval_start,
            interval_end,
            include_fresh_3d,
            force_device_os_source,
            stats,
        )
        cells.append(cell)
        if cell.get("error"):
            data_gaps.append(
                {
                    "natco": app.natco,
                    "env_tier": app.env_tier,
                    "version": version,
                    "reason": cell["error"],
                }
            )
        for gap in cell.get("data_gaps", []):
            data_gaps.append(
                {
                    "natco": app.natco,
                    "env_tier": app.env_tier,
                    "version": version,
                    "reason": gap,
                }
            )

    live = _BundleLiveStatus(len(jobs), stats)
    stop_keepalive = asyncio.Event()
    keepalive = asyncio.create_task(_mcp_keepalive_loop(ctx, live, stop_keepalive))
    prev_natco: str | None = None
    try:
        for idx, (natco, env_tier, version) in enumerate(jobs):
            natco_n = _normalize_natco(natco)
            await _mcp_cell_started(
                ctx,
                live,
                cell_index=idx,
                natco=natco_n,
                env_tier=env_tier,
                version=version,
            )
            await _async_pace_before_cell(
                cell_index=idx,
                natco=natco_n,
                prev_natco=prev_natco,
                multi_natco=multi_natco,
                stats=stats,
                ctx=ctx,
            )
            prev_natco = natco_n
            try:
                await anyio.to_thread.run_sync(
                    lambda n=natco, e=env_tier, v=version: _run_job(n, e, v)
                )
            except ToolError as exc:
                stats.cells_failed += 1
                reason = str(exc)
                data_gaps.append(
                    {
                        "natco": natco_n,
                        "env_tier": env_tier,
                        "version": version,
                        "reason": reason,
                    }
                )
                if "429" in reason or "rate-limited" in reason.lower():
                    failed_jobs.append((natco, env_tier, version, reason))

        # One cool-down pass for cells that still failed on 429 after per-request retries.
        if failed_jobs:
            cooldown = min(RATE_LIMIT_MAX_PAUSE_SEC, NATCO_WAVE_PAUSE_SEC * 2 or 60)
            stats.pace_waits += 1
            if ctx is not None:
                await ctx.info(f"429 cool-down {cooldown:.0f}s before retry")
            await asyncio.sleep(cooldown)
            for natco, env_tier, version, _old in failed_jobs:
                try:
                    data_gaps[:] = [
                        g
                        for g in data_gaps
                        if not (
                            g.get("natco") == _normalize_natco(natco)
                            and g.get("env_tier") == env_tier
                            and g.get("version") == version
                            and (
                                "429" in str(g.get("reason") or "")
                                or "rate-limited" in str(g.get("reason") or "").lower()
                            )
                        )
                    ]
                    stats.cells_failed = max(0, stats.cells_failed - 1)
                    await anyio.to_thread.run_sync(
                        lambda n=natco, e=env_tier, v=version: _run_job(n, e, v)
                    )
                except ToolError as exc:
                    stats.cells_failed += 1
                    data_gaps.append(
                        {
                            "natco": _normalize_natco(natco),
                            "env_tier": env_tier,
                            "version": version,
                            "reason": str(exc),
                        }
                    )
    finally:
        stop_keepalive.set()
        keepalive.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await keepalive

    return {
        "meta": {
            "catalog": cat,
            "platform": platform_key,
            "interval_start": interval_start,
            "interval_end": interval_end,
            "natcos": [_normalize_natco(n) for n in natcos],
            "env_tiers": tiers if cat == "internal" else [],
            "versions": versions,
            "pace": {
                "cell_pace_sec": CELL_PACE_SEC,
                "natco_wave_pause_sec": NATCO_WAVE_PAUSE_SEC if multi_natco else 0,
            },
        },
        "cells": cells,
        "data_gaps": data_gaps,
        "fetch_stats": stats.to_dict(),
    }


@mcp.tool()
@_handle_errors
def crashlytics_list_events(
    project_id: str,
    app_id: str,
    interval_start: str | None = None,
    interval_end: str | None = None,
    issue_id: str | None = None,
    version_display_names: list[str] | None = None,
    issue_error_types: list[str] | None = None,
    page_size: int = 1,
    trim_stack: bool = True,
) -> dict[str, Any]:
    """List recent Crashlytics events (stack traces when trim_stack=false). Read-only."""
    parent = _app_parent(project_id, app_id)
    filt = _build_filter(
        interval_start,
        interval_end,
        version_display_names=version_display_names,
        issue_error_types=issue_error_types,
        issue_id=issue_id,
    )
    query: list[tuple[str, str]] = [("pageSize", str(page_size))]
    query.extend(_filter_to_query(filt))
    payload = _api_get(f"{parent}/events", query, retries=1)
    events = [
        _trim_event(ev, trim_stack) for ev in payload.get("events", [])
    ]
    return {
        "events": events,
        "nextPageToken": payload.get("nextPageToken"),
        "trim_stack": trim_stack,
    }


@mcp.tool()
@_handle_errors
def crashlytics_batch_get_events(
    project_id: str,
    app_id: str,
    names: list[str],
    trim_stack: bool = True,
) -> dict[str, Any]:
    """Fetch specific events by resource name. Read-only."""
    if not names:
        raise ToolError("names must be a non-empty list.")
    if len(names) > 100:
        raise ToolError("Maximum 100 event names per batch.")
    parent = _app_parent(project_id, app_id)
    params = {"names": names}
    payload = _api_get(f"{parent}/events:batchGet", params, retries=1)
    events = [
        _trim_event(ev, trim_stack) for ev in payload.get("events", [])
    ]
    return {"events": events, "trim_stack": trim_stack}


@mcp.tool()
@_handle_errors
def crashlytics_get_issue(
    project_id: str,
    app_id: str,
    issue_id: str,
) -> dict[str, Any]:
    """Get Crashlytics issue detail. Read-only."""
    parent = _app_parent(project_id, app_id)
    path = f"{parent}/issues/{issue_id}"
    return _api_get(path, retries=1)


@mcp.tool()
@_handle_errors
def crashlytics_list_notes(
    project_id: str,
    app_id: str,
    issue_id: str,
    page_size: int = 20,
) -> dict[str, Any]:
    """List notes on a Crashlytics issue. Read-only."""
    parent = _app_parent(project_id, app_id)
    path = f"{parent}/issues/{issue_id}/notes"
    return _api_get(path, {"pageSize": page_size}, retries=1)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
