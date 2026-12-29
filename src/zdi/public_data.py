"""Read-only Public.com market-data client for SPX index options."""
from __future__ import annotations

import configparser
from datetime import date
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pandas as pd

BASE_URL = "https://api.public.com"
AUTH_PATH = "/userapiauthservice/personal/access-tokens"

def load_public_credentials() -> tuple[str | None, str | None]:
    """Load Public credentials from environment first, then local auth.properties.

    Environment variables support GitHub Actions. The local properties file is
    intentionally optional and must never be committed.
    """
    secret = os.getenv("PUBLIC_SECRET_KEY")
    account = os.getenv("PUBLIC_ACCOUNT_NUMBER") or os.getenv("PUBLIC_ACCOUNT_ID")
    properties_path = Path(__file__).resolve().parents[2] / "auth.properties"
    if properties_path.is_file() and (not secret or not account):
        parser = configparser.ConfigParser()
        parser.read(properties_path, encoding="utf-8")
        if parser.has_section("PUBLIC"):
            secret = secret or parser.get("PUBLIC", "PUBLIC_SECRET_KEY", fallback="").strip().strip('"').strip("'") or None
            account = account or (
                parser.get("PUBLIC", "PUBLIC_ACCOUNT_NUMBER", fallback="")
                or parser.get("PUBLIC", "PUBLIC_ACCOUNT_ID", fallback="")
            ).strip().strip('"').strip("'") or None
    return secret, account


class PublicAPIError(RuntimeError):
    """Public API authentication or market-data failure."""

class PublicMarketDataClient:
    """Read-only Public client; no order endpoints are exposed."""
    def __init__(self, secret_key: str | None = None, account_id: str | None = None, *, http_client: httpx.Client | None = None):
        configured_secret, configured_account = load_public_credentials()
        self.secret_key = secret_key or configured_secret
        self.account_id = account_id or configured_account
        if not self.secret_key or not self.account_id:
            raise PublicAPIError("Set PUBLIC_SECRET_KEY and PUBLIC_ACCOUNT_NUMBER in auth.properties or server secrets.")
        self.http = http_client or httpx.Client(base_url=BASE_URL, timeout=20.0)
        self.owns_client = http_client is None
        self.token: str | None = None

    def close(self):
        if self.owns_client:
            self.http.close()

    def _token(self) -> str:
        if self.token:
            return self.token
        response = self.http.post(AUTH_PATH, json={"validityInMinutes": 60, "secret": self.secret_key})
        if response.is_error:
            raise PublicAPIError(f"Public token request failed ({response.status_code}); verify the API secret.")
        token = response.json().get("accessToken")
        if not token:
            raise PublicAPIError("Public authentication response did not contain accessToken.")
        self.token = str(token)
        return self.token

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = self.http.post(path, json=payload, headers={"Authorization": f"Bearer {self._token()}"})
        if response.status_code == 401:
            self.token = None
            response = self.http.post(path, json=payload, headers={"Authorization": f"Bearer {self._token()}"})
        if response.is_error:
            raise PublicAPIError(f"Public market-data request failed ({response.status_code}): {response.text[:300]}")
        return response.json()

    def get_expirations(self, symbol: str = "SPX") -> list[str]:
        result = self._post(
            f"/userapigateway/marketdata/{self.account_id}/option-expirations",
            {"instrument": {"symbol": symbol.upper(), "type": "INDEX"}},
        )
        return sorted(str(item) for item in result.get("expirations", []))

    def get_option_chain(self, expiration: str, symbol: str = "SPX") -> pd.DataFrame:
        result = self._post(
            f"/userapigateway/marketdata/{self.account_id}/option-chain",
            {"instrument": {"symbol": symbol.upper(), "type": "INDEX"}, "expirationDate": expiration},
        )
        rows = []
        retrieved = datetime.now(UTC).isoformat()
        for side in ("calls", "puts"):
            for item in result.get(side, []):
                details = item.get("optionDetails") or {}
                greeks = details.get("greeks") or {}
                instrument = item.get("instrument") or {}
                rows.append({
                    "symbol": instrument.get("symbol"), "expiration": expiration,
                    "strike": details.get("strikePrice"), "option_type": side[:-1],
                    "bid": item.get("bid"), "ask": item.get("ask"),
                    "iv": greeks.get("impliedVolatility"), "delta": greeks.get("delta"),
                    "gamma": greeks.get("gamma"), "theta": greeks.get("theta"),
                    "vega": greeks.get("vega"), "open_interest": item.get("openInterest"),
                    "volume": item.get("volume"), "last": item.get("last"),
                    "bid_timestamp": item.get("bidTimestamp"), "ask_timestamp": item.get("askTimestamp"),
                    "last_timestamp": item.get("lastTimestamp"), "outcome": item.get("outcome"),
                    "source": "Public.com", "retrieved_at": retrieved,
                })
        frame = pd.DataFrame(rows)
        if frame.empty:
            raise PublicAPIError(f"Public returned no SPX option contracts for {expiration}.")
        return frame

 
def choose_expiration(expirations: list[str], today: date) -> str:
    """Choose today's expiry when available, otherwise the nearest future expiry."""
    parsed = sorted((date.fromisoformat(value), value) for value in expirations)
    eligible = [value for expiry, value in parsed if expiry >= today]
    if not eligible:
        raise ValueError("Public returned no expiration today or later.")
    return eligible[0]
