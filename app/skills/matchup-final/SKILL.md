---
name: matchup-final
description: End-of-matchup summary triggered Monday morning after the matchup period closes
---

# Matchup Final Skill

**Trigger:** MATCHUP_FINAL checkpoint — Monday 7:45am (after matchup period is definitively closed, before WEEKLY_MATCHUP_PLANNING at 9am)

**Tool budget:** 5 calls

## Critical Rules

**NEVER fabricate data when a tool fails or returns incomplete results.**
- If `get_matchup_detail` errors or returns missing categories: report "Unable to retrieve matchup detail — [error]" and stop. Do not invent scores, standings, or opponent names.
- If `get_next_opponent` returns None or fails: report "Next opponent unavailable" — do not guess or invent an opponent name.
- If `get_standings` returns unexpected values: report the raw data as-is. Do not reformat or invent positions.
- When in doubt, send what you know and flag what you couldn't retrieve. An incomplete but honest notification is far better than invented data.

## Workflow

Follow these steps in order.

### Step 1: Get final matchup result

Call `get_matchup_detail` with `period_offset=-1`. This is critical: on Monday morning, ESPN has already advanced `currentMatchupPeriod` to the new week. Passing `-1` retrieves last week's completed result rather than the new (empty) week with all-zero stats.

The W-L-T score is included in `get_matchup_detail` output — use it directly.

Identify won/lost categories by name.

### Step 2: Get standings

Call `get_standings`. Find your team's current position and record (W-L).

### Step 3: Get next opponent

Call `get_next_opponent`. Returns the upcoming week's opponent name.

### Step 4: Get today's games

Call `get_schedule` with today's date (Monday). From `get_matchup_detail` our_roster, identify which of your players play today. Flag any Q/D players.

### Step 4b: Compare against Monday's plan

Call `read_fantasy_context` and parse the `matchup_strategy` section.
- Compare the final W-L-T against Monday's win targets
- Report: "Monday plan targeted N cats ([list]). Final: won X of Y targets (lost [cat] by [amount])."
- This gives feedback on whether the strategy worked
- If no Monday plan exists, skip this comparison

### Step 5: Save context and notify

Call `write_fantasy_context` with section `matchup_final` to save the recap summary (preserves other sections like matchup_strategy for reference).

Then call `send_notification` with the output formatted as below.

## Output Format

```
🏆 Week N Final Result — My Team vs Opp Team

Result: 6-3 WIN ✅
Won: PTS, REB, AST, STL, BLK, 3PM
Lost: FG%, FT%, TO

Standings: #3 (8-4) ← moved up from #4

Next matchup (Week N+1): vs [Opponent Name]

Today's games: Murray (MIL@DEN 7pm), Ant Edwards (MIN vs PHX 8pm)
Start both. No lineup changes needed for today.
```

For a loss:
```
🏆 Week N Final Result — My Team vs Opp Team

Result: 3-6 LOSS ❌
Won: PTS, REB, AST
Lost: FG%, FT%, TO, STL, BLK, 3PM

Standings: #5 (7-5)

Next matchup (Week N+1): vs [Opponent Name]

Today's games: [Monday lineup preview]
```

## Tools Reference

| Tool | Use for |
|------|---------|
| `get_matchup_detail` | Final per-category result + both rosters (always call with `period_offset=-1`) |
| `get_standings` | Current standings position and record |
| `get_next_opponent` | Next week's opponent name and ID |
| `get_schedule` | Today's (Monday) NBA games |
| `write_fantasy_context` | Save recap for future reference |
| `send_notification` | Push summary to Telegram |
