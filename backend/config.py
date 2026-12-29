from __future__ import annotations

import os
import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

SX_NETWORKS = {
    4162: ("sx.bet", "0x6629ce1cf35cc1329ebb4f63202f3f197b3f050b"),
    79479957: ("toronto.sx.bet", "0x1bc6326ea6af2ab8e4b6bc83418044b1923b2956"),
}


class WalletConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    label: str = Field(min_length=1, max_length=100)
    wallet_address: str
    signer_address: str
    wallet_type: Literal['EOA', 'SX_PROXY'] = 'SX_PROXY'
    credential_ref: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{1,64}$')

    @field_validator('wallet_address', 'signer_address')
    @classmethod
    def validate_address(cls, value: str) -> str:
        if not re.fullmatch(r'0x[0-9a-fA-F]{40}', value):
            raise ValueError('invalid wallet address')
        return value.lower()


class WalletSecrets(BaseModel):
    model_config = ConfigDict(extra='forbid', hide_input_in_errors=True)
    private_key: SecretStr
    sx_api_key: SecretStr


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SXBET_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )
    database_url: SecretStr
    environment: Literal["development", "test", "production"] = "development"
    auth_secret: SecretStr
    agent_read_token: SecretStr | None = None
    public_origin: str
    api_football_key: SecretStr | None = None
    api_football_keys: SecretStr | None = None
    balldontlie_key: SecretStr | None = None
    wallets: list[WalletConfig] = Field(default_factory=list)
    wallet_credentials: dict[str, WalletSecrets] = Field(default_factory=dict, repr=False)
    sx_api_base_url: str = 'https://api.sx.bet'
    sx_ws_url: str = 'wss://realtime.sx.bet/connection/websocket'
    sx_rpc_url: SecretStr | None = None
    sx_chain_id: int = 4162
    sx_default_base_token: str = '0x6629ce1cf35cc1329ebb4f63202f3f197b3f050b'
    parlay_execution_enabled: bool = False
    order_limit_percent: Decimal | None = Field(default=None, gt=0, le=100, allow_inf_nan=False)
    order_limit_floor_usd: Decimal = Field(default=Decimal('1'), ge=0, allow_inf_nan=False)
    max_daily_usd: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    max_morning_usd: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    max_afternoon_usd: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
    ):
        # systemd 凭据模式下禁止从环境变量回退，防止管理员命令误连其他数据库。
        if os.environ.get('CREDENTIALS_DIRECTORY'):
            return init_settings, dotenv_settings
        return init_settings, env_settings, dotenv_settings, file_secret_settings

    @model_validator(mode="after")
    def unique_wallets(self):
        addresses = [wallet.wallet_address for wallet in self.wallets]
        if len(addresses) != len(set(addresses)):
            raise ValueError("duplicate wallet address")
        return self

    @model_validator(mode="after")
    def validate_production_sx(self):
        if self.environment == "production":
            host, token = SX_NETWORKS.get(self.sx_chain_id, ("", ""))
            if (
                not host
                or self.sx_api_base_url != f"https://api.{host}"
                or self.sx_ws_url != f"wss://realtime.{host}/connection/websocket"
                or self.sx_default_base_token != token
            ):
                raise ValueError("SX production API, WebSocket, chain ID and USDC must match one official network")
        return self

    def get_api_football_keys(self) -> list[str]:
        from .sports_sources import parse_api_football_keys

        return parse_api_football_keys(
            self.api_football_key.get_secret_value() if self.api_football_key else None,
            self.api_football_keys.get_secret_value() if self.api_football_keys else None,
        )

    @field_validator("sx_default_base_token")
    @classmethod
    def validate_base_token(cls, value: str) -> str:
        if not re.fullmatch(r'0x[0-9a-fA-F]{40}', value):
            raise ValueError("sx_default_base_token must be a valid EVM address")
        return value.lower()

    @field_validator("sx_api_base_url")
    @classmethod
    def validate_sx_api_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in ("https", "http") or not parsed.hostname:
            raise ValueError("sx_api_base_url must be a valid HTTP(S) URL")
        return value.rstrip("/")

    @field_validator("auth_secret")
    @classmethod
    def validate_auth_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value().encode("utf-8")) < 32 or value.get_secret_value().startswith("CHANGE_ME"):
            raise ValueError("AUTH_SECRET must contain at least 32 bytes")
        return value

    @field_validator("agent_read_token")
    @classmethod
    def validate_agent_read_token(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value()
        if not raw:
            return None
        if len(raw.encode("utf-8")) < 32 or raw.startswith("CHANGE_ME"):
            raise ValueError("AGENT_READ_TOKEN must contain at least 32 bytes")
        return value

    @field_validator("public_origin")
    @classmethod
    def validate_origin(cls, value: str) -> str:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("PUBLIC_ORIGIN must be an HTTPS origin without path")
        return value.rstrip("/")

    @field_validator("database_url")
    @classmethod
    def validate_postgresql_url(cls, value: SecretStr) -> SecretStr:
        try:
            url = make_url(value.get_secret_value())
            valid = (
                url.drivername == "postgresql+psycopg" and bool(url.host) and bool(url.database) and bool(url.username)
            )
        except Exception:
            valid = False
        if not valid:
            raise ValueError("DATABASE_URL must be a postgresql+psycopg URL with host, user and database")
        return value


@lru_cache
def get_settings() -> Settings:
    credential_dir = os.environ.get('CREDENTIALS_DIRECTORY')
    if credential_dir:
        credential_file = Path(credential_dir) / 'sxbet.env'
        if not credential_file.is_file():
            raise RuntimeError('systemd 配置凭据缺失')
        return Settings(_env_file=credential_file)
    return Settings()
