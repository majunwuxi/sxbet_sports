"""ExchangeAdapter abstraction and SX Bet OBv3 concrete implementation."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from eth_account import Account
from web3 import Web3

from .config import Settings, WalletConfig, WalletSecrets
from .sxbet_client import SxBetApiError, SxBetClient
from .sxbet_signing import (
    DEFAULT_LADDER_STEP_SIZE,
    SigningError,
    base_units_to_decimal,
    build_eip712_order,
    canonical_decimal,
    generate_salt,
    is_valid_ladder_odds,
    percentage_odds_to_prob,
    prob_to_decimal_odds,
    serialize_order_for_api,
    sign_eip712_order,
    stake_to_base_units,
)


class TradingError(Exception):
    def __init__(self, code: str, message: str, retry_after: int | None = None):
        self.code = code
        self.message = message
        self.retry_after = retry_after
        super().__init__(message)


_ERC20_ABI = [
    {
        "type": "function",
        "name": "balanceOf",
        "stateMutability": "view",
        "inputs": [{"name": "owner", "type": "address"}],
        "outputs": [{"type": "uint256"}],
    },
    {
        "type": "function",
        "name": "allowance",
        "stateMutability": "view",
        "inputs": [{"name": "owner", "type": "address"}, {"name": "spender", "type": "address"}],
        "outputs": [{"type": "uint256"}],
    },
    {
        "type": "function",
        "name": "decimals",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"type": "uint8"}],
    },
    {
        "type": "function",
        "name": "symbol",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"type": "string"}],
    },
]

_WEB3_CACHE: dict[str, tuple[float, Web3]] = {}
_WEB3_LOCK = threading.Lock()
_WEB3_TTL_SECONDS = 60


def get_sx_web3(rpc_url: str, expected_chain_id: int = 4162) -> Web3:
    now = time.monotonic()
    with _WEB3_LOCK:
        entry = _WEB3_CACHE.get(rpc_url)
        if entry is not None and entry[0] > now:
            return entry[1]
    w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 10}))
    chain_id = w3.eth.chain_id
    if int(chain_id) != int(expected_chain_id):
        raise TradingError("rpc_wrong_chain", f"RPC 链 ID 不匹配（期望 {expected_chain_id}，实际 {chain_id}）")
    with _WEB3_LOCK:
        _WEB3_CACHE[rpc_url] = (time.monotonic() + _WEB3_TTL_SECONDS, w3)
    return w3


def clear_web3_cache() -> None:
    with _WEB3_LOCK:
        _WEB3_CACHE.clear()


@dataclass(slots=True)
class OrderInspection:
    chain_id: int
    escrow_address: str
    base_token: str
    base_token_symbol: str
    base_token_decimals: int
    ladder_step_size: int
    min_order_size: Decimal
    balance: Decimal | None
    allowance: Decimal | None
    allowance_status: str
    maintenance_post_only: bool
    best_bid_prob: Decimal | None
    best_ask_prob: Decimal | None
    book_version: str


@dataclass(slots=True)
class SubmitOrderResult:
    ok: bool
    state: str
    external_order_id: str | None = None
    error_code: str | None = None
    message: str | None = None
    filled_stake: Decimal | None = None


class ExchangeAdapter(Protocol):
    def get_metadata(self, *, fresh: bool = False) -> dict[str, Any]: ...
    def get_orderbook(self, market_hash: str) -> dict[str, Any]: ...
    def get_balance_and_allowance(self, base_token: str, spender: str) -> tuple[Decimal | None, Decimal | None, str]: ...
    def inspect_order(self, market_hash: str, base_token: str, stake: Decimal, percentage_odds: int, time_in_force: str) -> OrderInspection: ...
    def sign_and_submit_order(
        self,
        *,
        market_hash: str,
        base_token: str,
        stake: Decimal,
        decimals: int,
        percentage_odds: int,
        expiry: int,
        is_outcome_one: bool,
        time_in_force: str,
        client_order_id: str,
        salt: int | None = None,
    ) -> tuple[int, SubmitOrderResult]: ...
    def cancel_order(self, external_order_id: str) -> dict[str, Any]: ...
    def fetch_orders(self, *, market_hashes: list[str] | None = None) -> list[dict[str, Any]]: ...
    def fetch_execution(self, order_id: str | None, client_id: str, market_hash: str) -> dict[str, Any]: ...
    def get_realtime_token(self) -> str: ...


class SxBetAdapter:
    def __init__(self, settings: Settings, wallet: WalletConfig, client: SxBetClient | None = None):
        self.settings = settings
        self.wallet = wallet
        self.client = client or SxBetClient(settings.sx_api_base_url)

    def _credential(self) -> WalletSecrets:
        ref = self.wallet.credential_ref
        cred = self.settings.wallet_credentials.get(ref) if ref else None
        if cred is None:
            raise TradingError("credentials_missing", "钱包未配置有效凭据")
        try:
            signer = Account.from_key(cred.private_key.get_secret_value()).address.lower()
        except Exception as exc:
            raise TradingError("wallet_invalid", "签名私钥无效") from exc
        if signer != self.wallet.signer_address.lower():
            raise TradingError("signer_mismatch", "私钥与配置签名者地址不一致")
        if self.wallet.wallet_type == "EOA" and signer != self.wallet.wallet_address.lower():
            raise TradingError("wallet_mismatch", "EOA 钱包地址与签名者地址不一致")
        return cred

    def get_metadata(self, *, fresh: bool = False) -> dict[str, Any]:
        try:
            return self.client.get_metadata_obv3(fresh=fresh)
        except SxBetApiError as exc:
            raise TradingError(exc.code, exc.message, retry_after=exc.retry_after) from exc

    def request_parlay(self, base_token: str, legs: dict[str, bool]) -> tuple[str, int | None]:
        cred = self._credential()
        try:
            return self.client.request_parlay(
                self.wallet.signer_address, base_token, legs, cred.sx_api_key.get_secret_value()
            )
        except SxBetApiError as exc:
            if exc.status_code in (401, 403):
                # Check the same credential on a documented read-only route. Never retry the RFQ.
                status = exc.status_code
                reason = "认证未通过" if status == 401 else "访问被拒绝"
                try:
                    self.client.get_realtime_token(cred.sx_api_key.get_secret_value())
                except SxBetApiError as check:
                    if check.status_code in (401, 403):
                        detail = f"实时令牌接口也被拒绝（HTTP {check.status_code}），请检查钱包 API Key 和服务器访问权限"
                    else:
                        detail = "实时令牌接口验证未完成，暂时无法判断 API Key 是否有效"
                else:
                    detail = "同一 API Key 可获取实时令牌，但无法直接询价。可开启官网询价监听"
                raise TradingError(f"rfq_http_{status}", f"SX 直接询价{reason}（HTTP {status}）。{detail}") from exc
            api_key = cred.sx_api_key.get_secret_value()
            raw_detail = ""
            if isinstance(getattr(exc, "error_detail", None), dict):
                raw_detail = str(exc.error_detail.get("message") or exc.error_detail.get("error") or "").strip()
            detail = (raw_detail or exc.message or exc.code).strip()
            if api_key:
                detail = detail.replace(api_key, "[redacted]")
            detail = detail[:200]
            raise TradingError(
                exc.code,
                f"SX 直接询价失败（{detail}），未提交订单。可改用官网询价监听",
                retry_after=exc.retry_after,
            ) from exc

    def get_orderbook(self, market_hash: str) -> dict[str, Any]:
        cred = self._credential()
        try:
            return self.client.get_orderbook_snapshot(
                market_hash, cred.sx_api_key.get_secret_value(), show_taker_perspective=True
            )
        except SxBetApiError as exc:
            raise TradingError(exc.code, exc.message, retry_after=exc.retry_after) from exc

    def get_proxy_balance(
        self, base_token: str, escrow_address: str = "", decimals: int = 6
    ) -> dict[str, Any] | None:
        if not hasattr(self.client, "get_balance_v3"):
            return None
        try:
            cred = self._credential()
            rows = self.client.get_balance_v3(cred.sx_api_key.get_secret_value())
        except (SxBetApiError, TradingError):
            return None
        dict_rows = [row for row in rows if isinstance(row, dict)]
        if not dict_rows:
            return None
        target_token = (base_token or "").lower()
        target_escrow = (escrow_address or "").lower()
        selected: dict[str, Any] | None = None
        if target_token and target_escrow:
            selected = next(
                (
                    row
                    for row in dict_rows
                    if str(row.get("tokenAddress") or "").lower() == target_token
                    and str(row.get("escrowAddress") or "").lower() == target_escrow
                ),
                None,
            )
        if selected is None and target_token and not target_escrow:
            selected = next(
                (row for row in dict_rows if str(row.get("tokenAddress") or "").lower() == target_token),
                None,
            )
        if selected is None:
            return None
        if str(selected.get("userAddress") or "").lower() != self.wallet.signer_address.lower():
            raise TradingError("sx_account_mismatch", "SX API Key 与签名账户不一致")
        return {
            "available": base_units_to_decimal(selected.get("availableAmount") or "0", decimals),
            "escrowed": base_units_to_decimal(selected.get("escrowedAmount") or "0", decimals),
            "pending_available": base_units_to_decimal(selected.get("pendingAvailableAmount") or "0", decimals),
            "pending_escrow": base_units_to_decimal(selected.get("pendingEscrowAmount") or "0", decimals),
            "proxy_wallet": str(selected.get("wallet") or "").lower() or None,
            "user_address": str(selected.get("userAddress") or "").lower() or None,
        }

    def get_balance_and_allowance(
        self, base_token: str, spender: str, decimals: int = 6
    ) -> tuple[Decimal | None, Decimal | None, str]:
        proxy_info = self.get_proxy_balance(base_token, spender, decimals)
        if proxy_info is not None:
            return proxy_info["available"], proxy_info["available"], "proxy_escrow"
        if not self.settings.sx_rpc_url:
            return None, None, "rpc_unconfigured"
        try:
            w3 = get_sx_web3(self.settings.sx_rpc_url.get_secret_value(), self.settings.sx_chain_id)
            token = w3.eth.contract(address=Web3.to_checksum_address(base_token), abi=_ERC20_ABI)
            owner = Web3.to_checksum_address(self.wallet.wallet_address)
            escrow = Web3.to_checksum_address(spender)
            raw_bal = token.functions.balanceOf(owner).call()
            raw_allow = token.functions.allowance(owner, escrow).call()
            balance = base_units_to_decimal(int(raw_bal), decimals)
            allowance = base_units_to_decimal(int(raw_allow), decimals)
            status = "approved" if allowance > 0 else "missing"
            return balance, allowance, status
        except TradingError:
            raise
        except Exception:
            return None, None, "unknown"

    def check_wallet_health(self) -> dict[str, Any]:
        steps: list[dict[str, Any]] = []
        try:
            meta = self.get_metadata()
            domain = meta.get("domain") or {}
            active_asset = meta.get("activeAsset") or {}
            escrow = str(domain.get("verifyingContract") or active_asset.get("escrowAddress") or "")
            base_token = str(active_asset.get("baseToken") or self.settings.sx_default_base_token).lower()
            symbol = str(active_asset.get("symbol") or "USDC")
            decimals = int(active_asset.get("decimals") or 6)
            steps.append({"step": "metadata", "ok": True, "detail": f"OBv3 链 ID {meta.get('chainId')} · {symbol}"})
        except TradingError as exc:
            steps.append({"step": "metadata", "ok": False, "detail": exc.message})
            return {"ok": False, "steps": steps, "balance": None, "allowance": None, "symbol": "USDC"}

        try:
            self._credential()
            steps.append({"step": "credentials", "ok": True, "detail": "私钥与签名者地址校验通过"})
        except TradingError as exc:
            steps.append({"step": "credentials", "ok": False, "detail": exc.message})
            return {"ok": False, "steps": steps, "balance": None, "allowance": None, "symbol": symbol}

        try:
            self.get_realtime_token()
            steps.append({"step": "api_key", "ok": True, "detail": "SX Bet API Key 鉴权通过"})
        except TradingError as exc:
            steps.append({"step": "api_key", "ok": False, "detail": exc.message})

        proxy_info = self.get_proxy_balance(base_token, escrow, decimals)
        proxy_wallet: str | None = None
        escrowed: Decimal | None = None
        if proxy_info is not None:
            balance = proxy_info["available"]
            escrowed = proxy_info["escrowed"]
            allowance = balance
            allow_status = "proxy_escrow"
            balance_source = "obv3_api"
            proxy_wallet = proxy_info["proxy_wallet"]
            detail = f"OBv3 Proxy 可用余额 {canonical_decimal(balance)} {symbol}"
            if escrowed > 0:
                detail = f"{detail}（托管中 {canonical_decimal(escrowed)} {symbol}）"
            steps.append(
                {
                    "step": "balance",
                    "ok": balance > 0 or escrowed > 0,
                    "detail": detail,
                }
            )
            steps.append(
                {
                    "step": "proxy_wallet",
                    "ok": True,
                    "detail": (
                        f"OBv3 Proxy 钱包 {proxy_wallet}（无需 EOA 手动授权）"
                        if proxy_wallet
                        else "OBv3 Proxy 钱包已就绪（无需 EOA 手动授权）"
                    ),
                }
            )
        else:
            balance_source = "rpc"
            balance, allowance, allow_status = self.get_balance_and_allowance(base_token, escrow, decimals)
            if allow_status == "rpc_unconfigured":
                steps.append({"step": "rpc", "ok": False, "detail": "未配置 SXBET_SX_RPC_URL"})
            elif allow_status == "unknown":
                steps.append({"step": "rpc", "ok": False, "detail": "无法读取链上余额与授权"})
            else:
                steps.append(
                    {
                        "step": "balance",
                        "ok": balance is not None and balance > 0,
                        "detail": f"余额 {canonical_decimal(balance)} {symbol}" if balance is not None else "未知",
                    }
                )
                steps.append(
                    {
                        "step": "allowance",
                        "ok": allow_status == "approved",
                        "detail": f"Escrow 授权 {canonical_decimal(allowance)} {symbol}" if allowance is not None else "未授权",
                    }
                )
        return {
            "ok": all(step["ok"] for step in steps),
            "steps": steps,
            "balance": canonical_decimal(balance) if balance is not None else None,
            "escrowed_balance": canonical_decimal(escrowed) if escrowed is not None else None,
            "balance_source": balance_source,
            "proxy_wallet": proxy_wallet,
            "allowance": canonical_decimal(allowance) if allowance is not None else None,
            "allowance_status": allow_status,
            "symbol": symbol,
            "base_token": base_token,
            "escrow_address": escrow,
            "chain_id": int(meta.get("chainId") or self.settings.sx_chain_id),
        }

    def inspect_order(
        self,
        market_hash: str,
        base_token: str,
        stake: Decimal,
        percentage_odds: int,
        time_in_force: str,
    ) -> OrderInspection:
        meta = self.get_metadata()
        domain = meta.get("domain") or {}
        active_asset = meta.get("activeAsset") or {}
        limits = meta.get("limits") or {}
        escrow = str(domain.get("verifyingContract") or active_asset.get("escrowAddress") or "")
        symbol = str(active_asset.get("symbol") or "USDC")
        decimals = int(active_asset.get("decimals") or 6)
        step_size = int(meta.get("oddsLadderStepSize") or DEFAULT_LADDER_STEP_SIZE)
        min_size = Decimal(str(limits.get("orderSizeMinimum") or "1"))
        maintenance_post_only = bool(meta.get("maintenancePostOnlyMode"))

        if maintenance_post_only and time_in_force in ("IOC", "FOK"):
            raise TradingError("post_only_mode", "SX Bet 当前处于仅挂单维护模式 (post-only)")
        if stake < min_size:
            raise TradingError("size_invalid", f"投注额不能低于最小限制 {canonical_decimal(min_size)} {symbol}")
        if not is_valid_ladder_odds(percentage_odds, step_size):
            raise TradingError("odds_ladder_invalid", f"赔率不符合阶梯步长（oddsLadderStepSize={step_size}）")

        book = self.get_orderbook(market_hash)
        version = str(book.get("version") or int(time.time()))
        best_o1 = None
        best_o2 = None
        o1_rows = book.get("outcomeOne") or []
        o2_rows = book.get("outcomeTwo") or []
        if isinstance(o1_rows, list) and o1_rows and isinstance(o1_rows[0], dict) and o1_rows[0].get("percentageOdds"):
            best_o1 = percentage_odds_to_prob(o1_rows[0]["percentageOdds"])
        if isinstance(o2_rows, list) and o2_rows and isinstance(o2_rows[0], dict) and o2_rows[0].get("percentageOdds"):
            best_o2 = percentage_odds_to_prob(o2_rows[0]["percentageOdds"])

        token_addr = (base_token or str(active_asset.get("baseToken") or self.settings.sx_default_base_token)).lower()
        balance, allowance, allow_status = self.get_balance_and_allowance(token_addr, escrow, decimals)
        if (
            token_addr != str(active_asset.get("baseToken")).lower()
            or domain.get("chainId") != self.settings.sx_chain_id
            or not escrow
            or escrow.lower() != str(active_asset.get("escrowAddress")).lower()
        ):
            raise TradingError("sx_network_mismatch", "SX 网络或结算代币不匹配")
        if allow_status != "proxy_escrow" or balance is None:
            raise TradingError("sx_proxy_required", "无法验证 SX 代理钱包余额")
        if balance < stake:
            raise TradingError("balance_insufficient", f"钱包 {symbol} 余额不足")
        if allowance is not None and allowance < stake:
            raise TradingError("allowance_insufficient", f"OBv3 Escrow {symbol} 授权额度不足，请先在链上授权")

        return OrderInspection(
            chain_id=int(meta.get("chainId") or self.settings.sx_chain_id),
            escrow_address=escrow,
            base_token=token_addr,
            base_token_symbol=symbol,
            base_token_decimals=decimals,
            ladder_step_size=step_size,
            min_order_size=min_size,
            balance=balance,
            allowance=allowance,
            allowance_status=allow_status,
            maintenance_post_only=maintenance_post_only,
            best_bid_prob=best_o1,
            best_ask_prob=best_o2,
            book_version=version,
        )

    def sign_and_submit_order(
        self,
        *,
        market_hash: str,
        base_token: str,
        stake: Decimal,
        decimals: int,
        percentage_odds: int,
        expiry: int,
        is_outcome_one: bool,
        time_in_force: str,
        client_order_id: str,
        salt: int | None = None,
    ) -> tuple[int, SubmitOrderResult]:
        cred = self._credential()
        meta = self.get_metadata()
        domain = meta.get("domain") or {}
        used_salt = salt if salt is not None else generate_salt()
        asset = meta.get("activeAsset") or {}
        if (domain.get("chainId") != self.settings.sx_chain_id
                or str(asset.get("baseToken")).lower() != base_token.lower()
                or asset.get("decimals") != decimals
                or str(asset.get("escrowAddress")).lower() != str(domain.get("verifyingContract")).lower()):
            return used_salt, SubmitOrderResult(ok=False, state="rejected", error_code="sx_network_mismatch")
        try:
            bet_units = stake_to_base_units(stake, decimals)
            order = build_eip712_order(
                market_hash=market_hash,
                base_token=base_token,
                total_bet_size=bet_units,
                percentage_odds=percentage_odds,
                salt=used_salt,
                expiry=expiry,
                maker=self.wallet.signer_address,
                is_maker_betting_outcome_one=is_outcome_one,
            )
            signature = sign_eip712_order(cred.private_key.get_secret_value(), domain, order)
        except SigningError as exc:
            return used_salt, SubmitOrderResult(ok=False, state="rejected", error_code="sign_failed", message=str(exc))

        payload_order = {
            **serialize_order_for_api(order),
            "orderSignature": signature,
            "timeInForce": time_in_force,
            "clientOrderId": client_order_id,
        }
        if time_in_force == "GTC":
            payload_order["postOnly"] = True
        try:
            response = self.client.post_orders_v3(
                cred.sx_api_key.get_secret_value(), [payload_order], wait_for_outcome=True
            )
        except SxBetApiError as exc:
            if exc.status_code in (400, 401, 403, 422):
                raw_code = ""
                if isinstance(getattr(exc, "error_detail", None), dict):
                    val = exc.error_detail.get("message")
                    if isinstance(val, str) and val.strip():
                        raw_code = val.strip()
                if not raw_code and exc.message:
                    raw_code = exc.message.strip()
                error_code = str(raw_code or exc.code)[:80]
                return used_salt, SubmitOrderResult(
                    ok=False, state="rejected", error_code=error_code, message=exc.message
                )
            return used_salt, SubmitOrderResult(ok=False, state="unknown", error_code=exc.code, message=exc.message)

        data = response.get("data")
        results = data if isinstance(data, list) else (data.get("orders") if isinstance(data, dict) else [])
        first = results[0] if isinstance(results, list) and results else {}
        if not isinstance(first, dict):
            return used_salt, SubmitOrderResult(ok=False, state="unknown", error_code="response_unknown")

        return used_salt, parse_submission(first, decimals, stake)

    def cancel_order(self, external_order_id: str) -> dict[str, Any]:
        cred = self._credential()
        try:
            return self.client.delete_orders_v3(cred.sx_api_key.get_secret_value(), [external_order_id])
        except SxBetApiError as exc:
            raise TradingError(exc.code, exc.message, retry_after=exc.retry_after) from exc

    def fetch_orders(self, *, market_hashes: list[str] | None = None) -> list[dict[str, Any]]:
        cred = self._credential()
        try:
            return self.client.get_orders_v3(cred.sx_api_key.get_secret_value(), market_hashes=market_hashes)
        except SxBetApiError as exc:
            raise TradingError(exc.code, exc.message, retry_after=exc.retry_after) from exc

    def fetch_execution(self, order_id: str | None, client_id: str, market_hash: str) -> dict[str, Any]:
        key = self._credential().sx_api_key.get_secret_value()
        order = self.client.get_order(key, order_id, client_id)
        if not order:
            return {"order": None, "fills": []}
        if str(order.get("marketHash")).lower() != market_hash.lower():
            raise TradingError("sx_order_mismatch", "SX market hash mismatch")
        fills = self.client.get_fills(key, order_id=order["id"])
        if any(
            not row.get("id") or row.get("orderId") != order["id"]
            or str(row.get("marketHash")).lower() != market_hash.lower()
            for row in fills
        ):
            raise TradingError("sx_fill_mismatch", "SX fill order mismatch")
        return {"order": order, "fills": list({row["id"]: row for row in fills}.values())}

    def get_realtime_token(self) -> str:
        cred = self._credential()
        try:
            return self.client.get_realtime_token(cred.sx_api_key.get_secret_value())
        except SxBetApiError as exc:
            raise TradingError(exc.code, exc.message, retry_after=exc.retry_after) from exc

    @staticmethod
    def odds_summary(percentage_odds: int) -> dict[str, str]:
        prob = percentage_odds_to_prob(percentage_odds)
        dec = prob_to_decimal_odds(prob)
        return {
            "percentage_odds": str(percentage_odds),
            "implied_prob": canonical_decimal(prob.quantize(Decimal("0.000001"))),
            "decimal_odds": canonical_decimal(dec.quantize(Decimal("0.0001"))),
        }

def parse_submission(first: dict[str, Any], decimals: int, stake: Decimal) -> SubmitOrderResult:
    oid = first.get("orderId")
    if first.get("status") == "FAILED":
        return SubmitOrderResult(ok=False, state="rejected", error_code=str(first.get("failureReason") or "rejected")[:80])
    outcome = first.get("outcome")
    if first.get("status") != "SUBMITTED" or not oid or not isinstance(outcome, dict):
        return SubmitOrderResult(ok=False, state="unknown", external_order_id=oid, error_code="response_unknown")
    state = outcome.get("state")
    mapped = {"RESTED": "pending", "FULLY_FILLED": "filled", "PARTIAL_FILL_RESTED": "partially_filled",
              "PARTIAL_FILL_DONE": "partially_filled", "CANCELLED": "cancelled"}.get(state)
    amount = str(outcome.get("fillAmount", "0"))
    if mapped and amount.isdecimal() and len(amount) <= 78:
        filled = base_units_to_decimal(amount, decimals)
        if ((mapped == "filled" and filled == stake) or
                (mapped == "partially_filled" and 0 < filled < stake) or
                (mapped in ("pending", "cancelled") and not filled)):
            return SubmitOrderResult(ok=mapped != "cancelled", state=mapped, external_order_id=oid,
                                     filled_stake=filled, error_code=str(outcome.get("cancelReason") or "")[:80] or None)
    return SubmitOrderResult(ok=False, state="unknown", external_order_id=oid, error_code="outcome_unconfirmed")
