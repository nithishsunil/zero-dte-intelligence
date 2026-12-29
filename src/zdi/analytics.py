"""Transparent descriptive analytics; no trade signals are generated here."""
from __future__ import annotations

import numpy as np
import pandas as pd


def summarize_trades(trades: pd.DataFrame) -> dict[str, float | int | None]:
    pnl = pd.to_numeric(trades["pnl"], errors="coerce").dropna()
    wins = pnl[pnl > 0]
    losses = pnl[pnl < 0]
    gross_profit = float(wins.sum())
    gross_loss = float(abs(losses.sum()))
    if gross_loss:
        profit_factor = gross_profit / gross_loss
    else:
        profit_factor = float("inf") if gross_profit else None
    return {
        "trade_count": int(pnl.size),
        "net_pnl": float(pnl.sum()),
        "win_rate": float((pnl > 0).mean()) if pnl.size else None,
        "profit_factor": float(profit_factor) if profit_factor is not None else None,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
    }


def trade_type_breakdown(trades: pd.DataFrame) -> pd.DataFrame:
    if "type" not in trades.columns:
        return pd.DataFrame()
    return trades.groupby("type", dropna=False)["pnl"].agg(
        trades="count", net_pnl="sum", average_pnl="mean"
    ).reset_index()


def prepare_chain(
    chain: pd.DataFrame,
    spot: float | None = None,
    *,
    now: pd.Timestamp | None = None,
    max_quote_age_seconds: int = 120,
    max_spread_pct: float = 0.10,
) -> pd.DataFrame:
    """Add quote-integrity, freshness, liquidity and ATM diagnostics.

    Freshness uses the older of the bid/ask timestamps. Missing timestamps are
    unknown, never considered fresh. ATM is defined as within 1.5% of supplied spot.
    """
    data = chain.copy()
    data["mid"] = (data["bid"] + data["ask"]) / 2.0
    data["spread"] = data["ask"] - data["bid"]
    data["spread_pct"] = np.where(data["mid"] > 0, data["spread"] / data["mid"], np.nan)
    valid = (
        data["gamma"].ge(0) & data["open_interest"].ge(0)
        & data["bid"].ge(0) & data["ask"].ge(data["bid"])
    )
    data["quote_valid"] = valid

    clock = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    if clock.tzinfo is None:
        clock = clock.tz_localize("UTC")
    else:
        clock = clock.tz_convert("UTC")
    if {"bid_timestamp", "ask_timestamp"}.issubset(data.columns):
        bid_time = pd.to_datetime(data["bid_timestamp"], errors="coerce", utc=True)
        ask_time = pd.to_datetime(data["ask_timestamp"], errors="coerce", utc=True)
        # A quote is only as fresh as its older side.
        oldest_side = pd.concat([bid_time, ask_time], axis=1).min(axis=1)
        data["quote_age_seconds"] = (clock - oldest_side).dt.total_seconds()
        data["quote_fresh"] = (
            oldest_side.notna()
            & data["quote_age_seconds"].ge(0)
            & data["quote_age_seconds"].le(max_quote_age_seconds)
        )
    else:
        data["quote_age_seconds"] = np.nan
        data["quote_fresh"] = False

    data["liquid_enough"] = (
        valid
        & data["spread_pct"].le(max_spread_pct)
        & data["open_interest"].ge(1)
        & data["volume"].ge(1)
    )
    if spot is not None and spot > 0:
        data["distance_from_spot_pct"] = (data["strike"] - spot).abs() / spot
        data["is_atm_range"] = data["distance_from_spot_pct"].le(0.015)
        absolute = data["gamma"] * data["open_interest"] * 100.0 * spot**2 * 0.01
        data["gex_proxy"] = np.where(
            data["option_type"].eq("call"), absolute, -absolute
        )
        data.loc[~valid, "gex_proxy"] = np.nan
    else:
        data["distance_from_spot_pct"] = np.nan
        data["is_atm_range"] = False
        data["gex_proxy"] = np.nan
    return data


def assess_market_readiness(
    chain: pd.DataFrame,
    spot: float | None,
    *,
    min_atm_liquid_contracts: int = 4,
) -> dict[str, object]:
    """Return a conservative data-readiness state, not a trade recommendation."""
    if spot is None or spot <= 0:
        return {"status": "WAIT", "reason": "Enter a current SPX spot price.", "atm_contracts": 0,
                "fresh_contracts": 0, "liquid_atm_contracts": 0}
    fresh = int(chain["quote_fresh"].sum()) if "quote_fresh" in chain else 0
    atm = chain.loc[chain["is_atm_range"]] if "is_atm_range" in chain else chain.iloc[0:0]
    liquid_atm = int((atm["liquid_enough"] & atm["quote_fresh"]).sum()) if not atm.empty else 0
    if fresh == 0:
        status, reason = "WAIT", "No contracts have verifiably fresh bid/ask timestamps."
    elif liquid_atm < min_atm_liquid_contracts:
        status, reason = "WAIT", (
            f"Only {liquid_atm} fresh, liquid contracts are within 1.5% of SPX spot; "
            f"{min_atm_liquid_contracts} are required."
        )
    else:
        status, reason = "READY FOR ANALYSIS", (
            "Fresh quotes and minimum ATM liquidity checks passed. This is not a trade signal."
        )
    return {
        "status": status, "reason": reason, "atm_contracts": int(len(atm)),
        "fresh_contracts": fresh, "liquid_atm_contracts": liquid_atm,
    }


def summarize_chain(chain: pd.DataFrame) -> dict[str, float | int | None]:
    spreads = chain.loc[chain["quote_valid"], "spread_pct"].replace(
        [np.inf, -np.inf], np.nan
    ).dropna()
    exposure = chain["gex_proxy"].replace([np.inf, -np.inf], np.nan).dropna()
    return {
        "contracts": len(chain),
        "valid_quotes": int(chain["quote_valid"].sum()),
        "invalid_quotes": int((~chain["quote_valid"]).sum()),
        "median_spread_pct": float(spreads.median()) if len(spreads) else None,
        "net_gex_proxy": float(exposure.sum()) if len(exposure) else None,
    }
