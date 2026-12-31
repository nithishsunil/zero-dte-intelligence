"""Read-only Public.com SPX quote audit for butterfly strike levels."""
from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from zdi.public_data import (
    PublicAPIError,
    PublicMarketDataClient,
    choose_expiration,
    load_public_credentials,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch Public SPX spot and selected butterfly-leg quotes.")
    parser.add_argument("--expiration", help="YYYY-MM-DD; defaults to today's New York expiration.")
    parser.add_argument("--strikes", default="7240,7245,7250", help="Comma-separated strikes (default: 7240,7245,7250).")
    parser.add_argument("--symbol", default="SPX")
    parser.add_argument("--output", default="output/public_quote_audit.csv")
    args = parser.parse_args()

    secret, account = load_public_credentials()
    if not secret or not account:
        print("FAIL: Set GitHub Actions secrets PUBLIC_SECRET_KEY and PUBLIC_ACCOUNT_NUMBER.")
        return 2

    client = None
    try:
        client = PublicMarketDataClient(secret, account)
        symbol = args.symbol.upper()
        today = datetime.now(ZoneInfo("America/New_York")).date()
        expirations = client.get_expirations(symbol)
        expiration = args.expiration or choose_expiration(expirations, today)
        if expiration not in expirations:
            raise PublicAPIError(f"Expiration {expiration} is not available from Public.")

        spot = client.get_spot_quote(symbol)
        chain = client.get_option_chain(expiration, symbol)
        strikes = sorted({float(value.strip()) for value in args.strikes.split(",") if value.strip()})
        if not strikes:
            raise ValueError("At least one strike is required.")

        selected = chain[pd.to_numeric(chain["strike"], errors="coerce").isin(strikes)].copy()
        selected = selected.sort_values(["strike", "option_type"])
        if selected.empty:
            raise PublicAPIError(f"No contracts found at requested strikes: {strikes}")

        selected["quote_age_seconds"] = pd.NA
        now = pd.Timestamp.now(tz="UTC")
        for column in ("bid_timestamp", "ask_timestamp"):
            if column in selected:
                stamps = pd.to_datetime(selected[column], errors="coerce", utc=True)
                age = (now - stamps).dt.total_seconds()
                selected[f"{column}_age_seconds"] = age.round(1)
                selected["quote_age_seconds"] = selected["quote_age_seconds"].fillna(age)
        selected["quote_fresh_120s"] = pd.to_numeric(selected["quote_age_seconds"], errors="coerce").le(120)
        selected["expiration"] = expiration
        selected["spot_price"] = spot["price"]
        selected["spot_timestamp"] = spot["timestamp"]
        selected["spot_source"] = spot["source"]

        columns = [
            "symbol", "option_type", "strike", "bid", "ask", "volume", "open_interest",
            "delta", "gamma", "iv", "bid_timestamp", "ask_timestamp",
            "bid_timestamp_age_seconds", "ask_timestamp_age_seconds",
            "quote_age_seconds", "quote_fresh_120s", "expiration",
            "spot_price", "spot_timestamp", "spot_source",
        ]
        columns = [column for column in columns if column in selected.columns]
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        selected[columns].to_csv(output, index=False)

        print("PUBLIC.COM READ-ONLY QUOTE AUDIT")
        print(f"Symbol: {symbol} | Expiration: {expiration}")
        print(f"SPX spot: {spot['price']:.2f} ({spot['price_source']}) | timestamp: {spot['timestamp'] or 'UNKNOWN'}")
        print(f"Requested strikes: {', '.join(f'{strike:g}' for strike in strikes)}")
        print(selected[columns].to_string(index=False))
        print(f"CSV: {output}")
        print("No orders submitted.")
        return 0
    except (PublicAPIError, ValueError, TypeError, KeyError) as exc:
        print(f"FAIL: {exc}")
        return 1
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    raise SystemExit(main())
