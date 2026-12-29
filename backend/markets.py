"""SX Bet market linking, freshness verification, and game market refresh."""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .models import Game, MarketLink, MarketRefresh, SxEvent, SxMarket, SxOutcome, Team, TeamAlias
from .scheduler import db_now
from .sports_sources import SourceError, timestamp
from .sxbet_client import SxBetApiError, SxBetClient
from .sxbet_markets import discover_event_for_game, names_match

FRESH_FOR = timedelta(minutes=15)


def aliases(db: Session, team_id: uuid.UUID) -> list[str]:
    team = db.get(Team, team_id)
    if not team:
        return []
    result = [team.source_name]
    if team.name_zh and team.translation_status == "verified":
        result.append(team.name_zh)
    result.extend(db.scalars(select(TeamAlias.alias).where(TeamAlias.team_id == team_id, TeamAlias.verified.is_(True))))
    return result


def evidence_for(game: Game, event, market, ordered: bool) -> dict:
    return {
        "game_start": game.starts_at.isoformat(),
        "home_team_id": str(game.home_team_id),
        "away_team_id": str(game.away_team_id),
        "event_start": event.starts_at.isoformat(),
        "event_home": event.home,
        "event_away": event.away,
        "sport_x_event_id": event.sport_x_event_id,
        "ordered": ordered,
        "market_fingerprint": market.fingerprint,
        "sport": game.sport,
    }


def valid_link(db: Session, link: MarketLink, *, require_confirmed: bool = True) -> bool:
    game = db.get(Game, link.game_id)
    market = db.get(SxMarket, link.market_id)
    event = db.get(SxEvent, market.sx_event_id) if market else None
    refresh = db.get(MarketRefresh, link.game_id)
    if not game or not market or not event or not refresh or refresh.status != "succeeded" or not refresh.finished_at:
        return False
    now = db_now(db)
    if now - refresh.finished_at > FRESH_FOR or now - market.last_verified_at > FRESH_FOR:
        return False
    if require_confirmed and link.state != "confirmed":
        return False
    if not require_confirmed and link.state not in ("candidate", "stale", "confirmed"):
        return False
    ev = link.evidence or {}
    if game.sport != event.sport or ev.get("sport") != game.sport or not ev.get("ordered"):
        return False
    try:
        if timestamp(ev.get("game_start")) != game.starts_at or timestamp(ev.get("event_start")) != event.starts_at:
            return False
    except SourceError:
        return False
    if ev.get("market_fingerprint") != market.fingerprint:
        return False
    if ev.get("home_team_id") != str(game.home_team_id) or ev.get("away_team_id") != str(game.away_team_id):
        return False
    allow_short = game.sport == "football" and game.provider == "sxbet"
    return names_match(aliases(db, game.home_team_id), event.home_name, allow_short_exact=allow_short) and names_match(
        aliases(db, game.away_team_id), event.away_name, allow_short_exact=allow_short
    )


def trading_blockers(db: Session, link: MarketLink) -> list[str]:
    blockers: list[str] = []
    if not valid_link(db, link):
        blockers.append("mapping_unconfirmed_or_stale")
    market = db.get(SxMarket, link.market_id)
    if not market or market.status != "ACTIVE":
        blockers.append("market_not_active")
    if not market or not db.scalar(select(SxOutcome.id).where(SxOutcome.market_id == market.id).limit(1)):
        blockers.append("outcomes_unknown")
    return blockers


def begin_refresh(engine, game_id: uuid.UUID) -> str:
    with Session(engine) as db, db.begin():
        game = db.scalar(select(Game).where(Game.id == game_id).with_for_update())
        if not game:
            return "not_found"
        now = db_now(db)
        refresh = db.get(MarketRefresh, game_id)
        if refresh and refresh.status == "running" and now - refresh.started_at < timedelta(minutes=15):
            return "running"
        if not refresh:
            db.add(MarketRefresh(game_id=game_id, status="running", started_at=now))
        else:
            refresh.status = "running"
            refresh.started_at = now
            refresh.finished_at = None
            refresh.error_code = None
        return "started"


def fail_refresh(engine, game_id: uuid.UUID, started_at, code: str) -> None:
    with Session(engine) as db, db.begin():
        refresh = db.scalar(select(MarketRefresh).where(MarketRefresh.game_id == game_id).with_for_update())
        if not refresh or refresh.started_at != started_at or refresh.status != "running":
            return
        now = db_now(db)
        refresh.status = "failed"
        refresh.finished_at = now
        refresh.error_code = code[:80]


def refresh_game(
    engine,
    game_id: uuid.UUID,
    client: SxBetClient | None = None,
    *,
    default_base_token: str = "0x6629ce1cf35cc1329ebb4f63202f3f197b3f050b",
) -> None:
    with Session(engine) as db:
        game = db.get(Game, game_id)
        refresh = db.get(MarketRefresh, game_id)
        if not game or not refresh or refresh.status != "running":
            return
        started = refresh.started_at
        snapshot = (game.sport, game.starts_at, game.home_team_id, game.away_team_id, game.provider, game.external_id)
        home_names = aliases(db, game.home_team_id)
        away_names = aliases(db, game.away_team_id)

    sx_client = client or SxBetClient()
    try:
        matches = discover_event_for_game(
            sx_client,
            snapshot[0],
            snapshot[1],
            home_names,
            away_names,
            only_main_line=snapshot[4] != "sxbet",
            source_event_id=snapshot[5] if snapshot[4] == "sxbet" else None,
            default_base_token=default_base_token,
        )
    except SxBetApiError as exc:
        fail_refresh(engine, game_id, started, exc.code)
        return
    except Exception:
        fail_refresh(engine, game_id, started, "market_refresh_failed")
        return

    with Session(engine) as db, db.begin():
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('sxbet-markets'))"))
        game = db.scalar(select(Game).where(Game.id == game_id).with_for_update())
        refresh = db.scalar(select(MarketRefresh).where(MarketRefresh.game_id == game_id).with_for_update())
        if not refresh or refresh.status != "running" or refresh.started_at != started:
            return
        if not game:
            return
        now = db_now(db)
        seen_market_ids: set[uuid.UUID] = set()
        for source_event, ordered in matches:
            event = db.scalar(
                select(SxEvent).where(SxEvent.sport_x_event_id == source_event.sport_x_event_id).with_for_update()
            )
            if not event:
                event = SxEvent(
                    id=uuid.uuid4(),
                    sport_x_event_id=source_event.sport_x_event_id,
                    sport=source_event.sport,
                    sport_id=source_event.sport_id,
                    league_id=source_event.league_id,
                    league_label=source_event.league_label,
                    starts_at=source_event.starts_at,
                    home_name=source_event.home,
                    away_name=source_event.away,
                    last_seen_at=now,
                )
                db.add(event)
                db.flush()
            else:
                event.league_id = source_event.league_id
                event.league_label = source_event.league_label
                event.starts_at = source_event.starts_at
                event.home_name = source_event.home
                event.away_name = source_event.away
                event.last_seen_at = now
                event.updated_at = now

            for sm in source_event.markets:
                market = db.scalar(select(SxMarket).where(SxMarket.market_hash == sm.market_hash).with_for_update())
                if not market:
                    market = SxMarket(
                        id=uuid.uuid4(),
                        market_hash=sm.market_hash,
                        sx_event_id=event.id,
                        market_type=sm.market_type,
                        market_category=sm.category,
                        line=sm.line,
                        outcome_one_name=sm.outcome_one_name,
                        outcome_two_name=sm.outcome_two_name,
                        question=sm.question,
                        status=sm.status,
                        live_enabled=sm.live_enabled,
                        base_token=sm.base_token,
                        fingerprint=sm.fingerprint,
                        last_verified_at=now,
                    )
                    db.add(market)
                    db.flush()
                else:
                    market.market_type = sm.market_type
                    market.market_category = sm.category
                    market.line = sm.line
                    market.outcome_one_name = sm.outcome_one_name
                    market.outcome_two_name = sm.outcome_two_name
                    market.question = sm.question
                    market.status = sm.status
                    market.live_enabled = sm.live_enabled
                    market.base_token = sm.base_token
                    market.fingerprint = sm.fingerprint
                    market.last_verified_at = now
                    market.updated_at = now

                for outcome in sm.outcomes:
                    existing_outcome = db.scalar(
                        select(SxOutcome).where(
                            SxOutcome.market_id == market.id, SxOutcome.outcome_index == outcome.index
                        )
                    )
                    if not existing_outcome:
                        db.add(
                            SxOutcome(
                                id=uuid.uuid4(),
                                market_id=market.id,
                                outcome_index=outcome.index,
                                is_outcome_one=outcome.is_outcome_one,
                                label=outcome.label,
                            )
                        )
                    else:
                        existing_outcome.label = outcome.label
                        existing_outcome.is_outcome_one = outcome.is_outcome_one
                        existing_outcome.updated_at = now
                db.flush()
                seen_market_ids.add(market.id)

                ev = evidence_for(game, source_event, sm, ordered)
                link = db.scalar(
                    select(MarketLink)
                    .where(MarketLink.game_id == game.id, MarketLink.market_id == market.id)
                    .with_for_update()
                )
                if not link:
                    auto_confirm = game.provider == "sxbet" and ordered
                    db.add(
                        MarketLink(
                            id=uuid.uuid4(),
                            game_id=game.id,
                            market_id=market.id,
                            state="confirmed" if auto_confirm else "candidate",
                            match_method="source_id" if auto_confirm else "manual",
                            evidence=ev,
                            confirmed_at=now if auto_confirm else None,
                        )
                    )
                elif link.state != "rejected":
                    if link.evidence != ev or link.state == "stale":
                        auto_confirm = game.provider == "sxbet" and ordered
                        link.state = "confirmed" if auto_confirm else "candidate"
                        link.confirmed_at = now if auto_confirm else None
                    link.evidence = ev
                    link.updated_at = now

        for link in db.scalars(
            select(MarketLink).where(MarketLink.game_id == game.id, MarketLink.state == "confirmed").with_for_update()
        ):
            if link.market_id not in seen_market_ids:
                link.state = "stale"
                link.updated_at = now

        game.market_available = bool(seen_market_ids)
        game.updated_at = now
        refresh.status = "succeeded"
        refresh.finished_at = now
        refresh.error_code = None
