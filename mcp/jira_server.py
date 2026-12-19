#!/usr/bin/env python3
"""Custom Jira tools for Release Intelligence (FastMCP).

Auth (same names as mcp-atlassian): JIRA_URL, JIRA_USERNAME, JIRA_API_TOKEN.
Never log token values. Field mapping for TTVI lives in config/jira.yml —
tools accept additional_fields for customs.

Registered onto the Crashlytics MCP via register_jira_tools() so RI needs
only one mcp.json entry. mcp-atlassian is not required for RI.
"""

from __future__ import annotations

import json
import os
from functools import wraps
from typing import Any
from urllib.parse import urljoin

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

_TIMEOUT = 60.0

_AUTH_HELP = (
    "Jira tools need JIRA_URL, JIRA_USERNAME, and JIRA_API_TOKEN on the "
    "crashlytics MCP env (same names as mcp-atlassian). "
    "Do not put tokens in config/jira.yml."
)


def _jira_env() -> tuple[str, str, str]:
    base = (os.environ.get("JIRA_URL") or "").strip().rstrip("/")
    user = (os.environ.get("JIRA_USERNAME") or "").strip()
    token = (os.environ.get("JIRA_API_TOKEN") or "").strip()
    if not base or not user or not token:
        raise ToolError(_AUTH_HELP)
    return base, user, token


def _client() -> tuple[httpx.Client, str]:
    base, user, token = _jira_env()
    client = httpx.Client(
        base_url=base + "/",
        auth=(user, token),
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        timeout=_TIMEOUT,
    )
    return client, base


def _raise_for_jira(resp: httpx.Response) -> None:
    if resp.is_success:
        return
    detail = resp.text[:800] if resp.text else resp.reason_phrase
    # Never include Authorization headers or token material.
    raise ToolError(f"Jira HTTP {resp.status_code}: {detail}")


def _parse_additional_fields(additional_fields: str | dict[str, Any] | None) -> dict[str, Any]:
    if additional_fields is None or additional_fields == "":
        return {}
    if isinstance(additional_fields, dict):
        return additional_fields
    try:
        parsed = json.loads(additional_fields)
    except json.JSONDecodeError as exc:
        raise ToolError(f"additional_fields must be valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ToolError("additional_fields JSON must be an object.")
    return parsed


def _handle_jira_errors(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except httpx.HTTPError as exc:
            raise ToolError(f"Jira request failed: {exc}") from exc
        except Exception as exc:
            raise ToolError(str(exc)) from exc

    return wrapper


@_handle_jira_errors
def jira_search(
    jql: str,
    fields: str = "summary,status,labels,key",
    max_results: int = 20,
    start_at: int = 0,
) -> dict[str, Any]:
    """Search Jira issues with JQL (read-only). Used for TTVI dedupe."""
    client, base = _client()
    with client:
        field_list = [f.strip() for f in fields.split(",") if f.strip()]
        resp = client.get(
            "rest/api/2/search",
            params={
                "jql": jql,
                "fields": ",".join(field_list) if field_list else "summary,status,labels,key",
                "maxResults": max(1, min(int(max_results), 100)),
                "startAt": max(0, int(start_at)),
            },
        )
        _raise_for_jira(resp)
        data = resp.json()
    issues_out = []
    for issue in data.get("issues") or []:
        f = issue.get("fields") or {}
        status = f.get("status") or {}
        issues_out.append(
            {
                "key": issue.get("key"),
                "id": issue.get("id"),
                "summary": f.get("summary"),
                "status": status.get("name") if isinstance(status, dict) else status,
                "labels": f.get("labels") or [],
                "self": issue.get("self"),
                "browse_url": urljoin(base + "/", f"browse/{issue.get('key')}"),
            }
        )
    return {
        "jql": jql,
        "total": data.get("total", len(issues_out)),
        "start_at": data.get("startAt", start_at),
        "max_results": data.get("maxResults", max_results),
        "issues": issues_out,
    }


@_handle_jira_errors
def jira_get_issue(
    issue_key: str,
    fields: str = "summary,status,labels,description,priority,assignee,reporter",
) -> dict[str, Any]:
    """Fetch one Jira issue by key (e.g. TTVI-4306). Read-only."""
    client, base = _client()
    key = (issue_key or "").strip()
    if not key:
        raise ToolError("issue_key is required.")
    with client:
        field_list = [f.strip() for f in fields.split(",") if f.strip()]
        params = {"fields": ",".join(field_list)} if field_list else None
        resp = client.get(f"rest/api/2/issue/{key}", params=params)
        _raise_for_jira(resp)
        data = resp.json()
    f = data.get("fields") or {}
    status = f.get("status") or {}
    priority = f.get("priority") or {}
    return {
        "key": data.get("key"),
        "id": data.get("id"),
        "summary": f.get("summary"),
        "status": status.get("name") if isinstance(status, dict) else status,
        "labels": f.get("labels") or [],
        "description": f.get("description"),
        "priority": priority.get("name") if isinstance(priority, dict) else priority,
        "fields": f,
        "browse_url": urljoin(base + "/", f"browse/{data.get('key')}"),
    }


@_handle_jira_errors
def jira_create_issue(
    project_key: str,
    summary: str,
    issue_type: str = "Bug",
    description: str | None = None,
    additional_fields: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a Jira issue. Pass TTVI customs via additional_fields JSON.

    Example additional_fields:
    {"priority": {"name": "Class 2"}, "labels": ["crash_autogenerated"],
     "environment": "...", "customfield_75110": ["AT"],
     "customfield_26213": [{"id": "153093"}]}
    """
    client, base = _client()
    project = (project_key or "").strip()
    summary_s = (summary or "").strip()
    if not project or not summary_s:
        raise ToolError("project_key and summary are required.")

    fields: dict[str, Any] = {
        "project": {"key": project},
        "issuetype": {"name": (issue_type or "Bug").strip()},
        "summary": summary_s,
    }
    if description is not None:
        fields["description"] = description
    extra = _parse_additional_fields(additional_fields)
    # Do not let extras overwrite project/issuetype/summary accidentally unless intentional —
    # allow merge; summary/project from args win.
    for k, v in extra.items():
        if k in ("project", "issuetype", "summary") and k in fields:
            continue
        fields[k] = v

    with client:
        resp = client.post("rest/api/2/issue", json={"fields": fields})
        _raise_for_jira(resp)
        data = resp.json()
    key = data.get("key")
    return {
        "key": key,
        "id": data.get("id"),
        "self": data.get("self"),
        "browse_url": urljoin(base + "/", f"browse/{key}") if key else None,
    }


def register_jira_tools(target: FastMCP) -> None:
    """Attach Jira tools to a FastMCP instance (Crashlytics wrapper)."""
    target.tool()(jira_search)
    target.tool()(jira_get_issue)
    target.tool()(jira_create_issue)


# Standalone debug server (not required in SETUP — use crashlytics MCP).
mcp = FastMCP(
    "jira-ri",
    json_response=True,
    instructions=(
        "Custom Jira tools for Release Intelligence. Prefer the crashlytics MCP "
        "wrapper which registers these tools. Auth: JIRA_URL, JIRA_USERNAME, JIRA_API_TOKEN."
    ),
)
register_jira_tools(mcp)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
