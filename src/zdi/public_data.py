"""Read-only Public.com market-data client for SPX index options."""
from __future__ import annotations

import configparser
import os
from datetime import UTC, date, datetime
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

    def get_spot_quote(self, symbol: str = "SPX") -> dict[str, Any]:
        """Retrieve a read-only real-time index quote and its provider timestamp."""
        result = self._post(
            f"/userapigateway/marketdata/{self.account_id}/quotes",
            {"instruments": [{"symbol": symbol.upper(), "type": "INDEX"}]},
        )
        quotes = result.get("quotes") or []
        quote = next(
            (item for item in quotes
             if (item.get("instrument") or {}).get("symbol", "").upper() == symbol.upper()),
            None,
        )
        if not quote or quote.get("outcome") not in (None, "SUCCESS"):
            raise PublicAPIError(f"Public returned no successful {symbol.upper()} index quote.")
        bid = pd.to_numeric(quote.get("bid"), errors="coerce")
        ask = pd.to_numeric(quote.get("ask"), errors="coerce")
        last = pd.to_numeric(quote.get("last"), errors="coerce")
        if pd.notna(bid) and pd.notna(ask) and bid > 0 and ask >= bid:
            price = float((bid + ask) / 2.0)
            price_source = "bid/ask midpoint"
        elif pd.notna(last) and last > 0:
            price = float(last)
            price_source = "last"
        else:
            raise PublicAPIError(f"Public returned no usable price for {symbol.upper()}.")
        side_times = [
            pd.to_datetime(quote.get(key), errors="coerce", utc=True)
            for key in ("bidTimestamp", "askTimestamp")
        ]
        valid_side_times = [value for value in side_times if not pd.isna(value)]
        timestamp = min(valid_side_times) if len(valid_side_times) == 2 else pd.to_datetime(
            quote.get("lastTimestamp"), errors="coerce", utc=True
        )
        return {
            "symbol": symbol.upper(),
            "price": price,
            "price_source": price_source,
            "bid": float(bid) if pd.notna(bid) else None,
            "ask": float(ask) if pd.notna(ask) else None,
            "last": float(last) if pd.notna(last) else None,
            "timestamp": timestamp.isoformat() if not pd.isna(timestamp) else None,
            "source": "Public.com",
        }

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
    """Return today's expiration only; never substitute a future-dated contract."""
    today_value = today.isoformat()
    valid = {date.fromisoformat(value).isoformat() for value in expirations}
    if today_value not in valid:
        raise ValueError(f"No same-day SPX expiration ({today_value}) is available; 0DTE analysis is paused.")
    return today_value
