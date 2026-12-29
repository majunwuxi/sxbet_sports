"""Unit tests for the interactive `.env` generator `backend.init_env`."""

from __future__ import annotations

import getpass
from pathlib import Path

from eth_account import Account

from backend import init_env
from backend.config import Settings


def test_init_env_generates_valid_config_without_leaking_secrets(tmp_path: Path, monkeypatch, capsys):
    eoa = Account.create()
    proxy_signer = Account.create()
    proxy_addr = "0x" + "22" * 20
    db_pass = "p@ss#word/123?"
    api_key_1 = "sx_secret_api_key_one"
    api_key_2 = "sx_secret_api_key_two"

    text_inputs = iter([
        "production",               # env
        "https://sx.example.com",   # origin
        "127.0.0.1",                # db_host
        "5432",                     # db_port
        "sxbet",                    # db_name
        "sxbet",                    # db_user
        "n",                        # agent token
        "n",                        # testnet
        "y",                        # configure wallets
        "wellmax's SX Bet",         # wallet 1 label (contains apostrophe)
        "EOA",                      # wallet 1 type
        "y",                        # add wallet 2
        "My Proxy",                 # wallet 2 label
        "SX_PROXY",                 # wallet 2 type
        proxy_addr,                 # wallet 2 proxy address
        "n",                        # no more wallets
        "y",                        # parlay enabled
        "5",                        # order limit percent
        "2",                        # order limit floor
        "50",                       # max morning
        "100",                      # max afternoon
    ])
    secret_inputs = iter([
        db_pass,                    # db password
        "https://rpc.example.com",  # rpc url
        eoa.key.hex(),              # wallet 1 pk
        api_key_1,                  # wallet 1 api key
        proxy_signer.key.hex(),     # wallet 2 pk
        api_key_2,                  # wallet 2 api key
        "",                         # api football
        "",                         # balldontlie
    ])

    monkeypatch.setattr("builtins.input", lambda _prompt="": next(text_inputs))
    monkeypatch.setattr(getpass, "getpass", lambda _prompt="": next(secret_inputs))

    out_file = tmp_path / "sxbet.env"
    rc = init_env.main(["--output", str(out_file), "--force"])
    assert rc == 0
    assert out_file.is_file()

    captured = capsys.readouterr().out
    for secret in (db_pass, eoa.key.hex(), proxy_signer.key.hex(), api_key_1, api_key_2):
        assert secret not in captured

    loaded = Settings(_env_file=out_file)
    assert loaded.environment == "production"
    assert loaded.public_origin == "https://sx.example.com"
    assert "p%40ss%23word%2F123%3F" in loaded.database_url.get_secret_value()
    assert loaded.parlay_execution_enabled is True
    assert len(loaded.wallets) == 2
    assert loaded.wallets[0].label == "wellmax's SX Bet"
    assert loaded.wallets[0].wallet_address == eoa.address.lower()
    assert loaded.wallets[0].signer_address == eoa.address.lower()
    assert loaded.wallets[1].wallet_address == proxy_addr.lower()
    assert loaded.wallets[1].signer_address == proxy_signer.address.lower()
    assert loaded.wallet_credentials["wallet_1"].sx_api_key.get_secret_value() == api_key_1
    assert loaded.wallet_credentials["wallet_2"].sx_api_key.get_secret_value() == api_key_2
