"""DeepEval MCPUseMetric — Crashlytics Release Intelligence golden path.

Evaluates whether the agent picks the right Crashlytics MCP tool(s) and args
for a typical internal stability-report prompt (G-MCP-4: one stability bundle).
"""

from __future__ import annotations

import json
from pathlib import Path

from deepeval import evaluate
from deepeval.metrics import MCPUseMetric
from deepeval.test_case import LLMTestCase, MCPServer, MCPToolCall
from mcp.types import CallToolResult, TextContent

ROOT = Path(__file__).resolve().parents[1]
BUNDLE_FIXTURE = ROOT / "tests" / "fixtures" / "bundle_at_internal_min.json"

# Live Crashlytics MCP tool catalog (stdio server "crashlytics" in mcp.json).
# Keep name / description / inputSchema aligned with GetMcpTools(user-crashlytics).
CRASHLYTICS_AVAILABLE_TOOLS = [
    {
        "name": "crashlytics_stability_bundle",
        "description": (
            "Fetch full stability report data for NatCo x env x version cells "
            "in one call. Returns trimmed JSON for HTML report generation."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "catalog": {"type": "string"},
                "platform": {"type": "string"},
                "natcos": {"type": "array", "items": {"type": "string"}},
                "versions": {"type": "array", "items": {"type": "string"}},
                "interval_start": {"type": "string"},
                "interval_end": {"type": "string"},
                "env_tiers": {
                    "anyOf": [
                        {"type": "array", "items": {"type": "string"}},
                        {"type": "null"},
                    ]
                },
                "include_fresh_3d": {"type": "boolean", "default": True},
                "force_device_os_source": {
                    "anyOf": [{"type": "string"}, {"type": "null"}]
                },
            },
            "required": [
                "catalog",
                "platform",
                "natcos",
                "versions",
                "interval_start",
                "interval_end",
            ],
        },
    },
    {
        "name": "crashlytics_select_versions",
        "description": (
            "Internal catalog only — select highest version numbers for "
            "crashlytics_stability_bundle when the user omits versions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "catalog": {"type": "string"},
                "natco": {"type": "string"},
                "platform": {"type": "string"},
                "interval_start": {"type": "string"},
                "interval_end": {"type": "string"},
                "env_tier": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                "count": {"type": "integer", "default": 3},
            },
            "required": [
                "catalog",
                "natco",
                "platform",
                "interval_start",
                "interval_end",
            ],
        },
    },
    {
        "name": "crashlytics_resolve_app",
        "description": (
            "Resolve NatCo + platform (+ env_tier for internal) to project/"
            "package from catalog, then live-resolve app_id."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "catalog": {"type": "string"},
                "natco": {"type": "string"},
                "platform": {"type": "string"},
                "env_tier": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            },
            "required": ["catalog", "natco", "platform"],
        },
    },
    {
        "name": "crashlytics_resolve_version",
        "description": (
            "Resolve version shorthand (e.g. 1470) to Crashlytics displayName."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "catalog": {"type": "string"},
                "natco": {"type": "string"},
                "platform": {"type": "string"},
                "version": {"type": "string"},
                "interval_start": {"type": "string"},
                "interval_end": {"type": "string"},
                "env_tier": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            },
            "required": [
                "catalog",
                "natco",
                "platform",
                "version",
                "interval_start",
                "interval_end",
            ],
        },
    },
    {
        "name": "crashlytics_list_new_issues_3d",
        "description": (
            "List FATAL issues that are new in the last 3 days for a version. "
            "Same helper that fills cells[].fresh_3d in the stability bundle."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "catalog": {"type": "string"},
                "natco": {"type": "string"},
                "platform": {"type": "string"},
                "version": {"type": "string"},
                "interval_start": {"type": "string"},
                "interval_end": {"type": "string"},
                "env_tier": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                "page_size": {"type": "integer", "default": 10},
            },
            "required": [
                "catalog",
                "natco",
                "platform",
                "version",
                "interval_start",
                "interval_end",
            ],
        },
    },
    {
        "name": "bigquery_get_report_metrics",
        "description": (
            "Preset release-health KPIs. Prefer cells[].bq_kpis from the "
            "stability bundle for the same report (do not call separately)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app_alias": {"type": "string"},
                "version": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                "hours": {"type": "integer", "default": 24},
                "interval_start": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                "interval_end": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            },
            "required": ["app_alias"],
        },
    },
    {
        "name": "jira_create_issue",
        "description": (
            "Create a Jira issue. RI default is chat-only Bug draft — do not "
            "create unless the user explicitly asks to file in Jira."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_key": {"type": "string"},
                "summary": {"type": "string"},
                "issue_type": {"type": "string", "default": "Bug"},
                "description": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            },
            "required": ["project_key", "summary"],
        },
    },
]

# Explicit version → one bundle call only (no crashlytics_select_versions).
BUNDLE_ARGS = {
    "catalog": "internal",
    "platform": "android",
    "natcos": ["AT"],
    "versions": ["1470"],
    "interval_start": "2026-04-21T00:00:00Z",
    "interval_end": "2026-07-20T00:00:00Z",
    "env_tiers": ["Prod"],
    "include_fresh_3d": True,
}


def _bundle_tool_call() -> MCPToolCall:
    bundle = json.loads(BUNDLE_FIXTURE.read_text())
    payload = json.dumps(bundle)
    return MCPToolCall(
        name="crashlytics_stability_bundle",
        args=BUNDLE_ARGS,
        result=CallToolResult(
            content=[TextContent(type="text", text=payload)],
            structuredContent=bundle,
        ),
    )


crashlytics_server = MCPServer(
    server_name="crashlytics",
    transport="stdio",
    available_tools=CRASHLYTICS_AVAILABLE_TOOLS,
    available_resources=[],
    available_prompts=[],
)

test_case = LLMTestCase(
    input="AT internal android Prod 1470",
    actual_output=(
        "Internal Android AT Prod stability report for version 1470 "
        "(last 90 days: Apr 21 – Jul 20, 2026). "
        "Fatals: 10 · ANRs: 2 · version_resolved: 2.0.1470. "
        "Top FATAL: com.example.Foo.bar (NullPointerException, 10 events, 3 users). "
        "HTML written under html-reports/. "
        "Chat Bug draft ready for the top FATAL (events ≥ 3); not filed in Jira."
    ),
    mcp_servers=[crashlytics_server],
    mcp_tools_called=[_bundle_tool_call()],
)

if __name__ == "__main__":
    # Needs OPENAI_API_KEY (or another deepeval judge model) for LLM-as-judge.
    metric = MCPUseMetric()
    # metric.measure(test_case)
    # print(metric.score, metric.reason)
    evaluate([test_case], [metric])
