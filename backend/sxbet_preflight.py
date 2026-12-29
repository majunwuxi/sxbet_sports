"""Read-only deployment check. No order creation, signing or cancellation."""

import argparse

from .config import SX_NETWORKS, get_settings
from .exchange_adapter import SxBetAdapter
from .sxbet_client import SxBetClient, close_sxbet_clients


def check(chain, settings=None):
    host, token = SX_NETWORKS[chain]
    url = f"https://api.{host}"
    if settings and (
        settings.sx_api_base_url.rstrip("/") != url
        or settings.sx_ws_url != f"wss://realtime.{host}/connection/websocket"
        or settings.sx_default_base_token.lower() != token
    ):
        raise ValueError("network configuration mismatch")
    client = SxBetClient(url)
    meta = client.get_metadata_obv3(fresh=True)
    asset = meta["activeAsset"]
    if (
        meta["domain"]["chainId"] != chain
        or asset["baseToken"].lower() != token
        or asset["decimals"] != 6
        or int(meta["oddsLadderStepSize"]) <= 0
        or meta["domain"]["verifyingContract"].lower() != asset["escrowAddress"].lower()
    ):
        raise ValueError("unexpected exchange metadata")
    page = client.get_active_markets(page_size=10)
    if not isinstance(page.get("markets"), list):
        raise ValueError("unexpected market response")
    print(f"PASS public network {chain}, markets={len(page['markets'])}")
    if not settings:
        return
    if not settings.wallets:
        raise ValueError("no wallets configured")
    for index, wallet in enumerate(settings.wallets, 1):
        adapter = SxBetAdapter(settings, wallet, client=client)
        if not adapter.get_proxy_balance(token, asset["escrowAddress"], 6):
            raise ValueError("proxy unavailable")
        adapter.get_realtime_token()
        orders = adapter.fetch_orders()
        if page["markets"]:
            adapter.get_orderbook(page["markets"][0]["marketHash"])
        print(f"PASS wallet {index}, active orders={len(orders)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--configured", action="store_true", help="Check configured wallets with authenticated GET only"
    )
    args = parser.parse_args()
    try:
        if args.configured:
            settings = get_settings()
            check(settings.sx_chain_id, settings)
        else:
            for chain in SX_NETWORKS:
                check(chain)
    except Exception as exc:
        print("FAIL", type(exc).__name__, getattr(exc, "code", "check configuration and connectivity"))
        return 1
    finally:
        close_sxbet_clients()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
