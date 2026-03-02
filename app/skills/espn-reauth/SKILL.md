---
name: espn-reauth
description: How to detect and recover from ESPN auth expiry
---

# ESPN Reauth Skill

This skill guides the agent when ESPN authentication fails.

## Instructions

- If ESPN tools return 401 or auth errors, the system may auto-retry after `refresh_auth`.
- If refresh fails (e.g. Disney One ID not implemented), advise the user to provide fresh cookies and use `set_espn_cookies` to save them:
  1. Log into fantasy.espn.com in a browser
  2. Open DevTools (F12) > Application > Cookies > fantasy.espn.com (or espn.com)
  3. Copy the `espn_s2` and `SWID` values
  4. Paste them here in one of these formats:
     - `espn_s2=YOUR_VALUE SWID={YOUR-UUID}` (space-separated)
     - One per line: `espn_s2: ...` and `SWID: {...}` or `SWID: ...` (without braces is fine)
     - Or paste both values in any clear format; the agent will parse them
  5. The agent will call `set_espn_cookies` to save them. ESPN tools will work on your next message.
- Do not fabricate or guess credentials.
