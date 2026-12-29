"""Unit tests for SX Bet market filtering and normalization."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

from backend.sxbet_client import SxBetClient
from backend.sxbet_markets import discover_events, names_match, normalize_market

DEFAULT_USDC = "0x6629ce1cf35cc1329ebb4f63202f3f197b3f050b"


def test_filters_outright_and_the_field():
    raw_outright = {
        "marketHash": "0x" + "11" * 32,
        "type": 274,
        "teamOneName": "Real Madrid",
        "teamTwoName": "The Field",
        "outcomeOneName": "Real Madrid",
        "outcomeTwoName": "The Field",
        "leagueLabel": "UEFA Champions League Winner",
    }
    assert normalize_market(raw_outright, DEFAULT_USDC) is None


def test_filters_half_and_quarter_markets():
    raw_half = {
        "marketHash": "0x" + "22" * 32,
        "type": 2,
        "teamOneName": "Lakers",
        "teamTwoName": "Celtics",
        "outcomeOneName": "Over",
        "outcomeTwoName": "Under",
        "group1": "First Half Total",
        "line": 110.5,
    }
    assert normalize_market(raw_half, DEFAULT_USDC) is None


def test_normalizes_full_game_totals_and_spreads():
    raw_total = {
        "marketHash": "0x" + "33" * 32,
        "type": 2,
        "teamOneName": "Arsenal",
        "teamTwoName": "Chelsea",
        "outcomeOneName": "Over",
        "outcomeTwoName": "Under",
        "line": 2.5,
        "status": "ACTIVE",
        "liveEnabled": True,
    }
    market = normalize_market(raw_total, DEFAULT_USDC)
    assert market is not None
    assert market.category == "totals"
    assert str(market.line) == "2.5"
    assert len(market.outcomes) == 2
    assert market.outcomes[0].is_outcome_one is True
    assert market.outcomes[1].is_outcome_one is False
    assert market.base_token == DEFAULT_USDC


def test_names_match():
    assert names_match(["Manchester United", "Man Utd"], "Manchester United FC")
    assert not names_match(["Arsenal"], "Chelsea")


def test_normalizes_nba_full_game_totals_type_28():
    raw_nba_total = {
        "marketHash": "0x" + "44" * 32,
        "type": 28,
        "teamOneName": "Dallas Mavericks",
        "teamTwoName": "Miami Heat",
        "outcomeOneName": "Over 231.5",
        "outcomeTwoName": "Under 231.5",
        "line": 231.5,
        "group1": "NBA",
        "status": "ACTIVE",
        "liveEnabled": True,
    }
    market = normalize_market(raw_nba_total, DEFAULT_USDC)
    assert market is not None
    assert market.category == "totals"
    assert market.market_type == 28
    assert str(market.line) == "231.5"
    assert market.outcomes[0].label == "Over 231.5"
    assert market.outcomes[1].label == "Under 231.5"


def test_client_get_active_markets_uses_singular_league_id_and_pagination_key():
    client = SxBetClient("https://api.sx.bet")
    mock_request = MagicMock(return_value={"data": {"markets": [], "nextKey": "nk2"}})
    client._request = mock_request  # type: ignore[method-assign]

    data = client.get_active_markets(
        sport_ids=[1],
        league_ids=[1],
        only_main_line=True,
        page_size=100,
        next_key="nk1",
    )
    assert data == {"markets": [], "nextKey": "nk2"}
    mock_request.assert_called_once_with(
        "GET",
        "/markets/active",
        params={
            "pageSize": 100,
            "sportIds": "1",
            "leagueId": "1",
            "onlyMainLine": "true",
            "paginationKey": "nk1",
        },
    )


def test_discover_events_paginates_and_stops_on_repeated_next_key():
    now = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
    gt = int(now.timestamp()) + 3600
    calls: list[tuple[bool, int, str | None]] = []

    class FakeClient:
        def get_active_markets(self, *, sport_ids=None, league_ids=None, only_main_line=False, page_size=50, next_key=None, event_id=None, game_time=None):
            calls.append((only_main_line, page_size, next_key))
            if next_key is None:
                return {
                    "markets": [
                        {
                            "marketHash": "0x" + "aa" * 32,
                            "sportXeventId": "E1",
                            "sportId": 1,
                            "leagueId": 1,
                            "leagueLabel": "NBA",
                            "teamOneName": "Atlanta Hawks",
                            "teamTwoName": "Chicago Bulls",
                            "gameTime": gt,
                            "type": 226,
                            "outcomeOneName": "Atlanta Hawks",
                            "outcomeTwoName": "Chicago Bulls",
                            "status": "ACTIVE",
                        }
                    ],
                    "nextKey": "page2",
                }
            if next_key == "page2":
                return {
                    "markets": [
                        {
                            "marketHash": "0x" + "bb" * 32,
                            "sportXeventId": "E1",
                            "sportId": 1,
                            "leagueId": 1,
                            "leagueLabel": "NBA",
                            "teamOneName": "Atlanta Hawks",
                            "teamTwoName": "Chicago Bulls",
                            "gameTime": gt,
                            "type": 28,
                            "outcomeOneName": "Over 231.5",
                            "outcomeTwoName": "Under 231.5",
                            "line": 231.5,
                            "status": "ACTIVE",
                        }
                    ],
                    "nextKey": "page2",  # repeat should stop loop
                }
            raise AssertionError("should not fetch past repeated nextKey")

    events = discover_events(FakeClient(), "nba", window_start=now, window_hours=24, default_base_token=DEFAULT_USDC)
    assert len(calls) == 2
    assert calls[0] == (True, 100, None)
    assert calls[1] == (True, 100, "page2")
    assert len(events) == 1
    assert len(events[0].markets) == 2
    assert {m.category for m in events[0].markets} == {"moneyline", "totals"}


def test_live_detail_uses_exact_event_and_exposes_taker_prices():
    from datetime import UTC, datetime
    from unittest.mock import Mock

    from backend.live_markets import fetch_live_markets

    client = Mock()
    now = datetime.now(UTC)
    row = dict(marketHash="0x" + "ac"*32, sportXeventId="L21371850", sportId=1, leagueId=1,
               teamOneName="Atlanta Hawks", teamTwoName="Chicago Bulls", type=226,
               outcomeOneName="Atlanta Hawks", outcomeTwoName="Chicago Bulls", gameTime=int(now.timestamp()))
    client.get_active_markets.return_value = {"markets": [row, dict(row, sportXeventId="wrong", marketHash="0x"+"bb"*32)]}
    client.event_taker_books.return_value = {
        row["marketHash"]: {"outcomeTwo": [{"percentageOdds": str(4*10**19), "size": "123"}]}
    }
    data = fetch_live_markets(client, source_id="L21371850", sport="nba", starts_at=now,
                              home="Atlanta Hawks", away="Chicago Bulls", api_key="test")
    assert client.get_active_markets.call_args.kwargs["event_id"] == "L21371850"
    event, = data["events"]
    market, = event["markets"]
    assert market["id"] == row["marketHash"] and market["category"] == "moneyline"
    assert market["accepting_orders"] and not market["closed"]
    assert [o["price"] for o in market["outcomes"]] == [None, "0.4"]


def test_detail_loads_alternate_lines_and_paginated_books():
    from datetime import UTC, datetime

    import httpx

    from backend.live_markets import fetch_live_markets
    from backend.sxbet_client import SxBetClient

    now = datetime.now(UTC)
    event = "L21353505"
    hashes = ["0x" + c * 64 for c in "ab"]

    def handle(req):
        assert req.url.params["eventId"] == event
        if req.url.path == "/markets/active":
            assert "onlyMainLine" not in req.url.params
            rows = [dict(marketHash=h, sportXeventId=event, sportId=5, type=2, line=n, mainLine=i == 0,
                         teamOneName="Casa Pia", teamTwoName="Famalicão", gameTime=int(now.timestamp()),
                         outcomeOneName=f"Over {n}", outcomeTwoName=f"Under {n}")
                    for i, (h, n) in enumerate(zip(hashes, (2.5, 3.5), strict=True))]
            return httpx.Response(200, json={"data": {"markets": rows}})
        assert req.url.path == "/orderbook-v3/snapshot/event"
        assert req.url.params["showTakerPerspective"] == "true"
        second = req.url.params.get("nextKey") == "next"
        book = {"marketHash": hashes[int(second)], "outcomeTwo": [
            {"percentageOdds": str((42 if second else 36)*10**18), "size": "1000000"}]}
        return httpx.Response(200, json={"data": {"markets": [book], "nextKey": None if second else "next"}})

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        data = fetch_live_markets(SxBetClient(http_client=http), source_id=event, sport="football",
                                  starts_at=now, home="Casa Pia", away="Famalicão", api_key="test")
    assert [m["outcomes"][1]["price"] for m in data["events"][0]["markets"]] == ["0.36", "0.42"]
