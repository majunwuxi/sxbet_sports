from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.sports_api import FOOTBALL_COMPETITIONS, selected_competitions, sx_event_url, sx_league_filter


def test_football_options_and_saved_settings():
    assert len(FOOTBALL_COMPETITIONS) == 21
    assert selected_competitions(None) == list(FOOTBALL_COMPETITIONS)
    for value in (None, [], ["epl", "uel"]):
        assert selected_competitions(SimpleNamespace(competition_ids=value)) == value


def test_sx_competition_filter():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE leagues (id TEXT, external_id TEXT, name TEXT, provider TEXT, sport TEXT)")
        conn.exec_driver_sql("INSERT INTO leagues VALUES (printf('%032x', ?), ?, ?, 'sxbet', 'football')", [
            (1, "237", "Netherlands Eredivisie"), (2, "1330", "Eredivisie"),
            (3, "1573", "AFC Asian Cup"), (4, "new", "AFC Champions League Elite"),
            (5, "29", "English Premier League"), (6, "10352", "UEFA Champions League Winner"),
        ])
    with Session(engine) as db:
        assert {x.int for x in db.scalars(sx_league_filter(["eredivisie", "acle"]))} == {1, 2, 4}
        assert {x.int for x in db.scalars(sx_league_filter(FOOTBALL_COMPETITIONS))} == {1, 2, 4, 5}
        assert not list(db.scalars(sx_league_filter([])))


def test_sx_event_urls():
    game = SimpleNamespace(provider="sxbet", sport="football", external_id="L21315724")
    league = SimpleNamespace(name="English Premier League", name_zh="英超")
    assert sx_event_url(game, league) == "https://sx.bet/soccer/english-premier-league/event/L21315724/1X2"
    game.sport, game.external_id = "nba", "L21371850"
    assert sx_event_url(game, SimpleNamespace(name="NBA")) == "https://sx.bet/basketball/nba/event/L21371850/game-lines"
    game.provider = "other"
    assert sx_event_url(game, league) is None
