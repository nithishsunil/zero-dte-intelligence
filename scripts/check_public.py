"""One-command read-only smoke test for the Public.com SPX options feed.

Run from the repository root after configuring auth.properties:
    python scripts/check_public.py
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

from zdi.analytics import prepare_chain
from zdi.ingestion import normalize_chain
from zdi.public_data import PublicAPIError, PublicMarketDataClient, load_public_credentials


def choose_expiration(expirations: list[str], today: date) -> str:
    """Choose today's expiry when available, otherwise the nearest future expiry."""
    parsed = sorted((date.fromisoformat(value), value) for value in expirations)
    eligible = [value for expiry, value in parsed if expiry >= today]
    if not eligible:
        raise ValueError("Public returned no expiration today or later.")
    return eligible[0]


def main() -> int:
    parser = argparse.ArgumentParser(description="Check Public.com SPX option-chain connectivity.")
    parser.add_argument("--symbol", default="SPX", help="Index symbol (default: SPX).")
    parser.add_argument("--expiration", help="Optional YYYY-MM-DD expiration; defaults to nearest available.")
    args = parser.parse_args()

    secret, account = load_public_credentials()
    if not secret or not account:
        print("FAIL: Public credentials not found.")
        print("Add PUBLIC_SECRET_KEY and PUBLIC_ACCOUNT_NUMBER under [PUBLIC] in auth.properties.")
        return 2

    client = None
    try:
        client = PublicMarketDataClient(secret, account)
        print(f"Connecting to Public.com market data for {args.symbol.upper()}...")
        expirations = client.get_expirations(args.symbol)
        if not expirations:
            print("FAIL: Authentication succeeded, but Public returned no expirations.")
            return 1

        today_ny = datetime.now(ZoneInfo("America/New_York")).date()
        expiration = args.expiration or choose_expiration(expirations, today_ny)
        if expiration not in expirations:
            print(f"FAIL: Requested expiration {expiration} is not in Public's expiration list.")
            return 1

        print(f"Authentication: OK")
        print(f"Available expirations: {len(expirations)}")
        print(f"Selected expiration: {expiration}")
        raw = client.get_option_chain(expiration, args.symbol)
        chain = normalize_chain(raw)
        prepared = prepare_chain(chain)

        calls = int(chain["option_type"].eq("call").sum())
        puts = int(chain["option_type"].eq("put").sum())
        valid_quotes = int(prepared["quote_valid"].sum())
        timestamp_columns = [name for name in ("bid_timestamp", "ask_timestamp") if name in chain]
        stamps = pd.Series(dtype="datetime64[ns, UTC]")
        if timestamp_columns:
            stamps = pd.to_datetime(
                pd.concat([chain[name] for name in timestamp_columns], ignore_index=True),
                errors="coerce",
                utc=True,
            ).dropna()
        print(f"Chain: OK · {len(chain)} contracts ({calls} calls / {puts} puts)")
        print(f"Valid two-sided quotes: {valid_quotes}/{len(chain)}")
        if not stamps.empty:
            newest = stamps.max()
            age_seconds = max(0.0, (pd.Timestamp.now(tz="UTC") - newest).total_seconds())
            print(f"Newest quote timestamp: {newest.isoformat()} ({age_seconds:.0f}s old)")
            if age_seconds > 120:
                print("WARNING: newest provider quote timestamp is over 120 seconds old.")
        else:
            print("WARNING: provider bid/ask timestamps unavailable; quote freshness is unknown.")

        display_columns = [
            name for name in (
                "symbol", "option_type", "strike", "bid", "ask", "volume",
                "open_interest", "delta", "gamma", "iv",
            ) if name in chain.columns
        ]
        print("\nSample contracts:")
        print(chain[display_columns].head(8).to_string(index=False))
        print("\nPASS: Public.com SPX chain is reachable and normalized. Read-only; no orders sent.")
        return 0
    except (PublicAPIError, ValueError, TypeError, KeyError) as exc:
        print(f"FAIL: {exc}")
        return 1
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    raise SystemExit(main())
