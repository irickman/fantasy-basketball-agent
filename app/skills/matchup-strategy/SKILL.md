---
name: matchup-strategy
description: How to produce a deep per-category matchup analysis with per-player projections
---

# Matchup Strategy Skill

Use this skill whenever the user asks about their matchup, matchup outlook, or wants a strategy update. The goal is a **per-category analysis** that accounts for remaining player-games on both sides, specific player averages, and a risk assessment per category.

## Category Reference

**Counting stats (cumulative):** PTS, REB, AST, STL, BLK, 3PM, TO
- Each player-game adds to the total. Projected remaining = player avg × games left.
- TO is inverse — lower is better.

**Ratio stats (volume-weighted):** FG%, FT%
- Cannot be projected by simple multiplication. Assess based on current gap and high-volume shooters on each side.

## Critical Rules

**NEVER fabricate data when a tool fails or returns incomplete results.**
- If `get_matchup_detail` errors: report the error and stop. Do not invent scores or category statuses.
- If a tool returns None or empty: say so explicitly. Do not guess or fill in with made-up numbers.
- An honest "I couldn't retrieve X" is far better than invented data sent to Telegram.

## Analysis Workflow

Follow these steps in order. You have a 6-tool-call budget, so combine where possible.

### Step 1: Gather data (1–2 tool calls)

Call `get_matchup_detail`. This returns everything you need including per-player stats, games remaining, projected remaining contributions, risk labels, slot budget, and slot plan.

What `get_matchup_detail` provides:
- Per-category current totals with gap and WIN/LOSS/TIE status
- SAFE / CLOSE / DANGER risk label per category — use these directly, do not apply your own thresholds
- Projected remaining stats for both sides (player avg × games left for active roster)
- Both full rosters with per-player 9-cat averages and games remaining
- Total player-games remaining on each side
- Category drivers showing which players contribute most per category
- FG%/FT% volume projections with per-player impact ratings
- Percentage impact summary with top shooters by volume on each side
- Slot budget (starts used vs remaining against 36-game cap) and slot plan (per-day optimal allocation)
- Projected remaining stats are slot-capped (accounts for the league's active slot count and weekly game cap, computed dynamically from league settings). The tool shows both slot-capped and naive projections so you can see the impact of slot constraints.
- The TO category updates live in ESPN's API. Do not assume TO data is stale or unavailable.

If you need more context (standings, matchup history), call `get_standings` and/or `read_fantasy_context`.

Use the roster and driver data to identify which specific players are driving category projections and where injury risks could reduce projected output. Discount projections for Q/D players by ~30-50% in your analysis.

### Step 2: Analyze each category (in your response)

For each of the 9 categories, produce an assessment using this framework:

**For counting stats (PTS, REB, AST, STL, BLK, 3PM, TO):**
1. Current gap (e.g., "You lead AST by +15")
2. Projected remaining output on both sides — cite specific player projections from the roster data in `get_matchup_detail`
3. Identify the **key players** driving the projection — name specific players and their averages (e.g., "Opponent has Luka Doncic (8.2 AST/gm) with 2 games left = ~16 projected AST")
4. **Discount Q/D/DTD players** — if a key contributor is flagged as questionable/day-to-day, reduce their projected contribution by 30-50% and note the risk
5. Combine current gap + adjusted projection → projected final gap
6. Use the SAFE/CLOSE/DANGER risk labels from the tool output directly. Do not apply your own thresholds.
7. If CLOSE or DANGER: recommend specific actions (streaming targets, lineup emphasis, punt consideration)

**For percentage stats (FG%, FT%):**
1. Current gap AND projected final percentage (both included in `get_matchup_detail` output)
2. Remaining volume on each side (FGM/FGA or FTM/FTA projections)
3. Identify specific players with high volume who move the needle (from Category Drivers section)
4. Risk label: use the projected final percentages, not just current gap
5. Punt recommendation if projected final gap > 1.5% and opponent has higher remaining volume

**For TO (lower is better):**
1. Current gap (positive gap = you have MORE turnovers = bad)
2. Projected remaining turnovers on both sides
3. Identify high-TO players (e.g., ball-dominant guards)
4. Risk label: **SAFE** if you project fewer total TO, **DANGER** if you project more

### Step 3: Strategic recommendations

Based on the per-category analysis, provide:

1. **Win targets** — which 5+ categories are you most likely to win?
2. **Punt candidates** — which categories should you concede to focus elsewhere?
3. **Swing categories** — which 1-2 categories are CLOSE and could go either way? What specific actions could tip them?
   For each CLOSE or DANGER category, provide ONE specific action:
   - "Stream a STL specialist (aim for 1.5+ SPG with 3+ games left)"
   - "Bench Westbrook on Saturday to protect FG% lead"
   - "No realistic action — concede AST this week"
   Do not just label categories. Every swing category needs a recommendation or explicit punt.
4. **Streaming advice** — if the user has a games-remaining disadvantage, suggest free agent streaming targets for critical categories
5. **Lineup emphasis** — for the next game day, which players should be prioritized in starting lineup slots?

### Step 4: Save and notify

- Write the analysis summary to `write_fantasy_context` using **section `matchup_strategy`**. The output MUST include this structured format:
```
## matchup_strategy
Week: [N]
Opponent: [Team Name]
Win targets: [comma-separated category list]
Punt this week: [categories being conceded]
Swing categories: [cat (CLOSE, gap +/-X), ...]
Danger categories: [cat (DANGER, gap +/-X), ...]
Games advantage: [+/- N]
Key risks: [specific player/scenario risks]
```
This section is read by waiver-scouting and lineup-optimization skills to coordinate strategy.
- If called from a scheduled checkpoint, use `send_notification` to push key findings to Telegram

## Scheduled Checkpoints

**WEEKLY_MATCHUP_PLANNING (Monday 9 AM):**
Full analysis following all steps above. Save complete strategy to fantasy_context.

**MATCHUP_PROGRESS (daily 11 PM):**

### Step 1: Detect matchup state

Call `get_matchup_detail`. Check `our_total_games_remaining + opp_total_games_remaining`:
- `> 0` → matchup **IN PROGRESS** — continue to steps below
- `== 0` → matchup **FINAL** — report final score only; skip the full analysis; send a FINAL notification (see format below) and stop

### Step 2 (IN PROGRESS only): Score + category status

**The W-L-T score is included in `get_matchup_detail` output — use it directly. Do not recount from categories.**

Compare against the saved strategy in `read_fantasy_context`:
- Flag any category that changed status since last check (SAFE→CLOSE, CLOSE→DANGER, DANGER→winnable)
- If no changes: note "no category changes since last check"

### Step 3 (IN PROGRESS only): Tomorrow's lineup

1. Call `get_roster` with `date` set to tomorrow (YYYY-MM-DD) to see the lineup ALREADY SET for tomorrow
2. Call `get_schedule` with tomorrow's date to see which NBA teams play
3. Identify players with games (game_time shown) vs benched
4. Flag any starting player with no game, or benched player with a game
5. Flag Q/D players in starting slots

### Step 4: Send notification

**IN PROGRESS format:**
```
📊 Week N Progress — My Team vs Opp Team

Score: 5-3-1 your favor (9 cats) | Games left: You=8, Opp=6

✅ SAFE (won't flip): PTS (+136), REB (+56), TO
⚠️ CLOSE: BLK (+5), STL (-2)
❌ LOSING: FT%, 3PM, AST

Changes since Monday: BLK moved SAFE→CLOSE (watch Lopez)

Tomorrow: Start Murray, Ant Edwards, MPJ (games). Bench Walker (no game). Lopez Q — monitor.
```

**FINAL (0 games remaining) format:**
```
📊 Week N FINAL — My Team vs Opp Team

Final: 6-3 your favor ✅ (won PTS, REB, AST, STL, BLK, 3PM / lost FG%, FT%, TO)

Full end-of-matchup summary arriving Monday morning.
Tomorrow: [Monday lineup preview — call get_schedule for Monday's games]
```

- Always send via `send_notification`
- Update `write_fantasy_context` with current status

## Example Output Format

```
📊 Week 18 Matchup: My Team vs Opponent Team
Player-games remaining: You=22, Opp=27 (they have +5 advantage)

CATEGORY BREAKDOWN:

✅ PTS: You=412 Opp=389 (+23) — SAFE
   Projected remaining: You +187, Opp +165. Final gap ~+45.
   Your drivers: Jayson Tatum (27.3 PPG, 3 games), Donovan Mitchell (24.1, 2 games)

⚠️ AST: You=142 Opp=127 (+15) — CLOSE
   Projected remaining: You +38, Opp +58. Final gap ~-5.
   ⚡ Opponent has Luka Doncic (8.2 APG, 2 games = ~16 AST) and Trae Young (11.1, 3 games = ~33 AST)
   Your AST leaders: Garland (6.8, 2 games = ~14 AST)
   → RISK: Lead likely erased. Consider streaming a high-AST guard.

🔴 REB: You=189 Opp=215 (-26) — DANGER
   Projected remaining: You +72, Opp +95. Final gap ~-49.
   Opponent has Domantas Sabonis (12.8 RPG, 3 games = ~38 REB).
   → Consider punting REB and focusing UTIL slots on high-AST/STL players.

STRATEGY:
Win targets: PTS, 3PM, STL, FT%, BLK (5 cats)
Punt: REB, FG%
Swing: AST (stream a PG), TO (bench high-TO guards if possible)
```

## Tools Reference

| Tool | Use for |
|------|---------|
| `get_matchup_detail` | Primary data source — categories, rosters, projections, risk labels, category drivers |
| `get_opponent_team_id` | Quick opponent lookup when you just need the team ID/name |
| `get_opponent_roster` | Detailed opponent roster if you need to inspect a specific team |
| `get_matchup_status` | Quick score check (e.g., "5-3 in your favor") |
| `get_roster` | Your roster with today's game times |
| `get_season_stats` | Team-level per-game averages (yours or opponent's) |
| `get_weekly_schedule` | Your player-game counts per day this week |
| `get_standings` | League standings for playoff context |
| `get_free_agents` | Streaming candidates for weekly advantage |
| `read_fantasy_context` | Prior strategy and matchup notes |
| `write_fantasy_context` | Save analysis for future reference |
| `send_notification` | Push urgent updates to Telegram |
