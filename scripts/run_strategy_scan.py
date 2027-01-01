"""Full SPX strategy scan with guarded Alpaca Paper-only order submission."""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

import pandas as pd

from zdi.alpaca_execution import (
    AlpacaExecutionError,
    AlpacaPaperClient,
    execute_qualifying_candidates,
    load_alpaca_credentials,
    paper_account_dedicated_to_zdi,
    paper_guardian_ready,
    verify_paper_account,
)
from zdi.analytics import (
    analyze_intraday_market,
    assess_market_readiness,
    build_sampled_candles,
    is_market_snapshot_fresh,
    prepare_chain,
)
from zdi.entry_guard import require_entry_permission
from zdi.execution_lock import paper_execution_lock
from zdi.ingestion import normalize_chain
from zdi.public_data import (
    PublicAPIError,
    PublicMarketDataClient,
    choose_expiration,
    load_public_credentials,
)
from zdi.risk_settings import load_strategy_risk_limits
from zdi.strategy import (
    evaluate_long_options,
    evaluate_neutral_structures,
    evaluate_vertical_spreads,
)


def paper_auto_execution_enabled() -> bool:
    """Require an explicit opt-in; default to scan-only until risk controls are integrated."""
    return os.getenv("ZDI_AUTO_EXECUTION_ENABLED", "false").strip().lower() == "true"


def _age(timestamp: str | None) -> float | None:
    stamp = pd.to_datetime(timestamp, errors="coerce", utc=True)
    if pd.isna(stamp):
        return None
    value = (pd.Timestamp.now(tz="UTC") - stamp).total_seconds()
    return float(value) if 0 <= value <= 120 else None


def collect_samples(client: PublicMarketDataClient, minutes: int, interval: int) -> pd.DataFrame:
    if minutes < 20 or interval < 15:
        raise ValueError("Sampling must span at least 20 minutes; interval must be at least 15 seconds.")
    rows: list[dict[str, Any]] = []
    stale = 0
    for index in range(minutes + 1):
        quote = client.get_spot_quote("SPX")
        age = _age(quote.get("timestamp"))
        if age is None:
            stale += 1
            print("Rejected stale/unknown SPX quote.")
        else:
            stale = 0
            rows.append({"timestamp": quote["timestamp"], "price": float(quote["price"]), "quote_age_seconds": round(age, 2)})
            print("SPX sample " + str(index + 1) + "/" + str(minutes + 1) + " · " + format(float(quote["price"]), ",.2f") + " · " + format(age, ".1f") + "s")
        if stale >= 3:
            raise PublicAPIError("Three consecutive stale SPX quotes; stopped fail-closed.")
        if index < minutes:
            time.sleep(interval)
    samples = pd.DataFrame(rows)
    if len(build_sampled_candles(samples)) < 20:
        raise PublicAPIError("Fewer than 20 valid one-minute SPX bars were sampled.")
    return samples


def evaluate_regime_strategies(chain: pd.DataFrame, market: dict[str, Any], spot: float, limits: dict[str, float], expiry: str, spot_age: float) -> dict[str, dict[str, Any]]:
    regime = str(market.get("regime", "")).upper()
    if regime in {"BULLISH", "BEARISH"}:
        return {
            ("bull_put_credit_spread" if regime == "BULLISH" else "bear_call_credit_spread"): evaluate_vertical_spreads(
                chain, market, spot, expected_expiration=expiry,
                max_risk_per_spread=limits["credit_spread"], spot_quote_age_seconds=spot_age,
            ),
            ("long_call" if regime == "BULLISH" else "long_put"): evaluate_long_options(
                chain, market, spot, expected_expiration=expiry,
                max_risk_per_call=limits["long_call"], max_risk_per_put=limits["long_put"],
                spot_quote_age_seconds=spot_age,
            ),
        }
    neutral = evaluate_neutral_structures(
        chain, market, spot, expected_expiration=expiry,
        max_risk_per_condor=limits["iron_condor"],
        max_risk_per_butterfly=limits["iron_butterfly"],
    )
    result = {}
    for label, key in (("IRON CONDOR", "iron_condor"), ("IRON BUTTERFLY", "iron_butterfly")):
        rows = [row for row in neutral.get("candidates", []) if row.get("strategy") == label]
        result[key] = {**neutral, "status": "CANDIDATES" if rows else "WAIT", "candidate_count": len(rows), "candidates": rows}
    return result


def _safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(v) for v in value]
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return value.item() if hasattr(value, "item") else value


def write_report(out: Path, expiry: str, quote: dict[str, Any], market: dict[str, Any], readiness: dict[str, Any], limits: dict[str, float], results: dict[str, dict[str, Any]], execution_result: dict[str, Any], samples: pd.DataFrame, bars: pd.DataFrame, chain: pd.DataFrame) -> None:
    out.mkdir(parents=True, exist_ok=True)
    candidates = [c for result in results.values() for c in result.get("candidates", [])]
    report = {
        "generated_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
        "symbol": "SPX", "expiration": expiry, "spot_quote": quote,
        "market": market, "readiness": readiness, "risk_limits": limits,
        "strategy_results": results, "candidate_count": len(candidates),
        "execution": execution_result,
        "disclaimer": "Paper-only execution. Scores are heuristics, not probabilities. No live orders are possible from this runner.",
    }
    (out / "strategy_scan.json").write_text(json.dumps(_safe(report), indent=2, default=str), encoding="utf-8")
    samples.to_csv(out / "spot_samples.csv", index=False)
    bars.to_csv(out / "sampled_spx_bars.csv", index=False)
    chain.to_csv(out / "prepared_option_chain.csv", index=False)
    frame = pd.DataFrame(candidates)
    for col in frame.columns:
        if frame[col].map(lambda x: isinstance(x, (dict, list))).any():
            frame[col] = frame[col].map(lambda x: json.dumps(_safe(x), default=str) if isinstance(x, (dict, list)) else x)
    frame.to_csv(out / "ranked_candidates.csv", index=False)
    lines = [
        "# ZDI full SPX strategy scan", "",
        "- Expiration: " + expiry,
        "- SPX: " + format(float(quote["price"]), ",.2f"),
        "- Quote timestamp: " + str(quote.get("timestamp")),
        "- Regime: " + str(market.get("regime")),
        "- RSI14: " + str(market.get("rsi14")),
        "- Readiness: " + str(readiness.get("status")) + " — " + str(readiness.get("reason")),
        "- Total candidates: " + str(len(candidates)), "", "## Strategy results", "",
    ]
    for name, result in results.items():
        lines += ["### " + name.replace("_", " ").title() + " — " + result.get("status", "UNKNOWN"), result.get("reason", "")]
        for c in result.get("candidates", [])[:5]:
            risk = c.get("max_loss", c.get("premium_risk", 0))
            lines.append("- Rank " + str(c.get("rank", "—")) + " · " + str(c.get("strategy")) + " · score " + str(c.get("ranking_score", "—")) + " · max risk $" + format(float(risk), ",.2f"))
        lines.append("")
    lines += ["## Risk limits", ""] + ["- " + k + ": $" + format(v, ",.0f") for k, v in limits.items()]
    lines += ["", "## Alpaca Paper execution", "", "- Status: " + str(execution_result.get("status")), "- Reason: " + str(execution_result.get("reason", ""))]
    account = execution_result.get("account_verification", {})
    if account:
        lines.append("- Verified paper account: options level " + str(account.get("options_trading_level")) + " · options buying power $" + format(float(account.get("options_buying_power", 0)), ",.2f"))
    for order in execution_result.get("orders", []):
        label = str(order.get("strategy") or "Existing ZDI order")
        fills = str(order.get("filled_quantity", "0")) + " filled @ " + str(order.get("filled_average_price", "—"))
        lines.append("- " + label + ": " + str(order.get("status", order.get("broker_status", "UNKNOWN"))) + " · order " + str(order.get("order_id", "—")) + " · " + str(order.get("client_order_id", "")) + " · " + fills)
    lines += ["", "Public.com is read-only. Order routing is pinned to Alpaca Paper; no live endpoint is configured."]
    (out / "strategy_scan.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Full ZDI SPX scan and Alpaca Paper-only execution.")
    parser.add_argument("--sample-minutes", type=int, default=20)
    parser.add_argument("--sample-interval-seconds", type=int, default=60)
    parser.add_argument("--output-dir", default="output/strategy-scan")
    args = parser.parse_args()
    secret, account = load_public_credentials()
    if not secret or not account:
        print("FAIL: Configure PUBLIC_SECRET_KEY and PUBLIC_ACCOUNT_NUMBER as GitHub Actions secrets.")
        return 2
    client = None
    try:
        client = PublicMarketDataClient(secret, account)
        expirations = client.get_expirations("SPX")
        expiry = choose_expiration(expirations, pd.Timestamp.now(tz="America/New_York").date())
        print("Exact same-day expiration: " + expiry)
        samples = collect_samples(client, args.sample_minutes, args.sample_interval_seconds)
        bars = build_sampled_candles(samples)
        market = analyze_intraday_market(bars)
        if not is_market_snapshot_fresh(market):
            raise PublicAPIError("Sampled market regime is stale; strategies blocked.")
        quote = client.get_spot_quote("SPX")
        spot_age = _age(quote.get("timestamp"))
        if spot_age is None:
            raise PublicAPIError("Final SPX quote is stale or timestamp unknown.")
        spot = float(quote["price"])
        chain = prepare_chain(normalize_chain(client.get_option_chain(expiry, "SPX")), spot)
        readiness = assess_market_readiness(chain, spot)
        limits = load_strategy_risk_limits()
        all_names = ("bull_put_credit_spread", "bear_call_credit_spread", "long_call", "long_put", "iron_condor", "iron_butterfly")
        if readiness["status"] == "READY FOR ANALYSIS":
            results = evaluate_regime_strategies(chain, market, spot, limits, expiry, spot_age)
            for name in all_names:
                if name not in results:
                    results[name] = {"status": "SUPPRESSED", "reason": "Not eligible in " + str(market["regime"]) + " regime.", "candidate_count": 0, "candidates": []}
        else:
            results = {name: {"status": "WAIT", "reason": str(readiness["reason"]), "candidate_count": 0, "candidates": []} for name in all_names}
        if not paper_auto_execution_enabled():
            execution_result = {
                "status": "AUTO_EXECUTION_PAUSED",
                "reason": "Scan-only mode: Paper order submission stays disabled until the durable ledger, S3 lockout enforcement, and independent guardian are integrated and verified.",
                "orders": [],
            }
        elif not paper_account_dedicated_to_zdi():
            execution_result = {
                "status": "BLOCKED_ACCOUNT_OWNERSHIP",
                "reason": "Set ZDI_PAPER_ACCOUNT_DEDICATED=true only after confirming this Alpaca Paper account has no manual SPXW positions or orders.",
                "orders": [],
            }
        elif not paper_guardian_ready():
            execution_result = {
                "status": "BLOCKED_GUARDIAN_NOT_READY",
                "reason": "Set ZDI_GUARDIAN_READY=true only after the Paper guardian is deployed, scheduled, and alerting is verified.",
                "orders": [],
            }
        else:
            # One S3 mutex serializes scan submissions against the emergency guardian.
            try:
                import boto3
                state_bucket = os.getenv("ZDI_STATE_BUCKET", "").strip()
                state_s3 = boto3.client("s3")
                with paper_execution_lock(state_s3, state_bucket):
                    require_entry_permission(state_s3, state_bucket)
                    alpaca_key, alpaca_secret = load_alpaca_credentials()
                    if not alpaca_key or not alpaca_secret:
                        execution_result = {"status": "BLOCKED", "reason": "AL_PAPER_KEY and AL_PAPER_SECRET are required; no order was submitted.", "orders": []}
                    else:
                        alpaca = AlpacaPaperClient(alpaca_key, alpaca_secret)
                        try:
                            account_summary = verify_paper_account(alpaca)
                            execution_result = execute_qualifying_candidates(
                                results, alpaca, expiry, limits, spot_quote_age_seconds=spot_age,
                                min_score=float(os.getenv("ZDI_MIN_AUTO_ORDER_SCORE", "70")),
                                max_orders_per_scan=int(os.getenv("ZDI_MAX_ORDERS_PER_SCAN", "1")),
                                max_orders_per_day=int(os.getenv("ZDI_MAX_ORDERS_PER_DAY", "1")),
                                max_contracts=int(os.getenv("ZDI_MAX_CONTRACTS_PER_ORDER", "1")),
                                account_snapshot=account_summary,
                                ledger_s3=state_s3,
                                ledger_bucket=state_bucket,
                            )
                            execution_result["account_verification"] = account_summary
                        except (AlpacaExecutionError, ValueError, TypeError) as exc:
                            execution_result = {"status": "BLOCKED", "reason": str(exc), "orders": []}
                        finally:
                            alpaca.close()
            except Exception as exc:  # noqa: BLE001 — lock or state uncertainty blocks entries
                execution_result = {
                    "status": "BLOCKED_BY_ENTRY_GUARD",
                    "reason": "Persistent lockout or Paper execution mutex failed: " + str(exc),
                    "orders": [],
                }
        out = Path(args.output_dir)
        write_report(out, expiry, quote, market, readiness, limits, results, execution_result, samples, bars, chain)
        print("ZDI FULL STRATEGY SCAN COMPLETE · regime " + str(market["regime"]) + " · readiness " + str(readiness["status"]))
        for name, result in results.items():
            print(name + ": " + result["status"] + " (" + str(result.get("candidate_count", 0)) + ")")
        print("Alpaca Paper execution: " + str(execution_result.get("status")) + " · " + str(execution_result.get("reason", "")))
        print("Report: " + str(out))
        return 1 if str(execution_result.get("status", "")).startswith("BLOCKED") else 0
    except (PublicAPIError, ValueError, TypeError, KeyError) as exc:
        print("FAIL: " + str(exc))
        return 1
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    raise SystemExit(main())
