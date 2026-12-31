"""GitHub-hosted, read-only full ZDI scan using Public.com market data."""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from zdi.analytics import analyze_intraday_market, build_sampled_candles, prepare_chain
from zdi.public_data import PublicAPIError, PublicMarketDataClient, choose_expiration, load_public_credentials
from zdi.risk_settings import load_max_risk_per_spread
from zdi.strategy import evaluate_neutral_structures, evaluate_vertical_spreads


def quote_age_seconds(timestamp: object, now: pd.Timestamp | None = None) -> float | None:
    parsed = pd.to_datetime(timestamp, errors="coerce", utc=True)
    if pd.isna(parsed):
        return None
    clock = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    if clock.tzinfo is None:
        clock = clock.tz_localize("UTC")
    else:
        clock = clock.tz_convert("UTC")
    age = (clock - parsed).total_seconds()
    return float(age) if age >= 0 else None


def chain_diagnostics(prepared: pd.DataFrame) -> pd.DataFrame:
    """Explain contract-level exclusions used by the candidate selector."""
    data = prepared.copy()
    reasons = []
    for row in data.itertuples(index=False):
        flags = []
        if not bool(row.quote_valid):
            flags.append("INVALID_QUOTE")
        if not bool(row.quote_fresh):
            flags.append("STALE_OR_UNKNOWN_TIMESTAMP")
        if not bool(row.liquid_enough):
            flags.append("LIQUIDITY_GATE_FAILED")
        reasons.append(";".join(flags) if flags else "PASSED_CONTRACT_GATES")
    data["gate_result"] = reasons
    return data


def run_scan(*, expiration: str | None, sample_minutes: int, poll_seconds: int,
             output_dir: Path, symbol: str = "SPX") -> dict[str, object]:
    secret, account = load_public_credentials()
    if not secret or not account:
        raise PublicAPIError("Set PUBLIC_SECRET_KEY and PUBLIC_ACCOUNT_NUMBER in GitHub Actions secrets.")

    output_dir.mkdir(parents=True, exist_ok=True)
    client = PublicMarketDataClient(secret, account)
    samples: list[dict[str, object]] = []
    try:
        today = datetime.now(ZoneInfo("America/New_York")).date()
        expirations = client.get_expirations(symbol)
        selected_expiration = expiration or choose_expiration(expirations, today)
        if selected_expiration not in expirations:
            raise PublicAPIError(f"Expiration {selected_expiration} is not available from Public.")
        if selected_expiration != today.isoformat():
            raise PublicAPIError("Full 0DTE scan only permits today's America/New_York expiration.")

        poll_count = max(20, (sample_minutes * 60 + poll_seconds - 1) // poll_seconds)
        print(f"Sampling {symbol} quotes for about {sample_minutes} minutes ({poll_count} polls, {poll_seconds}s interval).")
        for index in range(poll_count):
            quote = client.get_spot_quote(symbol)
            now = pd.Timestamp.now(tz="UTC")
            age = quote_age_seconds(quote.get("timestamp"), now)
            if age is None or age > 120:
                raise PublicAPIError("SPX spot quote is stale or has unknown timestamp; sampled regime is blocked.")
            samples.append({"timestamp": now.isoformat(), "price": float(quote["price"])})
            if index + 1 < poll_count:
                time.sleep(poll_seconds)

        sample_frame = pd.DataFrame(samples)
        candles = build_sampled_candles(sample_frame, interval="1min")
        bars_path = output_dir / "sampled_spx_bars.csv"
        candles.to_csv(bars_path, index=False)

        market: dict[str, object] | None = None
        if len(candles) >= 20:
            market = analyze_intraday_market(candles)
        else:
            print(f"WAIT: only {len(candles)} one-minute bars; 20 are required.")

        # Fetch a fresh spot and chain only after the tape-sampling window.
        spot = client.get_spot_quote(symbol)
        spot_age = quote_age_seconds(spot.get("timestamp"))
        chain = client.get_option_chain(selected_expiration, symbol)
        prepared = prepare_chain(chain, float(spot["price"]))
        diagnostics = chain_diagnostics(prepared)
        diagnostics.to_csv(output_dir / "chain_diagnostics.csv", index=False)

        risk_cap = load_max_risk_per_spread()
        setup: dict[str, object]
        if market is None:
            setup = {"status": "WAIT", "reason": "At least 20 locally sampled one-minute SPX bars are required.",
                     "candidates": [], "candidate_count": 0}
        elif spot_age is None or spot_age > 120:
            setup = {"status": "WAIT", "reason": "SPX spot quote is stale or has unknown timestamp.",
                     "candidates": [], "candidate_count": 0}
        elif str(market.get("regime", "")).upper() in {"NEUTRAL", "NEUTRAL / MIXED"}:
            setup = evaluate_neutral_structures(
                prepared, market, float(spot["price"]),
                expected_expiration=selected_expiration, max_risk_per_spread=risk_cap,
            )
        else:
            setup = evaluate_vertical_spreads(
                prepared, market, float(spot["price"]),
                expected_expiration=selected_expiration, max_risk_per_spread=risk_cap,
                spot_quote_age_seconds=spot_age,
            )

        candidates = setup.get("candidates", [])
        candidates_frame = pd.DataFrame(candidates)
        candidates_frame.to_csv(output_dir / "ranked_candidates.csv", index=False)
        summary = {
            "generated_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
            "generated_at_et": pd.Timestamp.now(tz="America/New_York").isoformat(),
            "source": "Public.com",
            "symbol": symbol,
            "expiration": selected_expiration,
            "spot": spot,
            "spot_quote_age_seconds": spot_age,
            "sample_count": len(samples),
            "sampled_bar_count": len(candles),
            "market": market,
            "market_data": {
                "contracts_received": int(len(chain)),
                "fresh_contracts": int(prepared["quote_fresh"].sum()),
                "liquid_contracts": int(prepared["liquid_enough"].sum()),
                "fresh_liquid_contracts": int((prepared["quote_fresh"] & prepared["liquid_enough"]).sum()),
            },
            "risk_filter_max_loss_per_spread": risk_cap,
            "setup": setup,
            "candidate_count": len(candidates),
            "guardrails": [
                "Read-only Public.com market data; no broker connection or orders.",
                "Same-day America/New_York expiration only.",
                "At least 20 locally sampled one-minute bars required for regime.",
                "All candidates are research-only estimates; fills, fees and slippage are not modeled.",
                "Entry-window eligibility is a workflow guardrail, not a validated predictive edge.",
            ],
        }
        (output_dir / "scan_summary.json").write_text(
            json.dumps(summary, indent=2, default=str), encoding="utf-8"
        )
        print("ZDI FULL SCAN RESULT")
        print(f"SPX: {spot['price']:.2f} | spot quote age: {spot_age if spot_age is not None else 'UNKNOWN'}s")
        print(f"Expiration: {selected_expiration} | sampled bars: {len(candles)}")
        print(f"Market regime: {market.get('regime') if market else 'WAIT'}")
        print(f"Market indicators: {json.dumps(market, default=str) if market else 'Unavailable'}")
        print(f"Candidate status: {setup.get('status')} | candidates: {len(candidates)}")
        print(f"Reason: {setup.get('reason', '')}")
        if candidates:
            display = candidates_frame.drop(columns=["ranking_components"], errors="ignore")
            print(display.to_string(index=False))
        print("Artifacts: scan_summary.json, ranked_candidates.csv, chain_diagnostics.csv, sampled_spx_bars.csv")
        print("No orders submitted.")
        return summary
    finally:
        client.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the complete read-only ZDI scan on GitHub Actions.")
    parser.add_argument("--expiration", help="Optional expiration; must be today's New York date.")
    parser.add_argument("--sample-minutes", type=int, default=21)
    parser.add_argument("--poll-seconds", type=int, default=15)
    parser.add_argument("--output-dir", default="output/full_scan")
    args = parser.parse_args()
    if args.sample_minutes < 20 or args.poll_seconds < 5:
        parser.error("Use at least 20 sampling minutes and a polling interval of at least 5 seconds.")
    try:
        run_scan(
            expiration=args.expiration,
            sample_minutes=args.sample_minutes,
            poll_seconds=args.poll_seconds,
            output_dir=Path(args.output_dir),
        )
        return 0
    except (PublicAPIError, ValueError, TypeError, KeyError) as exc:
        print(f"FULL SCAN FAILED: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
