"""Read live SX Bet markets and orderbook snapshots without mutating links."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from .sxbet_client import SxBetApiError, SxBetClient
from .sxbet_markets import discover_event_for_game
from .sxbet_signing import canonical_decimal, percentage_odds_to_prob, prob_to_decimal_odds


def _format_level(raw: dict[str, Any]) -> dict[str, str] | None:
    odds_raw = raw.get("percentageOdds")
    size_raw = raw.get("size") or raw.get("totalBetSize")
    if odds_raw in (None, "") or size_raw in (None, ""):
        return None
    try:
        prob = percentage_odds_to_prob(odds_raw)
        dec = prob_to_decimal_odds(prob)
        return {
            "percentage_odds": str(odds_raw),
            "implied_prob": canonical_decimal(prob.quantize(Decimal("0.000001"))),
            "decimal_odds": canonical_decimal(dec.quantize(Decimal("0.0001"))),
            "size": str(size_raw),
        }
    except Exception:
        return None


def fetch_live_markets(
    client: SxBetClient,
    *,
    source_id: str | None,
    sport: str,
    starts_at: datetime,
    home: str,
    away: str,
    default_base_token: str = "0x6629ce1cf35cc1329ebb4f63202f3f197b3f050b",
    api_key: str | None = None,
) -> dict[str, Any]:
    matches = discover_event_for_game(
        client,
        sport,
        starts_at,
        [home],
        [away],
        source_event_id=source_id,
        only_main_line=not source_id,
        default_base_token=default_base_token,
    )
    events_out = []
    prices_unavailable = False
    for ev, _ in matches:
        mkts = []
        books = {}
        if api_key:
            try:
                books = client.event_taker_books(ev.sport_x_event_id, api_key)
            except SxBetApiError:
                prices_unavailable = True
        for m in ev.markets:
            item: dict[str, Any] = {
                "id": m.market_hash,
                "market_hash": m.market_hash,
                "closed": m.status != "ACTIVE",
                "accepting_orders": m.status == "ACTIVE",
                "type": m.market_type,
                "category": m.category,
                "line": str(m.line) if m.line is not None else None,
                "question": m.question,
                "status": m.status,
                "live_enabled": m.live_enabled,
                "base_token": m.base_token,
                "outcomes": [
                    {"index": o.index, "is_outcome_one": o.is_outcome_one, "label": o.label}
                    for o in m.outcomes
                ],
            }
            if api_key:
                snap = books.get(m.market_hash, {})
                for side, key in (("outcomeOne", "outcome_one_book"), ("outcomeTwo", "outcome_two_book")):
                    item[key] = [
                        level for raw in (snap.get(side) or [])[:5] if (level := _format_level(raw))
                    ]
            for outcome in item["outcomes"]:
                levels = item.get("outcome_one_book" if outcome["is_outcome_one"] else "outcome_two_book")
                outcome["price"] = levels[0]["implied_prob"] if levels else None
            mkts.append(item)
        events_out.append(
            {
                "id": ev.sport_x_event_id,
                "title": f"{ev.home} vs {ev.away}",
                "read_only": not source_id or ev.sport_x_event_id != source_id,
                "sport": ev.sport,
                "league_label": ev.league_label,
                "starts_at": ev.starts_at.isoformat(),
                "home": ev.home,
                "away": ev.away,
                "markets": mkts,
            }
        )
    return {
        "events": events_out,
        "prices_unavailable": prices_unavailable,
        "match_status": "source_identity" if source_id else "candidate",
        "observed_at": (datetime.now(UTC)).isoformat(),
    }


def quick_parlay_window(start: datetime, end: datetime) -> tuple[datetime, datetime]:
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    if end <= start:
        end = start + timedelta(minutes=80)
    return start, end
