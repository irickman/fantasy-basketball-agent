"""ESPN Fantasy Basketball client with read primitives (espn-api) and write primitives (POST)."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote

import requests

# Browser-like User-Agent — some APIs throttle or block generic clients
ESPN_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

logger = logging.getLogger(__name__)

# Slot IDs: PG=0, SG=1, SF=2, PF=3, C=4, G=5, F=6, UTIL=11, BE=12, IR=13
SLOT_ID_TO_NAME = {0: "PG", 1: "SG", 2: "SF", 3: "PF", 4: "C", 5: "G", 6: "F", 11: "UTIL", 12: "BE", 13: "IR"}
H2H_CATEGORIES = ["FG%", "FT%", "3PM", "REB", "AST", "STL", "BLK", "TO", "PTS"]

# ESPN proTeamId -> abbreviation mapping
_PRO_TEAM_ID_TO_ABBREV = {
    1: "ATL", 2: "BOS", 3: "NOP", 4: "CHI", 5: "CLE",
    6: "DAL", 7: "DEN", 8: "DET", 9: "GSW", 10: "HOU",
    11: "IND", 12: "LAC", 13: "LAL", 14: "MIA", 15: "MIL",
    16: "MIN", 17: "BKN", 18: "NYK", 19: "ORL", 20: "PHI",
    21: "PHO", 22: "POR", 23: "SAC", 24: "SAS", 25: "OKC",
    26: "UTA", 27: "WAS", 28: "TOR", 29: "MEM", 30: "CHA",
}
LOWER_IS_BETTER = {"TO"}
PERCENTAGE_CATS = {"FG%", "FT%"}

# espn_api proTeam → ESPN scoreboard shortName normalization
_TEAM_ABBREV_ALIASES = {
    "GSW": "GS", "GS": "GSW",
    "NYK": "NY", "NY": "NYK",
    "NOP": "NO", "NO": "NOP",
    "PHO": "PHX", "PHX": "PHO",
    "PHL": "PHI", "PHI": "PHL",
    "WAS": "WSH", "WSH": "WAS",
    "SAS": "SA", "SA": "SAS",
}


def _normalize_team_abbrevs(abbrevs: set) -> set:
    """Expand a set of team abbreviations to include known aliases."""
    expanded = set(abbrevs)
    for a in abbrevs:
        alias = _TEAM_ABBREV_ALIASES.get(a)
        if alias:
            expanded.add(alias)
    return expanded


def _get_data_dir() -> Path:
    """Use /data if it exists (e.g. Docker), else project data/."""
    if Path("/data").exists():
        return Path("/data")
    return Path(__file__).resolve().parent.parent / "data"


DATA_DIR = _get_data_dir()
ESPN_AUTH_FILE = DATA_DIR / "espn_auth.json"


def _load_espn_auth_from_file() -> Optional[Dict[str, str]]:
    """Load espn_s2 and swid from /data/espn_auth.json if present."""
    if not ESPN_AUTH_FILE.exists():
        return None
    try:
        data = json.loads(ESPN_AUTH_FILE.read_text())
        espn_s2 = data.get("espn_s2") or data.get("ESPN_S2")
        swid = data.get("swid") or data.get("SWID")
        if espn_s2 and swid:
            return {"espn_s2": espn_s2, "swid": swid}
    except Exception as e:
        logger.warning("Failed to load ESPN auth from file: %s", e)
    return None


@dataclass
class Player:
    """Minimal player representation for tool responses."""

    player_id: int
    name: str
    position: str
    pro_team: str
    slot: str
    injury_status: Optional[str] = None
    eligible_slots: Optional[List[str]] = None


@dataclass
class Team:
    """Minimal team representation for standings."""

    team_id: int
    name: str
    wins: int
    losses: int
    standing: int


@dataclass
class Matchup:
    """Matchup data for current week."""

    home_team: Team
    away_team: Team
    home_score: float
    away_score: float
    week: int


@dataclass
class FreeAgent:
    """Free agent / waiver wire player with 2026 stats and schedule info."""

    player_id: int
    name: str
    position: str
    pro_team: str
    injury_status: Optional[str]
    eligible_slots: Optional[List[str]]
    stats_2026: Dict[str, float]
    games_remaining_this_week: int
    status: str  # "FREEAGENT" or "WAIVERS"


class EspnClient:
    """ESPN Fantasy Basketball client. Uses espn-api for reads, requests for lineup POST."""

    def __init__(
        self,
        league_id: str,
        team_id: str,
        espn_s2: Optional[str],
        swid: Optional[str],
        year: int,
        username: Optional[str] = None,
        password: Optional[str] = None,
    ):
        self.league_id = league_id
        self.team_id = team_id
        self.year = year
        self.username = username
        self.password = password

        # Resolve auth: file first, then constructor args
        file_auth = _load_espn_auth_from_file()
        if file_auth:
            self._espn_s2 = file_auth["espn_s2"]
            self._swid = file_auth["swid"]
        else:
            self._espn_s2 = espn_s2
            self._swid = swid

        if not self._espn_s2 or not self._swid:
            raise ValueError("ESPN auth (espn_s2, swid) required. Set via config or /data/espn_auth.json.")

        self._cookies = self._build_cookies()
        self._base_url = (
            f"https://lm-api-reads.fantasy.espn.com/apis/v3/games/fba/seasons/{year}/segments/0/leagues/{league_id}"
        )
        self._write_url = (
            f"https://lm-api-writes.fantasy.espn.com/apis/v3/games/fba/seasons/{year}/segments/0/leagues/{league_id}"
        )
        self._transactions_url = f"{self._write_url}/transactions"
        self._schedule_cache: Dict[str, List] = {}

        # Instance-level caches with TTLs
        self._league_obj: Any = None
        self._league_obj_ts: float = 0.0
        self._league_obj_ttl: float = 120.0  # 2 minutes

        self._mRoster_data: Optional[Dict[str, Any]] = None
        self._mRoster_ts: float = 0.0
        self._mRoster_ttl: float = 120.0  # 2 minutes

        self._settings_cache: Optional[Dict[str, Any]] = None

    def _build_cookies(self) -> Dict[str, str]:
        """Build the ESPN cookie dict with correct names (espn_s2, SWID) and decoded values."""
        s2 = unquote(self._espn_s2) if self._espn_s2 else ""
        swid = self._swid if self._swid.startswith("{") else f"{{{self._swid}}}"
        return {"espn_s2": s2, "SWID": swid}

    def _refresh_auth(self) -> None:
        """Refresh cookies via espn_auth and update internal state."""
        from .espn_auth import refresh_espn_cookies

        if not self.username or not self.password:
            raise RuntimeError("ESPN_USERNAME and ESPN_PASSWORD required for reauth.")
        refreshed = refresh_espn_cookies(self.username, self.password)
        self._espn_s2 = refreshed["espn_s2"]
        self._swid = refreshed["swid"]
        self._cookies = self._build_cookies()

    def _get_with_reauth(self, url: str, params: Optional[Dict] = None) -> Dict[str, Any]:
        """GET with automatic reauth on 401. Retries on timeout/connection errors."""
        headers = {"User-Agent": ESPN_USER_AGENT}
        last_err: Optional[Exception] = None
        for attempt in range(3):
            try:
                resp = requests.get(
                    url,
                    cookies=self._cookies,
                    params=params or {},
                    headers=headers,
                    timeout=45,
                )
                if resp.status_code == 401:
                    self._refresh_auth()
                    resp = requests.get(
                        url,
                        cookies=self._cookies,
                        params=params or {},
                        headers=headers,
                        timeout=45,
                    )
                resp.raise_for_status()
                try:
                    return resp.json()
                except ValueError as e:
                    logger.warning("ESPN returned non-JSON (status=%s, preview=%s)", resp.status_code, resp.text[:200])
                    raise RuntimeError(f"ESPN API returned invalid response: {resp.status_code}") from e
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
                last_err = e
                if attempt < 2:
                    time.sleep(2 ** attempt)  # 1s, 2s backoff
                else:
                    raise
        if last_err:
            raise last_err
        return {}  # unreachable

    def _post_with_reauth(self, url: str, json_body: Dict[str, Any]) -> requests.Response:
        """POST with automatic reauth on 401."""
        headers = {"Content-Type": "application/json", "User-Agent": ESPN_USER_AGENT}
        resp = requests.post(
            url,
            cookies=self._cookies,
            json=json_body,
            headers=headers,
            timeout=45,
        )
        if resp.status_code == 401:
            self._refresh_auth()
            resp = requests.post(
                url,
                cookies=self._cookies,
                json=json_body,
                headers=headers,
                timeout=45,
            )
        return resp

    def _get_league(self, params: Optional[Dict] = None) -> Dict[str, Any]:
        return self._get_with_reauth(self._base_url, params=params)

    def _get_cached_league(self) -> Any:
        """Return cached League() object, creating a new one if stale."""
        now = time.monotonic()
        if self._league_obj is not None and (now - self._league_obj_ts) < self._league_obj_ttl:
            return self._league_obj
        try:
            from espn_api.basketball import League
        except ImportError:
            raise RuntimeError("espn-api package not installed. Run: pip install espn-api")
        self._league_obj = League(
            league_id=int(self.league_id),
            year=self.year,
            espn_s2=self._espn_s2,
            swid=self._swid.replace("{", "").replace("}", "") if self._swid else None,
        )
        self._league_obj_ts = now
        return self._league_obj

    def _get_mRoster(self) -> Dict[str, Any]:
        """Return cached mRoster data, fetching fresh if stale."""
        now = time.monotonic()
        if self._mRoster_data is not None and (now - self._mRoster_ts) < self._mRoster_ttl:
            return self._mRoster_data
        self._mRoster_data = self._get_league(params={"view": "mRoster"})
        self._mRoster_ts = now
        return self._mRoster_data

    def _get_league_settings(self) -> Dict[str, Any]:
        """Fetch and cache league settings (lineupSlotCounts, matchupPeriods). Cached for season."""
        if self._settings_cache is not None:
            return self._settings_cache
        data = self._get_league(params={"view": "mSettings"})
        settings = data.get("settings") or {}
        roster_settings = settings.get("rosterSettings") or {}
        slot_counts = roster_settings.get("lineupSlotCounts") or {}
        schedule_settings = settings.get("scheduleSettings") or {}
        matchup_periods = schedule_settings.get("matchupPeriods") or {}

        # Active slots: exclude bench (12), IR (13), and any slot with count 0
        INACTIVE_SLOT_IDS = {12, 13}
        active_slots = 0
        for slot_id_str, count in slot_counts.items():
            try:
                slot_id = int(slot_id_str)
            except (TypeError, ValueError):
                continue
            if slot_id not in INACTIVE_SLOT_IDS and count > 0:
                active_slots += count

        self._settings_cache = {
            "slots_per_day": active_slots if active_slots > 0 else 9,
            "matchup_periods": matchup_periods,
            "slot_counts": slot_counts,
        }
        return self._settings_cache

    def _get_matchup_period_days(self, matchup_period_id: int) -> int:
        """Get the number of days in a matchup period from league settings."""
        settings = self._get_league_settings()
        periods = settings.get("matchup_periods") or {}
        # matchupPeriods maps period_id -> list of scoring period IDs
        period_key = str(matchup_period_id)
        scoring_periods = periods.get(period_key) or periods.get(matchup_period_id)
        if scoring_periods and isinstance(scoring_periods, list):
            return len(scoring_periods)
        return 7  # default to 7 if not found

    def _get_team(self) -> Any:
        """Get our team data from league."""
        league = self._get_cached_league()
        for team in league.teams:
            if str(team.team_id) == str(self.team_id):
                return team
        return None

    def get_current_scoring_period_id(self) -> int:
        """Get the current scoring period ID from mRoster."""
        data = self._get_mRoster()
        return data.get("scoringPeriodId", 1)

    def get_roster(self, scoring_period_id: Optional[int] = None) -> List[Player]:
        """Return roster as list of Player dataclasses.

        Args:
            scoring_period_id: If provided, fetch roster for that scoring period
                (e.g., tomorrow). When None, uses espn_api library (current day).
        """
        if scoring_period_id is not None:
            return self._get_roster_for_period(scoring_period_id)

        team = self._get_team()
        if not team:
            return []
        result: List[Player] = []
        for p in getattr(team, "roster", []) or []:
            result.append(
                Player(
                    player_id=getattr(p, "playerId", 0),
                    name=getattr(p, "name", ""),
                    position=getattr(p, "position", ""),
                    pro_team=str(getattr(p, "proTeam", "")),
                    slot=str(getattr(p, "lineupSlot", "")),
                    injury_status=getattr(p, "injuryStatus", None),
                    eligible_slots=getattr(p, "eligibleSlots", None),
                )
            )
        return result

    def _get_roster_for_period(self, scoring_period_id: int) -> List[Player]:
        """Fetch roster for a specific scoring period via raw API."""
        data = self._get_league(params={"view": "mRoster", "scoringPeriodId": scoring_period_id})
        result: List[Player] = []
        for team in data.get("teams", []):
            if str(team.get("id")) != str(self.team_id):
                continue
            for entry in team.get("roster", {}).get("entries", []) or []:
                pool_entry = entry.get("playerPoolEntry") or {}
                player = pool_entry.get("player") or {}
                pid = entry.get("playerId") or player.get("id", 0)
                name = player.get("fullName", "")
                # Position from defaultPositionId
                pos_id = player.get("defaultPositionId", 0)
                POS_MAP = {1: "PG", 2: "SG", 3: "SF", 4: "PF", 5: "C"}
                position = POS_MAP.get(pos_id, "")
                # Pro team
                pro_team_id = player.get("proTeamId", 0)
                pro_team = _PRO_TEAM_ID_TO_ABBREV.get(pro_team_id, "")
                # Slot
                slot_id = entry.get("lineupSlotId", 12)
                slot = SLOT_ID_TO_NAME.get(slot_id, str(slot_id))
                # Injury
                injury = player.get("injuryStatus")
                # Eligible slots
                eligible_slot_ids = player.get("eligibleSlots", [])
                eligible_slots = [SLOT_ID_TO_NAME.get(s, str(s)) for s in eligible_slot_ids if s not in (12, 13)]

                result.append(Player(
                    player_id=pid,
                    name=name,
                    position=position,
                    pro_team=pro_team,
                    slot=slot,
                    injury_status=injury,
                    eligible_slots=eligible_slots if eligible_slots else None,
                ))
        return result

    def get_matchup(self) -> Optional[Matchup]:
        """Get current week matchup for our team. Uses direct ESPN API (no espn_api lib) for reliability."""
        data = self._get_league(params={"view": ["mMatchup", "mTeam", "mStandings"]})
        status = data.get("status") or {}
        current_period = status.get("currentMatchupPeriod", 1)
        schedule = data.get("schedule") or []
        teams_by_id = {t["id"]: t for t in data.get("teams") or []}

        def _team_from_id(tid: int) -> Team:
            t = teams_by_id.get(tid, {})
            name = t.get("name") or ""
            if not name:
                name = f"{t.get('location', '')} {t.get('nickname', '')}".strip() or "?"
            rec = (t.get("record") or {}).get("overall") or {}
            return Team(
                team_id=tid,
                name=name,
                wins=rec.get("wins", 0) or 0,
                losses=rec.get("losses", 0) or 0,
                standing=t.get("playoffSeed", t.get("rank", 0)) or 0,
            )

        def _live_score(h_or_a: Dict[str, Any]) -> float:
            """Category league: wins + ties/2. Points league: totalPoints."""
            cs = (h_or_a or {}).get("cumulativeScore")
            if cs and (cs.get("scoreByStat") or {}):
                wins = float(cs.get("wins", 0) or 0)
                ties = float(cs.get("ties", 0) or 0)
                return wins + ties / 2
            return float((h_or_a or {}).get("totalPoints", 0) or 0)

        for m in schedule:
            if m.get("matchupPeriodId") != current_period:
                continue
            home_data = m.get("home") or {}
            away_data = m.get("away") or {}
            home_id = home_data.get("teamId")
            away_id = away_data.get("teamId")
            if str(home_id) != str(self.team_id) and str(away_id) != str(self.team_id):
                continue
            home_score = _live_score(home_data)
            away_score = _live_score(away_data)
            return Matchup(
                home_team=_team_from_id(home_id) if home_id else Team(0, "", 0, 0, 0),
                away_team=_team_from_id(away_id) if away_id else Team(0, "", 0, 0, 0),
                home_score=home_score,
                away_score=away_score,
                week=current_period,
            )
        return None

    def get_schedule(self, target_date: Optional[date] = None) -> List[Dict[str, Any]]:
        """Get NBA games for a date. Uses ESPN scoreboard API. Results are cached per-date."""
        d = target_date or date.today()
        cache_key = d.isoformat()
        if cache_key in self._schedule_cache:
            return self._schedule_cache[cache_key]
        url = f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={d.strftime('%Y%m%d')}"
        try:
            resp = requests.get(url, headers={"User-Agent": ESPN_USER_AGENT}, timeout=15)
            resp.raise_for_status()
            data = resp.json()
            events = data.get("events", [])
            result = [
                {
                    "id": e.get("id"),
                    "name": e.get("name"),
                    "date": e.get("date"),
                    "shortName": e.get("shortName"),
                }
                for e in events
            ]
            self._schedule_cache[cache_key] = result
            return result
        except Exception as e:
            logger.warning("Failed to fetch NBA schedule: %s", e)
            return []

    def _games_remaining_for_team(self, team_abbrev: str, reference_date: Optional[date] = None) -> int:
        """Count NBA games for team from reference_date through Sunday of that week."""
        d = reference_date or date.today()
        week_end = d + timedelta(days=6 - d.weekday())
        count = 0
        current = d
        while current <= week_end:
            for evt in self.get_schedule(current):
                short = (evt.get("shortName") or evt.get("name") or "").replace("@", " ").replace("vs", " ").split()
                teams = [t.strip() for t in short if len(t.strip()) >= 2 and t.strip().isalpha()]
                if team_abbrev in teams or _TEAM_ABBREV_ALIASES.get(team_abbrev, "") in teams:
                    count += 1
                    break
            current += timedelta(days=1)
        return count

    def _games_played_for_team(self, team_abbrev: str, reference_date: Optional[date] = None) -> int:
        """Count NBA games a team has played from Monday through yesterday of the current week."""
        d = reference_date or date.today()
        week_start = d - timedelta(days=d.weekday())  # Monday
        yesterday = d - timedelta(days=1)
        if yesterday < week_start:
            return 0
        count = 0
        current = week_start
        while current <= yesterday:
            for evt in self.get_schedule(current):
                short = (evt.get("shortName") or evt.get("name") or "").replace("@", " ").replace("vs", " ").split()
                teams = [t.strip() for t in short if len(t.strip()) >= 2 and t.strip().isalpha()]
                if team_abbrev in teams or _TEAM_ABBREV_ALIASES.get(team_abbrev, "") in teams:
                    count += 1
                    break
            current += timedelta(days=1)
        return count

    def get_free_agents(self, size: int = 50) -> List[FreeAgent]:
        """Get free agents with 2026 per-game stats, positions, games remaining, and waiver/FA status."""
        league = self._get_cached_league()
        fa_list = league.free_agents(size=size)
        result: List[FreeAgent] = []
        for p in fa_list:
            acq = getattr(p, "acquisitionType", None)
            if acq in (1, "1", "FREEAGENT", "FA"):
                status = "FREEAGENT"
            elif acq in (2, "2", "WAIVERS", "WAV", "WAIVER"):
                status = "WAIVERS"
            else:
                status = str(acq) if acq else "FREEAGENT"
            stats: Dict[str, float] = {}
            if hasattr(p, "nine_cat_averages"):
                try:
                    stats = dict(getattr(p, "nine_cat_averages") or {})
                except Exception:
                    pass
            pro_team = str(getattr(p, "proTeam", "") or "")
            games_remaining = self._games_remaining_for_team(pro_team) if pro_team else 0
            result.append(
                FreeAgent(
                    player_id=getattr(p, "playerId", 0),
                    name=getattr(p, "name", ""),
                    position=getattr(p, "position", ""),
                    pro_team=pro_team,
                    injury_status=getattr(p, "injuryStatus", None),
                    eligible_slots=getattr(p, "eligibleSlots", None),
                    stats_2026=stats,
                    games_remaining_this_week=games_remaining,
                    status=status,
                )
            )
        return result

    def get_player_status(self, player_id: int) -> str:
        """Get injury/status for a player. Returns ACTIVE/OUT/Q/D etc."""
        team = self._get_team()
        if not team:
            return "UNKNOWN"
        for p in getattr(team, "roster", []) or []:
            pid = getattr(p, "playerId", None)
            if pid == player_id:
                return str(getattr(p, "injuryStatus", "ACTIVE") or "ACTIVE")
        # Could also check free agents
        return "NOT_ON_ROSTER"

    def get_standings(self) -> List[Team]:
        """Get league standings."""
        league = self._get_cached_league()
        standings = league.standings()
        return [
            Team(
                team_id=getattr(t, "team_id", 0),
                name=getattr(t, "team_name", ""),
                wins=getattr(t, "wins", 0),
                losses=getattr(t, "losses", 0),
                standing=getattr(t, "final_standing", 0) or getattr(t, "standing", 0),
            )
            for t in standings
        ]

    def get_season_stats(self, team_id: Optional[str] = None) -> Dict[str, Any]:
        """Get 2026 season per-game averages for a team across all 9 H2H categories. Defaults to our team."""
        tid = team_id or self.team_id
        league = self._get_cached_league()
        team = league.get_team_data(int(tid))
        if not team:
            return {}
        result: Dict[str, Any] = {
            "team_id": str(tid),
            "team_name": getattr(team, "team_name", ""),
            "categories": {},
        }
        stats = getattr(team, "stats", None) or {}
        gp = stats.get("GP") or stats.get("42") or 1
        try:
            gp = float(gp) if gp else 1
        except (TypeError, ValueError):
            gp = 1
        for cat in H2H_CATEGORIES:
            raw = stats.get(cat)
            if raw is not None and gp > 0:
                try:
                    result["categories"][cat] = round(float(raw) / gp, 2)
                except (TypeError, ValueError):
                    result["categories"][cat] = float(raw)
            else:
                result["categories"][cat] = 0
        return result

    def get_weekly_schedule(self) -> Dict[str, int]:
        """Get game counts per day for my players this week. Uses get_schedule for each day of current scoring period."""
        roster = self.get_roster()
        our_pro_teams = {p.pro_team for p in roster if p.pro_team}
        if not our_pro_teams:
            return {}
        our_pro_teams_expanded = _normalize_team_abbrevs(our_pro_teams)
        week_start = date.today() - timedelta(days=date.today().weekday())
        week_end = week_start + timedelta(days=6)
        result: Dict[str, int] = {}
        for offset in range(7):
            d = week_start + timedelta(days=offset)
            schedule = self.get_schedule(d)
            count = 0
            for evt in schedule:
                short = evt.get("shortName") or evt.get("name") or ""
                parts = short.replace("@", " ").replace("vs", " ").replace("VS", " ").split()
                teams_playing = {p.strip() for p in parts if len(p.strip()) >= 2 and p.strip().isalpha()}
                if our_pro_teams_expanded & teams_playing:
                    for pt in our_pro_teams_expanded & teams_playing:
                        count += sum(1 for p in roster if p.pro_team == pt or _TEAM_ABBREV_ALIASES.get(p.pro_team, "") == pt)
            result[d.isoformat()] = count
        return result

    def get_matchup_status(self) -> str:
        """Get current live category score for active matchup (e.g. '5-3 in your favor')."""
        matchup = self.get_matchup()
        if not matchup:
            return "No active matchup found."
        home_wins = int(round(matchup.home_score))
        away_wins = int(round(matchup.away_score))
        we_are_home = str(matchup.home_team.team_id) == str(self.team_id)
        our_wins = home_wins if we_are_home else away_wins
        their_wins = away_wins if we_are_home else home_wins
        if our_wins > their_wins:
            return f"{our_wins}-{their_wins} in your favor"
        if their_wins > our_wins:
            return f"{their_wins}-{our_wins} in opponent's favor"
        return f"{our_wins}-{our_wins} tied"

    def get_next_opponent(self) -> Optional[Dict[str, Any]]:
        """Get next week's matchup opponent (team name and ID)."""
        league = self._get_cached_league()
        try:
            from datetime import datetime
            current_period = league.currentMatchupPeriod
            # On Monday, ESPN has already advanced currentMatchupPeriod to the new week.
            # That IS the upcoming week — no +1 needed. On other days, +1 gets next week.
            is_monday = datetime.now().weekday() == 0
            target_period = current_period if is_monday else current_period + 1
            for matchup in league.scoreboard(matchupPeriod=target_period):
                home_id = getattr(matchup.home_team, "team_id", None)
                away_id = getattr(matchup.away_team, "team_id", None)
                if str(home_id) == str(self.team_id):
                    opp = matchup.away_team
                    return {"team_id": opp.team_id, "team_name": getattr(opp, "team_name", str(opp))}
                if str(away_id) == str(self.team_id):
                    opp = matchup.home_team
                    return {"team_id": opp.team_id, "team_name": getattr(opp, "team_name", str(opp))}
        except Exception:
            logger.warning("get_next_opponent failed", exc_info=True)
        return None

    def get_opponent_team_id(self) -> Optional[Dict[str, Any]]:
        """Get the opponent's team ID and name for the current matchup period."""
        matchup = self.get_matchup()
        if not matchup:
            return None
        we_are_home = str(matchup.home_team.team_id) == str(self.team_id)
        opp = matchup.away_team if we_are_home else matchup.home_team
        return {"team_id": opp.team_id, "team_name": opp.name}

    def get_team_roster(self, team_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get any team's roster with per-player 9-cat averages and games remaining this week.

        Each entry: {player_id, name, position, pro_team, slot, injury_status,
                     eligible_slots, stats (dict of 9-cat per-game avgs),
                     games_remaining_this_week}
        """
        tid = int(team_id) if team_id else int(self.team_id)
        league = self._get_cached_league()
        target_team = None
        for t in league.teams:
            if t.team_id == tid:
                target_team = t
                break
        if not target_team:
            return []


        result: List[Dict[str, Any]] = []
        for p in getattr(target_team, "roster", []) or []:
            pro_team = str(getattr(p, "proTeam", "") or "")
            games_remaining = self._games_remaining_for_team(pro_team) if pro_team else 0
            games_played = self._games_played_for_team(pro_team) if pro_team else 0

            # Extract per-game averages — mirror get_free_agents pattern
            stats: Dict[str, float] = {}
            if hasattr(p, "nine_cat_averages"):
                try:
                    stats = dict(getattr(p, "nine_cat_averages") or {})
                    # Also pull FGM/FGA/FTM/FTA from raw stats for percentage projections
                    if hasattr(p, "stats"):
                        raw_stats = getattr(p, "stats", None) or {}
                        avg_dict = (
                            raw_stats.get(f"{self.year}_avg")
                            or raw_stats.get("avg")
                            or raw_stats.get("00")
                            or raw_stats.get("0")
                            or {}
                        )
                        if isinstance(avg_dict, dict):
                            for vcat in ("FGM", "FGA", "FTM", "FTA"):
                                v = avg_dict.get(vcat)
                                if v is not None and vcat not in stats:
                                    try:
                                        stats[vcat] = round(float(v), 2)
                                    except (TypeError, ValueError):
                                        pass
                except Exception:
                    pass
            if not stats:
                # Fallback: inspect p.stats which espn_api keys by scoring period
                raw_stats = getattr(p, "stats", None) or {}
                # Try common key formats for season averages
                avg_dict = (
                    raw_stats.get(f"{self.year}_avg")
                    or raw_stats.get("avg")
                    or raw_stats.get("00")
                    or raw_stats.get("0")
                    or {}
                )
                if isinstance(avg_dict, dict):
                    for cat in H2H_CATEGORIES:
                        v = avg_dict.get(cat)
                        if v is not None:
                            try:
                                stats[cat] = round(float(v), 2)
                            except (TypeError, ValueError):
                                pass
                    # Also extract FGM/FGA/FTM/FTA for percentage projections
                    for vcat in ("FGM", "FGA", "FTM", "FTA"):
                        v = avg_dict.get(vcat)
                        if v is not None and vcat not in stats:
                            try:
                                stats[vcat] = round(float(v), 2)
                            except (TypeError, ValueError):
                                pass
            if not stats:
                logger.warning("No stats found for player %s (type=%s, attrs=%s)",
                               getattr(p, "name", "?"),
                               type(p).__name__,
                               [a for a in dir(p) if not a.startswith("_") and "stat" in a.lower()])

            result.append({
                "player_id": getattr(p, "playerId", 0),
                "name": getattr(p, "name", ""),
                "position": getattr(p, "position", ""),
                "pro_team": pro_team,
                "slot": str(getattr(p, "lineupSlot", "")),
                "injury_status": getattr(p, "injuryStatus", None),
                "eligible_slots": getattr(p, "eligibleSlots", None),
                "stats": stats,
                "games_remaining_this_week": games_remaining,
                "games_played_this_week": games_played,
            })
        return result

    def _compute_slot_plan(
        self,
        roster: List[Dict[str, Any]],
        total_cap: Optional[int] = None,
        matchup_period_id: Optional[int] = None,
        matchup_end_date: Optional[date] = None,
    ) -> Dict[str, Any]:
        """Compute day-by-day optimal slot allocation for our roster.

        Args:
            total_cap: Override for total starts cap. Computed dynamically if None.
            matchup_period_id: Current matchup period ID for computing period length.
            matchup_end_date: End date of matchup period. Falls back to Sunday if not provided.

        Returns:
            {
                "total_cap": int,
                "starts_used": int,
                "starts_remaining": int,
                "slots_per_day": int,
                "slot_plan": {date_iso: {"starters": [...], "benched": [...], "slots_used_today": int}},
                "slot_congestion_days": [date_iso, ...],
                "player_missed_starts": {name: count},
            }
        """
        BENCH_SLOTS = {"BE", "Bench", "IR", "12", "13"}

        # Dynamic slot count from league settings
        settings = self._get_league_settings()
        SLOTS_PER_DAY = settings["slots_per_day"]

        # Dynamic total_cap from matchup period length
        if total_cap is None:
            if matchup_period_id is not None:
                period_days = self._get_matchup_period_days(matchup_period_id)
            else:
                period_days = 7
            total_cap = SLOTS_PER_DAY * period_days

        # Count starts already used this week
        starts_used = sum(
            p.get("games_played_this_week", 0)
            for p in roster
            if str(p.get("slot", "")) not in BENCH_SLOTS
        )
        starts_remaining = max(0, total_cap - starts_used)

        # Determine remaining days: today through end of matchup period
        today = date.today()
        week_end = matchup_end_date or (today + timedelta(days=6 - today.weekday()))
        remaining_days = []
        current = today
        while current <= week_end:
            remaining_days.append(current)
            current += timedelta(days=1)

        # Build active player list (non-bench, non-OUT)
        active_players = []
        for p in roster:
            if str(p.get("slot", "")) in BENCH_SLOTS:
                continue
            injury = p.get("injury_status") or ""
            if injury in ("OUT", "SUSPENSION"):
                continue
            active_players.append(p)

        # Compute a simple "value score" for each player: sum of counting stat averages
        COUNTING_CATS = ["PTS", "REB", "AST", "STL", "BLK", "3PM"]

        def _player_value(p: Dict[str, Any]) -> float:
            stats = p.get("stats") or {}
            val = sum(stats.get(cat, 0.0) for cat in COUNTING_CATS)
            # Subtract TO (lower is better, so high TO reduces value)
            val -= stats.get("TO", 0.0)
            return val

        slot_plan: Dict[str, Dict[str, Any]] = {}
        congestion_days: List[str] = []
        player_missed_starts: Dict[str, int] = {}
        budget = starts_remaining

        for day in remaining_days:
            day_iso = day.isoformat()
            schedule = self.get_schedule(day)
            # Find which teams play today
            teams_playing: set = set()
            for evt in schedule:
                short = (evt.get("shortName") or evt.get("name") or "").replace("@", " ").replace("vs", " ").split()
                for t in short:
                    t = t.strip()
                    if len(t) >= 2 and t.isalpha():
                        teams_playing.add(t)

            # Find players with games today
            available = []
            for p in active_players:
                pro_team = p.get("pro_team", "")
                has_game = (
                    pro_team in teams_playing
                    or _TEAM_ABBREV_ALIASES.get(pro_team, "") in teams_playing
                )
                if has_game:
                    available.append(p)

            # Sort by value (descending)
            available.sort(key=_player_value, reverse=True)

            slots_today = min(SLOTS_PER_DAY, budget, len(available))
            starters = available[:slots_today]
            benched = available[slots_today:]

            for p in benched:
                name = p.get("name", "Unknown")
                player_missed_starts[name] = player_missed_starts.get(name, 0) + 1

            slot_plan[day_iso] = {
                "starters": [p.get("name", "") for p in starters],
                "benched": [p.get("name", "") for p in benched],
                "slots_used_today": slots_today,
                "available_count": len(available),
            }

            if len(available) > SLOTS_PER_DAY:
                congestion_days.append(day_iso)

            budget -= slots_today

        return {
            "total_cap": total_cap,
            "starts_used": starts_used,
            "starts_remaining": starts_remaining,
            "slots_per_day": SLOTS_PER_DAY,
            "slot_plan": slot_plan,
            "slot_congestion_days": congestion_days,
            "player_missed_starts": player_missed_starts,
        }

    def get_matchup_detail(self, period_offset: int = 0) -> Optional[Dict[str, Any]]:
        """Get detailed per-category matchup breakdown with both rosters' projected remaining output.

        Returns dict with:
          - week, our_team, opp_team (id + name)
          - categories: per-cat {our_total, opp_total, gap, status (WIN/LOSS/TIE)}
          - our_roster / opp_roster: per-player stats + games remaining
          - our_total_games_remaining, opp_total_games_remaining
          - per-category projected_remaining for both sides

        Args:
          period_offset: offset from currentMatchupPeriod. Pass -1 to retrieve last week's
            final result (use on Monday when currentMatchupPeriod has already advanced to the new week).
        """
        # Clear schedule cache for fresh data each matchup detail call
        self._schedule_cache.clear()

        # 1. Get per-category live scores from raw API
        data = self._get_league(params={"view": ["mMatchup", "mMatchupScore", "mTeam", "mStandings"]})
        status_block = data.get("status") or {}
        current_period = status_block.get("currentMatchupPeriod", 1)
        target_period = current_period + period_offset
        schedule = data.get("schedule") or []
        teams_by_id = {t["id"]: t for t in data.get("teams") or []}

        # ESPN uses integer stat IDs
        STAT_ID_TO_CAT = {
            0: "PTS", 1: "BLK", 2: "STL", 3: "AST",
            6: "REB", 11: "TO", 17: "3PM",
            19: "FG%", 20: "FT%",
        }

        matchup_entry = None
        for m in schedule:
            if m.get("matchupPeriodId") != target_period:
                continue
            home_data = m.get("home") or {}
            away_data = m.get("away") or {}
            home_id = home_data.get("teamId")
            away_id = away_data.get("teamId")
            if str(home_id) == str(self.team_id) or str(away_id) == str(self.team_id):
                matchup_entry = m
                break

        if not matchup_entry:
            return None

        home_data = matchup_entry.get("home") or {}
        away_data = matchup_entry.get("away") or {}
        home_id = home_data.get("teamId")
        away_id = away_data.get("teamId")
        we_are_home = str(home_id) == str(self.team_id)
        our_data = home_data if we_are_home else away_data
        opp_data = away_data if we_are_home else home_data
        opp_id = away_id if we_are_home else home_id

        # Extract per-category totals
        def _extract_cat_totals(side_data: Dict[str, Any]) -> Dict[str, float]:
            cs = (side_data or {}).get("cumulativeScore") or {}
            by_stat = cs.get("scoreByStat") or {}
            totals: Dict[str, float] = {}
            for stat_id_int, cat_name in STAT_ID_TO_CAT.items():
                entry = by_stat.get(str(stat_id_int)) or by_stat.get(stat_id_int) or {}
                score = entry.get("score")
                if score is None:
                    score = entry.get("result")
                if score is not None:
                    try:
                        totals[cat_name] = round(float(score), 4)
                    except (TypeError, ValueError):
                        totals[cat_name] = 0.0
                else:
                    logger.warning("Stat %s (id=%d) not found in scoreByStat", cat_name, stat_id_int)
                    totals[cat_name] = 0.0
            return totals

        our_totals = _extract_cat_totals(our_data)
        opp_totals = _extract_cat_totals(opp_data)

        # Extract ESPN's authoritative matchup-level W-L-T counts
        our_cs = (our_data.get("cumulativeScore") or {})
        opp_cs = (opp_data.get("cumulativeScore") or {})
        espn_our_wins = int(our_cs.get("wins", 0) or 0)
        espn_our_ties = int(our_cs.get("ties", 0) or 0)

        # Also extract FGM/FGA/FTM/FTA from cumulativeScore for percentage projections
        VOLUME_STAT_IDS = {13: "FGM", 14: "FGA", 15: "FTM", 16: "FTA"}

        def _extract_volume_totals(side_data: Dict[str, Any]) -> Dict[str, float]:
            cs = (side_data or {}).get("cumulativeScore") or {}
            by_stat = cs.get("scoreByStat") or {}
            totals: Dict[str, float] = {}
            for stat_id_int, cat_name in VOLUME_STAT_IDS.items():
                entry = by_stat.get(str(stat_id_int)) or by_stat.get(stat_id_int) or {}
                score = entry.get("score")
                if score is None:
                    score = entry.get("result")
                if score is not None:
                    try:
                        totals[cat_name] = round(float(score), 2)
                    except (TypeError, ValueError):
                        totals[cat_name] = 0.0
                else:
                    totals[cat_name] = 0.0
            return totals

        our_volume_totals = _extract_volume_totals(our_data)
        opp_volume_totals = _extract_volume_totals(opp_data)

        # Build per-category summary
        categories: Dict[str, Dict[str, Any]] = {}
        for cat in H2H_CATEGORIES:
            ours = our_totals.get(cat, 0.0)
            theirs = opp_totals.get(cat, 0.0)
            gap = round(ours - theirs, 4)
            # For TO, lower is better
            if cat in LOWER_IS_BETTER:
                cat_status = "WIN" if ours < theirs else ("LOSS" if ours > theirs else "TIE")
            elif cat in PERCENTAGE_CATS:
                cat_status = "WIN" if ours > theirs else ("LOSS" if ours < theirs else "TIE")
            else:
                cat_status = "WIN" if ours > theirs else ("LOSS" if ours < theirs else "TIE")
            categories[cat] = {
                "our_total": ours,
                "opp_total": theirs,
                "gap": gap,
                "status": cat_status,
            }

        # 2. Get both rosters with per-player stats + games remaining
        our_roster = self.get_team_roster(str(self.team_id))
        opp_roster = self.get_team_roster(str(opp_id))

        # Count total remaining player-games for active (non-bench, non-IR) players
        BENCH_SLOTS = {"BE", "Bench", "IR", "12", "13"}

        def _total_remaining(roster: List[Dict[str, Any]]) -> int:
            return sum(
                p.get("games_remaining_this_week", 0)
                for p in roster
                if str(p.get("slot", "")) not in BENCH_SLOTS
            )

        our_remaining = _total_remaining(our_roster)
        opp_remaining = _total_remaining(opp_roster)

        # 3. Compute slot budget and plan for our roster
        # Compute matchup end date from settings
        matchup_end = None
        settings = self._get_league_settings()
        mp = settings.get("matchup_periods") or {}
        period_scoring_ids = mp.get(str(target_period)) or mp.get(target_period)
        if period_scoring_ids and isinstance(period_scoring_ids, list):
            # Scoring period IDs are 1-indexed day numbers from season start
            # Use period length to compute end date from today
            period_days = len(period_scoring_ids)
            today = date.today()
            # The last day is today + (remaining days in period)
            day_of_week = today.weekday()  # 0=Mon
            matchup_end = today + timedelta(days=period_days - 1 - day_of_week) if period_days > day_of_week else None

        slot_budget = self._compute_slot_plan(
            our_roster,
            matchup_period_id=target_period,
            matchup_end_date=matchup_end,
        )
        slot_plan = slot_budget["slot_plan"]

        # Build set of (player_name, date) pairs that are allocated starts
        slot_allocated_starts: Dict[str, int] = {}  # player_name -> allocated start count
        for day_iso, day_plan in slot_plan.items():
            for name in day_plan.get("starters", []):
                slot_allocated_starts[name] = slot_allocated_starts.get(name, 0) + 1

        # 3a. Compute per-category projected remaining for both sides
        def _project_remaining(
            roster: List[Dict[str, Any]],
            allocated_starts: Optional[Dict[str, int]] = None,
        ) -> Dict[str, float]:
            proj: Dict[str, float] = {cat: 0.0 for cat in H2H_CATEGORIES}
            for p in roster:
                if str(p.get("slot", "")) in BENCH_SLOTS:
                    continue
                injury = p.get("injury_status") or ""
                if injury in ("OUT", "SUSPENSION"):
                    continue
                # Use slot-capped games if allocated_starts provided
                if allocated_starts is not None:
                    games = allocated_starts.get(p.get("name", ""), 0)
                else:
                    games = p.get("games_remaining_this_week", 0)
                if games <= 0:
                    continue
                player_stats = p.get("stats") or {}
                for cat in H2H_CATEGORIES:
                    avg = player_stats.get(cat, 0.0)
                    if avg and cat not in PERCENTAGE_CATS:
                        proj[cat] += round(avg * games, 2)
            return proj

        # 3b. Compute volume-weighted FG%/FT% projections
        def _project_percentages(
            roster: List[Dict[str, Any]],
            current_totals: Dict[str, float],
            allocated_starts: Optional[Dict[str, int]] = None,
        ) -> Dict[str, Any]:
            """Project final FG%/FT% using per-player volume and current matchup totals."""
            proj_fgm = 0.0
            proj_fga = 0.0
            proj_ftm = 0.0
            proj_fta = 0.0
            player_volumes: List[Dict[str, Any]] = []

            for p in roster:
                if str(p.get("slot", "")) in BENCH_SLOTS:
                    continue
                injury = p.get("injury_status") or ""
                if injury in ("OUT", "SUSPENSION"):
                    continue
                # Use slot-capped games if allocated_starts provided
                if allocated_starts is not None:
                    games = allocated_starts.get(p.get("name", ""), 0)
                else:
                    games = p.get("games_remaining_this_week", 0)
                if games <= 0:
                    continue
                player_stats = p.get("stats") or {}
                discount = 0.5 if injury in ("QUESTIONABLE", "Q", "DAY_TO_DAY", "DTD", "D") else 1.0

                fgm = player_stats.get("FGM", 0.0) * games * discount
                fga = player_stats.get("FGA", 0.0) * games * discount
                ftm = player_stats.get("FTM", 0.0) * games * discount
                fta = player_stats.get("FTA", 0.0) * games * discount

                proj_fgm += fgm
                proj_fga += fga
                proj_ftm += ftm
                proj_fta += fta

                if fga > 0 or fta > 0:
                    fg_pct = player_stats.get("FG%", 0.0)
                    ft_pct = player_stats.get("FT%", 0.0)
                    player_volumes.append({
                        "name": p.get("name", ""),
                        "proj_fgm": round(fgm, 1),
                        "proj_fga": round(fga, 1),
                        "proj_ftm": round(ftm, 1),
                        "proj_fta": round(fta, 1),
                        "fg_pct": round(fg_pct, 3) if fg_pct else 0.0,
                        "ft_pct": round(ft_pct, 3) if ft_pct else 0.0,
                    })

            result: Dict[str, Any] = {
                "proj_remaining_fgm": round(proj_fgm, 1),
                "proj_remaining_fga": round(proj_fga, 1),
                "proj_remaining_ftm": round(proj_ftm, 1),
                "proj_remaining_fta": round(proj_fta, 1),
                "player_volumes": sorted(player_volumes, key=lambda x: x["proj_fga"], reverse=True),
            }

            return result

        # Slot-capped projections for our roster, naive for opponent
        our_pct_proj = _project_percentages(our_roster, our_totals, allocated_starts=slot_allocated_starts)
        opp_pct_proj = _project_percentages(opp_roster, opp_totals)

        our_projected = _project_remaining(our_roster, allocated_starts=slot_allocated_starts)
        opp_projected = _project_remaining(opp_roster)

        # Also compute naive (uncapped) projections for our roster for comparison
        our_projected_naive = _project_remaining(our_roster)

        # Add projected remaining to each category (slot-capped for ours, naive for opponent)
        for cat in H2H_CATEGORIES:
            categories[cat]["our_projected_remaining"] = round(our_projected.get(cat, 0.0), 2)
            categories[cat]["our_projected_remaining_naive"] = round(our_projected_naive.get(cat, 0.0), 2)
            categories[cat]["opp_projected_remaining"] = round(opp_projected.get(cat, 0.0), 2)

        # Add percentage projection data to FG% and FT% categories
        for pct_cat, made_key, att_key in [("FG%", "FGM", "FGA"), ("FT%", "FTM", "FTA")]:
            if pct_cat in categories:
                our_curr_made = our_volume_totals.get(made_key, 0.0)
                our_curr_att = our_volume_totals.get(att_key, 0.0)
                opp_curr_made = opp_volume_totals.get(made_key, 0.0)
                opp_curr_att = opp_volume_totals.get(att_key, 0.0)

                our_proj_made = our_pct_proj.get(f"proj_remaining_{made_key.lower()}", 0.0)
                our_proj_att = our_pct_proj.get(f"proj_remaining_{att_key.lower()}", 0.0)
                opp_proj_made = opp_pct_proj.get(f"proj_remaining_{made_key.lower()}", 0.0)
                opp_proj_att = opp_pct_proj.get(f"proj_remaining_{att_key.lower()}", 0.0)

                our_final_att = our_curr_att + our_proj_att
                opp_final_att = opp_curr_att + opp_proj_att

                our_final_pct = ((our_curr_made + our_proj_made) / our_final_att) if our_final_att > 0 else 0.0
                opp_final_pct = ((opp_curr_made + opp_proj_made) / opp_final_att) if opp_final_att > 0 else 0.0

                categories[pct_cat]["our_projected_final_pct"] = round(our_final_pct, 4)
                categories[pct_cat]["opp_projected_final_pct"] = round(opp_final_pct, 4)
                categories[pct_cat]["our_projected_remaining_volume"] = {
                    made_key: our_proj_made, att_key: our_proj_att
                }
                categories[pct_cat]["opp_projected_remaining_volume"] = {
                    made_key: opp_proj_made, att_key: opp_proj_att
                }

        # Team name lookups
        our_team_info = teams_by_id.get(int(self.team_id)) or {}
        opp_team_info = teams_by_id.get(int(opp_id)) or {}
        our_team_name = our_team_info.get("name") or f"{our_team_info.get('location', '')} {our_team_info.get('nickname', '')}".strip() or "My Team"
        opp_team_name = opp_team_info.get("name") or f"{opp_team_info.get('location', '')} {opp_team_info.get('nickname', '')}".strip() or "Opponent"

        # Detect whether matchup has started (any nonzero stat total)
        matchup_started = any(v != 0.0 for v in our_totals.values()) or any(v != 0.0 for v in opp_totals.values())

        return {
            "week": target_period,
            "our_team": {"team_id": int(self.team_id), "team_name": our_team_name},
            "opp_team": {"team_id": int(opp_id), "team_name": opp_team_name},
            "categories": categories,
            "our_roster": our_roster,
            "opp_roster": opp_roster,
            "our_total_games_remaining": our_remaining,
            "opp_total_games_remaining": opp_remaining,
            "our_pct_projections": our_pct_proj,
            "opp_pct_projections": opp_pct_proj,
            "our_volume_totals": our_volume_totals,
            "opp_volume_totals": opp_volume_totals,
            "espn_score": {"our_wins": espn_our_wins, "our_ties": espn_our_ties},
            "matchup_started": matchup_started,
            "slot_budget": {
                "total_cap": slot_budget["total_cap"],
                "starts_used": slot_budget["starts_used"],
                "starts_remaining": slot_budget["starts_remaining"],
                "slots_per_day": slot_budget["slots_per_day"],
            },
            "slot_plan": slot_budget["slot_plan"],
            "slot_congestion_days": slot_budget["slot_congestion_days"],
            "player_missed_starts": slot_budget["player_missed_starts"],
        }

    def set_lineup(self, moves: List[Dict[str, Any]], scoring_period_id: Optional[int] = None) -> bool:
        """Apply lineup moves. Each move: {player_id, to_slot} or {playerId, lineupSlotId}.

        Args:
            scoring_period_id: Optional scoring period for setting future lineups.
        """
        data = self._get_mRoster()
        scoring_period = scoring_period_id or data.get("scoringPeriodId", data.get("currentScoringPeriod", {}).get("id", 1))

        # Build full slot map from single mRoster call
        player_slot_map = self._build_slot_map_from_mRoster(data)

        items: List[Dict[str, Any]] = []
        for move in moves:
            pid = move.get("player_id") or move.get("playerId")
            to_slot = move.get("to_slot") or move.get("toLineupSlotId") or move.get("lineupSlotId")
            if pid is not None and to_slot is not None:
                pid = int(pid)
                from_slot = player_slot_map.get(pid, 12)
                items.append({
                    "playerId": pid,
                    "type": "LINEUP",
                    "fromLineupSlotId": from_slot,
                    "toLineupSlotId": int(to_slot),
                })

        if not items:
            return False

        member_id = self._swid if self._swid.startswith("{") else f"{{{self._swid}}}"
        body: Dict[str, Any] = {
            "isLeagueManager": False,
            "teamId": int(self.team_id),
            "type": "ROSTER",
            "memberId": member_id,
            "scoringPeriodId": scoring_period,
            "executionType": "EXECUTE",
            "items": items,
        }

        resp = self._post_with_reauth(self._transactions_url, body)
        if not resp.ok:
            error_detail = resp.text[:500]
            try:
                details = resp.json().get("details", [])
                if details:
                    error_detail = details[0].get("message", error_detail)
            except Exception:
                pass
            raise RuntimeError(f"ESPN rejected lineup change: {error_detail}")
        return True

    def _build_slot_map_from_mRoster(self, data: Optional[Dict[str, Any]] = None) -> Dict[int, int]:
        """Build player_id -> lineupSlotId map from mRoster data."""
        if data is None:
            data = self._get_mRoster()
        slot_map: Dict[int, int] = {}
        for team in data.get("teams", []):
            if str(team.get("id")) != str(self.team_id):
                continue
            for entry in team.get("roster", {}).get("entries", []) or []:
                pid = entry.get("playerId") or (
                    entry.get("playerPoolEntry", {}) or {}
                ).get("player", {}).get("id")
                slot = entry.get("lineupSlotId")
                if pid is not None and slot is not None:
                    slot_map[int(pid)] = int(slot)
        return slot_map

    def _slot_id_for_player(self, player_id: int) -> int:
        """Get lineup slot ID for a rostered player. Returns 12 (bench) if not found."""
        slot_map = self._build_slot_map_from_mRoster()
        return slot_map.get(player_id, 12)

    def add_player(
        self,
        add_id: int,
        drop_id: int,
        transaction_type: str = "FREEAGENT",
    ) -> bool:
        """Add player and drop another. transaction_type: FREEAGENT or WAIVER."""
        data = self._get_league(params={"view": "mRoster"})
        scoring_period = data.get("scoringPeriodId", data.get("currentScoringPeriod", {}).get("id", 1))
        slot = self._slot_id_for_player(drop_id)

        tx_type = "WAIVER" if str(transaction_type).upper() == "WAIVER" else "FREEAGENT"
        body: Dict[str, Any] = {
            "type": tx_type,
            "scoringPeriodId": scoring_period,
            "bidAmount": 0,
            "priority": 0,
            "rosterForCurrentScoringPeriod": {"entries": []},
            "items": [
                {"playerId": add_id, "type": "ADD", "lineupSlotId": slot},
                {"playerId": drop_id, "type": "DROP", "lineupSlotId": slot},
            ],
        }
        if tx_type == "WAIVER":
            body["executionType"] = "EXECUTE"
        resp = self._post_with_reauth(self._transactions_url, body)
        if not resp.ok:
            logger.warning("add_player failed: %s %s", resp.status_code, resp.text)
            return False
        return True

    def drop_player(self, player_id: int) -> bool:
        """Drop a rostered player without adding anyone."""
        slot = self._slot_id_for_player(player_id)
        data = self._get_league(params={"view": "mRoster"})
        scoring_period = data.get("scoringPeriodId", data.get("currentScoringPeriod", {}).get("id", 1))

        body: Dict[str, Any] = {
            "type": "DROP",
            "scoringPeriodId": scoring_period,
            "items": [{"playerId": player_id, "type": "DROP", "lineupSlotId": slot}],
        }
        resp = self._post_with_reauth(self._transactions_url, body)
        if not resp.ok:
            logger.warning("drop_player failed: %s %s", resp.status_code, resp.text)
            return False
        return True

    def refresh_auth(self) -> None:
        """Explicitly refresh auth (e.g. from tool)."""
        self._refresh_auth()
