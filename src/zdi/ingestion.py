"""CSV normalization and validation for ZDI inputs."""
from __future__ import annotations

import pandas as pd

TRADE_NUMERIC = (
    "quantity", "daysInTrade", "openPrice", "closePrice", "premium", "pnl",
    "ror", "returnPct", "risk", "ev", "alpha", "underlyingOpen", "underlyingClose",
)
TRADE_DATES = ("openDate", "closeDate", "expiration")
CHAIN_REQUIRED = (
    "symbol", "expiration", "strike", "option_type", "bid", "ask", "iv",
    "delta", "gamma", "open_interest", "volume",
)


def normalize_trade_log(frame: pd.DataFrame) -> pd.DataFrame:
    data = frame.copy()
    for column in TRADE_NUMERIC:
        if column in data.columns:
            data[column] = pd.to_numeric(data[column], errors="coerce")
    for column in TRADE_DATES:
        if column in data.columns:
            def to_utc_market_time(value: object) -> pd.Timestamp:
                timestamp = pd.to_datetime(value, errors="coerce")
                if pd.isna(timestamp):
                    return pd.NaT
                if timestamp.tzinfo is None:
                    timestamp = timestamp.tz_localize(
                        "America/New_York", ambiguous="NaT", nonexistent="NaT"
                    )
                return timestamp.tz_convert("UTC")

            data[column] = data[column].map(to_utc_market_time)
    if "pnl" not in data.columns:
        raise ValueError("Trade log must contain a 'pnl' column.")
    data["pnl"] = pd.to_numeric(data["pnl"], errors="coerce")
    return data


def normalize_chain(frame: pd.DataFrame) -> pd.DataFrame:
    data = frame.copy()
    missing = [column for column in CHAIN_REQUIRED if column not in data.columns]
    if missing:
        raise ValueError(f"Options chain missing required columns: {', '.join(missing)}")
    data["option_type"] = data["option_type"].astype(str).str.lower().str.strip()
    invalid = sorted(set(data["option_type"].dropna()) - {"call", "put"})
    if invalid:
        raise ValueError(f"option_type must be 'call' or 'put'; found: {invalid}")
    numeric = ("strike", "bid", "ask", "iv", "delta", "gamma", "open_interest", "volume")
    for column in numeric:
        data[column] = pd.to_numeric(data[column], errors="coerce")
    data["expiration"] = pd.to_datetime(data["expiration"], errors="coerce", utc=True)
    return data
