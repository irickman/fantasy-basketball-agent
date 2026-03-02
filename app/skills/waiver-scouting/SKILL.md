---
name: waiver-scouting
description: How to identify and prioritize waiver wire and free agent pickups. Matchup-first evaluation, 2026 stats only, high bar for daily notifications.
---

# Waiver Wire Scout Skill

Agent-native free agency and waiver wire scouting. Daily FA scanning is now handled by MORNING_LINEUP (see lineup-optimization skill); this skill handles the deeper weekly Tuesday waiver scout when claims clear.

## Two Distinct Checkpoints

- **Free agents** — players not on any roster, available for immediate pickup at any time
- **Waiver wire** — recently dropped players, held on waivers for 2 days then released as free agents; claims process by priority order on Tuesday morning

## Step 0: Read Matchup Context

Before evaluating any free agent, call `read_fantasy_context` FIRST. Parse the `matchup_strategy` section.
- Extract swing categories and danger categories from the weekly strategy
- Target free agents who specifically help swing categories (not just "best available")
- Do NOT recommend adds whose primary value is in punt categories for this week
- If no matchup context exists (new week, Monday morning), fall back to general best-available logic

## Core Rules

### 2026 stats only

**Always use 2026 season stats. Never use projections, career averages, or prior-season numbers.**

### Matchup-first evaluation

Use the swing and danger categories from the `matchup_strategy` section of `read_fantasy_context`. Evaluate each free agent against this week's matchup needs:
1. Which swing/danger categories does this player help? (from matchup_strategy context)
2. What's their projected total output in those categories THIS WEEK? (per-game avg * games remaining)
3. Who would you drop, and what category output do you lose?
4. Net category impact: does the add/drop improve your projected swing category outcome?
If the answer to #4 is no, skip the player regardless of overall quality.

### Daily FA scan bar

Only send a notification if **all** of these are true: (1) a free agent is meaningfully better than someone you could drop, (2) they have at least one game remaining this week, (3) they address a specific matchup need. If any condition fails, stay silent.

### Schedule weighting

Games remaining this week matters. A player with 3+ remaining games is worth significantly more than one with 1 game left on Wednesday.

### Drop logic

Every add recommendation must include a drop suggestion. Priority: (1) IR-eligible injured players, (2) players with no remaining games this week, (3) lowest-value players by 2026 stats.

### Waiver vs free agent distinction

Make this explicit in every recommendation. "This player is on waivers — claim processes Tuesday" vs "This player is a free agent — available immediately."

### Watchlist

After each Tuesday scout, update `write_fantasy_context` with section `waiver_notes` including 2–3 players worth checking next week and the swing categories targeted. The daily scan should consult this watchlist first.

### Don't over-rotate

If your roster is already competitive in 7+ categories, the bar for a recommended add is higher — say so.

## Tools

- Use `get_free_agents` to list available players with 2026 per-game stats, positions, and games remaining this week.
- Use `get_matchup_detail` for matchup context — it returns both rosters, per-player stats, and projections in one call.
- Use `get_schedule` for upcoming game volume.
- Use `get_player_status` for injury news on current roster (drop candidates).
- Consult `read_fantasy_context` for waivers watchlist and preferences.
- Use `add_player` to execute add/drop when appropriate.
- Use `drop_player` to drop a rostered player without adding anyone.
- Use `send_notification` only when the high bar is met (daily FA scan) or for the Tuesday scout report.

## Tuesday behavior

- **Tuesday WAIVER_SCOUT**: Always send a report, even if the recommendation is "nothing worth claiming this week."
- Daily FA scanning is handled by MORNING_LINEUP — see the lineup-optimization skill.
