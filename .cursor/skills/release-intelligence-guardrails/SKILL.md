---
name: release-intelligence-guardrails
description: >-
  Execution guardrails for Firebase Crashlytics release intelligence (G1–G35, G-MCP-4).
  MANDATORY: never print access tokens; one MCP bundle fetch only — no second hit.
  Read before fetch, HTML write, or auth. Prompt ask/reject lives in
  prompts/release-intelligence-gate.md — run gating before skills.
---

# Release Intelligence Guardrails

**Prompt gating (before fetch):** [prompts/release-intelligence-gate.md](../../../prompts/release-intelligence-gate.md)  
**Execution skills:** [release-intelligence](../release-intelligence/SKILL.md) · [internal-release-intelligence](../internal-release-intelligence/SKILL.md)  
**HTML:** [html-contract.md](../release-intelligence/html-contract.md)

> If it was not returned by Crashlytics MCP (bundle or read-only debug tools), do not report it as fact.

---

## G34 — never print tokens

Never print, quote, truncate, or partially reveal OAuth/`gcloud auth print-access-token` output, Bearer headers, refresh/ID tokens, or API keys. Do not run `print-access-token` for status. Say only: `token: present` / `missing` / `auth check: ok`.

---

## Rules (G*) — execution

### Data source

| ID | Rule |
|----|------|
| G-MCP-1 | Crashlytics metrics **only** via custom Crashlytics MCP (`crashlytics_stability_bundle` + optional read-only debug) |
| G-MCP-1b | Helpers: `select_versions` (**internal only**), `list_new_issues_3d`, `list_events`, `get_issue`, `list_notes`, `batch_get_events`, `resolve_app`, `resolve_version` |
| G-MCP-1c | **No official Firebase MCP** for this project |
| G-MCP-2 | No Firebase CLI / agent REST / scripts / web search for metrics |
| G-MCP-3 | MCP unavailable or bundle fails → **stop**; no fallback |
| **G-MCP-4** | **Exactly one** `crashlytics_stability_bundle` per report. Build HTML + chat **only** from that response (large payloads: keep in memory; do not re-fetch). **Allowed in the same run:** `crashlytics_select_versions` (internal, before bundle); `crashlytics_resolve_app` / `crashlytics_resolve_version` (before bundle); `crashlytics_list_events` (after, Jira stacks only, drafted issues). **Forbidden:** a second bundle; `import crashlytics_server` / local Python re-fetch; a separate `bigquery_get_report_metrics` (or other BQ KPI) for the same report — BQ KPIs/devices come from the bundle when `bigquery.yml` enables the app; re-querying “to dump JSON.” **Server pacing (anti-429):** cells ~1s, NatCo waves ~3s; FATAL **and ANR** build attribution across **all** version builds (parallel workers; ANR uses `anr_builds` when present). Tune via `CRASHLYTICS_CELL_PACE_SEC` / `CRASHLYTICS_NATCO_WAVE_PAUSE_SEC` / `CRASHLYTICS_BUILD_ATTR_WORKERS`. **Cursor `mcp.json` must set `"timeout": 1800`** on crashlytics. Server emits stderr heartbeats on every API call (and during pace/429 sleeps) so Cursor does not idle-close long runs. Do **not** split into multiple bundles to dodge quota. |

### Anti-hallucination

| ID | Rule |
|----|------|
| G1 | Never invent counts, %, titles, subtitles, stack traces |
| G2 | Never guess `app_id` / `project_id` — firebase-app-catalog + live MCP resolve |
| G3 | Empty MCP → "no data in period"; do not estimate |
| G4 | Do not render crash-free users / crash-free sessions / impacted-users KPI columns or panels (internal and Live External). BQ Top affected devices still allowed when returned |

### Scope (enforce; ask/reject copy in gate file)

| ID | Rule |
|----|------|
| G7 | Platform `ios`/`android` only. **Internal:** Version explicit **or** ReleaseScope `current_quarter` / `last_quarter` (omit → **current_quarter**). **Live External:** version optional → `live` / pin. Comparison needs previous |
| G8 | Platform: missing → **ask** ios/android only; invalid → **reject**. **Only** clarifying ask allowed. Other missing/invalid required fields → **reject** / stop; **no fetch** |
| G9 | Reject unrelated — usage only |
| G10 | Reject mixed requests — ask to split |
| G11 | One NatCo per prompt **or** all-NatCos shorthand (omit NatCo) for Live External **and** internal; reject listing multiple NatCos (e.g. `AT and HU`) |
| G12 | `help` / `usage` → usage only; **no fetch** |
| G29 | `internal` in prompt → internal catalog; else Live External. Bare prod without `internal` = Live External |
| G29b | Internal: **env_tier** — missing/invalid → **reject** unless NatCo scope is **all_eligible** (omit NatCo or `all natco`), then default **Prod**. Never expand all envs unless user listed them. **NatCo optional** — omit / `all natco` → all eligible for platform; unknown → reject |
| G-CASE | Case-insensitive match for triggers, NatCo, platform, `internal` |

### Report / HTML

| ID | Rule |
|----|------|
| G13 | Label **Findings (from Crashlytics MCP)** vs **Data gaps** |
| G14 | Root cause only in Analysis when user asks — never in Findings |
| G15 | Default: chat + 2-slide HTML; chat-only if `chat` / `chat_only` |
| G16 | HTML data inline from bundle — no runtime `fetch()` |
| G17 | Omit empty HTML sections |
| G19 | Version = `version_resolved` per cell; state user / pin / live |
| G20 | Never use issue-lifetime versions as report scope |
| G21 | FATAL + ANR only (no NON_FATAL unless asked) |
| G22 | Prod: OPEN only. Internal: OPEN + CLOSED (Status column) |
| G23 | Mandatory per cell: fatals, ANRs, top issues, `device_os[]` |
| G24 | Use issue `signals` from bundle — never invent |
| G25 | User period wins; explicit intervals; never widen. No traffic → 0/0 |
| G26 | One bundle issue row = one table row; verbatim fields |
| G27 | User NatCo wins. **Internal:** evaluation = explicit versions → else **current_quarter** / **last_quarter** (`select_versions` + Major-anchored quarter rules in internal skill, **including Major patches** `M+1…M+9` when present in Firebase) — never invent families not in Firebase; **sitting on Major** (no `M+10+` yet) → that Major’s trio is **current**; **stop** (no bundle/HTML) only if the resolved set for the requested scope is empty after intersect. **Live External:** user version → else `live` |
| G28 | Do not surface `bq_kpis` crash-free / impacted-user metrics in HTML. BQ device tables when `device_os_source == "bigquery"` still apply |
| G31 | Filename from active skill patterns |
| G32 | html-contract + skill tunables — same 2 slides any duration |
| G33 | Show evaluation vs live when they differ |
| G34 | No access tokens in chat |
| G35 | `html-reports/` = `*.html` only — no bundle JSON |

**Jira defect logging:** after stability reports, follow [crashlytics-jira-defects](../crashlytics-jira-defects/SKILL.md) **Mode A** (chat draft of top FATAL with **events ≥ 3** only — **no** Jira create). Real create = Mode B + confirm via Crashlytics MCP `jira_search` / `jira_create_issue` (not mcp-atlassian). Rules **J1–J8** (incl. **J1b** event floor).

**Partial bundle / skipped mandatory fields:** fail the report.

---

## Pre-fetch checklist

```
- [ ] Prompt gate passed (prompts/release-intelligence-gate.md)
- [ ] Crashlytics MCP available (`firebase login`)
- [ ] App resolved (catalog / live MCP)
- [ ] Explicit interval on crashlytics_stability_bundle
- [ ] ONE `crashlytics_stability_bundle` only (G-MCP-4); helpers allowed per rule — no second bundle / no separate BQ KPI / no local Python re-fetch
- [ ] Map that same bundle → HTML; no JSON dumps (G35)
```
