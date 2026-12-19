# Release Intelligence — Prompt Gating

**Sole prompt-gating source.** Run this **before** any skill execution.

**Do NOT** fetch data · call MCP · write HTML · invent metrics.

After validation succeeds → route to the matching **execution skill** (below). Skills fetch + HTML. Guardrails (G*) still apply at execution.

---

## Route (case-insensitive)

| Prompt | Next (after gate) |
|--------|-------------------|
| Contains **`internal`** | [internal-release-intelligence](../.cursor/skills/internal-release-intelligence/SKILL.md) |
| No `internal` | [release-intelligence](../.cursor/skills/release-intelligence/SKILL.md) (Live External) |

Bare `prod` / `production` without `internal` = Live External.  
`AT internal prod` = env_tier **Prod** (internal only).

Maps to guardrails: **G29** (route), **G8** (platform ask/reject), **G29b** (internal env; NatCo optional / `all natco` → all eligible; all-NatCo + omit env → Prod).

---

## Intents

| Intent | Signals |
|--------|---------|
| `stability_report` | default · stability · prod stability report |
| `top_crashes` | top crashes / fatals |
| `anr_report` | ANR |
| `version_compare` | `vs` / compare |

`help` / `what can you do` / `usage` → usage only; **stop** (no skill fetch).

Reject unrelated / mixed (report + code fix) / demo estimates — see copy below.

---

## Extract & validate

Match NatCo, platform, `internal`, env **case-insensitively**. Never guess.

### Shared

| Field | Rule |
|-------|------|
| **Platform** | **Required** — only `android` or `ios`. **Missing → ask** (only clarifying ask allowed). Anything else (e.g. mobile, both, AppleTv) → **reject / stop** (**G8**) |
| **Period** | User duration wins. Defaults after gate: Live External **90d** · internal **90d** |
| **Version** | Optional. **Live External:** omitted → skill uses `live` (traffic). **Internal:** see Internal version / release scope below. Comparison needs **previous** version |
| **Delivery** | `chat` / `chat_only` → chat only after fetch; else HTML + short chat |
| **NatCo × platform** | After NatCo + platform are known, check `platform_support` in `config/apps.yml` (Live External) or `config/apps-internal.yml` (internal). Unsupported pair → **reject / stop**. All-NatCos shorthand: **skip** unsupported pairs (do not reject the whole prompt). |

**Ask vs fail:** The **only** allowed clarifying ask is **missing platform** (`ios` / `android`). Every other missing or invalid required input → **reject / stop** (no fetch).

### Live External (no `internal`)

| Field | Rule |
|-------|------|
| **NatCo** | Optional. Present → that market; else all eligible (AT PL HR HU MK ME; skip missing pairs e.g. HR Android). Unknown NatCo → **reject / stop** |
| **Prod shorthand** | `prod stability report` · `production stability report` · `prod stability` · `production stability` → `stability_report`, Live External |

`platform_support` (prod): AT/PL/MK/ME android+ios; HU android only; HR ios only.

### Internal (has `internal`)

| Field | Rule |
|-------|------|
| **NatCo** | Optional. Present → that market. Omitted **or** prompt says `all` / `all natco` / `all NatCos` → **all eligible** for the platform (`platform_support` in `apps-internal.yml` — Android: AT HU PL HR; iOS: AT HU PL HR MK ME; skip unsupported pairs). Unknown NatCo → **reject / stop** |
| **env_tier** | Preferred — `QA` · `Preprod` · `Prod` (`pre-prod` → Preprod). **No default all-envs.** Multi only if user lists them. **If omitted:** default **`Prod`** when NatCo is `all_eligible` (all-NatCo / omit NatCo shorthand); otherwise **reject / stop** (**G29b**) |
| **Version / release scope** | **Internal only.** Extract only — do not resolve against Firebase in the gate. Priority: (1) explicit version(s) → `Version: <list>` · `ReleaseScope: explicit`; (2) **current quarter** / **this quarter** → `ReleaseScope: current_quarter`; (3) **last quarter** / **previous quarter** → `ReleaseScope: last_quarter`; (4) omitted → `ReleaseScope: current_quarter` (default). Skill resolves families before the bundle ([internal-release-intelligence](../.cursor/skills/internal-release-intelligence/SKILL.md)). **Sitting on Major** (Major present, no next-decade family yet) → that Major’s trio is **current**; skill also pulls in Major patches (`1471`/`1472`… after `1470`) when present in Firebase; if the resolved quarter set is empty after intersect, skill **stops** with a message (no invent / no silent fallback) |

`platform_support` (internal): AT/HU/PL/HR android+ios; MK/ME **ios only**.

---

## Ask / reject (no fetch)

### Reject (fail — stop, no MCP)

| Situation | Reply |
|-----------|-------|
| Invalid platform | Platform must be **ios** or **android**. Stopping — no report. |
| Unsupported NatCo × platform | **{NatCo}** has no **{platform}** app in this catalog. Stopping — no report. |
| Unknown NatCo | Unknown NatCo. Use a known code from the catalog. Stopping — no report. |
| Missing env (internal) | **Single NatCo:** reject — need **QA**, **Preprod**, or **Prod** (e.g. `AT internal android QA`). **All NatCos** (omit NatCo / `all natco`): default **Prod** — proceed. |
| Invalid internal env | Environment must be **QA**, **Preprod**, or **Prod**. Stopping — no report. |
| Unknown / missing app | Provide a known alias (`config/apps.yml` or `apps-internal.yml`). Stopping — no report. |
| Unrelated | This skill only runs Firebase Crashlytics stability reports. |
| Demo / estimates | Reports must use live Crashlytics MCP bundle data — no estimates. |
| Multi-app | Run one app per request in v1. Stopping — no report. |
| Mixed request | Split mixed requests into separate prompts. Stopping — no report. |
| Missing previous (compare) | Release comparison requires a previous version (e.g. vs 2.0.1411). Stopping — no report. |

### Ask (only this)

**Missing platform only:** Which platform — **ios** or **android**?  
Examples: `mk android 2.0.1332` · `AT internal android QA`

Do **not** ask for NatCo, env, or other fields — missing **env** fails unless **all-NatCo** shorthand (defaults to **Prod**); missing **NatCo** / `all natco` → all eligible (no ask).
---

## Gate output (success)

Emit briefly, then **continue into the routed skill** (same turn — do not stop after printing):

```
Flow: <live_external | internal>
Intent: <intent>
Platform: <android | ios>
NatCo: <code | all_eligible | —>
Env: <QA|Preprod|Prod|list | —>   # internal only
Version: <user list | omit | —>
ReleaseScope: <explicit | current_quarter | last_quarter | —>   # internal only; — for Live External
Previous: <version | —>
Period: <user phrase | default_by_skill>
Delivery: <html_chat | chat_only>
Skill: <release-intelligence | internal-release-intelligence>
```

---

## Examples

| Prompt | Gate |
|--------|------|
| `generate prod stability report for android` | live_external · all NatCos · platform ok (skip HR) |
| `prod stability report HU android last 7 days` | live_external · HU · 7d |
| `AT internal android` | **reject** missing env |
| `AT internal QA` | **ask** platform |
| `AT internal android QA` | internal · AT · QA |
| `internal android Prod 1470` | internal · **all_eligible** (AT HU PL HR) · Prod · Version 1470 · ReleaseScope **explicit** |
| `all natco internal android` | internal · **all_eligible** · Env **Prod** · ReleaseScope **current_quarter** (default) |
| `internal android current quarter` | internal · **all_eligible** · Env **Prod** (default) · ReleaseScope **current_quarter** |
| `AT internal android Prod last quarter` | internal · AT · Prod · ReleaseScope **last_quarter** |
| `internal ios QA` | internal · **all_eligible** (AT HU PL HR MK ME) · QA · ReleaseScope **current_quarter** |
| `AT internal android Staging` | **reject** invalid env |
| `report for mobile` / `AppleTv` | **reject** invalid platform |
| `generate stability report` | **ask** platform |
| `HR android prod stability` | **reject** unsupported NatCo × platform |
| `HU ios prod stability` | **reject** unsupported NatCo × platform |
| `MK internal android QA` | **reject** unsupported NatCo × platform |
| `ME internal ios Preprod` | internal · ME · ios · Preprod |
| `HU android 2.0.1412 vs 2.0.1411 last 30 days` | live_external · version_compare |
| `compare HU android 2.0.1412 vs` | **reject** missing previous |
| `AT and HU internal android QA` | **reject** multi-app |
| `production stability report android` | live_external (not internal Prod) |
| `help` | usage only · **stop** |

---

## Wiring

1. **This file** — prompt gating only  
2. **Skill** — fetch + HTML ([release-intelligence](../.cursor/skills/release-intelligence/SKILL.md) or [internal-release-intelligence](../.cursor/skills/internal-release-intelligence/SKILL.md))  
3. **Guardrails** — execution rules G* ([release-intelligence-guardrails](../.cursor/skills/release-intelligence-guardrails/SKILL.md)) · HTML: [html-contract.md](../.cursor/skills/release-intelligence/html-contract.md)
