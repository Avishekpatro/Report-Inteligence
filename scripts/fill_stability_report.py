#!/usr/bin/env python3
"""Fill internal Crashlytics stability HTML reports from crashlytics_stability_bundle JSON."""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = REPO_ROOT / "templates" / "html"
FRAGMENTS = TEMPLATES / "fragments"
APPS_INTERNAL = REPO_ROOT / "config" / "apps-internal.yml"

ENV_ORDER = ("QA", "Preprod", "Prod")

BQ_MSG = {
    # Kept for any residual callers; user KPI matrix/panel columns are not rendered.
    "summary_matrix_not_enabled": (
        "BigQuery not enabled for this market — Firebase crash metrics only"
    ),
    "summary_matrix_fetch_failed": (
        "BigQuery user KPIs unavailable for this fetch — see data gaps"
    ),
    "panel_not_enabled": "",
    "panel_fetch_failed": "",
}

PLACEHOLDER_RE = re.compile(r"\{\{([A-Z0-9_]+)\}\}")


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        import yaml  # type: ignore
    except ImportError:
        return _load_apps_internal_fallback(path)
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return data if isinstance(data, dict) else {}


def _load_apps_internal_fallback(path: Path) -> dict[str, Any]:
    """Minimal stdlib parser for config/apps-internal.yml tier lookups."""
    text = path.read_text(encoding="utf-8")
    natcos: dict[str, Any] = {"natcos": {}}
    current_natco: str | None = None
    current_platform: str | None = None
    current_tier: str | None = None
    tier_data: dict[str, str] = {}

    def flush_tier() -> None:
        nonlocal tier_data, current_tier, current_platform, current_natco
        if current_natco and current_platform and current_tier and tier_data:
            natcos["natcos"].setdefault(current_natco, {}).setdefault(
                current_platform, {"tiers": {}}
            )["tiers"][current_tier] = dict(tier_data)
        tier_data = {}

    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if re.match(r"^natcos:\s*$", line):
            continue
        natco_match = re.match(r"^  ([A-Z]{2}):\s*$", line)
        if natco_match:
            flush_tier()
            current_natco = natco_match.group(1)
            current_platform = None
            current_tier = None
            continue
        plat_match = re.match(r"^    (android|ios):\s*$", line)
        if plat_match and current_natco:
            flush_tier()
            current_platform = plat_match.group(1)
            current_tier = None
            continue
        tier_match = re.match(r"^        ([A-Za-z]+):\s*$", line)
        if tier_match and current_natco and current_platform:
            flush_tier()
            current_tier = tier_match.group(1)
            continue
        kv_match = re.match(r"^          ([a-z_]+):\s*(.+?)\s*$", line)
        if kv_match and current_tier:
            key, val = kv_match.group(1), kv_match.group(2)
            tier_data[key] = val.strip('"').strip("'")
    flush_tier()
    return natcos


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _fill(template: str, mapping: dict[str, str]) -> str:
    out = template
    for key, value in mapping.items():
        out = out.replace(f"{{{{{key}}}}}", value)
    return out


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc)


def _format_mon_d(dt: datetime) -> str:
    return f"{dt.strftime('%b')} {dt.day}"


def _format_date_range(start: datetime, end: datetime) -> str:
    if start.year == end.year:
        return f"{_format_mon_d(start)}–{_format_mon_d(end)}, {end.year}"
    return f"{_format_mon_d(start)}, {start.year}–{_format_mon_d(end)}, {end.year}"


def main_window_label(meta: dict[str, Any]) -> tuple[str, int]:
    start = _parse_iso(meta["interval_start"])
    end = _parse_iso(meta["interval_end"])
    days = max(1, (end.date() - start.date()).days)
    label = (
        f"last {days} days ({_format_mon_d(start)} – {_format_mon_d(end)}, {end.year})"
    )
    return label, days


def console_issue_title(title: str) -> str:
    t = (title or "").strip()
    if not t:
        return "—"
    head = t.split(".", 1)[0]
    if head.startswith("[") and "]" in head:
        return head
    if "." in t:
        return t.rsplit(".", 1)[-1].strip()
    return t


def _console_time_slug(days: int) -> str:
    if days <= 1:
        return "24h"
    if days <= 3:
        return "3d"
    if days <= 7:
        return "7d"
    if days <= 30:
        return "30d"
    return "90d"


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
    """Dashboard-style Crashlytics issue URL (package app key, relative time)."""
    from urllib.parse import quote

    pid = (project_id or "").strip()
    iid = (issue_id or "").strip()
    pkg = (package or "").strip()
    if not pid or not iid or not pkg:
        return ""
    plat = (platform or "android").strip().lower()
    app_key = f"ios:{pkg}" if plat == "ios" else f"android:{pkg}"
    types = "anr" if (error_type or "").upper() == "ANR" else "crash"
    slug = (time_slug or "90d").strip() or "90d"
    parts = [f"types={types}", f"time={quote(slug, safe='')}"]
    ver = (version_display or "").strip()
    if ver:
        # Console keeps parentheses literal: versions=2.0.1450%20(15528)
        parts.append(f"versions={quote(ver, safe='()')}")
    return (
        f"https://console.firebase.google.com/project/{pid}/crashlytics/app/"
        f"{app_key}/issues/{iid}?{'&'.join(parts)}"
    )


def _preferred_build_display(issue: dict[str, Any]) -> str | None:
    builds = issue.get("builds") or []
    if isinstance(builds, list) and builds and isinstance(builds[0], dict):
        display = (builds[0].get("display") or "").strip()
        return display or None
    return None


def rewrite_bundle_issue_uris(bundle: dict[str, Any]) -> None:
    """Rewrite API deep links to console-friendly URLs (in place).

    Uses cell ``package`` when present; else catalog ``package_debug`` / package.
    """
    meta = bundle.get("meta") or {}
    if meta.get("interval_start") and meta.get("interval_end"):
        _, days = main_window_label(meta)
    else:
        days = 90
    time_slug = _console_time_slug(days)
    platform = str(meta.get("platform") or "android")
    catalog = _APPS_CATALOG or _load_yaml(APPS_INTERNAL)

    for cell in bundle.get("cells") or []:
        project_id = (cell.get("project_id") or "").strip()
        package = (cell.get("package") or "").strip()
        if not package:
            try:
                _name, package = resolve_app_info(cell, catalog)
            except SystemExit:
                continue
        if not package or not project_id:
            # project_id may still be on cell from MCP even when package was catalog-filled
            project_id = project_id or str(
                ((catalog.get("natcos") or {}).get(cell.get("natco") or {}) or {})
                .get(cell.get("platform") or "")
                .get("project_id")
                or ""
            ).strip()
        if not package or not project_id:
            continue
        builds = cell.get("version_builds") or []
        single: str | None = None
        if isinstance(builds, list) and len(builds) == 1:
            only = builds[0]
            if isinstance(only, str):
                single = only
            elif isinstance(only, dict):
                single = (only.get("display") or only.get("displayName") or "").strip() or None

        for key, err in (
            ("top_issues_fatal", "FATAL"),
            ("top_issues_anr", "ANR"),
            ("fresh_3d", "FATAL"),
        ):
            slug = "3d" if key == "fresh_3d" else time_slug
            for issue in cell.get(key) or []:
                iid = issue.get("id")
                if not iid:
                    continue
                preferred = _preferred_build_display(issue) or single
                rewritten = console_friendly_issue_uri(
                    project_id=project_id,
                    platform=str(cell.get("platform") or platform),
                    package=package,
                    issue_id=str(iid),
                    time_slug=slug,
                    version_display=preferred,
                    error_type=err,
                )
                if rewritten:
                    issue["uri"] = rewritten


def short_version(version_resolved: str | None, version_requested: str | None = None) -> str:
    text = version_resolved or version_requested or ""
    match = re.search(r"2\.0\.(\d+)", text)
    if match:
        return match.group(1)
    return (version_requested or version_resolved or "—").strip()


def build_count(cell: dict[str, Any]) -> int | None:
    builds = cell.get("version_builds")
    if isinstance(builds, list) and builds:
        return len(builds)
    return None


def version_label(cell: dict[str, Any]) -> str:
    resolved = cell.get("version_resolved") or cell.get("version_requested") or "—"
    count = build_count(cell)
    if count and "(" not in str(resolved):
        return f"{resolved} ({count} builds)"
    return str(resolved)


def issue_status(issue: dict[str, Any]) -> str:
    return str(issue.get("state") or issue.get("status") or "—").upper()


def issue_builds_cell(
    issue: dict[str, Any],
    *,
    version_short: str | None = None,
) -> str:
    """Internal Builds cell: issue builds only, no event counts / ``N builds``."""
    nums: list[str] = []
    builds = issue.get("builds") or []
    if isinstance(builds, list):
        for entry in builds:
            if not isinstance(entry, dict):
                continue
            build = str(entry.get("build") or "").strip()
            if build:
                nums.append(build)

    if nums:
        body = ", ".join(nums)
    else:
        label = str(issue.get("builds_label") or "").strip()
        # Drop legacy summaries like ``1470 · 15 builds`` / ``+10 more``.
        if not label or label == "—" or re.search(r"\bbuilds\b", label, re.I):
            body = ""
        else:
            # ``1470 · 15579 (9), 15572 (1) +10 more`` → ``15579, 15572``
            cleaned = re.sub(r"\s*\+\d+\s+more\b", "", label, flags=re.I)
            cleaned = re.sub(r"^\s*\d{3,5}\s*·\s*", "", cleaned)
            cleaned = re.sub(r"\s*\(\d+\)", "", cleaned)
            nums = [p.strip() for p in cleaned.split(",") if p.strip()]
            body = ", ".join(nums)

    if not body:
        text = "—"
    elif version_short and not body.startswith(f"{version_short} ·"):
        text = f"{version_short} · {body}"
    else:
        text = body
    return f"<td>{_esc(text)}</td>"


def resolve_app_info(cell: dict[str, Any], catalog: dict[str, Any]) -> tuple[str, str]:
    app_name = cell.get("app_name_debug") or cell.get("app_name")
    package = cell.get("package_debug") or cell.get("package")
    if app_name and package:
        return str(app_name), str(package)

    natco = cell.get("natco", "")
    platform = cell.get("platform", "")
    env_tier = cell.get("env_tier", "")
    try:
        tier = catalog["natcos"][natco][platform]["tiers"][env_tier]
    except (KeyError, TypeError) as exc:
        raise SystemExit(
            f"Cannot resolve app for natco={natco!r} platform={platform!r} "
            f"env_tier={env_tier!r} from config/apps-internal.yml"
        ) from exc

    app_name = (
        cell.get("app_name_debug")
        or tier.get("app_name_debug")
        or tier.get("app_name")
        or ""
    )
    package = (
        cell.get("package_debug")
        or tier.get("package_debug")
        or tier.get("package")
        or tier.get("bundle_id")
        or ""
    )
    if not app_name or not package:
        raise SystemExit(
            f"Missing app_name/package for {natco}/{platform}/{env_tier}"
        )
    return str(app_name), str(package)


def join_natural(items: list[str]) -> str:
    items = [i for i in items if i]
    if not items:
        return "—"
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f" and {items[-1]}"


def join_slash(items: list[str]) -> str:
    items = [i for i in items if i]
    return " / ".join(items) if items else "—"


def natco_label(meta: dict[str, Any]) -> str:
    natcos = [str(n).upper() for n in (meta.get("natcos") or []) if n]
    if not natcos:
        return "—"
    if len(natcos) == 1:
        return natcos[0]
    return join_slash(natcos)


def is_multi_natco(meta: dict[str, Any]) -> bool:
    return len([n for n in (meta.get("natcos") or []) if n]) >= 2


def sort_cells(cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def key(cell: dict[str, Any]) -> tuple[str, int, int, str]:
        natco = str(cell.get("natco") or "").upper()
        env = cell.get("env_tier") or ""
        env_idx = ENV_ORDER.index(env) if env in ENV_ORDER else len(ENV_ORDER)
        ver = short_version(cell.get("version_resolved"), cell.get("version_requested"))
        try:
            ver_num = int(re.sub(r"\D", "", ver) or "0")
        except ValueError:
            ver_num = 0
        return (natco, env_idx, ver_num, ver)

    return sorted(cells, key=key)


def render_issue_rows(
    issues: list[dict[str, Any]],
    row_tpl: str,
    *,
    include_builds: bool,
    version_short: str | None = None,
) -> str:
    if not issues:
        return ""
    rows: list[str] = []
    for rank, issue in enumerate(issues, start=1):
        mapping = {
            "RANK": str(rank),
            "ISSUE_URI": _esc(issue.get("uri") or ""),
            "ISSUE_TITLE": _esc(console_issue_title(issue.get("title") or "")),
            "ISSUE_STATUS": _esc(issue_status(issue)),
            "ISSUE_BUILDS_CELL": (
                issue_builds_cell(issue, version_short=version_short)
                if include_builds
                else ""
            ),
            "EVENTS": _esc(issue.get("events", 0)),
            "USERS": _esc(issue.get("users", 0)),
        }
        rows.append(_fill(row_tpl, mapping))
    return "\n".join(rows)


def render_empty_anr_row(include_builds: bool) -> str:
    cols = 6 if include_builds else 5
    return f'<tr><td colspan="{cols}" class="bq-unavailable">0 ANR events</td></tr>'


def render_device_section(cell: dict[str, Any], main_label: str) -> str:
    source = cell.get("device_os_source") or ""
    device_rows = cell.get("device_os") or []
    if source == "bigquery":
        block = _read_text(FRAGMENTS / "block-top-affected-devices.html")
        row_tpl = _read_text(FRAGMENTS / "row-top-affected-device.html")
        rows: list[str] = []
        for row in device_rows[:5]:
            device = row.get("device") or ""
            os_name = row.get("os") or ""
            rows.append(
                _fill(
                    row_tpl,
                    {
                        "DEVICE_OS_LABEL": _esc(f"{device} / {os_name}".strip(" /")),
                        "IMPACTED_USERS": _esc(
                            row.get("impacted_users", row.get("impactedUsers", 0))
                        ),
                        "CRASH_EVENTS": _esc(
                            row.get("crash_events", row.get("events", 0))
                        ),
                        "UNIQUE_ISSUES": _esc(row.get("unique_issues", 0)),
                    },
                )
            )
        return _fill(block, {"MAIN_WINDOW_LABEL": main_label, "TOP_AFFECTED_DEVICE_ROWS": "\n".join(rows)})
    block = _read_text(FRAGMENTS / "block-device-os-crashlytics.html")
    row_tpl = _read_text(FRAGMENTS / "row-device-os.html")
    rows = []
    # Internal: all FATAL device·OS rows; Live External: top 5.
    device_limit = (
        None
        if str(cell.get("catalog") or "").strip().lower() == "internal"
        else 5
    )
    shown = device_rows if device_limit is None else device_rows[:device_limit]
    for row in shown:
        device = row.get("device") or ""
        os_name = row.get("os") or ""
        label = f"{device} · {os_name}".strip(" ·")
        rows.append(
            _fill(
                row_tpl,
                {
                    "DEVICE_OS_LABEL": _esc(label),
                    "EVENTS": _esc(row.get("events", 0)),
                },
            )
        )
    return _fill(block, {"MAIN_WINDOW_LABEL": main_label, "DEVICE_OS_ROWS": "\n".join(rows)})


def render_bq_panel(cell: dict[str, Any], main_label: str) -> str:
    """User KPI BQ panel removed (crash-free users/sessions, impacted users)."""
    del cell, main_label
    return ""


def matrix_top_issue(cell: dict[str, Any]) -> str:
    fatals = cell.get("top_issues_fatal") or []
    if not fatals:
        return "—"
    return _esc(console_issue_title(fatals[0].get("title") or ""))


def cells_for_summary_matrix(cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Slide-2 matrix rows: only cells that have at least one top fatal."""
    return [c for c in cells if c.get("top_issues_fatal")]


def matrix_share(cell: dict[str, Any]) -> str:
    share = cell.get("share_pct")
    if share is None:
        return "—"
    return f"{share}%"


def render_matrix_row(
    cell: dict[str, Any], *, multi_env: bool = False, multi_natco: bool = False
) -> str:
    if multi_natco:
        scope_value = _esc(str(cell.get("natco") or "—").upper())
        second_td = f"<td>{_esc(version_label(cell))}</td>"
    elif multi_env:
        scope_value = _esc(cell.get("env_tier") or "—")
        second_td = f"<td>{_esc(cell.get('version_resolved') or '—')}</td>"
    else:
        scope_value = _esc(version_label(cell))
        second_td = ""

    common = {
        "MATRIX_SCOPE_VALUE": scope_value,
        "MATRIX_SECOND_TD": second_td,
        "TOP_ISSUE": matrix_top_issue(cell),
        "SHARE_PCT": _esc(matrix_share(cell)),
    }
    # Same columns for BQ and non-BQ markets — no crash-free / impacted-user KPIs.
    tpl = _read_text(FRAGMENTS / "row-slide2-matrix-no-bq.html")
    return _fill(tpl, common)


def render_panel(
    cell: dict[str, Any],
    main_label: str,
    *,
    multi_natco: bool = False,
) -> str:
    app_name, _package = resolve_app_info(cell, _APPS_CATALOG)
    row_tpl = _read_text(FRAGMENTS / "row-issue-slide2.html")

    anr_issues = cell.get("top_issues_anr") or []
    ver = short_version(cell.get("version_resolved"), cell.get("version_requested"))
    natco = str(cell.get("natco") or "—").upper()
    panel_code = f"{natco} · {ver}" if multi_natco else ver
    # Panel meta: unique ANR issue count (table rows), not anrs event total.
    anr_unique = len(anr_issues)

    anr_rows = render_issue_rows(
        anr_issues, row_tpl, include_builds=True, version_short=ver
    )
    if not anr_rows:
        anr_rows = render_empty_anr_row(include_builds=True)

    return _fill(
        _read_text(FRAGMENTS / "natco-panel.html"),
        {
            "NATCO_CODE": _esc(panel_code),
            "PANEL_META": _esc(
                f"{natco} · {cell.get('env_tier', '—')} · {version_label(cell)} · "
                f"{anr_unique} ANR · OPEN+CLOSED · {app_name}"
            ),
            "FATAL_SECTION": "",
            "ANR_HEAD": _esc(
                f"All ANRs · {natco} · {version_label(cell)} · {main_label}"
                if multi_natco
                else f"All ANRs · {version_label(cell)} · {main_label}"
            ),
            "ISSUE_BUILDS_HEADER": "<th>Builds</th>",
            "ANR_ROWS": anr_rows,
            "DEVICE_SECTION": render_device_section(cell, main_label),
        },
    )


def aggregate_cross_scope_issues(
    cells: list[dict[str, Any]], *, scope_key: str
) -> list[dict[str, Any]]:
    """Issues shared across >=2 scopes (by issue id), top 5 by total events.

    ``scope_key`` is ``natco`` (cross-NatCo) or ``env_tier`` (cross-environment).
    """
    by_id: dict[str, dict[str, Any]] = {}
    for cell in cells:
        scope = str(cell.get(scope_key) or "—").upper() if scope_key == "natco" else (
            cell.get(scope_key) or "—"
        )
        for issue in cell.get("top_issues_fatal") or []:
            iid = issue.get("id")
            if not iid:
                continue
            bucket = by_id.setdefault(
                iid,
                {
                    "id": iid,
                    "uri": issue.get("uri") or "",
                    "title": issue.get("title") or "",
                    "scopes": set(),
                    "total_events": 0,
                },
            )
            bucket["scopes"].add(scope)
            bucket["total_events"] += int(issue.get("events") or 0)
            if issue.get("uri"):
                bucket["uri"] = issue["uri"]
            if issue.get("title"):
                bucket["title"] = issue["title"]

    shared = [v for v in by_id.values() if len(v["scopes"]) >= 2]
    shared.sort(key=lambda x: x["total_events"], reverse=True)
    return shared[:5]


def render_table2(
    cells: list[dict[str, Any]],
    main_label: str,
    *,
    multi_natco: bool = False,
) -> str:
    """Slide 1 table 2 — shared fatals across NatCos (preferred) or environments."""
    multi_env = len({c.get("env_tier") for c in cells if c.get("env_tier")}) >= 2

    if multi_natco:
        scope_key = "natco"
        head = f"Shared fatal crashes across NatCos · {main_label}"
        scope_column = "NatCos"
        sort_scopes = lambda scopes: join_slash(sorted(scopes))
    elif multi_env:
        scope_key = "env_tier"
        head = f"Shared fatal crashes across environments · {main_label}"
        scope_column = "Environments"

        def sort_scopes(scopes: set[str]) -> str:
            return join_slash(
                sorted(
                    scopes,
                    key=lambda e: ENV_ORDER.index(e) if e in ENV_ORDER else 99,
                )
            )
    else:
        return ""

    shared = aggregate_cross_scope_issues(cells, scope_key=scope_key)
    if not shared:
        return ""

    block = _read_text(FRAGMENTS / "block-slide1-table2.html")
    row_tpl = _read_text(FRAGMENTS / "row-slide1-cross-scope.html")
    rows = []
    for item in shared:
        rows.append(
            _fill(
                row_tpl,
                {
                    "ISSUE_URI": _esc(item["uri"]),
                    "ISSUE_LABEL": _esc(console_issue_title(item.get("title") or "")),
                    "SCOPES": _esc(sort_scopes(item["scopes"])),
                    "TOTAL_CRASHES": _esc(item["total_events"]),
                },
            )
        )
    return _fill(
        block,
        {
            "TABLE2_HEAD": _esc(head),
            "TABLE2_SCOPE_COLUMN": scope_column,
            "TABLE2_COUNT_HEADER": "Total events",
            "TABLE2_ROWS": "\n".join(rows),
        },
    )


def render_table3(
    cells: list[dict[str, Any]], main_label: str, period_days: int, interval_end: str
) -> str:
    if period_days <= 3:
        return ""

    end = _parse_iso(interval_end)
    start = end - timedelta(days=3)
    three_day_label = _format_date_range(start, end)

    multi_natco = len({str(c.get("natco") or "").upper() for c in cells if c.get("natco")}) >= 2
    multi_env = len({c.get("env_tier") for c in cells if c.get("env_tier")}) >= 2
    multi_version = (
        len(
            {
                short_version(c.get("version_resolved"), c.get("version_requested"))
                for c in cells
            }
        )
        >= 2
    )
    block = _read_text(FRAGMENTS / "block-slide1-table3.html")
    row_tpl = _read_text(FRAGMENTS / "row-slide1-table3.html")

    if multi_natco:
        mid_headers = "<th>NatCo</th>"
    elif multi_env:
        mid_headers = "<th>Environment</th>"
    else:
        mid_headers = ""

    rows_out: list[str] = []
    for cell in sort_cells(cells):
        natco = str(cell.get("natco") or "—").upper()
        env = cell.get("env_tier") or ""
        ver = short_version(cell.get("version_resolved"), cell.get("version_requested"))
        if multi_natco:
            scope = f"{natco} · {ver}" if multi_version else natco
        elif multi_env:
            scope = f"{env} · {ver}".strip(" ·") if multi_version else env
        else:
            scope = ""
        for issue in cell.get("fresh_3d") or []:
            rows_out.append(
                _fill(
                    row_tpl,
                    {
                        "ISSUE_URI": _esc(issue.get("uri") or ""),
                        "ISSUE_LABEL": _esc(
                            console_issue_title(issue.get("title") or "")
                        ),
                        "SCOPES_CELL": f"<td>{_esc(scope)}</td>" if mid_headers else "",
                        "ISSUE_STATUS": _esc(issue_status(issue)),
                        "EVENTS": _esc(issue.get("events", 0)),
                        "USERS": _esc(issue.get("users", 0)),
                    },
                )
            )

    if not rows_out:
        # Keep the slide‑1 section visible with an empty state (not on slide 2).
        cols = 5 if mid_headers else 4
        rows_out = [
            f'<tr><td colspan="{cols}" class="bq-unavailable">'
            f"No new fatals in last 3 days</td></tr>"
        ]

    return _fill(
        block,
        {
            "TABLE3_HEAD": _esc(
                f"New Fatal Issues (Last 3 Days) · {three_day_label}"
            ),
            "TABLE3_MID_HEADERS": mid_headers,
            "TABLE3_ROWS": "\n".join(rows_out),
        },
    )


def unique_fatal_counts_by_natco_release(
    cells: list[dict[str, Any]],
) -> tuple[list[str], list[str], dict[tuple[str, str], int]]:
    """Unique fatal issue ids per (release, natco).

    Same Crashlytics ``issue.id`` counted once within a NatCo×Release cell;
    counted again if it appears under another NatCo or release.
    Returns sorted release labels, sorted NatCo codes, and counts map.
    """
    counts: dict[tuple[str, str], set[str]] = {}
    releases: set[str] = set()
    natcos: set[str] = set()
    for cell in cells:
        natco = str(cell.get("natco") or "").upper()
        if not natco:
            continue
        release = short_version(cell.get("version_resolved"), cell.get("version_requested"))
        if not release or release == "—":
            continue
        natcos.add(natco)
        releases.add(release)
        key = (release, natco)
        bucket = counts.setdefault(key, set())
        for issue in cell.get("top_issues_fatal") or []:
            iid = issue.get("id")
            if iid:
                bucket.add(str(iid))
            else:
                # No id — treat each row as distinct (still unique within cell via title+events)
                title = str(issue.get("title") or "")
                bucket.add(f"row:{title}:{issue.get('events')}")

    release_list = sorted(releases, key=lambda v: int(re.sub(r"\D", "", v) or "0"))
    natco_list = sorted(natcos)
    flat = {(r, n): len(counts.get((r, n), set())) for r in release_list for n in natco_list}
    return release_list, natco_list, flat


def render_fatal_natco_release_summary(cells: list[dict[str, Any]]) -> str:
    """Compact executive matrix: unique fatal issues by NatCo × Release."""
    releases, natcos, counts = unique_fatal_counts_by_natco_release(cells)
    if not releases or not natcos:
        return ""

    block = _read_text(FRAGMENTS / "block-slide1-fatal-natco-summary.html")
    headers = "".join(f"<th class=\"num\">{_esc(n)}</th>" for n in natcos)
    rows: list[str] = []
    col_totals = [0] * len(natcos)
    for release in releases:
        cells_html = []
        total = 0
        for i, natco in enumerate(natcos):
            n = int(counts.get((release, natco), 0))
            total += n
            col_totals[i] += n
            cells_html.append(f'<td class="num">{n}</td>')
        rows.append(
            "<tr>"
            f"<td>{_esc(release)}</td>"
            f"{''.join(cells_html)}"
            f'<td class="num">{total}</td>'
            "</tr>"
        )
    grand = sum(col_totals)
    total_cells = "".join(f'<td class="num">{n}</td>' for n in col_totals)
    rows.append(
        '<tr class="matrix-total">'
        "<td>Total</td>"
        f"{total_cells}"
        f'<td class="num">{grand}</td>'
        "</tr>"
    )
    return _fill(
        block,
        {
            "NATCO_HEADERS": headers,
            "SUMMARY_ROWS": "\n".join(rows),
        },
    )


def render_table1(
    cells: list[dict[str, Any]], main_label: str, *, multi_natco: bool = False
) -> str:
    block = _read_text(FRAGMENTS / "block-slide1-table1-internal-fatals.html")
    row_tpl = _read_text(FRAGMENTS / "row-issue-slide2.html")

    all_rows: list[str] = []
    rank = 0
    for cell in sort_cells(cells):
        ver = short_version(cell.get("version_resolved"), cell.get("version_requested"))
        natco = str(cell.get("natco") or "").upper()
        # builds_label / builds: issue builds only (e.g. "1450 · 15528, 15520");
        # multi-NatCo prefix NatCo + release → "AT · 1450 · 15528, 15520".
        version_for_builds = (
            f"{natco} · {ver}" if multi_natco and natco and ver else (natco or ver)
        )
        for issue in cell.get("top_issues_fatal") or []:
            rank += 1
            all_rows.append(
                _fill(
                    row_tpl,
                    {
                        "RANK": str(rank),
                        "ISSUE_URI": _esc(issue.get("uri") or ""),
                        "ISSUE_TITLE": _esc(console_issue_title(issue.get("title") or "")),
                        "ISSUE_STATUS": _esc(issue_status(issue)),
                        "ISSUE_BUILDS_CELL": issue_builds_cell(
                            issue, version_short=version_for_builds
                        ),
                        "EVENTS": _esc(issue.get("events", 0)),
                        "USERS": _esc(issue.get("users", 0)),
                    },
                )
            )

    if len(cells) == 1:
        head = f"All fatal crashes · {version_label(cells[0])} · {main_label}"
    else:
        versions = join_slash(
            sorted(
                {
                    short_version(c.get("version_resolved"), c.get("version_requested"))
                    for c in cells
                },
                key=lambda v: int(re.sub(r"\D", "", v) or "0"),
            )
        )
        natcos = join_slash(
            sorted({str(c.get("natco") or "").upper() for c in cells if c.get("natco")})
        )
        if multi_natco and natcos:
            # Fixed product wording for all-NatCo internal slide-1 fatals table.
            days_m = re.search(r"last (\d+) days", main_label)
            days = days_m.group(1) if days_m else "90"
            head = (
                "All Fatal Crashes Across NATCOs – "
                f"Current Quarter Releases (last {days} days)"
            )
        else:
            head = f"All fatal crashes · {versions} · {main_label}"

    detail = _fill(
        block,
        {
            "TABLE1_HEAD": _esc(head),
            "FATAL_ROWS": "\n".join(all_rows) if all_rows else "",
        },
    )
    if multi_natco:
        summary = render_fatal_natco_release_summary(cells)
        if summary:
            return summary + "\n" + detail
    return detail


def count_issue_rows(cells: list[dict[str, Any]], key: str) -> int:
    """Count fatal/ANR issue rows as listed in report tables (per cell), not distinct IDs."""
    return sum(len(cell.get(key) or []) for cell in cells)


def build_summary_html(
    meta: dict[str, Any],
    cells: list[dict[str, Any]],
    total_fatals: int,
    total_anrs: int,
    period_days: int,
) -> str:
    """Internal Summary paragraph only (this fill script is catalog=internal).

    Closing line ``All issues are triaged and the release is stable.`` is
    **internal-only** — never use it for Live External summaries.
    """
    platform = "android" if meta.get("platform") == "android" else "ios"
    natcos = join_natural(
        sorted({str(n).upper() for n in (meta.get("natcos") or []) if n})
    )
    versions = join_natural(
        sorted(
            {short_version(None, v) for v in (meta.get("versions") or []) if v},
            key=lambda v: int(re.sub(r"\D", "", v) or "0"),
        )
    )
    fatal_issue_rows = count_issue_rows(cells, "top_issues_fatal")
    anr_issue_rows = count_issue_rows(cells, "top_issues_anr")
    return (
        f"<p>This report summarizes the stability of {platform} "
        f"releases ({versions}) across {natcos} over the last {period_days} days. "
        f"During this period, Crashlytics identified "
        f"<strong>{fatal_issue_rows} unique fatal crash issues</strong>, resulting in "
        f"<strong>{total_fatals} fatal crash events</strong>, along with "
        f"<strong>{anr_issue_rows} ANR issues</strong>. The following sections highlight "
        f"issue distribution by release, recurring issues, newly identified issues, "
        f"and their current status. All issues are triaged and the release is stable.</p>"
    )


def build_kpi_pills(
    meta: dict[str, Any],
    cells: list[dict[str, Any]],
    main_label: str,
    app_name: str,
) -> str:
    natco = natco_label(meta)
    multi = is_multi_natco(meta)
    envs = sorted(
        {c.get("env_tier") for c in cells if c.get("env_tier")},
        key=lambda e: ENV_ORDER.index(e) if e in ENV_ORDER else 99,
    )
    versions = " • ".join(
        sorted(
            {short_version(c.get("version_resolved"), c.get("version_requested")) for c in cells},
            key=lambda v: int(re.sub(r"\D", "", v) or "0"),
        )
    )

    pills: list[str] = []
    # Multi-NatCo: omit "{NatCos} · {env}" scope pill (NatCos already in Summary / tables).
    if not multi:
        if len(envs) == 1:
            pills.append(f"<span class=\"kpi-pill\">{natco} · {envs[0]}</span>")
            pills.append(f"<span class=\"kpi-pill\">{_esc(app_name)}</span>")
        elif envs:
            pills.append(
                f"<span class=\"kpi-pill\">{natco} · {join_slash(envs)}</span>"
            )
        else:
            pills.append(f"<span class=\"kpi-pill\">{natco}</span>")

    pills.append(f"<span class=\"kpi-pill\">{versions}</span>")
    pills.append(f"<span class=\"kpi-pill\">{main_label}</span>")
    unique_fatals = count_issue_rows(cells, "top_issues_fatal")
    unique_anrs = count_issue_rows(cells, "top_issues_anr")
    pills.append(
        f"<span class=\"kpi-pill\"><strong>{unique_fatals}</strong>"
        f"<span class=\"sub\">unique crashes</span></span>"
    )
    pills.append(
        f"<span class=\"kpi-pill\"><strong>{unique_anrs}</strong>"
        f"<span class=\"sub\">unique ANRs</span></span>"
    )
    return "\n  ".join(pills)


def _stability_report_heading(platform: str) -> str:
    """Main h1 / <title>: ``Android Quarter Release Stability Report``."""
    return f"{platform} Quarter Release Stability Report"


def _heading_release_tag(meta: dict[str, Any], cells: list[dict[str, Any]]) -> str:
    """Platform letter + highest full family in scope — e.g. ``A2.0.1471`` / ``I2.0.1470``."""
    families: list[tuple[int, str]] = []
    for c in cells:
        raw = str(c.get("version_resolved") or c.get("version_requested") or "").strip()
        if not raw:
            continue
        # Prefer ``2.0.1471`` from ``2.0.1471 (15830)`` or shorthand ``1471``
        m = re.search(r"(\d+\.\d+\.\d+)", raw)
        if m:
            full = m.group(1)
            num = int(full.rsplit(".", 1)[-1])
            families.append((num, full))
            continue
        short = short_version(c.get("version_resolved"), c.get("version_requested"))
        digits = re.sub(r"\D", "", short)
        if digits:
            families.append((int(digits), f"2.0.{digits}"))
    if not families:
        for v in meta.get("versions") or []:
            digits = re.sub(r"\D", "", str(v))
            if digits:
                families.append((int(digits), f"2.0.{digits}"))
    if not families:
        return ""
    _num, full = max(families, key=lambda t: t[0])
    prefix = "A" if (meta.get("platform") or "").lower() == "android" else "I"
    return f"{prefix}{full}"


def build_titles(
    meta: dict[str, Any], cells: list[dict[str, Any]], app_name: str
) -> tuple[str, str, str]:
    natco = natco_label(meta)
    multi = is_multi_natco(meta)
    platform = "Android" if meta.get("platform") == "android" else "iOS"
    envs = sorted(
        {c.get("env_tier") for c in cells if c.get("env_tier")},
        key=lambda e: ENV_ORDER.index(e) if e in ENV_ORDER else 99,
    )
    title = _stability_report_heading(platform)
    tag = _heading_release_tag(meta, cells)
    if tag:
        title = f"{title} {tag}"
    report_title = title

    if multi:
        if len(envs) == 1:
            kicker = f"Internal stability · {platform} · all NatCos · {envs[0]}"
        elif envs:
            kicker = f"Internal stability · {platform} · all NatCos · {join_slash(envs)}"
        else:
            kicker = f"Internal stability · {platform} · all NatCos"
        return kicker, title, report_title

    if len(envs) == 1:
        kicker = f"Internal stability · {platform} · {natco} {envs[0]} ({app_name})"
    elif envs:
        kicker = f"Internal stability · {platform} · {natco} · {join_slash(envs)}"
    else:
        kicker = f"Internal stability · {platform} · {natco}"

    return kicker, title, report_title


def build_slide2_lead(
    meta: dict[str, Any], cells: list[dict[str, Any]], main_label: str, app_name: str
) -> str:
    natco = natco_label(meta)
    multi = is_multi_natco(meta)
    envs = sorted(
        {c.get("env_tier") for c in cells if c.get("env_tier")},
        key=lambda e: ENV_ORDER.index(e) if e in ENV_ORDER else 99,
    )
    versions = join_slash(
        sorted(
            {short_version(c.get("version_resolved"), c.get("version_requested")) for c in cells},
            key=lambda v: int(re.sub(r"\D", "", v) or "0"),
        )
    )
    if multi:
        return ""
    if len(envs) == 1:
        inner = (
            f"{natco} {envs[0]} · <strong>{_esc(app_name)}</strong> · versions "
            f"<strong>{versions}</strong> · {main_label} · issue states "
            f"<strong>OPEN + CLOSED</strong>."
        )
    elif envs:
        inner = (
            f"{natco} Internal · environments <strong>{join_slash(envs)}</strong> · "
            f"versions <strong>{versions}</strong> · {main_label} · issue states "
            f"<strong>OPEN + CLOSED</strong>."
        )
    else:
        inner = (
            f"{natco} Internal · versions <strong>{versions}</strong> · {main_label} · "
            f"issue states <strong>OPEN + CLOSED</strong>."
        )
    return f'<p class="lead">{inner}</p>'


def find_top_fatal(cells: list[dict[str, Any]]) -> dict[str, Any] | None:
    best: dict[str, Any] | None = None
    best_events = -1
    for cell in cells:
        for issue in cell.get("top_issues_fatal") or []:
            events = int(issue.get("events") or 0)
            if events > best_events:
                best_events = events
                best = issue
    return best


def assert_no_placeholders(content: str) -> None:
    remaining = PLACEHOLDER_RE.findall(content)
    if remaining:
        uniq = ", ".join(sorted(set(remaining)))
        raise SystemExit(f"Unfilled placeholders remain in output: {uniq}")


def build_report(bundle: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    global _APPS_CATALOG
    _APPS_CATALOG = _load_yaml(APPS_INTERNAL)

    meta = bundle.get("meta") or {}
    catalog = str(meta.get("catalog") or "").strip().lower()
    if catalog != "internal":
        raise SystemExit(
            f"catalog must be 'internal' (got {catalog!r}). "
            "This script only fills internal stability reports."
        )

    # Prefer dashboard-style Crashlytics links (API uri often shows empty UI).
    rewrite_bundle_issue_uris(bundle)

    cells = sort_cells(list(bundle.get("cells") or []))
    if not cells:
        raise SystemExit("Bundle contains no cells[]")

    main_label, period_days = main_window_label(meta)

    total_fatals = sum(int(c.get("fatals") or 0) for c in cells)
    total_anrs = sum(int(c.get("anrs") or 0) for c in cells)

    first_app_name, first_package = resolve_app_info(cells[0], _APPS_CATALOG)
    kicker, title, report_title = build_titles(meta, cells, first_app_name)
    multi = is_multi_natco(meta)

    slide1 = _fill(
        _read_text(FRAGMENTS / "slide1.html"),
        {
            "SLIDE1_KICKER": _esc(kicker),
            "SLIDE1_TITLE": _esc(title),
            "SLIDE1_LEAD_OPTIONAL": "",
            "KPI_PILLS_HTML": build_kpi_pills(
                meta, cells, main_label, first_app_name
            ),
            "SUMMARY_HTML": build_summary_html(
                meta, cells, total_fatals, total_anrs, period_days
            ),
            "TABLE1_BLOCK": render_table1(cells, main_label, multi_natco=multi),
            "TABLE2_BLOCK": render_table2(cells, main_label, multi_natco=multi),
            "TABLE3_BLOCK": render_table3(
                cells, main_label, period_days, meta["interval_end"]
            ),
        },
    )

    multi_env = len({c.get("env_tier") for c in cells if c.get("env_tier")}) >= 2
    matrix_rows = "\n".join(
        render_matrix_row(c, multi_env=multi_env, multi_natco=multi)
        for c in cells_for_summary_matrix(cells)
    )
    panels = "\n".join(
        render_panel(c, main_label, multi_natco=multi) for c in cells
    )

    if multi:
        slide2_kicker = "NatCo · version detail"
        slide2_title = "Natco wise Top issue share"
        matrix_scope = "NatCo"
        matrix_second_th = "<th>Version</th>"
    elif multi_env:
        slide2_kicker = "Environment detail"
        slide2_title = "Per-environment · version — expand for full breakdown"
        matrix_scope = "Environment"
        matrix_second_th = "<th>Version</th>"
    else:
        slide2_kicker = "Version detail"
        slide2_title = "Per-version — expand for full breakdown"
        matrix_scope = "Version"
        matrix_second_th = ""

    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if multi:
        footer_note = (
            f"Crashlytics MCP · catalog internal · NatCos {natco_label(meta)}"
        )
    else:
        footer_note = (
            f"Crashlytics MCP · catalog internal · app {first_app_name} ({first_package})"
        )

    slide2 = _fill(
        _read_text(FRAGMENTS / "slide2.html"),
        {
            "SLIDE2_KICKER": _esc(slide2_kicker),
            "SLIDE2_TITLE": _esc(slide2_title),
            "SLIDE2_LEAD_HTML": build_slide2_lead(meta, cells, main_label, first_app_name),
            "MATRIX_SCOPE_COLUMN": matrix_scope,
            "MATRIX_SECOND_TH": matrix_second_th,
            "SUMMARY_MATRIX_ROWS": matrix_rows,
            "PANELS": panels,
            "SKIPPED_CALLOUT_HTML": "",
            "GENERATED_DATE": generated,
            "FOOTER_NOTE": _esc(footer_note),
        },
    )

    html_out = _fill(
        _read_text(TEMPLATES / "stability-report-base.html"),
        {
            "REPORT_TITLE": _esc(report_title),
            "SLIDE_1_CONTENT": slide1,
            "SLIDE_2_CONTENT": slide2,
        },
    )

    assert_no_placeholders(html_out)
    top_fatal = find_top_fatal(cells)
    meta_out = {
        "top_fatal": top_fatal,
        "report_title": report_title,
    }
    return html_out, meta_out


def load_bundle(path: str | None) -> dict[str, Any]:
    if path:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return json.load(sys.stdin)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fill internal Crashlytics stability HTML from a bundle JSON payload."
    )
    parser.add_argument(
        "--bundle",
        help="Path to crashlytics_stability_bundle JSON (omit to read stdin)",
    )
    parser.add_argument(
        "--out",
        required=True,
        help="Output HTML path (e.g. html-reports/android-at-internal-1470-prod-90d-stability_report.html)",
    )
    args = parser.parse_args(argv)

    bundle = load_bundle(args.bundle)
    html_out, meta_out = build_report(bundle)

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = REPO_ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_out, encoding="utf-8")

    top = meta_out.get("top_fatal")
    if top:
        title = console_issue_title(top.get("title") or "")
        events = top.get("events", 0)
        users = top.get("users", 0)
        print(f"wrote {out_path} · top fatal: {title} events={events} users={users}")
    else:
        print(f"wrote {out_path} · top fatal: — events=0 users=0")
    return 0


_APPS_CATALOG: dict[str, Any] = {}


if __name__ == "__main__":
    raise SystemExit(main())
