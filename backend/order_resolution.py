"""SX Bet single-bet and parlay settlement verification against verified external scores."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from .sxbet_markets import normalize_team_name as normal

_SPREAD_LABEL = re.compile(r"^(.*?)\s*([+-]\d{1,3}(?:\.\d{1,2})?)$")
_TOTAL_LINE = re.compile(r"(\d{1,4}(?:\.\d{1,2})?)")


def _dec(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return d if d.is_finite() else None


def _matches_team(label: str, team_name: str) -> bool:
    nl = normal(label)
    nt = normal(team_name)
    if not nl or not nt:
        return False
    if nl == nt:
        return True
    parts_l = nl.split()
    parts_t = nt.split()
    if parts_l and parts_t and parts_l[-1] == parts_t[-1] and len(parts_t[-1]) >= 4:
        return True
    return len(nt) >= 4 and nt in nl


def judge_sx_outcome(
    *,
    sport: str,
    market_category: str,
    outcome_label: str,
    outcome_one_name: str,
    outcome_two_name: str,
    is_outcome_one: bool,
    line: Decimal | str | None,
    home: str | None,
    away: str | None,
    home_score: int | None,
    away_score: int | None,
) -> tuple[str | None, str]:
    """Return ('won' | 'lost' | 'push' | 'void' | None, human_reason)."""
    if home_score is None or away_score is None or not home or not away:
        return None, "外部赛果尚未绑定核实或比分未确认"

    label = (outcome_label or "").strip()
    label_l = label.lower()
    total = Decimal(home_score + away_score)
    parsed_line = _dec(line)

    if market_category == "totals":
        if parsed_line is None:
            match = _TOTAL_LINE.search(label)
            parsed_line = _dec(match.group(1)) if match else None
        if parsed_line is None:
            return None, "大小分盘口缺少有效盘口数值"
        if total == parsed_line:
            return "push", f"总分 {home_score}+{away_score}={total} 正好等于盘口 {parsed_line}，走盘退本"
        if label_l.startswith("over") or label_l == "o":
            won = total > parsed_line
            return ("won" if won else "lost"), f"总分 {total} vs 盘口 {parsed_line}（Over）"
        if label_l.startswith("under") or label_l == "u":
            won = total < parsed_line
            return ("won" if won else "lost"), f"总分 {total} vs 盘口 {parsed_line}（Under）"
        return None, f"无法识别大小分选项：{label}"

    if market_category == "spreads":
        matched = _SPREAD_LABEL.fullmatch(label)
        if not matched:
            return None, f"让分盘选项缺少让分数：{label}"
        team_part, handicap_raw = matched.group(1).strip(), matched.group(2)
        handicap = _dec(handicap_raw)
        if handicap is None:
            return None, "让分数值无效"
        if _matches_team(team_part, home):
            own, other = Decimal(home_score), Decimal(away_score)
        elif _matches_team(team_part, away):
            own, other = Decimal(away_score), Decimal(home_score)
        else:
            return None, f"让分选项球队无法匹配：{team_part}"
        adjusted = own + handicap
        if adjusted == other:
            return "push", f"让分后 {own}{handicap_raw}={adjusted} 与对手 {other} 打平，走盘退本"
        won = adjusted > other
        return ("won" if won else "lost"), f"让分后 {adjusted} vs {other}"

    if market_category == "dnb":
        if home_score == away_score:
            return "push", f"全场战平 {home_score}:{away_score}，DNB 平局退款"
        if _matches_team(label, home):
            return ("won" if home_score > away_score else "lost"), f"全场比分 {home_score}:{away_score}"
        if _matches_team(label, away):
            return ("won" if away_score > home_score else "lost"), f"全场比分 {home_score}:{away_score}"
        return None, f"DNB 选项无法匹配球队：{label}"

    if market_category in ("1x2", "moneyline"):
        is_draw_label = label_l in ("draw", "tie", "x")
        if is_draw_label:
            return ("won" if home_score == away_score else "lost"), f"全场比分 {home_score}:{away_score}"
        if label_l.startswith("not ") or label_l.startswith("no "):
            target = label[4:].strip() if label_l.startswith("not ") else label[3:].strip()
            if target.lower() in ("draw", "tie"):
                return ("won" if home_score != away_score else "lost"), f"全场比分 {home_score}:{away_score}"
            if _matches_team(target, home):
                return ("won" if home_score <= away_score else "lost"), f"全场比分 {home_score}:{away_score}"
            if _matches_team(target, away):
                return ("won" if away_score <= home_score else "lost"), f"全场比分 {home_score}:{away_score}"
            return None, f"无法识别反向胜平负选项：{label}"
        if _matches_team(label, home):
            return ("won" if home_score > away_score else "lost"), f"全场比分 {home_score}:{away_score}"
        if _matches_team(label, away):
            return ("won" if away_score > home_score else "lost"), f"全场比分 {home_score}:{away_score}"
        if label_l == "yes":
            if _matches_team(outcome_one_name, home) == is_outcome_one:
                return ("won" if home_score > away_score else "lost"), f"全场比分 {home_score}:{away_score}"
        return None, f"无法识别胜平负选项：{label}"

    return None, f"不支持自动核对的盘口类型：{market_category}"


def judge_score_detail(
    *,
    sport: str,
    question: str | None,
    outcome_label: str | None,
    home: str | None,
    away: str | None,
    home_score: int | None,
    away_score: int | None,
    provider_status: str | None = None,
    market_category: str = "moneyline",
    outcome_one_name: str = "",
    outcome_two_name: str = "",
    is_outcome_one: bool = True,
    line: Decimal | str | None = None,
) -> tuple[bool | None, str]:
    """Compatibility helper returning (True/False/None, reason)."""
    outcome, reason = judge_sx_outcome(
        sport=sport,
        market_category=market_category,
        outcome_label=outcome_label or "",
        outcome_one_name=outcome_one_name or (question or ""),
        outcome_two_name=outcome_two_name,
        is_outcome_one=is_outcome_one,
        line=line,
        home=home,
        away=away,
        home_score=home_score,
        away_score=away_score,
    )
    if outcome == "won":
        return True, reason
    if outcome == "lost":
        return False, reason
    return None, reason
