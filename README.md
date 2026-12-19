# Release Intelligence

Crashlytics stability reports from natural-language prompts. Default output: **2-slide HTML** + a short chat summary.

**Do not use the official Firebase MCP** for this project. Use the **custom Crashlytics MCP** in `mcp/` (Crashlytics + optional BigQuery + Jira in one process).

## Quick start

1. Open this folder as your Cursor workspace.
2. Follow **[SETUP-FOR-TEAMMATES.md](SETUP-FOR-TEAMMATES.md)** (`uv sync`, `firebase login`, Cursor MCP green).
3. Ask for a report, for example:

```text
generate prod stability report for android
AT internal android Prod 1470
all natco internal android
internal android last quarter
```

Flow: [prompt gate](prompts/release-intelligence-gate.md) → prod or internal skill → (`crashlytics_select_versions` when needed) → one `crashlytics_stability_bundle` → HTML under `html-reports/` → optional chat Bug draft (FATAL events ≥ 3).

## Docs (by role)

| Need | Doc |
|------|-----|
| Install / auth / mcp.json | [SETUP-FOR-TEAMMATES.md](SETUP-FOR-TEAMMATES.md) |
| Prompt rules (ask / reject) | [prompts/release-intelligence-gate.md](prompts/release-intelligence-gate.md) |
| Live External reports | [.cursor/skills/release-intelligence/SKILL.md](.cursor/skills/release-intelligence/SKILL.md) |
| Internal reports (quarters, Major patches) | [.cursor/skills/internal-release-intelligence/SKILL.md](.cursor/skills/internal-release-intelligence/SKILL.md) |
| HTML shape & fill rules | [.cursor/skills/release-intelligence/html-contract.md](.cursor/skills/release-intelligence/html-contract.md) |
| Guardrails (G-MCP-4, etc.) | [.cursor/skills/release-intelligence-guardrails/SKILL.md](.cursor/skills/release-intelligence-guardrails/SKILL.md) |
| Jira bug drafts | [.cursor/skills/crashlytics-jira-defects/SKILL.md](.cursor/skills/crashlytics-jira-defects/SKILL.md) |
| App catalogs | `config/apps.yml` · `config/apps-internal.yml` |
| BigQuery markets | `config/bigquery.yml` |
| Jira field config | `config/jira.yml` |
| DeepEval MCP tool-use eval | [Evals/McpUseMetric.py](Evals/McpUseMetric.py) |

## Layout

```text
FireBase/
├── .cursor/skills/     # prod · internal · Jira · guardrails · catalog
├── prompts/            # release-intelligence-gate.md
├── config/             # apps · bigquery · jira
├── mcp/                # crashlytics_server (+ BQ + Jira tools)
├── templates/html/     # report shell + fragments
├── scripts/            # fill_stability_report.py
├── html-reports/       # generated HTML only (no JSON dumps)
├── Evals/              # DeepEval MCPUseMetric golden path
└── tests/              # offline pytest
```

## Testing

```bash
pip install "pytest>=8" "PyYAML>=6"
pytest
```

Offline only (HTML fill helpers + synthetic bundle). CI: `.github/workflows/ci.yml`.

**MCPUseMetric** (tool choice / args for RI prompts) — see [Evals/McpUseMetric.py](Evals/McpUseMetric.py). Needs a DeepEval judge model key (e.g. `OPENAI_API_KEY`):

```bash
python Evals/McpUseMetric.py
```

`LLMTestCase` supplies `input`, `actual_output`, `mcp_servers` (Crashlytics only for this case), and `mcp_tools_called` when tools were used. Resources/prompts are optional if unused.

## Rules (short)

- One custom Crashlytics MCP install — no official Firebase MCP for RI data
- Exactly one `crashlytics_stability_bundle` per report (G-MCP-4); optional `crashlytics_select_versions` before it for internal quarter / omitted versions
- Never invent metrics; note gaps instead
- **Internal quarters:** Major trio steps by 10; Major when `family % 30 == 0`. Include Major patches (`1471` / `1472` … after `1470`) when present in Firebase — never invent missing families
- **HTML h1 / `<title>`:** append highest family in scope — Android `A2.0.{N}` · iOS `I2.0.{N}` (e.g. `Android Quarter Release Stability Report A2.0.1471`)
- **Internal Summary:** `the stability of {android|ios} releases …` (not “production stability of … internal releases”)
- **Multi-NatCo KPI pills:** omit `{NatCos} · {env}`; keep versions · window · unique crashes / ANRs
- Internal Android eligible NatCos: AT HU PL HR (MK/ME are iOS-only internal)
