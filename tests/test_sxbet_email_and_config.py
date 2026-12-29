"""Unit tests for Fernet SMTP encryption, config validation, and log redaction."""

import pytest

from backend.config import Settings
from backend.email_notifications import decrypt_smtp_password, encrypt_smtp_password
from backend.log_redaction import collect_secrets, redact_text


def test_fernet_smtp_password_round_trip():
    secret = "a" * 40
    token = encrypt_smtp_password(secret, "my-smtp-password-123")
    assert token.startswith("fernet:")
    assert decrypt_smtp_password(secret, token) == "my-smtp-password-123"
    with pytest.raises(ValueError):
        decrypt_smtp_password("b" * 40, token)


def test_settings_and_log_redaction():
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://sxbet:supersecretdbpass@127.0.0.1:5432/sxbet",
        auth_secret="x" * 40,
        public_origin="https://sxbet.example.com",
        sx_rpc_url="https://rpc.sx-rollup.gelato.digital/v2/my_secret_rpc_token_123",
        wallets=[
            {
                "label": "Main",
                "wallet_address": "0x" + "11" * 20,
                "signer_address": "0x" + "11" * 20,
                "wallet_type": "EOA",
                "credential_ref": "main",
            }
        ],
        wallet_credentials={
            "main": {
                "private_key": "0x" + "aa" * 32,
                "sx_api_key": "sx_live_super_secret_key",
            }
        },
    )
    secrets = collect_secrets(settings)
    sample = "Failed calling sx_live_super_secret_key and supersecretdbpass and my_secret_rpc_token_123"
    redacted = redact_text(sample, secrets)
    assert "sx_live_super_secret_key" not in redacted
    assert "supersecretdbpass" not in redacted
    assert "my_secret_rpc_token_123" not in redacted
    assert "[REDACTED]" in redacted
