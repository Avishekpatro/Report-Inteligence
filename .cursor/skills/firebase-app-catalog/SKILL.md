---
name: firebase-app-catalog
description: >-
  Resolves Firebase Crashlytics apps from config/apps.yml / apps-internal.yml
  (NatCo → project_id + package). app_id is always live-resolved by Crashlytics MCP
  at report time. Use when resolving app alias, NatCo+platform, or onboarding apps.
---

# Firebase App Catalog

Resolve **NatCo → project_id + package/bundle**. **`app_id` is live-resolved** by Crashlytics MCP (Firebase Management list-apps) on every `crashlytics_resolve_app` / `crashlytics_stability_bundle` call. YAML `app_id` is optional reference only — ignored at report time.

**Data files:** `config/apps.yml` (prod) · `config/apps-internal.yml` (internal).  
**Report fetch:** custom Crashlytics MCP only (`crashlytics_stability_bundle` / `crashlytics_resolve_app`). Do not use official Firebase MCP.  
**Also read:** prod/internal skills for scope · `config/bigquery.yml` (BQ `enabled` per app).  
**Internal apps:** [internal-release-intelligence/SKILL.md](../internal-release-intelligence/SKILL.md) — `catalog: internal`.

## Workflow

```
1. Parse scope: alias | NatCo+platform | prod all markets
2. Map from apps.yml / apps-internal.yml → project_id + package (+ app_name)
3. Call crashlytics_resolve_app or crashlytics_stability_bundle
4. MCP live-lists Firebase apps for that project and matches package → app_id
5. Never invent app_id; never use stale YAML app_id as source of truth
```

## Resolution order

Read `config/apps.yml` (same **natcos → platform** style as `apps-internal.yml`, case-insensitive):

1. **NatCo + platform** — `natcos.HU.android` (primary)
2. **Direct alias** — optional `alias` on a platform block (only `mk-mobile` today for BQ); else default `{natco}-live-{platform}`

| NatCo | Default / alias |
|-------|-----------------|
| AT | `at-live-android` · `at-live-ios` |
| PL | `pl-live-android` · `pl-live-ios` |
| HU | `hu-live-android` |
| MK | **`mk-mobile`** (explicit) · `mk-live-ios` |
| ME | `me-live-android` · `me-live-ios` |
| HR | `hr-live-ios` |

**Prod all markets:** every NatCo in `apps.yml` — skip missing pairs (e.g. HR Android).  
**Platform (G7):** required when NatCo has both platforms; ask if missing.

## Prod scope (G29)

- This file is Live External only
- Never substitute staging/dev/QA from MCP
- MCP: match on catalog `project_id` + `package` / `bundle_id` only

## Catalog schema (`apps.yml`)

```yaml
natcos:
  HU:
    android:
      project_id: onetv-android-live
      app_name: Telekom TV GO
      package: hu.telekom.telekomtv
  MK:
    android:
      project_id: mk-live-external
      app_name: OneTV Android Mobile
      package: mk.telekom.telekomtv
      alias: mk-mobile   # only when ≠ {natco}-live-{platform}
```

| Field | Source — never invent |
|-------|------------------------|
| `app_id` | **Live** via Crashlytics MCP — not YAML |
| `project_id` | `apps.yml` / `apps-internal.yml` |
| `package` / `bundle_id` | Catalog — required for live match |
| `alias` | Optional — only if BQ/legacy key ≠ default |

## ResolvedApp output

```yaml
app_alias: hu-live-android     # default or YAML alias
project_id: onetv-android-live
app_id: "1:…:android:…"          # from live resolve
platform: android
market: HU
package: hu.telekom.telekomtv
resolution_source: live
```

## Live app_id (Crashlytics MCP — automatic)

On every resolve/report, MCP:

1. Reads catalog `project_id` + `package` (or `bundle_id` / `app_name`)
2. Calls Firebase Management `androidApps.list` / `iosApps.list`
3. Matches exact package/bundle (case-insensitive); else exact `displayName` ≈ `app_name`
4. Sets `app_id` from the match (`resolution_source: live`)

**Internal Android:** try debug packages first (`package_debug` / auto `…prod` → `…prodDebug`), then non-debug if debug is absent.

Ambiguous / no match → stop; list candidates; ask user (G2).  
Do **not** fall back to YAML `app_id`.

## Onboarding / catalog map only

YAML stores **map fields**, not trust for `app_id`:

```yaml
natcos:
  XX:
    android:
      project_id: <Firebase project id>
      app_name: <displayName hint>
      package: <packageName>   # required for live app_id match
```

When **adding a new NatCo**, discover `project_id` + package from Firebase console / teammates, then add under `natcos` in `apps.yml` or `apps-internal.yml`. Live `app_id` resolve happens in Crashlytics MCP.

## Errors

| Situation | Action |
|-----------|--------|
| Alias not in catalog | MCP → still no match → stop |
| No row for NatCo+platform | Stop (e.g. HR Android) |
| MCP 429 | Pause; retry sequentially |
| Ambiguous match | Stop; ask user |

## Examples

**Direct alias** — `mk-mobile 2.0.1332` → catalog map → live `app_id`.

**NatCo scope** — prod android, user said HU → `hu-live-android`, Live External ✓ → live `app_id`.

**NatCo + platform** — `mk android 7d` → `natcos.MK.android` (alias `mk-mobile` for BQ).

**Live resolve** — every report: package match in Firebase project → `resolution_source: live`.

**Unknown alias** — `foo-bar-android` → no catalog map → stop.

**Prod all NatCos** — AT, PL, HU, MK, ME android mapped; HR android skipped → 5 live resolves.

**Ambiguous match** — two apps same package in project → list both; ask user before report.

## Integration

- **release-intelligence:** step 1 delegates here; step 4 uses `crashlytics_stability_bundle`
- **internal-release-intelligence:** `config/apps-internal.yml` + `crashlytics_resolve_app`
- **GUARDRAILS:** G2, G29 — see [release-intelligence-guardrails/SKILL.md](../release-intelligence-guardrails/SKILL.md)
- **BigQuery:** `bigquery.yml` `enabled: true` is separate — bundle includes `bq_kpis` when enabled
