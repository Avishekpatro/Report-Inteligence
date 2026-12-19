#!/usr/bin/env python3
"""Read-only BigQuery tools for Release Intelligence (FastMCP).

Auth: GOOGLE_APPLICATION_CREDENTIALS (service account JSON path).
Config: BIGQUERY_CONFIG path to config/bigquery.yml (no project hardcoded in env).

Preferred: registered onto the Crashlytics MCP via register_bigquery_tools()
so RI needs only one mcp.json entry. Standalone main() is for local debug.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import Any

import yaml
from google.cloud import bigquery
from google.cloud.exceptions import GoogleCloudError
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

_FORBIDDEN_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|CREATE|ALTER|TRUNCATE|MERGE|REPLACE|"
    r"GRANT|REVOKE|CALL|EXECUTE|EXEC)\b",
    re.IGNORECASE,
)

DEFAULT_MAX_ROWS = 500
DEFAULT_MAX_BYTES_BILLED = 5_000_000_000  # 5 GB

mcp = FastMCP(
    "bigquery",
    json_response=True,
    instructions=(
        "Read-only BigQuery access for Firebase Crashlytics and Sessions exports. "
        "Prefer the crashlytics MCP wrapper which registers these tools. "
        "Windows <= 72h use *_REALTIME tables; longer windows union daily batch + realtime "
        "(split at batch MAX(event_timestamp) to avoid duplicates). "
        "Pass project_id per call or resolve via app_alias from config/bigquery.yml."
    ),
)


@dataclass
class AppConfig:
    alias: str
    enabled: bool
    project_id: str
    platform: str
    package: str
    datasets: dict[str, str]
    tables: dict[str, str]
    realtime_suffix: str = "_REALTIME"

    def fqn(self, table_key: str) -> str:
        if table_key in ("crashes", "crashes_realtime"):
            dataset = self.datasets["crashlytics"]
        elif table_key in ("sessions", "sessions_realtime"):
            dataset = self.datasets["sessions"]
        else:
            raise KeyError(f"Unknown table key: {table_key}")
        return f"`{self.project_id}.{dataset}.{self.tables[table_key]}`"

    def fqn_batch(self, kind: str) -> str:
        """Return FQN for the daily batch export table (crashes or sessions)."""
        if kind not in ("crashes", "sessions"):
            raise KeyError(f"Unknown kind: {kind}")
        if kind not in self.tables:
            raise KeyError(f"No batch table configured for '{kind}' on {self.alias}")
        return self.fqn(kind)

    def has_batch(self, kind: str) -> bool:
        return kind in self.tables

    def fqn_active(self, kind: str) -> str:
        """Return FQN for the realtime export table (crashes or sessions)."""
        if kind not in ("crashes", "sessions"):
            raise KeyError(f"Unknown kind: {kind}")
        realtime_key = f"{kind}_realtime"
        if realtime_key in self.tables:
            return self.fqn(realtime_key)
        if kind not in self.tables:
            raise KeyError(f"No table configured for '{kind}' on {self.alias}")
        return self.fqn(kind).replace(
            f".{self.tables[kind]}`",
            f".{self.tables[kind]}{self.realtime_suffix}`",
        )

    def active_table_names(self) -> dict[str, str]:
        """Human-readable realtime table names for crashes and sessions."""
        result: dict[str, str] = {}
        for kind in ("crashes", "sessions"):
            fqn = self.fqn_active(kind).strip("`")
            result[kind] = fqn.split(".")[-1]
        return result


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _load_config() -> dict[str, Any]:
    config_path = os.environ.get("BIGQUERY_CONFIG")
    path = (
        Path(config_path).expanduser()
        if config_path
        else _repo_root() / "config" / "bigquery.yml"
    )
    if not path.exists():
        raise ToolError(f"BigQuery config not found: {path}")
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


_config_cache: dict[str, Any] | None = None


def _config() -> dict[str, Any]:
    global _config_cache
    if _config_cache is None:
        _config_cache = _load_config()
    return _config_cache


def _realtime_max_hours() -> int:
    return int(_config().get("defaults", {}).get("realtime_max_hours", 72))


def _fetch_active_users_1h(
    app: AppConfig, version: str | None, client: bigquery.Client
) -> dict[str, Any]:
    """Past-hour active users and adoption % (matches Crashlytics console banner)."""
    sessions = app.fqn_active("sessions")
    version_filter = (
        f"AND s.application.display_version = '{version}'" if version else ""
    )
    sql = f"""
WITH period AS (
  SELECT TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 1 HOUR) AS start_ts
),
version_users AS (
  SELECT COUNT(DISTINCT s.instance_id) AS n
  FROM {sessions} s, period p
  WHERE s.event_timestamp >= p.start_ts
    AND s.event_type = 'SESSION_START'
    {version_filter}
),
all_users AS (
  SELECT COUNT(DISTINCT s.instance_id) AS n
  FROM {sessions} s, period p
  WHERE s.event_timestamp >= p.start_ts
    AND s.event_type = 'SESSION_START'
)
SELECT
  version_users.n AS active_users_1h,
  ROUND(100 * SAFE_DIVIDE(version_users.n, all_users.n), 1) AS adoption_pct_1h
FROM version_users, all_users
"""
    row = list(client.query(sql).result())[0]
    return dict(row.items())


def _extract_report_kpis(
    metrics: dict[str, Any], hourly: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Map internal SQL metrics + 1h query to HTML report_kpis."""
    report: dict[str, Any] = {}
    if hourly:
        if hourly.get("adoption_pct_1h") is not None:
            report["adoption_pct_1h"] = hourly["adoption_pct_1h"]
    for key in ("crash_free_users_pct", "crash_free_sessions_pct"):
        if metrics.get(key) is not None:
            report[key] = metrics[key]
    if metrics.get("total_fatal_events") is not None:
        report["total_fatal_events"] = metrics["total_fatal_events"]
    if metrics.get("impacted_users_fatal") is not None:
        report["impacted_users"] = metrics["impacted_users_fatal"]
    return report


def _data_source_mode(app: AppConfig, hours: int) -> str:
    if hours <= _realtime_max_hours():
        return "realtime"
    if app.has_batch("crashes") and app.has_batch("sessions"):
        return "batch+realtime"
    return "realtime"


def _crashes_data_source_mode(app: AppConfig, hours: int) -> str:
    """Data source for crash-only queries (no sessions join)."""
    if hours <= _realtime_max_hours():
        return "realtime"
    if app.has_batch("crashes"):
        return "batch+realtime"
    return "realtime"


TOP_AFFECTED_DEVICES_LIMIT = 5


def _build_top_affected_devices_sql(
    app: AppConfig,
    version: str | None,
    interval_start: str,
    interval_end: str,
    limit: int = TOP_AFFECTED_DEVICES_LIMIT,
) -> tuple[str, str, dict[str, str]]:
    """Top Device / OS rows by impacted users (FATAL only)."""
    _, version_filter_crashes = _version_filters(version)
    period = _period_cte(
        hours=None, interval_start=interval_start, interval_end=interval_end
    )
    effective_hours = _effective_hours(None, interval_start, interval_end)
    mode = _crashes_data_source_mode(app, effective_hours)

    select_agg = f"""
SELECT
  COALESCE(manufacturer, '') AS manufacturer,
  COALESCE(model, '') AS model,
  COALESCE(os_version, '') AS os_version,
  COUNT(DISTINCT installation_uuid) AS impacted_users,
  COUNT(DISTINCT event_id) AS crash_events,
  COUNT(DISTINCT issue_id) AS unique_issues
FROM crash_rows
GROUP BY 1, 2, 3
ORDER BY impacted_users DESC, crash_events DESC
LIMIT {int(limit)}
"""

    if mode == "batch+realtime":
        crashes_batch = app.fqn_batch("crashes")
        crashes_rt = app.fqn_active("crashes")
        sql = f"""
WITH {period},
batch_crash_watermark AS (
  SELECT MAX(event_timestamp) AS max_ts FROM {crashes_batch}
),
crash_rows AS (
  SELECT
    c.installation_uuid,
    c.event_id,
    c.issue_id,
    c.device.manufacturer AS manufacturer,
    c.device.model AS model,
    c.operating_system.display_version AS os_version
  FROM {crashes_batch} c, period p
  CROSS JOIN batch_crash_watermark w
  WHERE c.event_timestamp >= p.start_ts AND c.event_timestamp <= p.end_ts
    AND c.error_type = 'FATAL'
    AND (w.max_ts IS NULL OR c.event_timestamp <= w.max_ts)
    {version_filter_crashes}
  UNION DISTINCT
  SELECT
    c.installation_uuid,
    c.event_id,
    c.issue_id,
    c.device.manufacturer AS manufacturer,
    c.device.model AS model,
    c.operating_system.display_version AS os_version
  FROM {crashes_rt} c, period p
  CROSS JOIN batch_crash_watermark w
  WHERE c.event_timestamp >= p.start_ts AND c.event_timestamp <= p.end_ts
    AND c.error_type = 'FATAL'
    AND w.max_ts IS NOT NULL
    AND c.event_timestamp > w.max_ts
    {version_filter_crashes}
)
{select_agg}
"""
        active = app.active_table_names()
        tables = {
            "crashes_batch": app.tables["crashes"],
            "crashes_realtime": active["crashes"],
        }
        return sql, mode, tables

    crashes = app.fqn_active("crashes")
    sql = f"""
WITH {period},
crash_rows AS (
  SELECT
    c.installation_uuid,
    c.event_id,
    c.issue_id,
    c.device.manufacturer AS manufacturer,
    c.device.model AS model,
    c.operating_system.display_version AS os_version
  FROM {crashes} c, period p
  WHERE c.event_timestamp >= p.start_ts AND c.event_timestamp <= p.end_ts
    AND c.error_type = 'FATAL'
    {version_filter_crashes}
)
{select_agg}
"""
    return sql, mode, app.active_table_names()


def fetch_top_affected_devices(
    app_alias: str,
    version: str | None,
    interval_start: str,
    interval_end: str,
    limit: int = TOP_AFFECTED_DEVICES_LIMIT,
    platform: str = "android",
) -> list[dict[str, Any]]:
    """Return top Device / OS rows for stability report panels (BQ only)."""
    app = _get_app(app_alias)
    if not app.enabled:
        raise ToolError(
            f"BigQuery not enabled for '{app.alias}'. "
            "Set enabled: true in config/bigquery.yml when export is on."
        )
    sql, _mode, _tables = _build_top_affected_devices_sql(
        app, version, interval_start, interval_end, limit=limit
    )
    client = _client(app.project_id)
    rows = list(client.query(sql).result())
    os_prefix = "Android" if platform.lower() == "android" else "iOS"
    result: list[dict[str, Any]] = []
    for row in rows:
        manufacturer = row["manufacturer"] or ""
        model = row["model"] or ""
        device = f"{manufacturer} {model}".strip() or "Unknown"
        os_version = (row["os_version"] or "").strip()
        os_label = f"{os_prefix} {os_version}".strip() if os_version else os_prefix
        crash_events = int(row["crash_events"])
        result.append(
            {
                "device": device,
                "os": os_label,
                "impacted_users": int(row["impacted_users"]),
                "crash_events": crash_events,
                "unique_issues": int(row["unique_issues"]),
                # Backward-compatible alias used by older HTML fillers
                "events": crash_events,
            }
        )
    return result


def _parse_version(version: str | None) -> tuple[str | None, str | None]:
    """Split `2.0.1412 (14835)` into display + build for console-aligned filters."""
    if not version:
        return None, None
    text = version.strip()
    match = re.match(r"^(.+?)\s*\((\d+)\)\s*$", text)
    if match:
        return match.group(1).strip(), match.group(2)
    return text, None


def _version_filters(
    version: str | None, build: str | None = None
) -> tuple[str, str]:
    display, parsed_build = _parse_version(version)
    use_build = build or parsed_build
    if not display and not use_build:
        return "", ""
    session_parts: list[str] = []
    crash_parts: list[str] = []
    if display:
        session_parts.append(f"s.application.display_version = '{display}'")
        crash_parts.append(f"c.application.display_version = '{display}'")
    if use_build:
        session_parts.append(f"s.application.build_version = '{use_build}'")
        crash_parts.append(f"c.application.build_version = '{use_build}'")
    return (
        "AND " + " AND ".join(session_parts),
        "AND " + " AND ".join(crash_parts),
    )


def _report_timezone() -> str:
    return str(_config().get("defaults", {}).get("report_timezone", "UTC"))


def _build_daily_fatal_trend_sql(
    app: AppConfig,
    version: str | None,
    hours: int | None = None,
    interval_start: str | None = None,
    interval_end: str | None = None,
    timezone: str | None = None,
) -> tuple[str, str, dict[str, str]]:
    """Daily FATAL event counts grouped by calendar day (Trends card complement)."""
    if not interval_start or not interval_end:
        raise ToolError(
            "daily_fatal_trend requires interval_start and interval_end "
            "(calendar period aligned with Firebase console)."
        )
    tz = timezone or _report_timezone()
    crashes_batch = app.fqn_batch("crashes")
    crashes_rt = app.fqn_active("crashes")
    _, version_filter_crashes = _version_filters(version)
    period = _period_cte(hours, interval_start, interval_end)
    sql = f"""
WITH {period},
batch_crash_watermark AS (
  SELECT MAX(event_timestamp) AS max_ts FROM {crashes_batch}
),
crash_rows AS (
  SELECT c.event_id, c.event_timestamp
  FROM {crashes_batch} c, period p
  CROSS JOIN batch_crash_watermark w
  WHERE c.event_timestamp >= p.start_ts AND c.event_timestamp <= p.end_ts
    AND c.error_type = 'FATAL'
    AND (w.max_ts IS NULL OR c.event_timestamp <= w.max_ts)
    {version_filter_crashes}
  UNION DISTINCT
  SELECT c.event_id, c.event_timestamp
  FROM {crashes_rt} c, period p
  CROSS JOIN batch_crash_watermark w
  WHERE c.event_timestamp >= p.start_ts AND c.event_timestamp <= p.end_ts
    AND c.error_type = 'FATAL'
    AND w.max_ts IS NOT NULL
    AND c.event_timestamp > w.max_ts
    {version_filter_crashes}
),
daily AS (
  SELECT
    DATE(event_timestamp, '{tz}') AS day_date,
    COUNT(DISTINCT event_id) AS fatal_events
  FROM crash_rows
  GROUP BY day_date
)
SELECT
  FORMAT_DATE('%b %d', day_date) AS day_label,
  FORMAT_DATE('%Y-%m-%d', day_date) AS day_date,
  fatal_events
FROM daily
ORDER BY day_date
"""
    active = app.active_table_names()
    tables = {
        "crashes_batch": app.tables["crashes"],
        "crashes_realtime": active["crashes"],
    }
    return sql, "batch+realtime", tables


def _period_cte(
    hours: int | None = None,
    interval_start: str | None = None,
    interval_end: str | None = None,
) -> str:
    """Calendar interval (console-aligned) or rolling hours."""
    if interval_start and interval_end:
        return f"""
period AS (
  SELECT TIMESTAMP('{interval_start}') AS start_ts,
         TIMESTAMP('{interval_end}') AS end_ts
)"""
    use_hours = hours if hours is not None else 24
    return f"""
period AS (
  SELECT TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {use_hours} HOUR) AS start_ts,
         CURRENT_TIMESTAMP() AS end_ts
)"""


def _fetch_daily_fatal_trend(
    app: AppConfig,
    version: str | None,
    hours: int | None,
    interval_start: str | None,
    interval_end: str | None,
    timezone: str | None,
    client: bigquery.Client,
) -> list[dict[str, Any]]:
    sql, _, _ = _build_daily_fatal_trend_sql(
        app, version, hours, interval_start, interval_end, timezone
    )
    rows = list(client.query(sql).result())
    return [
        {
            "day": row["day_label"],
            "date": row["day_date"],
            "count": int(row["fatal_events"]),
        }
        for row in rows
    ]


def _effective_hours(
    hours: int | None,
    interval_start: str | None,
    interval_end: str | None,
) -> int:
    if interval_start and interval_end:
        return 168
    return hours if hours is not None else 24


def _metrics_select_sql() -> str:
    return """
SELECT
  (SELECT COUNT(DISTINCT instance_id) FROM session_rows) AS total_users,
  (SELECT COUNT(*) FROM users_with_fatal) AS users_with_fatal,
  ROUND(100 * SAFE_DIVIDE(
    (SELECT COUNT(DISTINCT instance_id) FROM session_rows)
      - (SELECT COUNT(*) FROM users_with_fatal),
    (SELECT COUNT(DISTINCT instance_id) FROM session_rows)
  ), 3) AS crash_free_users_pct,
  (SELECT COUNT(DISTINCT session_id) FROM session_rows) AS total_sessions,
  (SELECT COUNT(DISTINCT fs.session_id)
   FROM fatal_sessions fs
   INNER JOIN session_rows sr ON sr.session_id = fs.session_id) AS sessions_with_fatal,
  ROUND(100 * SAFE_DIVIDE(
    (SELECT COUNT(DISTINCT session_id) FROM session_rows)
      - (SELECT COUNT(DISTINCT fs.session_id)
         FROM fatal_sessions fs
         INNER JOIN session_rows sr ON sr.session_id = fs.session_id),
    (SELECT COUNT(DISTINCT session_id) FROM session_rows)
  ), 3) AS crash_free_sessions_pct,
  (SELECT COUNT(DISTINCT installation_uuid) FROM fatal_events) AS impacted_users_fatal,
  (SELECT COUNT(*) FROM fatal_events) AS total_fatal_events
"""


def _build_realtime_metrics_sql(
    app: AppConfig,
    version: str | None,
    hours: int | None = None,
    interval_start: str | None = None,
    interval_end: str | None = None,
) -> tuple[str, dict[str, str]]:
    crashes = app.fqn_active("crashes")
    sessions = app.fqn_active("sessions")
    version_filter_sessions, version_filter_crashes = _version_filters(version)
    period = _period_cte(hours, interval_start, interval_end)
    sql = f"""
WITH {period},
session_rows AS (
  SELECT s.session_id, s.instance_id
  FROM {sessions} s, period p
  WHERE s.event_timestamp >= p.start_ts AND s.event_timestamp <= p.end_ts
    AND s.event_type = 'SESSION_START'
    {version_filter_sessions}
),
fatal_sessions AS (
  SELECT DISTINCT c.firebase_session_id AS session_id
  FROM {crashes} c, period p
  WHERE c.event_timestamp >= p.start_ts AND c.event_timestamp <= p.end_ts
    AND c.error_type = 'FATAL'
    AND c.firebase_session_id IS NOT NULL
    {version_filter_crashes}
),
users_with_fatal AS (
  SELECT DISTINCT sr.instance_id
  FROM session_rows sr
  INNER JOIN fatal_sessions fs ON sr.session_id = fs.session_id
),
fatal_events AS (
  SELECT c.installation_uuid, c.event_id
  FROM {crashes} c, period p
  WHERE c.event_timestamp >= p.start_ts AND c.event_timestamp <= p.end_ts
    AND c.error_type = 'FATAL'
    {version_filter_crashes}
)
{_metrics_select_sql()}
"""
    return sql, app.active_table_names()


def _build_union_metrics_sql(
    app: AppConfig,
    version: str | None,
    hours: int | None = None,
    interval_start: str | None = None,
    interval_end: str | None = None,
) -> tuple[str, dict[str, str]]:
    crashes_batch = app.fqn_batch("crashes")
    crashes_rt = app.fqn_active("crashes")
    sessions_batch = app.fqn_batch("sessions")
    sessions_rt = app.fqn_active("sessions")
    version_filter_sessions, version_filter_crashes = _version_filters(version)
    period = _period_cte(hours, interval_start, interval_end)
    sql = f"""
WITH {period},
batch_session_watermark AS (
  SELECT MAX(event_timestamp) AS max_ts FROM {sessions_batch}
),
session_rows AS (
  SELECT s.session_id, s.instance_id
  FROM {sessions_batch} s, period p
  CROSS JOIN batch_session_watermark w
  WHERE s.event_timestamp >= p.start_ts AND s.event_timestamp <= p.end_ts
    AND s.event_type = 'SESSION_START'
    AND (w.max_ts IS NULL OR s.event_timestamp <= w.max_ts)
    {version_filter_sessions}
  UNION DISTINCT
  SELECT s.session_id, s.instance_id
  FROM {sessions_rt} s, period p
  CROSS JOIN batch_session_watermark w
  WHERE s.event_timestamp >= p.start_ts AND s.event_timestamp <= p.end_ts
    AND s.event_type = 'SESSION_START'
    AND w.max_ts IS NOT NULL
    AND s.event_timestamp > w.max_ts
    {version_filter_sessions}
),
batch_crash_watermark AS (
  SELECT MAX(event_timestamp) AS max_ts FROM {crashes_batch}
),
crash_rows AS (
  SELECT c.firebase_session_id, c.installation_uuid, c.event_id
  FROM {crashes_batch} c, period p
  CROSS JOIN batch_crash_watermark w
  WHERE c.event_timestamp >= p.start_ts AND c.event_timestamp <= p.end_ts
    AND c.error_type = 'FATAL'
    AND (w.max_ts IS NULL OR c.event_timestamp <= w.max_ts)
    {version_filter_crashes}
  UNION DISTINCT
  SELECT c.firebase_session_id, c.installation_uuid, c.event_id
  FROM {crashes_rt} c, period p
  CROSS JOIN batch_crash_watermark w
  WHERE c.event_timestamp >= p.start_ts AND c.event_timestamp <= p.end_ts
    AND c.error_type = 'FATAL'
    AND w.max_ts IS NOT NULL
    AND c.event_timestamp > w.max_ts
    {version_filter_crashes}
),
fatal_sessions AS (
  SELECT DISTINCT firebase_session_id AS session_id
  FROM crash_rows
  WHERE firebase_session_id IS NOT NULL
),
users_with_fatal AS (
  SELECT DISTINCT sr.instance_id
  FROM session_rows sr
  INNER JOIN fatal_sessions fs ON sr.session_id = fs.session_id
),
fatal_events AS (
  SELECT installation_uuid, event_id FROM crash_rows
)
{_metrics_select_sql()}
"""
    active = app.active_table_names()
    tables = {
        "crashes_batch": app.tables["crashes"],
        "crashes_realtime": active["crashes"],
        "sessions_batch": app.tables["sessions"],
        "sessions_realtime": active["sessions"],
    }
    return sql, tables


def _build_metrics_sql(
    app: AppConfig,
    version: str | None,
    hours: int | None = None,
    interval_start: str | None = None,
    interval_end: str | None = None,
) -> tuple[str, str, dict[str, str]]:
    effective_hours = _effective_hours(hours, interval_start, interval_end)
    mode = _data_source_mode(app, effective_hours)
    if mode == "batch+realtime":
        sql, tables = _build_union_metrics_sql(
            app, version, hours, interval_start, interval_end
        )
        return sql, mode, tables
    sql, tables = _build_realtime_metrics_sql(
        app, version, hours, interval_start, interval_end
    )
    return sql, mode, tables


def _get_app(alias: str) -> AppConfig:
    raw = _config()
    apps = raw.get("apps", {})
    key = alias.lower()
    if key not in apps:
        raise ToolError(
            f"Unknown app alias '{alias}'. Known: {', '.join(sorted(apps))}"
        )
    entry = apps[key]
    defaults = raw.get("defaults", {})
    datasets = {**defaults.get("datasets", {}), **entry.get("datasets", {})}
    return AppConfig(
        alias=key,
        enabled=bool(entry.get("enabled", False)),
        project_id=entry["project_id"],
        platform=entry["platform"],
        package=entry["package"],
        datasets=datasets,
        tables=entry["tables"],
        realtime_suffix=defaults.get("realtime_suffix", "_REALTIME"),
    )


def _client(project_id: str) -> bigquery.Client:
    return bigquery.Client(project=project_id)


def _assert_read_only(sql: str) -> None:
    if _FORBIDDEN_SQL.search(sql):
        raise ToolError(
            "Only read-only SELECT queries are allowed. "
            "Mutating or DDL statements are blocked."
        )


def _rows_to_json(rows: list[Any], max_rows: int) -> dict[str, Any]:
    truncated = len(rows) > max_rows
    display = rows[:max_rows]
    return {
        "row_count": len(rows),
        "truncated": truncated,
        "rows": [dict(row.items()) for row in display],
    }


def _handle_bq_errors(fn):
    """Wrap tool bodies to surface BigQuery API errors as ToolError."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except GoogleCloudError as exc:
            raise ToolError(f"BigQuery API error: {exc}") from exc
        except (ValueError, FileNotFoundError, KeyError) as exc:
            raise ToolError(str(exc)) from exc

    return wrapper


@_handle_bq_errors
def bigquery_resolve_app(
    app_alias: str, hours: int | None = None
) -> dict[str, Any]:
    """Resolve app alias to project_id, datasets, and table names.

    Pass hours (e.g. 24 or 168) to see which data source strategy applies.
    """
    app = _get_app(app_alias)
    active = app.active_table_names()
    max_hours = _realtime_max_hours()
    period_hours = hours if hours is not None else max_hours
    mode = _data_source_mode(app, period_hours)
    result: dict[str, Any] = {
        "app_alias": app.alias,
        "enabled": app.enabled,
        "project_id": app.project_id,
        "platform": app.platform,
        "package": app.package,
        "data_source": mode,
        "realtime_max_hours": max_hours,
        "datasets": app.datasets,
        "tables": app.tables,
        "active_tables": active,
        "fully_qualified": {
            "crashes": app.fqn_active("crashes"),
            "sessions": app.fqn_active("sessions"),
            "crashes_batch": app.fqn("crashes") if app.has_batch("crashes") else None,
            "sessions_batch": app.fqn("sessions") if app.has_batch("sessions") else None,
        },
    }
    if mode == "realtime":
        result["retention_note"] = (
            f"Windows <= {max_hours}h use *_REALTIME only (~3 day retention)."
        )
    else:
        result["retention_note"] = (
            f"Windows > {max_hours}h union daily batch + realtime "
            "(realtime fills gap after batch MAX(event_timestamp))."
        )
    if hours is not None:
        result["period_hours"] = hours
    return result


@_handle_bq_errors
def bigquery_list_datasets(project_id: str) -> dict[str, Any]:
    """List datasets in a GCP project. project_id is required per call."""
    client = _client(project_id)
    datasets = [
        {"dataset_id": ds.dataset_id, "project_id": ds.project}
        for ds in client.list_datasets(project=project_id)
    ]
    return {"project_id": project_id, "datasets": datasets}


@_handle_bq_errors
def bigquery_list_tables(project_id: str, dataset_id: str) -> dict[str, Any]:
    """List tables in a BigQuery dataset."""
    client = _client(project_id)
    tables = [
        {
            "table_id": t.table_id,
            "table_type": t.table_type,
            "full_name": f"{t.project}.{t.dataset_id}.{t.table_id}",
        }
        for t in client.list_tables(f"{project_id}.{dataset_id}")
    ]
    return {"project_id": project_id, "dataset_id": dataset_id, "tables": tables}


@_handle_bq_errors
def bigquery_get_table_schema(
    project_id: str, dataset_id: str, table_id: str
) -> dict[str, Any]:
    """Return column schema for a BigQuery table."""
    client = _client(project_id)
    table = client.get_table(f"{project_id}.{dataset_id}.{table_id}")
    schema = [
        {
            "name": field.name,
            "type": field.field_type,
            "mode": field.mode,
            "description": field.description or "",
        }
        for field in table.schema
    ]
    return {
        "project_id": project_id,
        "dataset_id": dataset_id,
        "table_id": table_id,
        "num_rows": table.num_rows,
        "schema": schema,
    }


@_handle_bq_errors
def bigquery_run_query(
    project_id: str, sql: str, max_rows: int = DEFAULT_MAX_ROWS
) -> dict[str, Any]:
    """Run read-only BigQuery SQL. project_id sets the billing/job project."""
    _assert_read_only(sql.strip())
    client = _client(project_id)
    job_config = bigquery.QueryJobConfig(maximum_bytes_billed=DEFAULT_MAX_BYTES_BILLED)
    job = client.query(sql.strip(), job_config=job_config)
    rows = list(job.result())
    payload = _rows_to_json(rows, max_rows)
    payload["project_id"] = project_id
    payload["bytes_processed"] = job.total_bytes_processed
    return payload


@_handle_bq_errors
def bigquery_get_report_metrics(
    app_alias: str,
    version: str | None = None,
    hours: int = 24,
    project_id: str | None = None,
    interval_start: str | None = None,
    interval_end: str | None = None,
    timezone: str | None = None,
) -> dict[str, Any]:
    """Preset release-health KPIs for the stability HTML report.

    Use interval_start + interval_end (ISO 8601 UTC) for calendar windows
    (matches Firebase console). Use hours for rolling windows (e.g. 24h).
    """
    app = _get_app(app_alias)
    if not app.enabled:
        raise ToolError(
            f"BigQuery not enabled for '{app.alias}'. "
            "Set enabled: true in config/bigquery.yml when export is on."
        )
    billing_project = project_id or app.project_id
    sql, mode, tables = _build_metrics_sql(
        app, version, hours, interval_start, interval_end
    )
    max_hours = _realtime_max_hours()

    client = _client(billing_project)
    metrics = dict(list(client.query(sql).result())[0].items())
    report_kpis = _extract_report_kpis(
        metrics, _fetch_active_users_1h(app, version, client)
    )
    period_mode = "calendar" if interval_start and interval_end else "rolling"
    notes: dict[str, str] = {
        "html": "Embed html_kpis only in the Firebase stability HTML KPI row — not total_fatal_events.",
        "period_mode": period_mode,
        "adoption_pct_1h": "Version share of all active users in the past hour.",
        "crash_free_users_pct": "Session-join based; approximate vs Firebase console.",
        "crash_free_sessions_pct": "Session-join based; approximate vs Firebase console.",
        "total_fatal_events": "FATAL events from BQ export — use in derived/supporting metrics only; do not show in HTML KPI row alongside Firebase version totals.",
        "impacted_users": "Distinct installation_uuid with at least one FATAL crash in period.",
        "daily_fatal_trend": (
            "Daily FATAL counts by calendar day (UTC by default). "
            "Complements console Trends card; individual days may differ slightly from live console."
        ),
        "data_source": (
            f"Queries *_REALTIME only (window <= {max_hours}h)."
            if mode == "realtime"
            else (
                f"Unions batch + realtime (window > {max_hours}h); "
                "realtime fills gap after batch MAX(event_timestamp)."
            )
        ),
    }
    result: dict[str, Any] = {
        "app_alias": app.alias,
        "project_id": billing_project,
        "version": version,
        "period_mode": period_mode,
        "data_source": mode,
        "tables": tables,
        "report_kpis": report_kpis,
        "notes": notes,
    }
    if interval_start and interval_end:
        result["interval_start"] = interval_start
        result["interval_end"] = interval_end
        result["report_timezone"] = timezone or _report_timezone()
        result["daily_fatal_trend"] = _fetch_daily_fatal_trend(
            app,
            version,
            hours,
            interval_start,
            interval_end,
            timezone,
            client,
        )
    else:
        result["period_hours"] = hours
    return result


def register_bigquery_tools(target: FastMCP) -> None:
    """Attach BigQuery tools to a FastMCP instance (Crashlytics wrapper or standalone)."""
    target.tool()(bigquery_resolve_app)
    target.tool()(bigquery_list_datasets)
    target.tool()(bigquery_list_tables)
    target.tool()(bigquery_get_table_schema)
    target.tool()(bigquery_run_query)
    target.tool()(bigquery_get_report_metrics)


register_bigquery_tools(mcp)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
