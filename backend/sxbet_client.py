"""HTTP client for SX Bet OBv3 REST API with persistent pooling and metadata caching."""

from __future__ import annotations

import re
import threading
import time
from typing import Any
from urllib.parse import quote

import httpx


class SxBetApiError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: int | None = None,
        error_detail: dict[str, Any] | None = None,
    ):
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retry_after = retry_after
        self.error_detail = error_detail
        super().__init__(message)


_METADATA_TTL_SECONDS = 60
_CLIENT_LOCK = threading.Lock()
_SHARED_CLIENT: httpx.Client | None = None
_META_LOCK = threading.Lock()
_META_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def _get_shared_client() -> httpx.Client:
    global _SHARED_CLIENT
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is None or _SHARED_CLIENT.is_closed:
            _SHARED_CLIENT = httpx.Client(
                timeout=20.0,
                follow_redirects=False,
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20),
            )
        return _SHARED_CLIENT


def close_sxbet_clients() -> None:
    global _SHARED_CLIENT
    with _CLIENT_LOCK:
        client = _SHARED_CLIENT
        _SHARED_CLIENT = None
    with _META_LOCK:
        _META_CACHE.clear()
    if client is not None:
        try:
            client.close()
        except Exception:
            pass


def _retry_after(response: httpx.Response) -> int | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(0, int(float(raw)))
    except ValueError:
        return None


class SxBetClient:
    def __init__(self, base_url: str = "https://api.sx.bet", http_client: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/")
        self._injected_client = http_client

    @property
    def _client(self) -> httpx.Client:
        return self._injected_client if self._injected_client is not None else _get_shared_client()

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        api_key: str | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if api_key:
            headers["x-sx-api-key"] = api_key
        url = f"{self.base_url}{path}"
        try:
            response = self._client.request(
                method,
                url,
                params=params,
                json=json_body,
                headers=headers,
                timeout=timeout,
                follow_redirects=False,
            )
        except httpx.TimeoutException as exc:
            raise SxBetApiError("sx_timeout", "SX Bet 接口请求超时") from exc
        except httpx.RequestError as exc:
            raise SxBetApiError("sx_network_error", "无法连接 SX Bet 接口") from exc

        if response.status_code == 429:
            raise SxBetApiError(
                "sx_rate_limited", "SX Bet 接口限频，请稍后重试", status_code=429, retry_after=_retry_after(response)
            )
        if response.status_code in (401, 403):
            detail = ""
            try:
                err_body = response.json()
                if isinstance(err_body, dict):
                    detail = str(err_body.get("message") or "").strip()
            except ValueError:
                detail = ""
            if response.status_code == 401:
                msg = "SX Bet API Key 无效（401）"
            else:
                msg = "SX Bet 拒绝访问，可能受地区或权限限制（403）"
            if detail:
                msg = f"{msg}: {detail}"
            raise SxBetApiError("sx_unauthorized", msg, status_code=response.status_code)
        if response.status_code >= 500:
            raise SxBetApiError(
                "sx_server_error", f"SX Bet 服务异常 ({response.status_code})", status_code=response.status_code
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise SxBetApiError("sx_invalid_json", "SX Bet 返回非 JSON 响应", status_code=response.status_code) from exc

        if response.status_code >= 400:
            err_msg = ""
            err_detail = body if isinstance(body, dict) else None
            if err_detail is not None:
                err_msg = str(err_detail.get("message") or err_detail.get("error") or "")
            raise SxBetApiError(
                "sx_request_rejected",
                err_msg or f"SX Bet 拒绝请求 ({response.status_code})",
                status_code=response.status_code,
                error_detail=err_detail,
            )
        if not isinstance(body, dict):
            raise SxBetApiError("sx_invalid_response", "SX Bet 响应格式无效", status_code=response.status_code)
        if body.get("status") == "failure":
            raise SxBetApiError("sx_failure", str(body.get("message") or "SX Bet request failed"))
        return body

    def get_metadata_obv3(self, *, fresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not fresh:
            with _META_LOCK:
                entry = _META_CACHE.get(self.base_url)
                if entry is not None and entry[0] > now:
                    return entry[1]
        body = self._request("GET", "/metadata/obv3")
        data = body.get("data")
        if not isinstance(data, dict):
            raise SxBetApiError("sx_metadata_invalid", "OBv3 元数据格式无效")
        with _META_LOCK:
            _META_CACHE[self.base_url] = (time.monotonic() + _METADATA_TTL_SECONDS, data)
        return data

    def get_sports(self) -> list[dict[str, Any]]:
        body = self._request("GET", "/sports")
        data = body.get("data")
        return data if isinstance(data, list) else []

    def get_active_markets(
        self,
        *,
        sport_ids: list[int] | None = None,
        league_ids: list[int] | None = None,
        only_main_line: bool = False,
        page_size: int = 50,
        next_key: str | None = None,
        event_id: str | None = None,
        game_time: int | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"pageSize": min(max(page_size, 1), 100)}
        if event_id:
            params["eventId"] = event_id
        if game_time is not None:
            params["gameTime"] = game_time
        if sport_ids:
            params["sportIds"] = ",".join(str(x) for x in sport_ids)
        if league_ids:
            if len(league_ids) != 1:
                raise ValueError("SX supports one leagueId per request")
            params["leagueId"] = str(league_ids[0])
        if only_main_line:
            params["onlyMainLine"] = "true"
        if next_key:
            params["paginationKey"] = next_key
        body = self._request("GET", "/markets/active", params=params)
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    def request_parlay(
        self, requestor: str, base_token: str, legs: dict[str, bool], api_key: str,
    ) -> tuple[str, int | None]:
        """Website RFQ contract. Never retry a POST or copy browser credentials."""
        payload = {
            "requestor": requestor,
            "baseToken": base_token,
            "chainVersion": "SXR",
            "legs": [{"marketHash": key, "bettingOutcomeOne": side} for key, side in legs.items()],
        }
        body = self._request("POST", "/markets/parlay", json_body=payload, api_key=api_key, timeout=5)
        data = body.get("data", body)
        if not isinstance(data, dict) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", str(data.get("marketHash"))):
            raise SxBetApiError("sx_invalid_response", "SX 未返回有效的串关市场哈希")
        expiry = data.get("expiry")
        if expiry is not None and (type(expiry) is not int or not 10**12 <= expiry < 10**13):
            raise SxBetApiError("sx_invalid_response", "SX 返回的串关到期时间无效")
        return data["marketHash"].lower(), expiry

    def find_market(self, market_hash: str) -> dict[str, Any]:
        rows = self._request("GET", "/markets/find", params={"marketHashes": market_hash.lower()}).get("data")
        for row in rows or []:
            if str(row.get("marketHash")).lower() == market_hash.lower() and row.get("status") == "ACTIVE":
                return row
        raise SxBetApiError("sx_market_missing", "SX market unavailable")

    def best_taker_odds(self, hashes: list[str], api_key: str) -> dict[str, dict]:
        result = {}
        for start in range(0, len(hashes), 80):
            data = self._request(
                "GET", "/orders-v3/odds/best",
                params={"marketHashes": ",".join(hashes[start:start + 80]), "showTakerPerspective": "true"},
                api_key=api_key,
            ).get("data")
            if not isinstance(data, dict) or not isinstance(data.get("bestOdds"), list):
                raise SxBetApiError("invalid_odds", "SX Bet 报价格式无效")
            for row in data["bestOdds"]:
                result[row["marketHash"].lower()] = row
        return result

    def event_taker_books(self, event_id: str, api_key: str) -> dict[str, dict]:
        rows = self._pages(
            "/orderbook-v3/snapshot/event", api_key, "markets", eventId=event_id, showTakerPerspective="true"
        )
        return {row["marketHash"].lower(): row for row in rows}

    def get_orderbook_snapshot(
        self,
        market_hash: str,
        api_key: str,
        *,
        show_taker_perspective: bool = True,
    ) -> dict[str, Any]:
        body = self._request(
            "GET",
            "/orderbook-v3/snapshot/market",
            params={
                "marketHash": market_hash.lower(),
                "showTakerPerspective": "true" if show_taker_perspective else "false",
            },
            api_key=api_key,
        )
        data = body.get("data")
        return data if isinstance(data, dict) else body

    def post_orders_v3(
        self,
        api_key: str,
        orders: list[dict[str, Any]],
        *,
        wait_for_outcome: bool = True,
    ) -> dict[str, Any]:
        payload = {"waitForOutcome": bool(wait_for_outcome), "orders": orders}
        return self._request("POST", "/orders-v3", json_body=payload, api_key=api_key, timeout=25.0)

    def _pages(self, path: str, key: str, field: str, **params: str) -> list[dict[str, Any]]:
        rows = []
        seen = set()
        while True:
            data = self._request("GET", path, params=dict(params), api_key=key).get("data")
            page = data.get(field) if isinstance(data, dict) else None
            if not isinstance(page, list) or not all(isinstance(row, dict) for row in page):
                raise SxBetApiError("sx_invalid_response", f"Invalid {field} response")
            rows.extend(page)
            cursor = data.get("nextKey")
            if not cursor:
                return rows
            if not isinstance(cursor, str) or cursor in seen or len(seen) >= 1000:
                raise SxBetApiError("sx_bad_cursor", "Invalid SX pagination cursor")
            seen.add(cursor)
            params["nextKey"] = cursor

    def get_orders_v3(self, api_key: str, *, market_hashes: list[str] | None = None) -> list[dict[str, Any]]:
        if not market_hashes:
            return self._pages("/orders-v3", api_key, "orders")
        return [
            row
            for h in dict.fromkeys(market_hashes)
            for row in self._pages("/orders-v3", api_key, "orders", marketHash=h.lower())
        ]

    def get_order(self, api_key: str, order_id: str | None, client_id: str) -> dict[str, Any] | None:
        path = "/orders-v3/" + (quote(order_id, safe="") if order_id else "client/" + quote(client_id, safe=""))
        try:
            data = self._request("GET", path, api_key=api_key).get("data")
        except SxBetApiError as exc:
            if exc.status_code == 404:
                return None
            raise
        order = data.get("order") if isinstance(data, dict) else None
        if (
            not isinstance(order, dict)
            or not order.get("id")
            or (order_id and order["id"] != order_id)
            or (not order_id and order.get("clientOrderId") != client_id)
        ):
            raise SxBetApiError("sx_invalid_order", "Unexpected SX order identity")
        return order

    def delete_orders_v3(self, api_key: str, order_ids: list[str]) -> dict[str, Any]:
        return self._request(
            "DELETE", "/orders-v3", json_body={"orders": [{"orderId": i} for i in order_ids]}, api_key=api_key
        )

    def delete_market_orders_v3(self, api_key: str, market_hash: str) -> dict[str, Any]:
        return self._request("DELETE", "/orders-v3/market", params={"marketHash": market_hash.lower()}, api_key=api_key)

    def get_fills(self, api_key: str, *, order_id: str) -> list[dict[str, Any]]:
        return self._pages("/fills-v3", api_key, "fills", orderId=order_id)

    def get_balance_v3(self, api_key: str) -> list[dict[str, Any]]:
        data = self._request("GET", "/user/balance-v3", api_key=api_key).get("data")
        if not isinstance(data, dict) or not isinstance(data.get("balances"), list):
            raise SxBetApiError("sx_invalid_balance", "Invalid SX balance response")
        return data["balances"]

    def get_realtime_token(self, api_key: str) -> str:
        body = self._request("GET", "/user/realtime-token-v3/api-key", api_key=api_key)
        token = body.get("token")
        if not token and isinstance(body.get("data"), dict):
            token = body["data"].get("token")
        if not isinstance(token, str) or not token:
            raise SxBetApiError("sx_ws_token_missing", "SX Bet 未返回有效的实时订阅令牌")
        return token
