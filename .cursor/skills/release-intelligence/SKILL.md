---
name: release-intelligence
description: >-
  Firebase Crashlytics Live External reports (apps.yml). Use when prompt has NO word
  "internal" (case-insensitive): prod / production / Live External stability, generate prod
  stability report, ANR, release health, comparison. ALWAYS run prompt gating first
  (prompts/release-intelligence-gate.md). If prompt contains "internal", use
  internal-release-intelligence instead. Current/last quarter scope is internal-only.
---

# Release Intelligence (Live External)

## Order

1. **Prompt gate** — [prompts/release-intelligence-gate.md](../../../prompts/release-intelligence-gate.md) (validate / ask / reject; **no MCP**)
2. **This skill** — execute only after gate success with `Flow: live_external`
3. **Guardrails** — [release-intelligence-guardrails](../release-intelligence-guardrails/SKILL.md) during fetch/HTML

If gate routes to **internal** → [internal-release-intelligence](../internal-release-intelligence/SKILL.md).

**MCP:** `crashlytics_stability_bundle` (`catalog: "prod"`). No official Firebase MCP. **BQ:** when `bigquery.yml` marks enabled. **HTML:** [html-contract.md](html-contract.md). **Catalog:** [firebase-app-catalog](../firebase-app-catalog/SKILL.md).  
**After report:** [crashlytics-jira-defects](../crashlytics-jira-defects/SKILL.md) **Mode A** — auto-draft top FATAL with **events ≥ 3** as Bug **in chat only** (no Jira create).

```
gate OK → resolve scope → crashlytics_stability_bundle → HTML (+ short chat) → chat Bug draft (top fatal)
```

---

## Execution (post-gate)

**Prod shorthand** (from gate): NatCos AT PL HR HU MK ME (skip missing pairs).  
**Intents:** `stability_report` · `top_crashes` · `anr_report` · `version_compare`.  
**Events:** FATAL + ANR. **Issue state:** OPEN only.

### Period

User duration wins. Else: **90d** (all Live External). Max **90d**.  
Always pass `interval_start` / `interval_end`. Never widen. No traffic → **0 / 0**.  
Label: `last {N} days ({Mon D} – {Mon D}, {YYYY})` (html-contract).

| Phrase | Window |
|--------|--------|
| last 24h / today | Rolling 24h |
| last 7 / 14 / 30 / 90 days · last week · last 3 months | UTC calendar |

### Scope & version

| User / gate | Do |
|-------------|-----|
| NatCo | That market only |
| Version | That family → highest-traffic build |
| Neither | All eligible NatCos · `versions: ["live"]` |

Comparison needs **previous**. Do **not** use `crashlytics_select_versions`.  
**Do not** apply Current/Last Quarter rules here — those are **internal only** ([internal-release-intelligence](../internal-release-intelligence/SKILL.md)).

### Fetch

**Exactly one** `crashlytics_stability_bundle` via Crashlytics MCP (**G-MCP-4**). Optional before: `resolve_app` / `resolve_version`. Fill HTML from that bundle only — no second bundle, no `import crashlytics_server`, no separate `bigquery_get_report_metrics`.  
`include_fresh_3d: true` if period > 3d.  
Mandatory per cell: `version_resolved`, fatals, anrs, top issues, `device_os`, `share_pct`, `fresh_3d` when requested.  
Panels: top 3 fatals · top 3 ANRs · device section (BQ Top affected devices ≤ 5, else Crashlytics device·OS ≤ 5). Cross-NatCo shared: ≥2 markets, max 5.  
BQ: Top affected devices when enabled (inside the same bundle). Do **not** render crash-free users / crash-free sessions / impacted-users KPI columns or panels.

### HTML & filenames

[html-contract.md](html-contract.md). `html-reports/*.html` only (G35).  
**h1/title:** append highest-family tag — Android `A2.0.{N}` · iOS `I2.0.{N}` (see html-contract `{{SLIDE1_TITLE}}`).  
Short chat + HTML; `chat` / `chat_only` → chat only.

| Case | Pattern |
|------|---------|
| Multi NatCo | `{platform}-all-natcos-{period}-stability_report.html` |
| One NatCo | `{platform}-{natco}-{period}-stability_report.html` |
| + version | `{platform}-{natco}-{version}-{period}-stability_report.html` |
| Legacy alias | `{alias}-{version}-{period}-stability_report.html` |
| Compare | `{alias}-{current}-vs-{previous}-{period}-release_comparison.html` |

---

## Usage

`generate prod stability report for android` · `HU android 2.0.1412 last 7 days` · `… chat`
