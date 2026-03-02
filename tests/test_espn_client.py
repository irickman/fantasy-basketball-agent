"""Comprehensive tests for app.espn_client.EspnClient."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from app.espn_client import EspnClient, FreeAgent, Matchup, Player, Team


@pytest.fixture
def client():
    """Build an EspnClient with fake auth, skipping file-based auth loading."""
    with patch("app.espn_client._load_espn_auth_from_file", return_value=None):
        return EspnClient(
            league_id="123",
            team_id="1",
            espn_s2="fake_s2",
            swid="{FAKE-SWID}",
            year=2026,
        )


def _mock_player(name="Player A", player_id=101, position="PG", pro_team="LAL",
                 lineup_slot="PG", injury_status=None, eligible_slots=None,
                 stats=None, avg_stats=None, acquisition_type="FREEAGENT",
                 nine_cat_averages=None):
    p = SimpleNamespace(
        playerId=player_id,
        name=name,
        position=position,
        proTeam=pro_team,
        lineupSlot=lineup_slot,
        injuryStatus=injury_status,
        eligibleSlots=eligible_slots or ["PG", "G", "UTIL"],
        stats=stats or {},
        avg_stats=avg_stats,
        acquisitionType=acquisition_type,
    )
    if nine_cat_averages is not None:
        p.nine_cat_averages = nine_cat_averages
    return p


def _mock_team(team_id=1, team_name="My Team", wins=10, losses=5,
               final_standing=3, roster=None):
    t = SimpleNamespace(
        team_id=team_id,
        team_name=team_name,
        wins=wins,
        losses=losses,
        final_standing=final_standing,
        roster=roster or [],
    )
    return t


def test_get_season_stats_returns_per_game_averages(client):
    mock_team = SimpleNamespace(
        team_name="My Team",
        stats={
            "GP": 10,
            "PTS": 250.0,
            "REB": 100.0,
            "AST": 70.0,
            "STL": 15.0,
            "BLK": 10.0,
            "3PM": 30.0,
            "TO": 25.0,
            "FG%": 4.8,
            "FT%": 8.5,
        },
    )
    mock_league = MagicMock()
    mock_league.get_team_data.return_value = mock_team

    with patch("espn_api.basketball.League", return_value=mock_league):
        result = client.get_season_stats()

    assert result["team_id"] == "1"
    assert result["team_name"] == "My Team"
    cats = result["categories"]
    assert cats["PTS"] == 25.0
    assert cats["REB"] == 10.0
    assert cats["AST"] == 7.0
    assert cats["STL"] == 1.5
    assert cats["BLK"] == 1.0
    assert cats["3PM"] == 3.0
    assert cats["TO"] == 2.5


def test_get_standings_sorted_by_wins(client):
    teams = [
        _mock_team(team_id=1, team_name="Team A", wins=5, losses=10),
        _mock_team(team_id=2, team_name="Team B", wins=12, losses=3),
        _mock_team(team_id=3, team_name="Team C", wins=8, losses=7),
    ]
    mock_league = MagicMock()
    mock_league.standings.return_value = teams

    with patch("espn_api.basketball.League", return_value=mock_league):
        standings = client.get_standings()

    assert len(standings) == 3
    assert standings[0].name == "Team A"
    assert standings[1].name == "Team B"
    assert standings[2].name == "Team C"
    wins = [s.wins for s in standings]
    assert wins == [5, 12, 8]


def test_get_free_agents_returns_stats_and_games_remaining(client):
    fa_player = _mock_player(
        name="FA Guy",
        player_id=200,
        pro_team="BOS",
        acquisition_type="FREEAGENT",
        nine_cat_averages={"PTS": 18.0, "AST": 5.0, "REB": 6.0},
    )
    mock_league = MagicMock()
    mock_league.free_agents.return_value = [fa_player]

    with patch("espn_api.basketball.League", return_value=mock_league), \
         patch.object(client, "_games_remaining_for_team", return_value=3):
        agents = client.get_free_agents(size=10)

    assert len(agents) == 1
    fa = agents[0]
    assert fa.name == "FA Guy"
    assert fa.status == "FREEAGENT"
    assert fa.stats_2026 == {"PTS": 18.0, "AST": 5.0, "REB": 6.0}
    assert fa.games_remaining_this_week == 3


def test_get_weekly_schedule_returns_day_game_counts(client):
    roster_players = [
        Player(player_id=1, name="P1", position="PG", pro_team="LAL", slot="PG"),
        Player(player_id=2, name="P2", position="SG", pro_team="BOS", slot="SG"),
    ]

    def fake_get_schedule(d):
        return [{"shortName": "LAL @ BOS"}]

    with patch.object(client, "get_roster", return_value=roster_players), \
         patch.object(client, "get_schedule", side_effect=fake_get_schedule):
        result = client.get_weekly_schedule()

    assert isinstance(result, dict)
    assert len(result) == 7
    for day_key, count in result.items():
        assert count == 2


def test_set_lineup_sends_correct_post_payload(client):
    mock_league_data = {"scoringPeriodId": 120}

    with patch.object(client, "_get_league", return_value=mock_league_data), \
         patch.object(client, "_slot_id_for_player", return_value=12), \
         patch.object(client, "_post_with_reauth") as mock_post:
        mock_post.return_value = MagicMock(ok=True)
        result = client.set_lineup([{"player_id": 101, "to_slot": 5}])

    assert result is True
    call_args = mock_post.call_args
    url = call_args[0][0]
    body = call_args[0][1]
    assert "transactions" in url
    assert body["type"] == "ROSTER"
    assert body["scoringPeriodId"] == 120
    assert body["isLeagueManager"] is False
    assert body["teamId"] == 1
    assert body["memberId"] == "{FAKE-SWID}"
    assert body["executionType"] == "EXECUTE"
    assert body["items"] == [
        {"playerId": 101, "type": "LINEUP", "fromLineupSlotId": 12, "toLineupSlotId": 5}
    ]


def test_add_player_waiver_sends_correct_transaction_type(client):
    mock_league_data = {"scoringPeriodId": 120}

    with patch.object(client, "_get_league", return_value=mock_league_data), \
         patch.object(client, "_slot_id_for_player", return_value=12), \
         patch.object(client, "_post_with_reauth") as mock_post:
        mock_post.return_value = MagicMock(ok=True)
        result = client.add_player(add_id=200, drop_id=101, transaction_type="WAIVER")

    assert result is True
    body = mock_post.call_args[0][1]
    assert body["type"] == "WAIVER"
    assert body["executionType"] == "EXECUTE"
    assert len(body["items"]) == 2
    add_item = body["items"][0]
    drop_item = body["items"][1]
    assert add_item["playerId"] == 200
    assert add_item["type"] == "ADD"
    assert drop_item["playerId"] == 101
    assert drop_item["type"] == "DROP"


def test_drop_player_sends_drop_payload(client):
    mock_league_data = {"scoringPeriodId": 120}

    with patch.object(client, "_slot_id_for_player", return_value=4), \
         patch.object(client, "_get_league", return_value=mock_league_data), \
         patch.object(client, "_post_with_reauth") as mock_post:
        mock_post.return_value = MagicMock(ok=True)
        result = client.drop_player(player_id=101)

    assert result is True
    body = mock_post.call_args[0][1]
    assert body["type"] == "DROP"
    assert body["items"] == [{"playerId": 101, "type": "DROP", "lineupSlotId": 4}]


def test_get_roster_returns_players_with_injury_status(client):
    roster = [
        _mock_player(name="Healthy Guy", injury_status=None),
        _mock_player(name="Hurt Guy", player_id=102, injury_status="OUT"),
        _mock_player(name="Questionable", player_id=103, injury_status="QUESTIONABLE"),
    ]
    mock_team = _mock_team(roster=roster)

    with patch.object(client, "_get_team", return_value=mock_team):
        result = client.get_roster()

    assert len(result) == 3
    assert result[0].name == "Healthy Guy"
    assert result[0].injury_status is None
    assert result[1].name == "Hurt Guy"
    assert result[1].injury_status == "OUT"
    assert result[2].name == "Questionable"
    assert result[2].injury_status == "QUESTIONABLE"


def test_auth_retry_on_401_refreshes_and_retries(client):
    resp_401 = MagicMock()
    resp_401.status_code = 401

    resp_200 = MagicMock()
    resp_200.status_code = 200
    resp_200.json.return_value = {"teams": []}
    resp_200.raise_for_status.return_value = None

    with patch("app.espn_client.requests.get", side_effect=[resp_401, resp_200]) as mock_get, \
         patch.object(client, "_refresh_auth") as mock_refresh:
        result = client._get_with_reauth("https://example.com/api")

    mock_refresh.assert_called_once()
    assert mock_get.call_count == 2
    assert result == {"teams": []}


def test_get_matchup_detail_handles_missing_stats_gracefully(client):
    league_data = {
        "status": {"currentMatchupPeriod": 18},
        "schedule": [
            {
                "matchupPeriodId": 18,
                "home": {
                    "teamId": 1,
                    "cumulativeScore": {
                        "wins": 5, "ties": 0,
                        "scoreByStat": {},
                    },
                },
                "away": {
                    "teamId": 7,
                    "cumulativeScore": {
                        "wins": 3, "ties": 0,
                        "scoreByStat": {},
                    },
                },
            }
        ],
        "teams": [
            {"id": 1, "name": "My Team", "record": {"overall": {"wins": 10, "losses": 5}}, "playoffSeed": 3},
            {"id": 7, "name": "Rival", "record": {"overall": {"wins": 8, "losses": 7}}, "playoffSeed": 6},
        ],
    }

    empty_roster = [
        {
            "player_id": 101, "name": "No Stats Player", "position": "PG",
            "pro_team": "LAL", "slot": "PG", "injury_status": None,
            "eligible_slots": ["PG"], "stats": {},
            "games_remaining_this_week": 2,
        },
    ]

    with patch.object(client, "_get_league", return_value=league_data), \
         patch.object(client, "get_team_roster", return_value=empty_roster):
        result = client.get_matchup_detail()

    assert result is not None
    assert result["week"] == 18
    assert "PTS" in result["categories"]
    for cat, data in result["categories"].items():
        assert "our_total" in data
        assert "opp_total" in data
