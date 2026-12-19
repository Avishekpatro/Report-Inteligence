# HTML Report Contract

**Mandatory for every stability HTML report** (prod and internal).  
**Prod workflow:** [SKILL.md](SKILL.md) · **Internal workflow:** [internal-release-intelligence/SKILL.md](../internal-release-intelligence/SKILL.md)  
**Tunables (shared):** 2 slides · top 3 fatals + top 3 ANRs per panel (prod) · Crashlytics device·OS ≤ 5 rows (**prod**) · **internal: all FATAL device·OS rows** · BQ Top affected devices ≤ 5 (prod) / all (internal, capped) · cross-scope max 5 rows (≥2 NatCos/envs). Filenames: see prod/internal skills.

**Data source:** **`crashlytics_stability_bundle`** (Crashlytics MCP). Map `cells[]` to HTML — do not loop per-call `crashlytics_get_report`.

**Duration-agnostic:** the **same 2-slide structure** applies for **any** user-requested period (`24h`, `3d`, `7d`, `30d`, `90d`, …). Only these change with duration: bundle intervals, KPI/table labels (`{{MAIN_WINDOW_LABEL}}`), and filename (`{period_slug}`).

**`{{MAIN_WINDOW_LABEL}}` format (required, prod and internal):**  
`last {N} days ({Mon D} – {Mon D}, {YYYY})` — e.g. `last 90 days (Apr 16 – Jul 15, 2026)` or `last 7 days (Jul 8 – Jul 15, 2026)`.  
Use this **same string** in: kicker (or a KPI pill), every slide 1/2 panel head that cites the main window, and slide 2 lead. Never use bare `last 7 days` / `last 90 days` without the date range in those places.  
**Summary exception:** the fixed Summary paragraph uses `last {D} days` only (no calendar range) — see § Summary.

**How to fill templates:** [README.md](../../README.md) § HTML templates.

**When to write HTML:** after every successful bundle for stability/prod/legacy — plus a short chat summary. Exception: `chat` / `chat_only` → short chat only. Chat: scope line · absolute HTML path · gaps — no full tables.

## Before writing HTML

1. Resolve **platform**, **NatCo scope**, **period**, **version**, **intent** from the user prompt.
2. Call **`crashlytics_stability_bundle`** **once** via Crashlytics MCP — embed only data from **this** bundle response (G26, **G-MCP-4**). Helpers before/after per G-MCP-4 allowlist OK. **Forbidden:** second bundle, `import crashlytics_server`, or a separate BigQuery KPI call for the same report.
3. From each `cells[].top_issues_fatal` / `top_issues_anr` row store: `id`, `uri`, `title`, `events`, `users`.
4. From each `cells[].device_os[]` row store device breakdown fields (see § Device section below).
5. Resolve **filename** from the active skill (prod vs internal patterns, G31) — never a fixed path. Output **`.html` only** under `html-reports/` — **never** write `*-bundle.json` or other sidecars (G35).
6. **Template-first:** copy base + fragments → fill placeholders from the **same** in-memory MCP bundle. **Never hardcode** events/users/fatals/ANRs/builds. Never hand-write a new layout. Never re-fetch “to dump JSON.” No dedicated fill script required.
7. **Version scope:** version-scoped tables use user/pin/`live` evaluation target and `version_resolved` per cell. When evaluation ≠ live_version, optional one-line under title only (not a full lead).
8. **Cross-NatCo slide 1 tables:** aggregate across bundle `cells[]` by `issue.id` (agent-side from that same bundle, not a second MCP fetch).

## Bundle → HTML field map

| Bundle path | HTML use |
|-------------|----------|
| `cells[].natco` | Slide 1 country / slide 2 panel key |
| `cells[].version_resolved` | Matrix live/eval version column |
| `cells[].fatals` / `anrs` | Matrix + KPI pills |
| `cells[].top_issues_fatal[0]` | Slide 1 top crash per country |
| `cells[].top_issues_fatal` | Slide 2 fatal table — **prod:** top 3; **internal:** all issues in window |
| `cells[].top_issues_anr` | Slide 2 ANR table — **prod:** top 3; **internal:** all issues in window |
| `cells[].top_issues_*.builds_label` | **Internal only** — short version · build numbers **with the issue** (no event counts), e.g. `1470 · 15805, 15740`. Never ``N builds`` / ``+N more`` |
| `cells[].fresh_3d` | Slide 1 table 3 **only** — new fatals in last 3d (window-diff, **FATAL only** — never NON_FATAL / ANR) when period > 3d — include **Status**; multi-NatCo adds **NatCo** column. **Not** repeated on slide 2 panels |
| `cells[].issue_states` | States fetched (`OPEN` only prod; `OPEN`+`CLOSED` internal) |
| `cells[].device_os` | Slide 2 device section — see § Device section |
| `cells[].device_os_source` | `bigquery` → Top affected devices; else Crashlytics Device · OS |
| `cells[].bq_kpis` | Not shown in HTML (crash-free / impacted-user KPIs removed); BQ still used for Top affected devices when `device_os_source == "bigquery"` |
| `cells[].share_pct` | Matrix share % of top issue vs version fatals |
| `data_gaps` | Data gaps section |

## Slide 1 — Executive summary

**One template for prod and internal:** `templates/html/fragments/slide1.html` (+ optional `block-slide1-table2.html` / `block-slide1-table3.html`).

| Rule | Requirement |
|------|-------------|
| **Block order** | Kicker → title → **KPI pills** → **Summary** → table 1 → table 2 (optional) → table 3 (optional) |
| **KPI pills** | `{scope}` · `{{MAIN_WINDOW_LABEL}}` · `{N} version fatals` · `{N} ANRs` — same style for prod and internal |
| **Summary** | Required — `{{SUMMARY_HTML}}` (§ Summary below) |
| **Table 1** | `{{TABLE1_BLOCK}}` — **Prod:** `block-slide1-table1-prod.html` (Country · Issue ID · Status · events). **Internal:** `block-slide1-table1-internal-fatals.html` (**all** fatals: # · Issue · Status · Builds · Events · Users) — **not** “top crash per version”. **Internal multi-NatCo only:** prepend `block-slide1-fatal-natco-summary.html` — **Unique Fatal Crash Issues by NATCO & Release** (Release rows × NatCo columns + row Total; bottom **Total** row = column sums + grand total, styled `tr.matrix-total`: darker bg, bold, top border; unique `issue.id` per NatCo×Release). Do **not** change the detailed fatals table |
| **Table 2** | Fill `{{TABLE2_BLOCK}}` from `block-slide1-table2.html` when ≥2 scopes share an `issue.id`; else **empty** |
| **Table 3** | Fill `{{TABLE3_BLOCK}}` from `block-slide1-table3.html` when period > 3d — **New Fatal Issues (Last 3 Days)** with **Status**; multi-NatCo: **NatCo** column. Slide 1 only |
| **Links** | Prod table 1: `href` = `uri`, text = `id`. Internal fatals / shared / new-fatals tables: text = `consoleIssueTitle(title)`. **`uri`** must be console-friendly: `…/crashlytics/app/{android\|ios}:{package}/issues/{id}?types=crash\|anr&time={24h\|3d\|7d\|30d\|90d}` and **at most one** `versions=` build (never the API `/v1/appid/…` absolute-time multi-build deep link — those often show empty charts). |
| **Status** | Always render Status (`OPEN` / `CLOSED` / `—`) from bundle; internal includes CLOSED issues |
| **Forbidden** | Separate prod/internal slide1 files; `subtitle` column; Users on **prod** slide 1 top-crash table; internal “top crash per version” table |

### Summary (slide 1)

**Audience:** tech leads **and** non-tech stakeholders. Label the block **Summary**. Put this in `{{SUMMARY_HTML}}`.

#### Internal reports only (`catalog: internal`)

**Always use this single paragraph.** Fill placeholders from the bundle. Closing sentence **All issues are triaged and the release is stable.** is **internal only** — never add it to Live External / prod summaries.

```html
<p>This report summarizes the stability of {platform} releases ({VERSIONS}) across {NATCOS} over the last {D} days. During this period, Crashlytics identified <strong>{UF} unique fatal crash issues</strong>, resulting in <strong>{F} fatal crash events</strong>, along with <strong>{UA} ANR issues</strong>. The following sections highlight issue distribution by release, recurring issues, newly identified issues, and their current status. All issues are triaged and the release is stable.</p>
```

| Placeholder | Rule |
|-------------|------|
| **`{platform}`** | `android` or `ios` (from bundle `platform`, lowercase) |
| **`{VERSIONS}`** | Evaluated versions, sorted ascending, natural join — e.g. `1450, 1460 and 1470` |
| **`{NATCOS}`** | Uppercase NatCos, sorted, natural join — e.g. `AT, HR, HU and PL` |
| **`{D}`** | Main-window day count (e.g. `90`) — integer, no word “days” inside the placeholder |
| **`{UF}`** | Fatal issue **table rows** — sum of `len(cells[].top_issues_fatal)` (same issue on two NatCos counts twice, matching slide‑1 listing) |
| **`{F}`** | Sum of `cells[].fatals` (fatal **events**) |
| **`{UA}`** | ANR issue **table rows** — sum of `len(cells[].top_issues_anr)` |
| **KPI pills** | Separate pills: `{U} unique crashes` and `{UA} unique ANRs` (issue-row counts, same as Summary) — never event totals in the KPI row |
| **Only summary body** | This paragraph is the full `{{SUMMARY_HTML}}` content (one `<p>`) |
| **Wording** | Keep the template verbatim aside from the placeholders. Closing triage/stable sentence is **internal-only** |
| **Scope** | Internal (`catalog: internal`) only — Live External must omit the triage/stable sentence |

**Example (Android · AT/HR/HU/PL · 1450/1460/1470 · 90d):**

```html
<p>This report summarizes the stability of android releases (1450, 1460 and 1470) across AT, HR, HU and PL over the last 90 days. During this period, Crashlytics identified <strong>39 unique fatal crash issues</strong>, resulting in <strong>175 fatal crash events</strong>, along with <strong>56 ANR issues</strong>. The following sections highlight issue distribution by release, recurring issues, newly identified issues, and their current status. All issues are triaged and the release is stable.</p>
```

#### Prod / Live External

**One common paragraph for every Live External report.** Same audience — tech and non-tech. Fill placeholders from the bundle only; do not invent counts or replace with multi-paragraph status/action prose. **Do not** append “All issues are triaged and the release is stable.” (that line is internal-only).

```html
<p>This report summarizes the production stability of {PLATFORM_SCOPE} over the last {D} days. During this period, Crashlytics recorded <strong>{F} fatal crashes</strong> and <strong>{A} ANRs</strong> across the analyzed app versions. The following sections provide a breakdown of issues by {BREAKDOWN}, highlight newly introduced and recurring issues, and summarize their current resolution status.</p>
```

| Placeholder | Rule |
|-------------|------|
| **`{PLATFORM_SCOPE}`** | Single NatCo: `{PLATFORM} {NATCO} production releases` (e.g. `Android AT production releases`). Multi / all eligible: `{PLATFORM} production releases across {NATCOS}` (e.g. `Android production releases across AT, PL, HU, MK and ME`; use `and` before the last) |
| **`{PLATFORM}`** | `Android` or `iOS` (inside `{PLATFORM_SCOPE}`) |
| **`{D}`** | Main-window day count (e.g. `90`) |
| **`{F}`** / **`{A}`** | Sum of `cells[].fatals` / `cells[].anrs` — keep **separate**; never invent |
| **`{BREAKDOWN}`** | Single NatCo: `app version`. Multi-NatCo: `country` |
| **Only summary body** | One `<p>` for `{{SUMMARY_HTML}}` |
| **KPI pills** | Separate `{U} unique crashes` and `{UA} unique ANRs` |
| **Wording** | Keep the template verbatim aside from the placeholders |
| **Scope** | Live External / prod shorthand only |

**Example (Android · AT · 90d · 24 fatals · 47 ANRs):**

```html
<p>This report summarizes the production stability of Android AT production releases over the last 90 days. During this period, Crashlytics recorded <strong>24 fatal crashes</strong> and <strong>47 ANRs</strong> across the analyzed app versions. The following sections provide a breakdown of issues by app version, highlight newly introduced and recurring issues, and summarize their current resolution status.</p>
```

**Example (Android · all NatCos · 90d):**

```html
<p>This report summarizes the production stability of Android production releases across AT, PL, HU, MK and ME over the last 90 days. During this period, Crashlytics recorded <strong>17105 fatal crashes</strong> and <strong>4575 ANRs</strong> across the analyzed app versions. The following sections provide a breakdown of issues by country, highlight newly introduced and recurring issues, and summarize their current resolution status.</p>
```

### Cross-scope table (slide 1 table 2)

- Window: **main report window**
- Prod: shared `issue.id` in ≥ **2** NatCos — column **Countries**
- Internal **multi-NatCo** (omit NatCo / `all natco`): shared `issue.id` in ≥ **2** NatCos — column **NatCos**; head “Shared fatal crashes across NatCos”
- Internal **multi-env** (single NatCo): shared `issue.id` in ≥ **2** env_tiers — column **Environments**
- Else leave `{{TABLE2_BLOCK}}` empty
- Top **5**, sort by total events descending

### Fresh table (slide 1 table 3, when period > 3d)

- **FATAL only** — never NON_FATAL, never ANR (`cells[].fresh_3d`)
- **Meaning:** FATAL issues new in the last 3 days for the evaluated version — present in 3d `topIssues`, absent from prior lookback (`interval_start` → 3d start). Do **not** use `SIGNAL_FRESH`.
- **Slide 1 only** — do **not** repeat new fatals under each slide 2 NatCo/version panel
- Internal / prod **multi-NatCo**: list each cell’s fresh fatals with mid column **NatCo** (value `AT` or `AT · 1450` when multiple versions); head **“New Fatal Issues (Last 3 Days)”**
- Internal **multi-env** (single NatCo): mid column **Environment**
- Internal single NatCo · single env: list fresh fatals (**Issue** title via `consoleIssueTitle` · Status · Events · Users); `{{TABLE3_MID_HEADERS}}` empty
- Empty state: `No new fatals in last 3 days` row (keep the table visible)

### Fresh issues (slide 2 panels)

- **Removed** — new fatals are slide 1 table 3 only (see above)

## Slide 2 — Technical detail

**One template:** `templates/html/fragments/slide2.html` + `natco-panel.html` (panel code = NatCo **or** env_tier).

| Rule | Requirement |
|------|-------------|
| **Summary matrix** | First column = Version (internal) or NatCo (prod). **Do not** add an Environment column when a single `env_tier` is in scope (env is already in kicker/title/lead). Multi-env internal only: optional Environment column. Then **Top issue · share % only** — **no** Crash-free users / Crash-free sessions / Impacted users columns; **no** Fatals / ANR columns (counts live in KPI pills + panel meta). **Omit rows with no top fatal** (`top_issues_fatal` empty) — do not render blank Top issue / share `—` rows |
| **Panels** | `{{PANELS}}` — one `natco-panel.html` per NatCo (prod) or env_tier (internal) |
| **Per panel** | **Prod:** `{{FATAL_SECTION}}` = top 3 fatals · Device · top 3 ANRs. **Internal:** `{{FATAL_SECTION}}` **empty** (all fatals already on slide 1) · Device · **all** ANRs — include **Builds** column from `builds_label`. **No** per-panel User KPI / BQ crash-free block. **No** per-panel “New fatals” table |
| **Links** | `href` = `uri`; text = `consoleIssueTitle(title)` |
| **Forbidden** | Separate prod/internal slide2 files; duplicating the full fatals table on slide 2 for internal; duplicating slide‑1 new-fatals on slide 2 |

### Device section (`{{DEVICE_SECTION}}`)

Fill from `cells[].device_os` + `cells[].device_os_source`. Never invent rows.

| Condition | Template | Columns |
|-----------|----------|---------|
| `device_os_source == "bigquery"` | `block-top-affected-devices.html` + `row-top-affected-device.html` | **Device / OS** · Impacted users · Crash events · Unique crash issues |
| else (Crashlytics / fallback / none) | `block-device-os-crashlytics.html` + `row-device-os.html` — head **Fatal Crash Distribution by Device & OS · {{MAIN_WINDOW_LABEL}}** (period dynamic) | **Device · OS** · Events — **prod:** top 5; **internal:** **all** FATAL device·OS rows |

**BigQuery Top affected devices** (when `device_os_source == "bigquery"`):

| Field | Bundle path | Definition |
|-------|-------------|------------|
| Device / OS | `device` + `os` | manufacturer + model + OS display version (label as `{device} / {os}`) |
| Impacted users | `impacted_users` | `COUNT(DISTINCT installation_uuid)` |
| Crash events | `crash_events` (or `events`) | `COUNT(DISTINCT event_id)` |
| Unique crash issues | `unique_issues` | `COUNT(DISTINCT issue_id)` |

- Scope: report window + selected app version · **FATAL only**
- Sort: impacted users DESC, then crash events DESC · **prod top 5** · **internal: all rows** (BQ helper cap applies)
- Non-BQ NatCos: keep Crashlytics Device · OS fallback. **Do not** render crash-free users / crash-free sessions / impacted-users KPI panels or matrix columns (removed for internal and Live External).

## BQ messages

User KPI matrix/panel messages (`summary_matrix_*`, `panel_not_enabled`, `panel_fetch_failed`, `summary_footnote`) are **retired** — those columns/panels are not rendered. BigQuery remains only for Top affected devices when `device_os_source == "bigquery"`.

## Issue link patterns

**Slide 1:**
```html
<a class="issue-link issue-link--id" href="{uri}" target="_blank" rel="noopener">{id}</a>
```

**Slide 2:**
```html
<a class="issue-link" href="{uri}" target="_blank" rel="noopener">{consoleIssueTitle(title)}</a>
```

## Filename (G31)

Patterns live in the **prod** and **internal** skills. Examples:

| User request | Output file |
|--------------|-------------|
| `prod stability report android` | `android-all-natcos-90d-stability_report.html` |
| `prod stability report HU android last 7 days` | `android-hu-7d-stability_report.html` |
| `AT internal android 1470 QA Preprod Prod last 7d` | `android-at-internal-1470-qa-preprod-prod-7d-stability_report.html` |

## Internal apps (QA / Preprod / Prod)

**Same templates as prod** — `slide1.html` + `slide2.html`. Change **placeholder values only** (see [README.md](../../../README.md) § HTML templates).

Internal reports use a **version-centric** layout (one row / panel per evaluated version family), matching the reference `android-at-internal-*-prod-30d-stability_report.html` style.

| Placeholder | Internal value |
|-------------|----------------|
| `{{SLIDE1_KICKER}}` | `Internal stability · {Platform} · {NatCo} {env} ({app_name_debug})` — e.g. `Internal stability · Android · AT Prod (OTV-Prod-D-AT)` |
| `{{SLIDE1_TITLE}}` | `{Android\|iOS} Quarter Release Stability Report` + space + **highest-family tag**: Android `A2.0.{N}` · iOS `I2.0.{N}` (capital **I**). `{N}` = max version family in report scope (e.g. `2.0.1471` → `1471`). Examples: `Android Quarter Release Stability Report A2.0.1471` · `iOS Quarter Release Stability Report I2.0.1470`. Same string in `<title>` / `{{REPORT_TITLE}}`. Version **list** stays in KPI pills only — not in the h1. Omit the tag only if no version can be resolved from the bundle |
| KPI pills | **Single NatCo:** `{NatCo} · {env}` · `{app_name_debug}` · `{version list}` · `{{MAIN_WINDOW_LABEL}}` · unique crashes / ANRs. **All-NatCo / multi-NatCo:** omit `{NatCos} · {env}` — start with `{version list}` · `{{MAIN_WINDOW_LABEL}}` · unique crashes / ANRs. **No** event-total pills; **no** `OPEN + CLOSED` pill (still fetch OPEN+CLOSED issues) |
| `{{SCOPE_COLUMN}}` / table 1 | **Internal:** use `block-slide1-table1-internal-fatals.html`. Single NatCo: `All fatal crashes · {version} · {{MAIN_WINDOW_LABEL}}`. **All-NatCo:** summary matrix **Unique Fatal Crash Issues by NATCO & Release** then detailed `All Fatal Crashes Across NATCOs – Current Quarter Releases (last {N} days)`. **no** “Top crash per version” table |
| Slide 1 table 1 rows | Internal: all `top_issues_fatal` via `row-issue-slide2.html` (Builds column required). Multi-NatCo summary counts unique `issue.id` per NatCo×Release (same id in two NatCos → two counts) |
| `{{TABLE2_BLOCK}}` | Multi-NatCo: shared `issue.id` in ≥2 NatCos (column **NatCos**). Single NatCo multi-env: shared in ≥2 env_tiers (column **Environments**). Else empty |
| `{{SLIDE2_KICKER}}` / title | Single NatCo: `Version detail` / `Per-version — expand for full breakdown`. **All-NatCo:** `NatCo · version detail` / `Natco wise Top issue share` |
| `{{SLIDE2_LEAD_HTML}}` | `{NatCo} {env} · **{app_name_debug}** · versions **{list}** · {{MAIN_WINDOW_LABEL}} · issue states **OPEN + CLOSED** |
| `{{MATRIX_SCOPE_COLUMN}}` / `{{MATRIX_SECOND_TH}}` | `Version` / **empty** when one env (omit Environment). Multi-env only: second `<th>Environment</th>` |
| Panel `{{NATCO_CODE}}` | Short version label — `1470`, `1460`, … (not env tier) |
| Panel `{{PANEL_META}}` | `{natco} · {env} · {version label} · {N} ANR · OPEN+CLOSED · {app_name_debug}` — **no fatals count** (fatals live on slide 1). **`{N}` = unique ANR issues** (`len(top_issues_anr)`), **not** `cells[].anrs` event total |
| Filename | `android-{natco}-internal-{version}-{env_slug}-{period}-stability_report.html` |
| `{{SUMMARY_HTML}}` | **Scoped summary paragraph** (platform · NatCo · versions · days · **F** fatals · **A** ANRs, separate) — see § Summary → Internal only |
| `{{ISSUE_BUILDS_HEADER}}` | Internal: `<th>Builds</th>` in fatal/ANR tables on slide 2; prod: empty |
| `{{ISSUE_BUILDS_CELL}}` | Internal: `<td>{short_version} · {builds}</td>` e.g. `1450 · 15528, 15520` — **only builds that have the issue**; no `(events)` counts; no ``N builds`` |
| Issue **Status** | Always include Status column (`OPEN` / `CLOSED`) from `issue.state` / `issue.status` — internal fetches both |
| Footer | `Generated {date} · Crashlytics MCP · catalog internal · app {app_name_debug} ({package_debug})` |

Do **not** create or use `slide1-internal.html` / other forks.

## Post-write checklist

- [ ] Exactly **2 slides** — same structure for any resolved period
- [ ] Data from **one** `crashlytics_stability_bundle` only (G-MCP-4 allowlist for helpers) — no second bundle / no separate BQ KPI / no local Python re-hit
- [ ] Slide 1 includes **Summary** (`{{SUMMARY_HTML}}`) before the tables
- [ ] `{{MAIN_WINDOW_LABEL}}` includes calendar dates in kicker / KPI / panel heads; Summary uses the fixed short `last {D} days` paragraph (§ Summary)
- [ ] Prod Summary = Live External scoped paragraph; Internal Summary = Internal scoped paragraph — one `<p>` each, separate fatals/ANRs
- [ ] Slide 1 = main-window top-per-country + cross-NatCo shared crashes + **issue.id** links — no Users
- [ ] Slide 2 tables include **Users** (`users` from bundle issues, G26)
- [ ] Slide 2 panels: **prod** top 3 fatals + top 3 ANRs; **internal** all fatals + all ANRs with **Builds** column (`builds_label`)
- [ ] Slide 2 panels include **Device section**: BQ → Top affected devices; else Crashlytics Device · OS (**all** rows internal; top 5 prod)
- [ ] BQ KPIs in matrix + enabled panels; not-enabled messages elsewhere
- [ ] Built from **shared** `slide1.html` + `slide2.html` only (no prod/internal template forks)
- [ ] Filename and `<title>` match resolved scope
- [ ] **Only** `html-reports/*.html` written — no bundle JSON / fetch dumps (G35)
- [ ] Chat includes **absolute path** to HTML file
- [ ] Footer cites **Crashlytics MCP** as source
