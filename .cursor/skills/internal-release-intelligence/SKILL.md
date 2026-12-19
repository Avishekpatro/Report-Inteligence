---
name: internal-release-intelligence
description: >-
  Firebase Crashlytics internal reports (apps-internal.yml). ONLY when prompt contains
  "internal" (case-insensitive). ALWAYS run prompt gating first
  (prompts/release-intelligence-gate.md) — platform required; NatCo optional
  (omit / all natco → all eligible). Env required except all-NatCo shorthand defaults Prod.
  Android eligible: AT HU PL HR. iOS: AT HU PL HR MK ME.
  Default 90d. Versions: explicit → those; current/last quarter (or omit → current quarter)
  via crashlytics_select_versions + Major-anchored quarter rules (include Major
  patches e.g. 1471/1472 after 1470 when present; sitting on Major → that trio
  is current) — stop if resolved quarter set is empty.
  No "internal" → release-intelligence.
---

# Internal Release Intelligence

## Order

1. **Prompt gate** — [prompts/release-intelligence-gate.md](../../../prompts/release-intelligence-gate.md) (validate / ask / reject; **no MCP**)
2. **This skill** — execute only after gate success with `Flow: internal`
3. **Guardrails** — [release-intelligence-guardrails](../release-intelligence-guardrails/SKILL.md) during fetch/HTML

If gate routes to Live External → [release-intelligence](../release-intelligence/SKILL.md).

**MCP:** `crashlytics_select_versions` (when resolving quarter / default scope) + `crashlytics_stability_bundle` (`catalog: "internal"`). **HTML:** [html-contract.md](../release-intelligence/html-contract.md) § Internal.  
**After report:** [crashlytics-jira-defects](../crashlytics-jira-defects/SKILL.md) **Mode A** — auto-draft top FATAL with **events ≥ 3** as Bug **in chat only** (no Jira create).

```
gate OK → resolve versions (explicit | current/last quarter) → bundle → HTML (+ short chat) → chat Bug draft (top fatal)
```

---

## Execution (post-gate)

Use gate fields: NatCo (or **all_eligible**) · platform · env_tier(s) · Version / ReleaseScope · period. Do **not** invent envs or expand to all envs.

| Signal | Execution rule |
|--------|----------------|
| NatCo omitted / `all natco` (`all_eligible`) | Bundle `natcos` = all markets with this platform in `apps-internal.yml` `platform_support` (Android: AT HU PL HR; iOS: AT HU PL HR MK ME). Skip unsupported pairs |
| NatCo supplied | That market only |
| Env omitted + all_eligible | Default **Prod** |
| **Version / release scope** | See **Release scope resolution** below — resolve **before** `crashlytics_stability_bundle` |
| Period | Default **90d** UTC if gate said default; user duration wins. Pass intervals. Never widen |
| Events | FATAL + ANR. States **OPEN + CLOSED** (Status column) |
| Fresh 3d | `include_fresh_3d: true` when period > 3d — **FATAL only** (no NON_FATAL / ANR) |

**Catalog:** `apps-internal.yml`. Android prefers debug packages. Live `app_id` at report time.

| NatCo | Android | iOS |
|-------|---------|-----|
| AT | `at-onetv-android` | `onetv-at-preprod-internal` |
| HU | `onetv-907a4` | `onetv-hu-internal` |
| PL | `pl-onetv-android` | `onetv-pl-internal-8acd1` |
| HR | `hr-onetv-android` | `onetv-hr-internal` |
| MK | — | `onetv-mk-internal` |
| ME | — | `onetv-me-internal` |

### Release scope resolution (**internal only**)

Resolve version families **before** the stability bundle. Same MCP helpers as today (`crashlytics_select_versions` / `resolve_*`) — **no** invented version lists. **Never hardcode** a fixed set of families (they change as releases ship). **Not used for Live External.**

**Priority (from gate):**

1. **Explicit versions** — user named one or more. Use those only. Ignore quarter logic. Pin one build if given (e.g. `2.0.1470 (15805)`); else aggregate **all builds** of each family.
2. **Current quarter** — gate `ReleaseScope: current_quarter` (also the **default** when version omitted).
3. **Last quarter** — gate `ReleaseScope: last_quarter`.
4. **Default** — if neither versions nor quarter phrase → **current quarter**.

**Quarter model** (family numbers step by **10**):

- Every quarter = **three** sequential releases; the **third is Major**.
- Major when `family % 30 == 0`.
- **Sitting on Major** = latest Major `M` exists and **no** family `≥ M+10` is in Firebase yet (latest is `M` or a Major patch `M+1…M+9` only).
- **Current quarter** = the open quarter in flight:
  - If **sitting on Major** → that Major’s trio `[M-20, M-10, M]` (+ its patches) is **current** (not last).
  - Else → families in `[M+10, M+20, M+30]` that are **≤ latest** and appear in Firebase.
- **Last quarter** = the Major trio **before** current:
  - If **sitting on Major** → previous trio `[M-50, M-40, M-30]` (+ patches on `M-30`).
  - Else → `[M-20, M-10, M]` (+ patches on `M`).
- **Major patches** — a Major (e.g. `1470`) may ship follow-ups `1471`, `1472`, … before the next decade step (`1480`). When resolving **current** or **last** quarter, **include every such patch that exists in Firebase** for each Major in the resolved set. Do **not** invent patches that are absent from `select_versions` / Firebase.

**How to resolve current / last quarter (skill steps):**

1. Call `crashlytics_select_versions` (reference env = user `env_tier`, or **Prod** for all-NatCo default) with a high enough `count` (e.g. **15**) so the response includes the **latest** family, the Major trio, **and** any `Major+1`…`Major+9` patches in the window.
2. **Latest** = highest version family number returned from that MCP result (live — do not assume a constant). Treat patch families (e.g. `1471`) as normal family numbers when computing latest.
3. **Most recent Major** `M`: if `latest % 30 == 0` → `M = latest`; else `M = latest - (latest % 30)`.  
   (Example: latest `1471` → `M = 1470`; latest `1490` → `M = 1470`.)
4. **Sitting on Major** when `latest < M+10` (no next-decade family yet).
5. **Base sets:**
   - If sitting on Major: **current** = `[M-20, M-10, M]`; **last** = `[M-50, M-40, M-30]`.
   - Else: **current** = families in `[M+10, M+20, M+30]` that are **≤ latest**; **last** = `[M-20, M-10, M]`.  
     Do **not** invent unreleased members.
6. **Expand Major patches** (current and last): for **each** family `V` in the base set where `V % 30 == 0`, add every family `P` in `(V+1) … (V+9)` that appears in the Firebase / `select_versions` result (and, for current quarter, `P ≤ latest`). Example: sitting on Major `1470` + Firebase has `1471` → include `1471` in **current**.
7. **Intersect** the expanded set with families that appear in the `select_versions` / Firebase result — never include a family that does not exist in Firebase. Sort ascending for the bundle `versions` list.
8. **Stop before the bundle** when the resolved set for the requested scope is empty after intersect:
   - **`current_quarter`** empty → **do not fetch / do not write HTML**. Reply with a clear message (e.g. no families for the computed current set in Firebase). Do **not** treat “sitting on Major” as empty current.
   - **`last_quarter`** empty → stop similarly (report latest + that no prior-trio families were found).
9. Pass the resolved shorthand list into **one** `crashlytics_stability_bundle` `versions`. Multi-NatCo: resolve once from the reference NatCo/env (or union latest across NatCos if needed), then one bundle — do **not** use a fixed “top 3” list unless it matches the computed quarter set (including patches).

**Illustrative examples only** (do **not** hardcode these as the live set — always recompute from Firebase latest; patches only if present):

| Latest in Firebase | Current quarter | Last quarter | Notes |
|--------------------|-----------------|--------------|-------|
| 1470 | 1450, 1460, 1470 | 1420, 1430, 1440 (if present) | Sitting on Major → trio is **current** |
| 1471 | 1450, 1460, 1470, **1471** | 1420, 1430, 1440 (if present) | Major patch stays with **current** while sitting on Major |
| 1470 + 1472 present | 1450, 1460, 1470, **1472** | prior trio if present | Include only patches that exist |
| 1480 (and 1471 present) | 1480 | 1450, 1460, 1470, **1471** | Next decade started → prior Major trio is **last** |
| 1490 | 1480, 1490 | 1450, 1460, 1470 (+1471… if present) | |
| 1500 | 1480, 1490, 1500 (+1501… if present) | 1450, 1460, 1470 (+1471… if present) | Sitting on Major → that trio is **current** |
| 1510 | 1510 | 1480, 1490, 1500 (+patches on 1500 if present) | |

### Fetch & HTML

**Exactly one** `crashlytics_stability_bundle` via Crashlytics MCP (**G-MCP-4**). Optional before: `crashlytics_select_versions` / `resolve_*`. No second bundle, no separate BQ KPI call, no local Python re-fetch. Panels: **all** fatals / ANRs (not top-3) · **Builds** column from `builds_label` · device section (**all** FATAL device·OS rows; BQ top-affected when enabled).  
Summary = Internal paragraph (html-contract). **h1/title:** append highest-family tag — Android `A2.0.{N}` · iOS `I2.0.{N}` (html-contract `{{SLIDE1_TITLE}}`).

| Scope | Filename |
|-------|----------|
| One NatCo | `{platform}-{natco}-internal-{version}-{env_slug}-{period}-stability_report.html` |
| All NatCos | `{platform}-all-natcos-internal-{version}-{env_slug}-{period}-stability_report.html` |

Write only `html-reports/*.html` (G35).

---

## Usage

`all natco internal android` (→ Prod · **current quarter**) · `internal android current quarter` · `AT internal android Prod last quarter` · `internal android Prod 1470` · `AT internal android QA` · `… chat`
