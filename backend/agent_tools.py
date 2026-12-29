"""Read-only MCP tool server for SXBet Sports."""

from __future__ import annotations

import os
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

import httpx


def _setting(name: str) -> str | None:
    value = os.getenv(name)
    return value.strip() if value and value.strip() else None


def _base_url() -> str:
    value = (_setting("SXBET_BASE_URL") or "").rstrip("/")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.path or parsed.query or parsed.fragment:
        raise ValueError("尚未配置 SXBet Sports 服务地址（SXBET_BASE_URL，必须为纯 HTTPS origin）")
    return value


def _token() -> str:
    token = _setting("SXBET_AGENT_READ_TOKEN")
    if not token or len(token) < 32:
        raise ValueError("尚未配置至少 32 字符的只读令牌（SXBET_AGENT_READ_TOKEN）")
    return token


async def _get_json(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    url = _base_url() + path
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
        resp = await client.get(url, params=params, headers={"Authorization": f"Bearer {_token()}"})
        resp.raise_for_status()
        return resp.json()


def calculate_stake(available_usdc: str, remaining_limit_usdc: str | None = None, percent: str = "5", floor: str = "1") -> dict[str, Any]:
    avail = Decimal(available_usdc)
    pct = Decimal(percent) / Decimal(100)
    floor_dec = Decimal(floor)
    cap = min(avail, Decimal(remaining_limit_usdc)) if remaining_limit_usdc is not None else avail
    if cap < floor_dec:
        return {"status": "skip", "stake_usdc": None, "reason": f"可用资金或剩余额度不足 {floor_dec} USDC"}
    raw = max(floor_dec, min(cap, avail * pct))
    return {"status": "ok", "stake_usdc": format(raw.quantize(Decimal("0.000001")), "f")}


def main() -> None:
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError("请先安装可选依赖：uv sync --locked --extra agent") from exc

    mcp = FastMCP("sxbet-sports")

    @mcp.tool()
    async def project_wallets() -> dict[str, Any]:
        """List configured SX Bet wallets."""
        return await _get_json("/api/v1/wallets")

    @mcp.tool()
    async def project_wallet_budget(wallet_id: str) -> dict[str, Any]:
        """Check wallet balance and remaining period limit in USDC."""
        status = await _get_json(f"/api/v1/wallets/{wallet_id}/status")
        limits = await _get_json(f"/api/v1/wallets/{wallet_id}/trade-limits")
        return {"status": status, "limits": limits}

    @mcp.tool()
    async def project_games(sport: str = "football") -> dict[str, Any]:
        """List upcoming SX Bet sports games."""
        return await _get_json("/api/v1/games", {"sport": sport})

    @mcp.tool()
    async def parlay_stake(available_usdc: str, remaining_limit_usdc: str | None = None) -> dict[str, Any]:
        """Calculate suggested parlay stake in USDC."""
        return calculate_stake(available_usdc, remaining_limit_usdc)

    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
