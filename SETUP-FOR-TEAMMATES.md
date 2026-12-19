# Setup for teammates

Get the **Crashlytics MCP** working on your machine — **one MCP install** for Release Intelligence.  
BigQuery and Jira tools run **inside** that same server (no separate BQ / Atlassian MCP required for RI).  
This project does **not** use the official Firebase MCP.  
**Do not copy** someone else’s `mcp.json` or `firebase-tools.json`.

---

## 1. Install these tools

| Tool | Check |
|------|--------|
| Cursor | App opens |
| Node.js (`npx`) | `npx --version` |
| [uv](https://docs.astral.sh/uv/) | `uv --version` |

You need Firebase access to the same projects as everyone else.

---

## 2. Get the repo

1. Clone or copy the `FireBase` folder.
2. Open that folder as your **Cursor workspace**.
3. Remember your path, e.g. `/Users/you/Documents/FireBase`.

---

## 3. Install MCP dependencies

```bash
cd /YOUR/PATH/TO/FireBase/mcp
uv sync
```

---

## 4. Log in (your own account)

```bash
npx -y firebase-tools@latest login
```

This creates your own Firebase login file. Do not edit or share it.

---

## 5. Add MCP config (crashlytics only)

Create or edit `~/.cursor/mcp.json`.  
Replace `/YOUR/PATH/TO/FireBase` with **your** absolute path.

**Minimum (Crashlytics reports only):**

```json
{
  "mcpServers": {
    "crashlytics": {
      "timeout": 1800,
      "command": "uv",
      "args": [
        "run",
        "--project",
        "/YOUR/PATH/TO/FireBase/mcp",
        "python",
        "/YOUR/PATH/TO/FireBase/mcp/crashlytics_server.py"
      ]
    }
  }
}
```

`timeout` is **seconds**. Large bundles still run several minutes (many Crashlytics GETs + pacing). Without a high timeout, Cursor may close the tool call early. The server also sends MCP **log/progress** during fetches so the stdio transport stays alive (sync blocking alone caused `Connection closed` even with stderr logs).

**With Jira create + optional BigQuery** (still one server — env on the same entry):

```json
{
  "mcpServers": {
    "crashlytics": {
      "timeout": 1800,
      "command": "uv",
      "args": [
        "run",
        "--project",
        "/YOUR/PATH/TO/FireBase/mcp",
        "python",
        "/YOUR/PATH/TO/FireBase/mcp/crashlytics_server.py"
      ],
      "env": {
        "JIRA_URL": "https://jira.telekom.de",
        "JIRA_USERNAME": "your.email@example.com",
        "JIRA_API_TOKEN": "your-token",
        "GOOGLE_APPLICATION_CREDENTIALS": "/YOUR/PATH/TO/your_service_account.json",
        "BIGQUERY_CONFIG": "/YOUR/PATH/TO/FireBase/config/bigquery.yml",
        "CRASHLYTICS_NATCO_WAVE_PAUSE_SEC": "5",
        "CRASHLYTICS_CELL_PACE_SEC": "1.5"
      }
    }
  }
}
```

- `JIRA_*` — same names as mcp-atlassian; copy values if you already have them. Needed only for real Bug create (`jira_create_issue`).
- `GOOGLE_APPLICATION_CREDENTIALS` / `BIGQUERY_CONFIG` — only if BigQuery export is enabled for your markets.
- Do **not** add a separate `bigquery` MCP for RI.
- Do **not** add the official `firebase` MCP for this workflow.
- mcp-atlassian is optional for other work; RI defect logging uses wrapped `jira_*` on **crashlytics**.

---

## 6. Restart and check

1. Restart Cursor.
2. Go to **Settings → MCP** — `crashlytics` should be green.
3. Tools should include `crashlytics_*`, and when env is set also `jira_*` / `bigquery_*`.
4. Try: `generate prod stability report for android`

---

## Checklist

- [ ] Installed `npx`, `uv`
- [ ] Opened `FireBase` as Cursor workspace
- [ ] Ran `uv sync` in `mcp/`
- [ ] Ran `firebase login`
- [ ] Wrote `mcp.json` with my paths (**crashlytics only**)
- [ ] Optional: `JIRA_*` / BQ env on that same entry
- [ ] Restarted Cursor — `crashlytics` MCP green

---

## Common problems

| Problem | Fix |
|---------|-----|
| MCP tool `Connection closed` on big reports | Set `"timeout": 1800` on the crashlytics MCP entry and **restart MCP**. Root cause: long sync tools blocked the MCP event loop — server now runs `crashlytics_stability_bundle` **async** with progress/log keepalive. Stderr-only heartbeats do **not** fix this. |
| Auth / permission errors | Re-run `firebase login`; ask admin for Firebase access |
| Jira tool errors | Set `JIRA_URL`, `JIRA_USERNAME`, `JIRA_API_TOKEN` on crashlytics env |
| Skills missing | Workspace root must be the `FireBase` folder |

---

## Never share

- Your or anyone’s `mcp.json` with secrets  
- `~/.config/configstore/firebase-tools.json`  
- Service account JSON files  
- Jira API tokens  

---

## Jira (defect logging)

Skill: `.cursor/skills/crashlytics-jira-defects/SKILL.md`. Config: `config/jira.yml`.

After a stability report, the agent **auto-drafts** the top FATAL as a Bug **in chat only** (not created in Jira).  
Real create: say `create this bug in Jira` → uses Crashlytics MCP `jira_search` + `jira_create_issue`.
