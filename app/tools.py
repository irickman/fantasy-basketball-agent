from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from .espn_auth import save_espn_auth
from .espn_client import DATA_DIR
from .models import ToolContext

logger = logging.getLogger(__name__)

ToolHandler = Callable[[ToolContext, Dict[str, Any]], Awaitable[str]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: Dict[str, Any]
    handler: ToolHandler


ESPN_NOT_CONFIGURED = "ESPN Fantasy is not configured. Set ESPN_LEAGUE_ID, ESPN_TEAM_ID, and ESPN auth (espn_s2/swid or /data/espn_auth.json)."


def _team_abbrevs_from_short_name(short_name: str) -> List[str]:
    """Extract team abbreviations from ESPN shortName, e.g. 'BOS @ CLE' -> ['BOS', 'CLE']."""
    if not short_name:
        return []
    parts = short_name.replace("@", " ").replace("vs", " ").replace("VS", " ").split()
    return [p.strip() for p in parts if len(p.strip()) >= 2 and p.strip().isalpha()]


def _fantasy_context_path() -> Path:
    return DATA_DIR / "fantasy_context.md"


def _agent_guidance_path() -> Path:
    return DATA_DIR / "agent_guidance.md"


def _replace_section(existing: str, section: str, content: str) -> str:
    """Replace a named section (## section_name) in markdown, preserving others."""
    header = f"## {section}"
    lines = existing.split("\n")
    new_lines: List[str] = []
    in_target_section = False
    section_found = False

    for line in lines:
        if line.strip().startswith("## "):
            if line.strip() == header:
                in_target_section = True
                section_found = True
                new_lines.append(header)
                new_lines.append(content.strip())
                continue
            else:
                in_target_section = False
        if not in_target_section:
            new_lines.append(line)

    if not section_found:
        if new_lines and new_lines[-1].strip():
            new_lines.append("")
        new_lines.append(header)
        new_lines.append(content.strip())

    return "\n".join(new_lines)


# --- Tool handlers ---


async def tool_get_roster(tool_context: ToolContext, _arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    try:
        tz = ZoneInfo(tool_context.config.timezone)
        today = datetime.now(tz).date()

        # Support fetching roster for a specific date (e.g., tomorrow)
        date_arg = str(_arguments.get("date") or "").strip()
        if date_arg:
            try:
                target_date = datetime.fromisoformat(date_arg).date()
            except ValueError:
                return "date must be in YYYY-MM-DD format."
        else:
            target_date = today

        scoring_period_id = None
        if target_date != today:
            current_period = await asyncio.to_thread(tool_context.espn.get_current_scoring_period_id)
            day_delta = (target_date - today).days
            scoring_period_id = current_period + day_delta

        roster = await asyncio.to_thread(tool_context.espn.get_roster, scoring_period_id)
        if not roster:
            return "Roster is empty or could not be fetched."
        schedule = await asyncio.to_thread(tool_context.espn.get_schedule, target_date)
        team_to_game: Dict[str, Dict[str, Any]] = {}
        for evt in schedule:
            teams = _team_abbrevs_from_short_name(evt.get("shortName", "") or evt.get("name", ""))
            date_str = evt.get("date", "")
            for t in teams:
                team_to_game[t] = {"date": date_str, "shortName": evt.get("shortName", "")}
        date_label = f" (for {target_date.isoformat()})" if target_date != today else ""
        lines: List[str] = [f"Roster{date_label}:"]
        for p in roster:
            injury = f" [{p.injury_status}]" if p.injury_status else ""
            eligible = f" eligible={p.eligible_slots}" if p.eligible_slots else ""
            game_info = ""
            if p.pro_team and p.pro_team in team_to_game:
                g = team_to_game[p.pro_team]
                try:
                    dt = datetime.fromisoformat(g["date"].replace("Z", "+00:00"))
                    game_info = f" game_time={dt.astimezone(tz).strftime('%H:%M')}"
                except Exception:
                    game_info = f" game_today={g.get('shortName', '')}"
            else:
                no_game_label = "NO_GAME_TODAY" if target_date == today else f"NO_GAME_{target_date.isoformat()}"
                game_info = f" {no_game_label}"
            lines.append(
                f"id={p.player_id} {p.name} {p.position} {p.pro_team} slot={p.slot}{injury}{eligible}{game_info}"
            )
        return "\n".join(lines)
    except Exception as exc:
        logger.exception("get_roster failed")
        return f"get_roster failed: {exc}"


async def tool_get_schedule(tool_context: ToolContext, arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    tz = ZoneInfo(tool_context.config.timezone)
    today = datetime.now(tz).date()
    date_arg = str(arguments.get("date") or "").strip()
    if date_arg:
        try:
            target_date = datetime.fromisoformat(date_arg).date()
        except ValueError:
            return "date must be in YYYY-MM-DD format."
    else:
        target_date = today
    try:
        schedule = await asyncio.to_thread(tool_context.espn.get_schedule, target_date)
        if not schedule:
            return f"No NBA games on {target_date.isoformat()}."
        roster = await asyncio.to_thread(tool_context.espn.get_roster)
        our_teams = {p.pro_team for p in roster if p.pro_team}
        lines: List[str] = []
        for evt in schedule:
            teams = set(_team_abbrevs_from_short_name(evt.get("shortName", "") or evt.get("name", "")))
            if our_teams and not (teams & our_teams):
                continue
            our_players = [p.name for p in roster if p.pro_team in teams]
            date_str = evt.get("date", "")
            lines.append(f"{evt.get('shortName', evt.get('name', ''))} {date_str} my_players={our_players}")
        if not lines:
            return f"No NBA games for your players on {target_date.isoformat()}."
        return "\n".join(lines)
    except Exception as exc:
        logger.exception("get_schedule failed")
        return f"get_schedule failed: {exc}"


async def tool_get_player_status(tool_context: ToolContext, arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    pid = arguments.get("player_id")
    if pid is None:
        return "player_id is required."
    try:
        player_id = int(pid)
    except (TypeError, ValueError):
        return "player_id must be an integer."
    try:
        status = tool_context.espn.get_player_status(player_id)
        return f"player_id={player_id} status={status}"
    except Exception as exc:
        logger.exception("get_player_status failed")
        return f"get_player_status failed: {exc}"


async def tool_set_lineup(tool_context: ToolContext, arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    moves = arguments.get("moves", [])
    if not isinstance(moves, list):
        return "moves must be a list of {playerId, lineupSlotId}."
    normalized: List[Dict[str, Any]] = []
    for m in moves:
        if not isinstance(m, dict):
            continue
        pid = m.get("playerId") or m.get("player_id")
        slot = m.get("lineupSlotId") or m.get("to_slot")
        if pid is not None and slot is not None:
            normalized.append({"playerId": int(pid), "lineupSlotId": int(slot)})
    if not normalized:
        return "No valid moves. Each move needs playerId and lineupSlotId (PG=0,SG=1,SF=2,PF=3,C=4,G=5,F=6,UTIL=11,BE=12,IR=13)."
    try:
        ok = await asyncio.to_thread(tool_context.espn.set_lineup, normalized)
        if ok:
            return f"Lineup updated. Applied {len(normalized)} move(s)."
        return "set_lineup returned false; ESPN API may have rejected the request."
    except RuntimeError as exc:
        return f"set_lineup failed: {exc}"
    except Exception as exc:
        logger.exception("set_lineup failed")
        return f"set_lineup failed: {exc}"


async def tool_schedule_pregame_check(tool_context: ToolContext, arguments: Dict[str, Any]) -> str:
    player_id = arguments.get("player_id")
    player_name = str(arguments.get("player_name", "") or "")
    team_abbrev = str(arguments.get("team_abbrev", "") or "")
    game_time = str(arguments.get("game_time", "") or "").strip()
    opponent = str(arguments.get("opponent", "") or "")

    if player_id is None:
        return "player_id is required."
    try:
        pid = int(player_id)
    except (TypeError, ValueError):
        return "player_id must be an integer."
    if not game_time:
        return "game_time is required (ISO datetime string)."
    try:
        trigger_dt = datetime.fromisoformat(game_time.replace("Z", "+00:00")) - timedelta(minutes=30)
    except ValueError:
        return "game_time must be a valid ISO datetime string."

    def _run_check() -> None:
        from .config import get_cached_config
        from .telegram_router import run_fantasy_agent_checkpoint

        config = get_cached_config()
        context = (
            f"player_id={pid} player_name={player_name} team={team_abbrev} "
            f"game_time={game_time} opponent={opponent}"
        )
        import asyncio
        asyncio.run(run_fantasy_agent_checkpoint(config, "PREGAME_CHECK", context))

    try:
        from apscheduler.triggers.date import DateTrigger

        from .main import scheduler

        if scheduler is None:
            return "Scheduler not available. Pre-game check could not be scheduled."
        job_id = f"pregame_{pid}_{int(trigger_dt.timestamp())}"
        scheduler.add_job(
            _run_check,
            trigger=DateTrigger(run_date=trigger_dt),
            id=job_id,
            replace_existing=True,
        )
        return f"Scheduled pre-game check for {player_name or pid} ({team_abbrev}) 30 min before tip ({trigger_dt.isoformat()})."
    except ImportError as exc:
        logger.warning("Could not schedule pre-game check: %s", exc)
        return "Scheduler not available. Pre-game check could not be scheduled."
    except Exception as exc:
        logger.exception("schedule_pregame_check failed")
        return f"schedule_pregame_check failed: {exc}"


async def tool_send_notification(tool_context: ToolContext, arguments: Dict[str, Any]) -> str:
    message = str(arguments.get("message", "") or "").strip()
    if not message:
        return "message is required."
    token = tool_context.config.telegram_bot_token
    allowed = getattr(tool_context.config, "telegram_allowed_chat_id", None) or ""
    chat_ids = [c.strip() for c in allowed.split(",") if c.strip()]
    if not chat_ids:
        return "No Telegram chat IDs configured (TELEGRAM_ALLOWED_CHAT_ID)."
    try:
        from .telegram_router import _send_telegram_message

        for cid in chat_ids:
            _send_telegram_message(token, cid, message)
        return f"Notification sent to {len(chat_ids)} chat(s)."
    except Exception as exc:
        logger.exception("send_notification failed")
        return f"send_notification failed: {exc}"


async def tool_read_fantasy_context(tool_context: ToolContext, _arguments: Dict[str, Any]) -> str:
    path = _fantasy_context_path()
    if not path.exists():
        return "(fantasy_context.md is empty or does not exist)"
    try:
        return path.read_text(encoding="utf-8")
    except Exception as exc:
        logger.exception("read_fantasy_context failed")
        return f"read_fantasy_context failed: {exc}"


async def tool_write_fantasy_context(tool_context: ToolContext, arguments: Dict[str, Any]) -> str:
    content = str(arguments.get("content", "") or "")
    section = arguments.get("section")
    path = _fantasy_context_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if section:
            existing = path.read_text(encoding="utf-8") if path.exists() else ""
            updated = _replace_section(existing, section, content)
            path.write_text(updated, encoding="utf-8")
            return f"Updated section '{section}' in fantasy_context.md ({len(content)} chars)."
        else:
            path.write_text(content, encoding="utf-8")
            return f"Wrote fantasy_context.md ({len(content)} chars)."
    except Exception as exc:
        logger.exception("write_fantasy_context failed")
        return f"write_fantasy_context failed: {exc}"


async def tool_get_season_stats(tool_context: ToolContext, arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    team_id = arguments.get("team_id")
    tid = str(team_id).strip() if team_id is not None else None
    if tid == "":
        tid = None
    try:
        stats = tool_context.espn.get_season_stats(tid)
        if not stats:
            return "Could not fetch season stats for that team."
        lines = [f"Team: {stats.get('team_name', '')} (id={stats.get('team_id', '')})"]
        for cat, val in (stats.get("categories") or {}).items():
            lines.append(f"  {cat}: {val}")
        return "\n".join(lines)
    except Exception as exc:
        logger.exception("get_season_stats failed")
        return f"get_season_stats failed: {exc}"


async def tool_get_weekly_schedule(tool_context: ToolContext, _arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    try:
        by_day = await asyncio.to_thread(tool_context.espn.get_weekly_schedule)
        if not by_day:
            return "No schedule data for your players this week."
        lines = ["Game counts per day for your players this week:"]
        for d in sorted(by_day):
            lines.append(f"  {d}: {by_day[d]} player-games")
        total = sum(by_day.values())
        lines.append(f"  Total: {total} player-games")
        return "\n".join(lines)
    except Exception as exc:
        logger.exception("get_weekly_schedule failed")
        return f"get_weekly_schedule failed: {exc}"


async def tool_get_matchup_status(tool_context: ToolContext, _arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    try:
        return await asyncio.to_thread(tool_context.espn.get_matchup_status)
    except Exception as exc:
        logger.exception("get_matchup_status failed")
        return f"get_matchup_status failed: {exc}"


async def tool_get_opponent_team_id(tool_context: ToolContext, _arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    try:
        result = await asyncio.to_thread(tool_context.espn.get_opponent_team_id)
        if not result:
            return "No active matchup found — cannot determine opponent."
        return f"Opponent: {result['team_name']} (team_id={result['team_id']})"
    except Exception as exc:
        logger.exception("get_opponent_team_id failed")
        return f"get_opponent_team_id failed: {exc}"


async def tool_get_next_opponent(tool_context: ToolContext, _arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    try:
        result = await asyncio.to_thread(tool_context.espn.get_next_opponent)
        if not result:
            return "Could not determine next opponent — next matchup period may not be scheduled yet."
        return f"Next opponent: {result['team_name']} (team_id={result['team_id']})"
    except Exception as exc:
        logger.exception("get_next_opponent failed")
        return f"get_next_opponent failed: {exc}"


async def tool_get_opponent_roster(tool_context: ToolContext, arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    team_id = arguments.get("team_id")
    try:
        if team_id is None:
            opp = await asyncio.to_thread(tool_context.espn.get_opponent_team_id)
            if not opp:
                return "No active matchup found — cannot determine opponent."
            team_id = str(opp["team_id"])
        tid = str(team_id).strip()
        roster = await asyncio.to_thread(tool_context.espn.get_team_roster, tid)
        if not roster:
            return f"Could not fetch roster for team_id={tid}."
        lines: List[str] = [f"Roster for team_id={tid} ({len(roster)} players):"]
        for p in roster:
            injury = f" [{p['injury_status']}]" if p.get("injury_status") else ""
            stats_str = ", ".join(
                f"{k}={v}" for k, v in sorted((p.get("stats") or {}).items())
            ) if p.get("stats") else "no stats"
            lines.append(
                f"  {p['name']} ({p['position']}, {p['pro_team']}) slot={p['slot']}{injury} "
                f"games_left={p['games_remaining_this_week']} | {stats_str}"
            )
        return "\n".join(lines)
    except Exception as exc:
        logger.exception("get_opponent_roster failed")
        return f"get_opponent_roster failed: {exc}"


async def tool_get_matchup_detail(tool_context: ToolContext, _arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    try:
        period_offset = int(_arguments.get("period_offset", 0))
        detail = await asyncio.to_thread(tool_context.espn.get_matchup_detail, period_offset)
        if not detail:
            return "No active matchup found."

        our_team = detail["our_team"]["team_name"]
        opp_team = detail["opp_team"]["team_name"]
        our_remaining = detail["our_total_games_remaining"]
        opp_remaining = detail["opp_total_games_remaining"]

        espn_score = detail.get("espn_score", {})
        wins = espn_score.get("our_wins", 0)
        ties = espn_score.get("our_ties", 0)
        losses = 9 - wins - ties

        computed_wins = sum(1 for info in detail["categories"].values() if info["status"] == "WIN")
        computed_losses = sum(1 for info in detail["categories"].values() if info["status"] == "LOSS")
        computed_ties = sum(1 for info in detail["categories"].values() if info["status"] == "TIE")
        if (computed_wins, computed_losses, computed_ties) != (wins, losses, ties):
            logger.warning(
                "W-L-T mismatch: ESPN=%d-%d-%d, computed=%d-%d-%d — using ESPN's count",
                wins, losses, ties, computed_wins, computed_losses, computed_ties
            )

        score_str = f"{wins}-{losses}" + (f"-{ties}" if ties else "")
        favor = "your favor" if wins > losses else ("opponent favor" if losses > wins else "tied")

        if not detail.get("matchup_started", True):
            lines: List[str] = [
                f"Week {detail['week']} matchup (9-cat H2H): {our_team} vs {opp_team} — NO GAMES PLAYED YET. All categories are tied at 0.",
                f"Total player-games remaining: You={our_remaining}, Opp={opp_remaining} (diff={our_remaining - opp_remaining})",
                "",
                "Your roster (active, with games remaining):",
            ]
            for p in detail.get("our_roster") or []:
                if p.get("games_remaining_this_week", 0) <= 0:
                    continue
                slot = str(p.get("slot", ""))
                if slot in ("BE", "Bench", "IR", "12", "13"):
                    continue
                injury = f" [{p.get('injury_status')}]" if p.get("injury_status") else ""
                lines.append(
                    f"  {p['name']} ({p['pro_team']}) {p.get('games_remaining_this_week', 0)} games left{injury}"
                )
            lines.append("")
            lines.append("Opponent roster (active, with games remaining):")
            for p in detail.get("opp_roster") or []:
                if p.get("games_remaining_this_week", 0) <= 0:
                    continue
                slot = str(p.get("slot", ""))
                if slot in ("BE", "Bench", "IR", "12", "13"):
                    continue
                injury = f" [{p.get('injury_status')}]" if p.get("injury_status") else ""
                lines.append(
                    f"  {p['name']} ({p['pro_team']}) {p.get('games_remaining_this_week', 0)} games left{injury}"
                )
            return "\n".join(lines)

        lines: List[str] = [
            f"Week {detail['week']} matchup (9-cat H2H): {our_team} vs {opp_team}",
            f"Total player-games remaining: You={our_remaining}, Opp={opp_remaining} (diff={our_remaining - opp_remaining})",
            "",
            f"Score: {score_str} ({favor})",
            "",
            "Category-by-category breakdown:",
        ]

        LOWER_IS_BETTER_CATS = {"TO"}
        for cat, info in detail["categories"].items():
            ours = info["our_total"]
            theirs = info["opp_total"]
            gap = info["gap"]
            status = info["status"]
            our_proj = info.get("our_projected_remaining", 0)
            opp_proj = info.get("opp_projected_remaining", 0)

            max_games = max(our_remaining, opp_remaining, 1)
            if cat in LOWER_IS_BETTER_CATS:
                projected_final_gap = (ours + our_proj) - (theirs + opp_proj)
                to_threshold = max(3, max_games * 0.4)
                if projected_final_gap < -to_threshold:
                    risk = "SAFE"
                elif projected_final_gap > to_threshold:
                    risk = "DANGER"
                else:
                    risk = "CLOSE"
            elif cat in ("FG%", "FT%"):
                our_final_pct = info.get("our_projected_final_pct")
                opp_final_pct = info.get("opp_projected_final_pct")
                if our_final_pct is not None and opp_final_pct is not None:
                    pct_gap = our_final_pct - opp_final_pct
                    if pct_gap > 0.015:
                        risk = "SAFE"
                    elif pct_gap < -0.015:
                        risk = "DANGER"
                    else:
                        risk = "CLOSE"
                else:
                    if status == "WIN" and abs(gap) > 0.02:
                        risk = "SAFE"
                    elif status == "LOSS" and abs(gap) > 0.02:
                        risk = "DANGER"
                    else:
                        risk = "CLOSE"
            else:
                projected_final_gap = (ours + our_proj) - (theirs + opp_proj)
                count_threshold = max(8, max_games * 1.5)
                if projected_final_gap > count_threshold:
                    risk = "SAFE"
                elif projected_final_gap < -count_threshold:
                    risk = "DANGER"
                else:
                    risk = "CLOSE"

            gap_str = f"+{gap}" if gap > 0 else str(gap)
            our_naive = info.get("our_projected_remaining_naive", our_proj)
            if cat not in ("FG%", "FT%") and our_naive and our_naive != our_proj:
                lines.append(
                    f"  {cat}: You={ours} Opp={theirs} (gap={gap_str}, {status}) "
                    f"| proj_remaining: You={our_proj} (slot-capped, naive={our_naive}) Opp={opp_proj} → {risk}"
                )
            else:
                lines.append(
                    f"  {cat}: You={ours} Opp={theirs} (gap={gap_str}, {status}) "
                    f"| proj_remaining: You={our_proj} Opp={opp_proj} → {risk}"
                )
            if cat in ("FG%", "FT%"):
                our_final_pct = info.get("our_projected_final_pct")
                opp_final_pct = info.get("opp_projected_final_pct")
                if our_final_pct is not None and opp_final_pct is not None:
                    our_vol = info.get("our_projected_remaining_volume", {})
                    opp_vol = info.get("opp_projected_remaining_volume", {})
                    lines.append(
                        f"    Projected final: You={our_final_pct:.3f} Opp={opp_final_pct:.3f} "
                        f"(remaining volume: You={our_vol}, Opp={opp_vol})"
                    )

        our_pct = detail.get("our_pct_projections", {})
        opp_pct = detail.get("opp_pct_projections", {})
        fg_info = detail["categories"].get("FG%", {})
        ft_info = detail["categories"].get("FT%", {})

        lines.append("")
        lines.append("PERCENTAGE IMPACT SUMMARY:")

        for pct_cat, info_d, made_key, att_key in [
            ("FG%", fg_info, "FGM", "FGA"),
            ("FT%", ft_info, "FTM", "FTA"),
        ]:
            curr_ours = info_d.get("our_total", 0)
            curr_theirs = info_d.get("opp_total", 0)
            curr_gap = curr_ours - curr_theirs
            our_final = info_d.get("our_projected_final_pct")
            opp_final = info_d.get("opp_projected_final_pct")
            if our_final is not None and opp_final is not None:
                proj_gap = our_final - opp_final
                risk_label = "SAFE" if proj_gap > 0.015 else ("DANGER" if proj_gap < -0.015 else "CLOSE")
                lines.append(
                    f"  {pct_cat}: Current {curr_ours:.3f} vs {curr_theirs:.3f} ({curr_gap:+.3f}) "
                    f"→ Projected final {our_final:.3f} vs {opp_final:.3f} ({proj_gap:+.3f}) [{risk_label}]"
                )
            else:
                lines.append(f"  {pct_cat}: Current {curr_ours:.3f} vs {curr_theirs:.3f} ({curr_gap:+.3f})")

            pct_key = "fg_pct" if pct_cat == "FG%" else "ft_pct"
            att_label = "FGA" if pct_cat == "FG%" else "FTA"
            proj_att_key = f"proj_{att_label.lower()}"

            our_vols = our_pct.get("player_volumes", [])
            if our_vols:
                top_notes = []
                for pv in our_vols[:3]:
                    if pv.get(proj_att_key, 0) > 0:
                        pct_val = pv.get(pct_key, 0)
                        threshold = 0.47 if pct_cat == "FG%" else 0.80
                        low_thresh = 0.43 if pct_cat == "FG%" else 0.70
                        impact = "helps" if pct_val > threshold else ("hurts" if pct_val < low_thresh else "neutral")
                        top_notes.append(f"{pv['name']} ({pv[proj_att_key]:.0f} {att_label}, .{int(pct_val*1000):03d} — {impact})")
                if top_notes:
                    lines.append(f"    Your top {att_label}: {', '.join(top_notes)}")

            opp_vols = opp_pct.get("player_volumes", [])
            if opp_vols:
                opp_notes = []
                for pv in opp_vols[:3]:
                    if pv.get(proj_att_key, 0) > 0:
                        pct_val = pv.get(pct_key, 0)
                        threshold = 0.47 if pct_cat == "FG%" else 0.80
                        low_thresh = 0.43 if pct_cat == "FG%" else 0.70
                        impact = "helps" if pct_val > threshold else ("hurts" if pct_val < low_thresh else "neutral")
                        opp_notes.append(f"{pv['name']} ({pv[proj_att_key]:.0f} {att_label}, .{int(pct_val*1000):03d} — {impact})")
                if opp_notes:
                    lines.append(f"    Opp top {att_label}: {', '.join(opp_notes)}")

            our_remaining_vol = our_pct.get(f"proj_remaining_{att_label.lower()}", 0)
            opp_remaining_vol = opp_pct.get(f"proj_remaining_{att_label.lower()}", 0)
            lines.append(f"    Volume: You={our_remaining_vol:.0f} proj {att_label} remaining, Opp={opp_remaining_vol:.0f}")

        slot_budget = detail.get("slot_budget", {})
        slot_plan = detail.get("slot_plan", {})
        player_missed = detail.get("player_missed_starts", {})

        if slot_budget:
            lines.append("")
            lines.append("SLOT BUDGET:")
            lines.append(
                f"  {slot_budget.get('total_cap', 36)} game cap: "
                f"{slot_budget.get('starts_used', 0)} starts used, "
                f"{slot_budget.get('starts_remaining', 0)} remaining "
                f"({slot_budget.get('slots_per_day', 8)} slots/day)"
            )

        if slot_plan:
            lines.append("")
            lines.append("SLOT PLAN (projected optimal allocation):")
            from datetime import datetime as _dt
            for day_iso in sorted(slot_plan.keys()):
                day_data = slot_plan[day_iso]
                avail = day_data.get("available_count", 0)
                used = day_data.get("slots_used_today", 0)
                benched = day_data.get("benched", [])
                try:
                    day_label = _dt.strptime(day_iso, "%Y-%m-%d").strftime("%a %-m/%-d")
                except ValueError:
                    day_label = day_iso
                if benched:
                    lines.append(f"  {day_label}: {avail} players available, {used} starting → Bench: {', '.join(benched)}")
                elif avail > 0:
                    lines.append(f"  {day_label}: {avail} players available, all starting")
                else:
                    lines.append(f"  {day_label}: no players with games")

            if player_missed:
                lines.append("")
                missed_parts = [f"{name} ({count} missed)" for name, count in sorted(player_missed.items(), key=lambda x: -x[1])]
                lines.append(f"  Players projected to miss starts: {', '.join(missed_parts)}")

        tz = ZoneInfo(tool_context.config.timezone)
        today_iso = datetime.now(tz).date().isoformat()
        today_plan = slot_plan.get(today_iso, {})
        today_starters = set(today_plan.get("starters", []))
        today_benched = set(today_plan.get("benched", []))
        today_has_game = today_starters | today_benched

        lines.append("")
        lines.append("Your roster (active, with games remaining):")
        for p in detail.get("our_roster") or []:
            if p.get("games_remaining_this_week", 0) <= 0:
                continue
            slot = str(p.get("slot", ""))
            if slot in ("BE", "Bench", "IR", "12", "13"):
                continue
            injury = f" [{p.get('injury_status')}]" if p.get("injury_status") else ""
            p_name = p["name"]
            if p_name in today_starters:
                game_tag = " [GAME TODAY]"
            elif p_name in today_benched:
                game_tag = " [GAME TODAY - benched in slot plan]"
            else:
                game_tag = " [no game today]"
            stats = p.get("stats") or {}
            stat_parts = [f"{k}={v}" for k, v in sorted(stats.items()) if v]
            lines.append(
                f"  {p_name} ({p['pro_team']}) {p.get('games_remaining_this_week', 0)} games left{game_tag}{injury} | {', '.join(stat_parts)}"
            )

        lines.append("")
        lines.append("Opponent roster (active, with games remaining):")
        for p in detail.get("opp_roster") or []:
            if p.get("games_remaining_this_week", 0) <= 0:
                continue
            slot = str(p.get("slot", ""))
            if slot in ("BE", "Bench", "IR", "12", "13"):
                continue
            injury = f" [{p.get('injury_status')}]" if p.get("injury_status") else ""
            stats = p.get("stats") or {}
            stat_parts = [f"{k}={v}" for k, v in sorted(stats.items()) if v]
            lines.append(
                f"  {p['name']} ({p['pro_team']}) {p.get('games_remaining_this_week', 0)} games left{injury} | {', '.join(stat_parts)}"
            )

        COUNTING_CATS = ["PTS", "REB", "AST", "STL", "BLK", "3PM", "TO"]

        def _compute_drivers(roster: List[Dict[str, Any]], label: str) -> List[str]:
            driver_lines: List[str] = []
            driver_lines.append(f"\nCategory drivers ({label}):")
            for cat in COUNTING_CATS:
                contributions = []
                total = 0.0
                for p in roster:
                    if str(p.get("slot", "")) in ("BE", "Bench", "IR", "12", "13"):
                        continue
                    injury = p.get("injury_status") or ""
                    if injury in ("OUT", "SUSPENSION"):
                        continue
                    games = p.get("games_remaining_this_week", 0)
                    if games <= 0:
                        continue
                    avg = (p.get("stats") or {}).get(cat, 0.0)
                    proj = avg * games
                    if proj > 0 or (cat == "TO" and proj > 0):
                        contributions.append((p.get("name", ""), proj))
                        total += proj
                if total > 0:
                    contributions.sort(key=lambda x: x[1], reverse=True)
                    top = contributions[:3]
                    parts = [f"{name} ({pct:.0f}%)" for name, val in top for pct in [val / total * 100]]
                    driver_lines.append(f"  {cat}: {', '.join(parts)}")
            pct_proj = detail.get("our_pct_projections" if "your" in label.lower() else "opp_pct_projections", {})
            volumes = pct_proj.get("player_volumes", [])
            if volumes:
                fg_notes = []
                for pv in volumes[:3]:
                    if pv["proj_fga"] > 0:
                        fg_pct = pv["fg_pct"]
                        impact = "helps" if fg_pct > 0.47 else "hurts" if fg_pct < 0.43 else "neutral"
                        fg_notes.append(f"{pv['name']} ({pv['proj_fga']:.0f} FGA, .{int(fg_pct*1000):03d} FG% — {impact})")
                if fg_notes:
                    driver_lines.append(f"  FG% volume: {', '.join(fg_notes)}")
                ft_notes = []
                for pv in volumes[:3]:
                    if pv["proj_fta"] > 0:
                        ft_pct = pv["ft_pct"]
                        impact = "helps" if ft_pct > 0.80 else "hurts" if ft_pct < 0.70 else "neutral"
                        ft_notes.append(f"{pv['name']} ({pv['proj_fta']:.0f} FTA, .{int(ft_pct*1000):03d} FT% — {impact})")
                if ft_notes:
                    driver_lines.append(f"  FT% volume: {', '.join(ft_notes)}")
            return driver_lines

        lines.extend(_compute_drivers(detail.get("our_roster") or [], "your team"))
        lines.extend(_compute_drivers(detail.get("opp_roster") or [], "opponent"))

        return "\n".join(lines)
    except Exception as exc:
        logger.exception("get_matchup_detail failed")
        return f"get_matchup_detail failed: {exc}"


async def tool_get_standings(tool_context: ToolContext, _arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    try:
        standings = tool_context.espn.get_standings()
        if not standings:
            return "Could not fetch standings."
        lines = ["League standings (W-L, rank):"]
        for t in standings:
            lines.append(f"  #{t.standing} {t.name}: {t.wins}-{t.losses}")
        return "\n".join(lines)
    except Exception as exc:
        logger.exception("get_standings failed")
        return f"get_standings failed: {exc}"


async def tool_get_free_agents(tool_context: ToolContext, arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    size_raw = arguments.get("size", 50)
    try:
        size = max(1, min(int(size_raw), 100)) if size_raw is not None else 50
    except (TypeError, ValueError):
        size = 50
    try:
        agents = await asyncio.to_thread(tool_context.espn.get_free_agents, size)
        if not agents:
            return "No free agents found."
        lines: List[str] = []
        for a in agents:
            stats_str = ", ".join(f"{k}={v}" for k, v in sorted(a.stats_2026.items())) if a.stats_2026 else "no stats"
            status_label = "FA" if a.status == "FREEAGENT" else "WAIVERS"
            injury = f" [{a.injury_status}]" if a.injury_status else ""
            lines.append(
                f"id={a.player_id} {a.name} ({a.pro_team}, {a.position}){injury} {status_label} "
                f"games_left={a.games_remaining_this_week} | {stats_str}"
            )
        return "\n".join(lines)
    except Exception as exc:
        logger.exception("get_free_agents failed")
        return f"get_free_agents failed: {exc}"


async def tool_add_player(tool_context: ToolContext, arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    add_id = arguments.get("add_player_id")
    drop_id = arguments.get("drop_player_id")
    if add_id is None:
        return "add_player_id is required."
    if drop_id is None:
        return "drop_player_id is required."
    try:
        add_player_id = int(add_id)
        drop_player_id = int(drop_id)
    except (TypeError, ValueError):
        return "add_player_id and drop_player_id must be integers."
    tx_type = str(arguments.get("transaction_type", "FREEAGENT") or "FREEAGENT").upper()
    if tx_type not in ("FREEAGENT", "WAIVER"):
        return "transaction_type must be FREEAGENT or WAIVER."
    try:
        ok = await asyncio.to_thread(
            lambda: tool_context.espn.add_player(
                add_player_id, drop_player_id, transaction_type=tx_type
            )
        )
        if ok:
            return f"Added player {add_player_id} and dropped {drop_player_id}."
        return "add_player returned false; ESPN API may have rejected the request."
    except Exception as exc:
        logger.exception("add_player failed")
        return f"add_player failed: {exc}"


async def tool_drop_player(tool_context: ToolContext, arguments: Dict[str, Any]) -> str:
    if tool_context.espn is None:
        return ESPN_NOT_CONFIGURED
    pid = arguments.get("player_id")
    if pid is None:
        return "player_id is required."
    try:
        player_id = int(pid)
    except (TypeError, ValueError):
        return "player_id must be an integer."
    try:
        ok = await asyncio.to_thread(tool_context.espn.drop_player, player_id)
        if ok:
            return f"Dropped player {player_id}."
        return "drop_player returned false; ESPN API may have rejected the request."
    except Exception as exc:
        logger.exception("drop_player failed")
        return f"drop_player failed: {exc}"


async def tool_set_espn_cookies(tool_context: ToolContext, arguments: Dict[str, Any]) -> str:
    espn_s2 = str(arguments.get("espn_s2") or "").strip()
    swid_raw = str(arguments.get("swid") or arguments.get("ESPN_SWID") or "").strip()
    if not espn_s2:
        return "espn_s2 is required. User should paste the espn_s2 cookie value from DevTools > Application > Cookies > fantasy.espn.com."
    if not swid_raw:
        return "swid is required. User should paste the SWID cookie value (with or without curly braces)."
    swid = swid_raw if swid_raw.startswith("{") else f"{{{swid_raw}}}"
    try:
        save_espn_auth(espn_s2=espn_s2, swid=swid)
        return (
            "ESPN cookies saved. ESPN tools will use them on your next message. "
            "Try your ESPN request again (e.g. get_roster, get_matchup_status)."
        )
    except Exception as exc:
        logger.exception("set_espn_cookies failed")
        return f"Failed to save ESPN cookies: {exc}"


async def tool_record_feedback_lesson(tool_context: ToolContext, arguments: Dict[str, Any]) -> str:
    lesson = str(arguments.get("lesson", "") or "").strip()
    if not lesson:
        return "lesson is required."
    mistake_summary = str(arguments.get("mistake_summary", "") or "").strip()
    path = _agent_guidance_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        today = datetime.now(ZoneInfo(tool_context.config.timezone)).strftime("%Y-%m-%d")
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        block = f"\n## {today}\n"
        if mistake_summary:
            block += f"**What went wrong:** {mistake_summary}\n"
        block += f"**Prevention:** {lesson}\n"
        path.write_text(existing + block, encoding="utf-8")
        return "Recorded feedback lesson. It will be shown to you in future sessions."
    except Exception as exc:
        logger.exception("record_feedback_lesson failed")
        return f"record_feedback_lesson failed: {exc}"


async def tool_clear_conversation(tool_context: ToolContext, _arguments: Dict[str, Any]) -> str:
    if tool_context.session_store is None or not tool_context.chat_id:
        return "Conversation state is not available for this request."
    tool_context.session_store.clear_session(tool_context.chat_id)
    return "Conversation history cleared."


async def tool_get_current_time(tool_context: ToolContext, _arguments: Dict[str, Any]) -> str:
    now = datetime.now(ZoneInfo(tool_context.config.timezone))
    return (
        f"Current time: {now.strftime('%Y-%m-%d %H:%M:%S')} "
        f"({tool_context.config.timezone}, {now.strftime('%A')})"
    )


# --- Tool specs ---

TOOL_SPECS: Tuple[ToolSpec, ...] = (
    ToolSpec(
        name="get_roster",
        description="Get fantasy roster with injury status, eligible slots, and game time. Optional date for future rosters.",
        input_schema={
            "type": "object",
            "properties": {"date": {"type": "string", "description": "Optional date in YYYY-MM-DD format (e.g. tomorrow). Defaults to today."}},
        },
        handler=tool_get_roster,
    ),
    ToolSpec(
        name="get_schedule",
        description="Get today's NBA games filtered to your players' teams. Optional date in YYYY-MM-DD.",
        input_schema={
            "type": "object",
            "properties": {"date": {"type": "string", "description": "Optional date in YYYY-MM-DD format."}},
        },
        handler=tool_get_schedule,
    ),
    ToolSpec(
        name="get_player_status",
        description="Get current injury/status for a single player (ACTIVE/OUT/Q/D).",
        input_schema={
            "type": "object",
            "properties": {"player_id": {"type": "integer"}},
            "required": ["player_id"],
        },
        handler=tool_get_player_status,
    ),
    ToolSpec(
        name="set_lineup",
        description="Apply lineup moves. Each move: {playerId, lineupSlotId}. Slots: PG=0,SG=1,SF=2,PF=3,C=4,G=5,F=6,UTIL=11,BE=12,IR=13.",
        input_schema={
            "type": "object",
            "properties": {
                "moves": {
                    "type": "array",
                    "items": {"type": "object", "properties": {"playerId": {"type": "integer"}, "lineupSlotId": {"type": "integer"}}},
                }
            },
            "required": ["moves"],
        },
        handler=tool_set_lineup,
    ),
    ToolSpec(
        name="schedule_pregame_check",
        description="Schedule a pre-game status check 30 min before tip. Adds DateTrigger job.",
        input_schema={
            "type": "object",
            "properties": {
                "player_id": {"type": "integer"},
                "player_name": {"type": "string"},
                "team_abbrev": {"type": "string"},
                "game_time": {"type": "string", "description": "ISO datetime of game tip."},
                "opponent": {"type": "string"},
            },
            "required": ["player_id", "game_time"],
        },
        handler=tool_schedule_pregame_check,
    ),
    ToolSpec(
        name="send_notification",
        description="Send a Telegram message to all allowed chat IDs. Keep messages under 3000 characters. Use short headers and bullet points.",
        input_schema={
            "type": "object",
            "properties": {"message": {"type": "string"}},
            "required": ["message"],
        },
        handler=tool_send_notification,
    ),
    ToolSpec(
        name="read_fantasy_context",
        description="Read fantasy_context.md (matchup notes, preferences).",
        input_schema={"type": "object", "properties": {}},
        handler=tool_read_fantasy_context,
    ),
    ToolSpec(
        name="write_fantasy_context",
        description="Write content to fantasy_context.md. Optionally update a specific section while preserving others.",
        input_schema={
            "type": "object",
            "properties": {
                "content": {"type": "string"},
                "section": {
                    "type": "string",
                    "description": "Named section to update (e.g., 'matchup_strategy', 'waiver_notes', 'lineup_notes', 'matchup_final'). Only this section is replaced; others preserved. Omit for full overwrite.",
                },
            },
            "required": ["content"],
        },
        handler=tool_write_fantasy_context,
    ),
    ToolSpec(
        name="get_season_stats",
        description="Get season per-game averages for a team across all 9 H2H categories. Defaults to my team.",
        input_schema={
            "type": "object",
            "properties": {"team_id": {"type": "string", "description": "Optional team ID. Omit for my team."}},
        },
        handler=tool_get_season_stats,
    ),
    ToolSpec(
        name="get_weekly_schedule",
        description="Get game counts per day for my players this week.",
        input_schema={"type": "object", "properties": {}},
        handler=tool_get_weekly_schedule,
    ),
    ToolSpec(
        name="get_matchup_status",
        description="Get current live category score for active matchup (e.g. '5-3 in your favor').",
        input_schema={"type": "object", "properties": {}},
        handler=tool_get_matchup_status,
    ),
    ToolSpec(
        name="get_opponent_team_id",
        description="Get the opponent's team ID and name for the current matchup week.",
        input_schema={"type": "object", "properties": {}},
        handler=tool_get_opponent_team_id,
    ),
    ToolSpec(
        name="get_next_opponent",
        description="Get next week's matchup opponent (team name and ID). Call after matchup ends to preview upcoming opponent.",
        input_schema={"type": "object", "properties": {}},
        handler=tool_get_next_opponent,
    ),
    ToolSpec(
        name="get_opponent_roster",
        description=(
            "Get any team's roster with per-player 9-cat per-game averages and games remaining this week. "
            "Defaults to the current matchup opponent if no team_id provided."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "team_id": {"type": "string", "description": "Optional team ID. Omit to auto-detect current opponent."},
            },
        },
        handler=tool_get_opponent_roster,
    ),
    ToolSpec(
        name="get_matchup_detail",
        description=(
            "Get comprehensive matchup breakdown: per-category current totals with gap, "
            "both rosters with per-player averages and games remaining, "
            "projected remaining stats on both sides, and SAFE/CLOSE/DANGER risk per category."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "period_offset": {
                    "type": "integer",
                    "description": (
                        "Offset from currentMatchupPeriod. Pass -1 to retrieve last week's "
                        "final result (use on Monday when currentMatchupPeriod has already "
                        "advanced to the new week). Defaults to 0 (current week)."
                    ),
                }
            },
        },
        handler=tool_get_matchup_detail,
    ),
    ToolSpec(
        name="get_standings",
        description="Get league standings with W-L and rank.",
        input_schema={"type": "object", "properties": {}},
        handler=tool_get_standings,
    ),
    ToolSpec(
        name="get_free_agents",
        description="Get available free agents and waiver wire players with per-game stats, positions, games remaining this week. Indicates FA vs WAIVERS.",
        input_schema={
            "type": "object",
            "properties": {
                "size": {"type": "integer", "description": "Optional. Max players to return (default 50)."},
            },
        },
        handler=tool_get_free_agents,
    ),
    ToolSpec(
        name="add_player",
        description="Add a player and drop another. Use for free agent adds or waiver claims.",
        input_schema={
            "type": "object",
            "properties": {
                "add_player_id": {"type": "integer", "description": "Player ID to add."},
                "drop_player_id": {"type": "integer", "description": "Player ID to drop."},
                "transaction_type": {
                    "type": "string",
                    "enum": ["FREEAGENT", "WAIVER"],
                    "description": "FREEAGENT for immediate add, WAIVER for waiver claim.",
                },
            },
            "required": ["add_player_id", "drop_player_id"],
        },
        handler=tool_add_player,
    ),
    ToolSpec(
        name="drop_player",
        description="Drop a rostered player without adding anyone.",
        input_schema={
            "type": "object",
            "properties": {"player_id": {"type": "integer"}},
            "required": ["player_id"],
        },
        handler=tool_drop_player,
    ),
    ToolSpec(
        name="set_espn_cookies",
        description=(
            "Save espn_s2 and SWID cookies from browser DevTools when ESPN auth expires. "
            "Use when the user pastes these values from fantasy.espn.com cookies."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "espn_s2": {"type": "string", "description": "The espn_s2 cookie value from DevTools."},
                "swid": {"type": "string", "description": "The SWID cookie value, with or without curly braces."},
            },
            "required": ["espn_s2", "swid"],
        },
        handler=tool_set_espn_cookies,
    ),
    ToolSpec(
        name="record_feedback_lesson",
        description="Record a lesson from user feedback so you avoid repeating the same mistake. Use when the user points out an error and asks how to prevent it.",
        input_schema={
            "type": "object",
            "properties": {
                "lesson": {
                    "type": "string",
                    "description": "Concise, actionable rule to prevent the mistake. Write in second person.",
                },
                "mistake_summary": {
                    "type": "string",
                    "description": "Brief description of what went wrong.",
                },
            },
            "required": ["lesson"],
        },
        handler=tool_record_feedback_lesson,
    ),
    ToolSpec(
        name="clear_conversation",
        description="Clear stored conversation history for this chat.",
        input_schema={"type": "object", "properties": {}},
        handler=tool_clear_conversation,
    ),
    ToolSpec(
        name="get_current_time",
        description="Get current date and time in the configured timezone.",
        input_schema={"type": "object", "properties": {}},
        handler=tool_get_current_time,
    ),
)

TOOL_MAP = {spec.name: spec for spec in TOOL_SPECS}


def anthropic_tools() -> List[Dict[str, Any]]:
    return [
        {
            "name": spec.name,
            "description": spec.description,
            "input_schema": spec.input_schema,
        }
        for spec in TOOL_SPECS
    ]


async def execute_tool(name: str, arguments: Dict[str, Any], tool_context: ToolContext) -> str:
    spec = TOOL_MAP.get(name)
    if not spec:
        return f"Unknown tool: {name}"

    try:
        logger.info("Executing tool: %s", name)
        return await spec.handler(tool_context, arguments)
    except Exception as exc:
        logger.exception("Tool execution failed for %s", name)
        return f"Tool {name} failed: {exc}"
