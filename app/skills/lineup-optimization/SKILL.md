---
name: lineup-optimization
description: How to set today's best lineup for ESPN Fantasy Basketball
---

# Lineup Optimization Skill

This skill guides the agent on how to optimize daily lineups for H2H category leagues. The agent applies judgment; there is no hardcoded algorithm.

## Core principles

- **Prioritize players with games today** — A slot with a player and NO game is almost always a bench candidate.
- **Today's games are definitive** — The `get_roster` tool marks each player with either `game_time=HH:MM` (has a game today) or `NO_GAME_TODAY`. Only start players who have `game_time` shown. A player with `games_remaining_this_week > 0` but `NO_GAME_TODAY` plays later in the week, not today.
- **FG%/FT% are ratio stats** — Consider whether a low-volume, low-percentage player drags down your team average.
- **Games budget** — The `get_matchup_detail` tool returns a `SLOT BUDGET` section showing starts used vs remaining against the weekly game cap (dynamically computed from league settings — slot count and matchup period length). Use this to decide whether to fill all active slots today or conserve for days when your best players have games. The `SLOT PLAN` shows projected optimal allocation — override it with `set_lineup` if you disagree with the ranking.
- **Injury tiers** — ACTIVE = start; QUESTIONABLE = flag and recommend; DOUBTFUL/OUT = bench.
- **IR slot** — Only mention your IR slot if a player on it is no longer OUT (i.e., they've cleared to ACTIVE/QUESTIONABLE and can be moved off). Otherwise ignore it entirely.
- **Opponent's IR** — Never mention or analyze the opponent's injured reserve. It is irrelevant.
- **Respect `eligibleSlots`** — A PF-only player cannot start at C.
- **UTIL slots** — Fill with the highest-value player who doesn't have a natural position slot open. Do NOT recommend moving a player out of UTIL to a positional slot unless doing so frees UTIL for another player who has no other eligible starting position. UTIL reshuffling is only worth it when it unlocks an extra start, not as a cosmetic move.
- **Surface all Q/D players** — Show QUESTIONABLE and DOUBTFUL players to the user with your confidence level.

## Matchup-Aware Reasoning

Before setting lineup, call `read_fantasy_context` to load weekly strategy.
- If swing categories are identified, prefer starting players who contribute to those categories
- If FG% or FT% is CLOSE, check each starter's shooting efficiency:
  - Players shooting below team average in a CLOSE percentage category are bench candidates
  - Prioritize high-volume efficient shooters to protect percentage leads
- If a counting stat is in DANGER, prioritize volume in that category (start the specialist even over a slightly better generalist)
- If you've already locked 5+ category wins, optimize for comfort (bench injury risks, protect leads)

## Instructions

- Start by calling `read_fantasy_context` to check the weekly matchup strategy for swing/danger categories.
- If you need matchup context for category-aware lineup decisions, call `get_matchup_detail` — it includes both rosters and projections. Avoid calling `get_season_stats` or `get_opponent_roster` separately.
- Use `get_roster` to see current roster with injury status, eligible slots, and today's game time.
- Use `get_schedule` to identify NBA games for a date (today by default), filtered to your players' teams.
- Use `get_player_status` for a fresh single-player status check (especially for pre-game checks).
- Respect the weekly game cap (shown in slot budget); prioritize players with games today.
- Use `set_lineup` to apply moves. Each move: `{playerId, lineupSlotId}`. Slot IDs: PG=0, SG=1, SF=2, PF=3, C=4, G=5, F=6, UTIL=11, BE=12, IR=13.
- Weight percentage cats (FG%, FT%) by volume when comparing options.
- After confirming the lineup, call `schedule_pregame_check` for each player with a game today to add 30-minute pre-tipoff status checks.
- Use `send_notification` to send the lineup card and any alerts to the user via Telegram.
- Use `read_fantasy_context` to load weekly strategy. Use `write_fantasy_context` with section `lineup_notes` to save lineup decisions.

## Scheduled Checkpoints

**MORNING_LINEUP (daily 9 AM):**
Follow all steps above. After setting the lineup, call `schedule_pregame_check` for every
starting player with a game today. Then send a lineup summary notification.

**PREGAME_CHECK (30 min before tip):**
Context contains: `player_id`, `player_name`, `team`, `game_time`, `opponent`.
- Call `get_player_status` for the specific player in context
- If status is OUT or DOUBTFUL:
  - Call `get_roster` to confirm they are in a starting slot
  - If starting: call `get_free_agents` to find the best available replacement at their position
  - Send a notification: "[ALERT] {player_name} is {status} — swap in {replacement} before tip"
  - Optionally call `set_lineup` to bench them if a clear replacement exists
- If status is ACTIVE or QUESTIONABLE: send nothing (no notification needed)

## Free Agent Quick Scan (MORNING_LINEUP only)

After setting lineup and scheduling pregame checks:
1. Check `read_fantasy_context` for matchup_strategy swing/danger categories and waiver_notes watchlist
2. Call `get_free_agents`
3. Only flag a player if ALL true: (a) meaningfully better than a droppable roster player, (b) has 1+ game remaining this week, (c) addresses a swing/danger category
4. If a pickup qualifies, include in notification: "FA alert: [player] available for [category], drop [candidate]"
5. If nothing qualifies, don't mention FA scanning
