"""SX Bet REST market discovery, filtering, and normalization for Soccer & NBA."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from .sxbet_client import SxBetApiError, SxBetClient

SPORT_IDS = {
    "football": 5,
    "nba": 1,
}
NBA_LEAGUE_IDS = frozenset({1})

MARKET_CATEGORY_BY_TYPE: dict[int, str] = {
    1: "1x2",
    2: "totals",
    3: "spreads",
    28: "totals",
    52: "dnb",
    # Type 88 is qualification, not the match winner.
    226: "moneyline",
    342: "spreads",
}
OUTRIGHT_MARKET_TYPES = frozenset({274})

_HASH_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
_ADDR_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_PARTIAL_RE = re.compile(
    r"\b(?:first|second|1st|2nd|1h|2h|half|quarter|period|q[1-4]|team\s+total|outright|winner|champion|finals|to\s+win\s+the)\b",
    re.IGNORECASE,
)


def normalize_team_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def names_match(candidates: list[str], target: str, *, allow_short_exact: bool = False) -> bool:
    norm_target = normalize_team_name(target)
    if not norm_target:
        return False
    for raw in candidates:
        norm = normalize_team_name(raw)
        if not norm:
            continue
        if norm == norm_target:
            return True
        if not allow_short_exact and len(norm) >= 4 and len(norm_target) >= 4:
            if norm in norm_target or norm_target in norm:
                return True
    return False


@dataclass(slots=True)
class NormalizedOutcome:
    index: int
    is_outcome_one: bool
    label: str


@dataclass(slots=True)
class NormalizedMarket:
    market_hash: str
    market_type: int
    category: str
    line: Decimal | None
    outcome_one_name: str
    outcome_two_name: str
    question: str
    status: str
    live_enabled: bool
    base_token: str
    fingerprint: str
    outcomes: list[NormalizedOutcome] = field(default_factory=list)


@dataclass(slots=True)
class NormalizedEvent:
    sport_x_event_id: str
    sport: str
    sport_id: int
    league_id: int | None
    league_label: str | None
    starts_at: datetime
    home: str
    away: str
    markets: list[NormalizedMarket] = field(default_factory=list)


def _is_full_game_market(raw: dict[str, Any]) -> bool:
    market_type = raw.get("type")
    if not isinstance(market_type, int) or market_type in OUTRIGHT_MARKET_TYPES:
        return False
    if market_type not in MARKET_CATEGORY_BY_TYPE:
        return False
    team_two = str(raw.get("teamTwoName") or "").strip()
    if team_two.lower() == "the field":
        return False
    for field_name in ("group1", "outcomeOneName", "outcomeTwoName", "leagueLabel"):
        val = raw.get(field_name)
        if isinstance(val, str) and field_name == "leagueLabel" and "outright" in val.lower():
            return False
        if isinstance(val, str) and field_name == "group1" and _PARTIAL_RE.search(val):
            return False
    return True


def _parse_line(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return dec if dec.is_finite() else None


def _market_question(raw: dict[str, Any], category: str, line: Decimal | None) -> str:
    team_one = str(raw.get("teamOneName") or "").strip()
    team_two = str(raw.get("teamTwoName") or "").strip()
    o1 = str(raw.get("outcomeOneName") or "").strip()
    o2 = str(raw.get("outcomeTwoName") or "").strip()
    matchup = f"{team_one} vs {team_two}" if team_one and team_two else ""
    if category == "totals":
        label = f"全场大小 {line}" if line is not None else "全场大小"
        return f"{matchup}: {label}" if matchup else label
    if category == "spreads":
        label = f"让分盘 ({o1} / {o2})"
        return f"{matchup}: {label}" if matchup else label
    if category == "1x2":
        label = f"胜平负 · {o1}"
        return f"{matchup}: {label}" if matchup else label
    if category == "dnb":
        label = "平局退款 (DNB)"
        return f"{matchup}: {label}" if matchup else label
    return f"{matchup}: 胜负盘 (Moneyline)" if matchup else "胜负盘 (Moneyline)"


def _market_fingerprint(
    market_hash: str,
    market_type: int,
    line: Decimal | None,
    o1: str,
    o2: str,
    base_token: str,
) -> str:
    payload = {
        "market_hash": market_hash.lower(),
        "type": market_type,
        "line": str(line) if line is not None else None,
        "outcome_one": o1,
        "outcome_two": o2,
        "base_token": base_token.lower(),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def normalize_market(raw: dict[str, Any], default_base_token: str) -> NormalizedMarket | None:
    if not _is_full_game_market(raw):
        return None
    mhash = str(raw.get("marketHash") or "").lower()
    if not _HASH_RE.fullmatch(mhash):
        return None
    market_type = int(raw["type"])
    category = MARKET_CATEGORY_BY_TYPE.get(market_type, "other")
    o1 = str(raw.get("outcomeOneName") or "").strip()
    o2 = str(raw.get("outcomeTwoName") or "").strip()
    if not o1 or not o2:
        return None
    line = _parse_line(raw.get("line"))
    base_token = str(raw.get("baseToken") or default_base_token).lower()
    if not _ADDR_RE.fullmatch(base_token):
        base_token = default_base_token.lower()
    status = str(raw.get("status") or "ACTIVE").upper()
    question = _market_question(raw, category, line)
    fp = _market_fingerprint(mhash, market_type, line, o1, o2, base_token)
    return NormalizedMarket(
        market_hash=mhash,
        market_type=market_type,
        category=category,
        line=line,
        outcome_one_name=o1,
        outcome_two_name=o2,
        question=question,
        status=status,
        live_enabled=bool(raw.get("liveEnabled")),
        base_token=base_token,
        fingerprint=fp,
        outcomes=[
            NormalizedOutcome(index=0, is_outcome_one=True, label=o1),
            NormalizedOutcome(index=1, is_outcome_one=False, label=o2),
        ],
    )


def discover_events(
    client: SxBetClient,
    sport: str,
    *,
    window_start: datetime | None = None,
    window_hours: int = 36,
    default_base_token: str = "0x6629ce1cf35cc1329ebb4f63202f3f197b3f050b",
    max_pages: int = 30,
    page_size: int = 100,
    only_main_line: bool = True,
    event_id_filter: str | None = None,
) -> list[NormalizedEvent]:
    if sport not in SPORT_IDS:
        raise ValueError(f"unsupported sport: {sport}")
    sport_id = SPORT_IDS[sport]
    start_dt = (window_start or datetime.now(UTC)).astimezone(UTC)
    end_dt = start_dt + timedelta(hours=window_hours)
    earliest = start_dt - timedelta(minutes=150 if sport == "football" else 180)

    grouped: dict[str, NormalizedEvent] = {}
    seen_hashes: set[str] = set()
    seen_next_keys: set[str] = set()
    next_key: str | None = None
    for _ in range(max_pages):
        try:
            body = client.get_active_markets(
                sport_ids=[sport_id],
                league_ids=list(NBA_LEAGUE_IDS) if sport == "nba" else None,
                only_main_line=only_main_line,
                page_size=page_size,
                next_key=next_key,
                event_id=event_id_filter,
                game_time=None if event_id_filter else int(earliest.timestamp()),
            )
        except SxBetApiError:
            raise
        rows = body.get("markets") if isinstance(body, dict) else None
        if not isinstance(rows, list) or not rows:
            break
        for raw in rows:
            if not isinstance(raw, dict):
                continue
            event_id = str(raw.get("sportXeventId") or "").strip()
            if event_id_filter and event_id != event_id_filter:
                continue
            if raw.get("sportId", sport_id) != sport_id:
                continue
            game_time = raw.get("gameTime")
            if not event_id or not isinstance(game_time, (int, float)):
                continue
            starts_at = datetime.fromtimestamp(int(game_time), tz=UTC)
            if starts_at < earliest or starts_at > end_dt:
                continue
            home = str(raw.get("teamOneName") or "").strip()
            away = str(raw.get("teamTwoName") or "").strip()
            if not home or not away or home.lower() == away.lower():
                continue
            league_id = raw.get("leagueId") if isinstance(raw.get("leagueId"), int) else None
            if sport == "nba" and league_id is not None and league_id not in NBA_LEAGUE_IDS:
                continue
            market = normalize_market(raw, default_base_token)
            if market is None or market.market_hash in seen_hashes:
                continue
            seen_hashes.add(market.market_hash)
            event = grouped.get(event_id)
            if event is None:
                event = NormalizedEvent(
                    sport_x_event_id=event_id,
                    sport=sport,
                    sport_id=sport_id,
                    league_id=league_id,
                    league_label=raw.get("leagueLabel") if isinstance(raw.get("leagueLabel"), str) else None,
                    starts_at=starts_at,
                    home=home,
                    away=away,
                )
                grouped[event_id] = event
            event.markets.append(market)
        next_key = body.get("nextKey") if isinstance(body, dict) else None
        if not next_key or next_key in seen_next_keys:
            break
        seen_next_keys.add(next_key)
    return sorted(grouped.values(), key=lambda ev: (ev.starts_at, ev.sport_x_event_id))


def discover_event_for_game(
    client: SxBetClient,
    sport: str,
    starts_at: datetime,
    home_names: list[str],
    away_names: list[str],
    *,
    source_event_id: str | None = None,
    only_main_line: bool = True,
    default_base_token: str = "0x6629ce1cf35cc1329ebb4f63202f3f197b3f050b",
) -> list[tuple[NormalizedEvent, bool]]:
    """Find SX Bet events matching an internal game, returning (event, ordered) tuples."""
    events = discover_events(
        client,
        sport,
        window_start=starts_at - timedelta(hours=2),
        window_hours=6,
        default_base_token=default_base_token,
        max_pages=10,
        event_id_filter=source_event_id,
        only_main_line=only_main_line,
    )
    matches: list[tuple[NormalizedEvent, bool]] = []
    allow_short = sport == "football"
    for ev in events:
        if source_event_id and ev.sport_x_event_id == source_event_id:
            matches.append((ev, True))
            continue
        if abs((ev.starts_at - starts_at).total_seconds()) > 7200:
            continue
        if names_match(home_names, ev.home, allow_short_exact=allow_short) and names_match(
            away_names, ev.away, allow_short_exact=allow_short
        ):
            matches.append((ev, True))
        elif names_match(home_names, ev.away, allow_short_exact=allow_short) and names_match(
            away_names, ev.home, allow_short_exact=allow_short
        ):
            matches.append((ev, False))
    return matches
