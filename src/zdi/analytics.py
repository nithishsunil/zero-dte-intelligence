"""Transparent descriptive analytics; no trade signals are generated here."""
from __future__ import annotations

import numpy as np
import pandas as pd


def summarize_trades(trades: pd.DataFrame) -> dict[str, float | int | None]:
    """Summarize realized outcomes and reported-risk efficiency.

    Drawdown follows realized close order. Return on reported risk is a
    descriptive ratio, not a substitute for portfolio-level risk measurement.
    """
    data = trades.copy()
    data["pnl"] = pd.to_numeric(data["pnl"], errors="coerce")
    data = data.dropna(subset=["pnl"])
    pnl = data["pnl"]
    wins = pnl[pnl > 0]
    losses = pnl[pnl < 0]
    gross_profit = float(wins.sum())
    gross_loss = float(abs(losses.sum()))
    profit_factor = (
        gross_profit / gross_loss
        if gross_loss
        else (float("inf") if gross_profit else None)
    )
    risk_total: float | None = None
    return_on_risk: float | None = None
    if "risk" in data.columns:
        risk = pd.to_numeric(data["risk"], errors="coerce")
        risk_total = float(risk.where(risk.gt(0)).sum())
        if risk_total > 0:
            return_on_risk = float(pnl.sum() / risk_total)
    drawdown: float | None = None
    date_column = next((column for column in ("closeDate", "openDate") if column in data.columns), None)
    if date_column is not None and not data.empty:
        timestamps = pd.to_datetime(data[date_column], errors="coerce", utc=True)
        ordered = data.assign(_time=timestamps).dropna(subset=["_time"]).sort_values("_time")
        if not ordered.empty:
            curve = ordered["pnl"].cumsum()
            drawdown = float((curve.cummax().clip(lower=0) - curve).max())
    return {
        "trade_count": int(pnl.size),
        "net_pnl": float(pnl.sum()),
        "win_rate": float((pnl > 0).mean()) if pnl.size else None,
        "profit_factor": float(profit_factor) if profit_factor is not None else None,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "total_reported_risk": risk_total,
        "return_on_reported_risk": return_on_risk,
        "max_realized_drawdown": drawdown,
        "average_win": float(wins.mean()) if not wins.empty else None,
        "average_loss": float(losses.mean()) if not losses.empty else None,
    }


def trade_type_breakdown(trades: pd.DataFrame) -> pd.DataFrame:
    """Compare realized performance by strategy type without inferring signals."""
    if not {"type", "pnl"}.issubset(trades.columns):
        return pd.DataFrame()
    data = trades.copy()
    data["pnl"] = pd.to_numeric(data["pnl"], errors="coerce")
    data = data.dropna(subset=["pnl"])
    rows: list[dict[str, object]] = []
    for trade_type, group in data.groupby("type", dropna=False):
        pnl = group["pnl"]
        wins = pnl.loc[pnl.gt(0)]
        losses = pnl.loc[pnl.lt(0)]
        gross_profit = float(wins.sum())
        gross_loss = float(abs(losses.sum()))
        profit_factor = (
            gross_profit / gross_loss
            if gross_loss > 0
            else (float("inf") if gross_profit > 0 else None)
        )
        row: dict[str, object] = {
            "type": trade_type,
            "trades": int(pnl.size),
            "wins": int(pnl.gt(0).sum()),
            "losses": int(pnl.lt(0).sum()),
            "win_rate": float(pnl.gt(0).mean()),
            "net_pnl": float(pnl.sum()),
            "average_pnl": float(pnl.mean()),
            "gross_profit": gross_profit,
            "gross_loss": gross_loss,
            "profit_factor": profit_factor,
        }
        if "risk" in group.columns:
            risk = pd.to_numeric(group["risk"], errors="coerce")
            valid_risk = risk.where(risk.gt(0))
            total_risk = float(valid_risk.sum())
            row["average_reported_risk"] = float(valid_risk.mean()) if valid_risk.notna().any() else None
            row["average_risk"] = row["average_reported_risk"]  # Backward-compatible field name.
            row["total_reported_risk"] = total_risk
            row["return_on_reported_risk"] = (
                float(pnl.sum() / total_risk) if total_risk > 0 else None
            )
        rows.append(row)
    return pd.DataFrame(rows).sort_values("net_pnl", ascending=False).reset_index(drop=True)


def trade_entry_time_breakdown(trades: pd.DataFrame) -> pd.DataFrame:
    """Summarize realized outcomes and reported-risk efficiency by New York entry hour."""
    if not {"openDate", "pnl"}.issubset(trades.columns):
        return pd.DataFrame()
    data = trades.copy()
    data["pnl"] = pd.to_numeric(data["pnl"], errors="coerce")
    timestamps = pd.to_datetime(data["openDate"], errors="coerce", utc=True)
    data = data.assign(
        entry_hour=timestamps.dt.tz_convert("America/New_York").dt.hour
    ).dropna(subset=["entry_hour", "pnl"])
    if data.empty:
        return pd.DataFrame(columns=[
            "entry_hour_et", "trades", "win_rate", "net_pnl", "average_pnl",
            "profit_factor", "total_reported_risk", "return_on_reported_risk",
        ])

    rows: list[dict[str, object]] = []
    for hour, group in data.groupby("entry_hour"):
        pnl = group["pnl"]
        gross_profit = float(pnl.loc[pnl.gt(0)].sum())
        gross_loss = float(abs(pnl.loc[pnl.lt(0)].sum()))
        profit_factor = (
            gross_profit / gross_loss
            if gross_loss > 0
            else (float("inf") if gross_profit > 0 else None)
        )
        total_risk: float | None = None
        risk_return: float | None = None
        if "risk" in group.columns:
            risk = pd.to_numeric(group["risk"], errors="coerce")
            total_risk = float(risk.where(risk.gt(0)).sum())
            if total_risk > 0:
                risk_return = float(pnl.sum() / total_risk)
        rows.append({
            "entry_hour_et": f"{int(hour):02d}:00–{int(hour):02d}:59",
            "trades": int(pnl.size),
            "win_rate": float(pnl.gt(0).mean()),
            "net_pnl": float(pnl.sum()),
            "average_pnl": float(pnl.mean()),
            "profit_factor": profit_factor,
            "total_reported_risk": total_risk,
            "return_on_reported_risk": risk_return,
        })
    return pd.DataFrame(rows).sort_values("entry_hour_et").reset_index(drop=True)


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
        "status": status, "reason": reason, "atm_contracts": len(atm),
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



def is_market_snapshot_fresh(
    market: dict[str, object] | None,
    *,
    now: pd.Timestamp | None = None,
    max_age_seconds: int = 120,
) -> bool:
    """Return whether the sampled market regime is based on a recent bar."""
    if not market or not market.get("last_timestamp"):
        return False
    timestamp = pd.to_datetime(market["last_timestamp"], errors="coerce", utc=True)
    if pd.isna(timestamp):
        return False
    clock = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    if clock.tzinfo is None:
        clock = clock.tz_localize("UTC")
    else:
        clock = clock.tz_convert("UTC")
    age = (clock - timestamp).total_seconds()
    return 0 <= age <= max_age_seconds


def analyze_intraday_market(
    bars: pd.DataFrame,
    *,
    lookback_bars: int = 20,
) -> dict[str, object]:
    """Summarize intraday OHLCV trend, momentum, volatility and nearby levels.

    Requires timestamp, open, high, low, close; volume is optional.
    Classification is descriptive and deliberately does not produce a trade signal.
    """
    required = {"timestamp", "open", "high", "low", "close"}
    missing = sorted(required - set(bars.columns))
    if missing:
        raise ValueError(f"OHLC data missing required columns: {', '.join(missing)}")
    data = bars.copy()
    data["timestamp"] = pd.to_datetime(data["timestamp"], errors="coerce", utc=True)
    for column in ("open", "high", "low", "close"):
        data[column] = pd.to_numeric(data[column], errors="coerce")
    data = data.dropna(subset=["timestamp", "open", "high", "low", "close"])
    data = data.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
    if len(data) < 20:
        raise ValueError("At least 20 valid intraday OHLC bars are required.")
    if (data["high"] < data[["open", "close", "low"]].max(axis=1)).any() or (
        data["low"] > data[["open", "close", "high"]].min(axis=1)
    ).any():
        raise ValueError("OHLC rows contain inconsistent high/low values.")

    close = data["close"]
    data["ema9"] = close.ewm(span=9, adjust=False).mean()
    data["ema20"] = close.ewm(span=20, adjust=False).mean()
    data["ema50"] = close.ewm(span=50, adjust=False).mean()
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    if loss.eq(0).iloc[-1] and gain.iloc[-1] > 0:
        rsi.iloc[-1] = 100.0
    data["rsi14"] = rsi
    previous_close = close.shift(1)
    true_range = pd.concat([
        data["high"] - data["low"],
        (data["high"] - previous_close).abs(),
        (data["low"] - previous_close).abs(),
    ], axis=1).max(axis=1)
    atr = true_range.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    last = data.iloc[-1]
    recent = data.tail(max(lookback_bars, 1))
    bullish = last["close"] > last["ema20"] and last["ema9"] > last["ema20"] and last["rsi14"] >= 52
    bearish = last["close"] < last["ema20"] and last["ema9"] < last["ema20"] and last["rsi14"] <= 48
    if bullish:
        regime, momentum = "BULLISH", "Positive"
    elif bearish:
        regime, momentum = "BEARISH", "Negative"
    else:
        regime, momentum = "NEUTRAL / MIXED", "Mixed"
    atr_value = float(atr.iloc[-1]) if pd.notna(atr.iloc[-1]) else None
    return {
        "bar_count": len(data),
        "last_timestamp": last["timestamp"].isoformat(),
        "last_close": float(last["close"]),
        "ema9": float(last["ema9"]),
        "ema20": float(last["ema20"]),
        "ema50": float(last["ema50"]),
        "rsi14": float(last["rsi14"]) if pd.notna(last["rsi14"]) else None,
        "atr14": atr_value,
        "atr_pct": (atr_value / float(last["close"]) * 100) if atr_value is not None and last["close"] else None,
        "regime": regime,
        "momentum": momentum,
        "support": float(recent["low"].min()),
        "resistance": float(recent["high"].max()),
        "levels_lookback_bars": len(recent),
    }


def estimate_atm_straddle_move(
    chain: pd.DataFrame, spot: float
) -> dict[str, object]:
    """Estimate the chain-implied one-standard-deviation move from nearest ATM straddle.

    Uses call+put midpoint at the same strike as a simple premium-based proxy;
    it is not a statistically calibrated forecast.
    """
    if spot <= 0:
        return {"available": False, "reason": "A positive SPX spot is required."}
    data = chain.copy()
    data["mid"] = (pd.to_numeric(data["bid"], errors="coerce") + pd.to_numeric(data["ask"], errors="coerce")) / 2
    valid = data.loc[data["mid"].gt(0) & data["option_type"].isin(["call", "put"])]
    paired = valid.pivot_table(index="strike", columns="option_type", values="mid", aggfunc="first").dropna(
        subset=["call", "put"]
    )
    if paired.empty:
        return {"available": False, "reason": "No same-strike call/put pair has valid two-sided prices."}
    strike = float((paired.index.to_series() - spot).abs().idxmin())
    straddle = float(paired.loc[strike, "call"] + paired.loc[strike, "put"])
    return {
        "available": True,
        "strike": strike,
        "call_mid": float(paired.loc[strike, "call"]),
        "put_mid": float(paired.loc[strike, "put"]),
        "straddle_premium": straddle,
        "move_points": straddle,
        "lower_level": spot - straddle,
        "upper_level": spot + straddle,
        "method": "Nearest-ATM call + put midpoint (premium-based proxy)",
    }


def build_sampled_candles(
    samples: pd.DataFrame, *, interval: str = "1min"
) -> pd.DataFrame:
    """Aggregate timestamped spot-quote polls into explicitly sampled OHLC bars.

    These are locally sampled candles, not provider-supplied historical candles.
    Each input row needs timestamp and price; duplicate timestamps are removed.
    """
    required = {"timestamp", "price"}
    missing = sorted(required - set(samples.columns))
    if missing:
        raise ValueError(f"Quote samples missing required columns: {', '.join(missing)}")
    data = samples.copy()
    data["timestamp"] = pd.to_datetime(data["timestamp"], errors="coerce", utc=True)
    data["price"] = pd.to_numeric(data["price"], errors="coerce")
    data = data.dropna(subset=["timestamp", "price"])
    data = data.loc[data["price"].gt(0)].sort_values("timestamp")
    data = data.drop_duplicates("timestamp").set_index("timestamp")
    if data.empty:
        return pd.DataFrame(columns=["open", "high", "low", "close"])
    candles = data["price"].resample(interval).ohlc().dropna()
    candles.index.name = "timestamp"
    return candles.reset_index()


def summarize_gamma_levels(chain: pd.DataFrame, spot: float) -> dict[str, object]:
    """Return OI-based call/put walls and an approximate cumulative-GEX zero.

    Uses the project's transparent call-positive / put-negative GEX proxy.
    This is not a dealer-position model; open interest does not reveal who is
    long or short each contract. Only valid, fresh, liquid quotes are included.
    """
    if spot <= 0:
        return {"available": False, "reason": "A positive SPX spot is required."}
    required = {"strike", "option_type", "gex_proxy", "quote_valid", "quote_fresh", "liquid_enough"}
    if not required.issubset(chain.columns):
        return {"available": False, "reason": "Freshness and liquidity fields are required for GEX levels."}
    data = chain.loc[
        chain["quote_valid"] & chain["quote_fresh"] & chain["liquid_enough"]
    ].copy()
    data["strike"] = pd.to_numeric(data["strike"], errors="coerce")
    data["gex_proxy"] = pd.to_numeric(data["gex_proxy"], errors="coerce")
    data = data.dropna(subset=["strike", "gex_proxy"])
    if data.empty:
        return {"available": False, "reason": "No fresh, liquid contracts are available for GEX analysis."}
    calls = data.loc[data["option_type"].eq("call")].groupby("strike")["gex_proxy"].sum()
    puts = data.loc[data["option_type"].eq("put")].groupby("strike")["gex_proxy"].sum()
    by_strike = data.groupby("strike")["gex_proxy"].sum().sort_index()
    cumulative = by_strike.cumsum()
    crossings = []
    strikes = cumulative.index.to_list()
    values = cumulative.to_list()
    for index in range(1, len(values)):
        left, right = values[index - 1], values[index]
        if left == 0:
            crossings.append(float(strikes[index - 1]))
        elif left * right < 0:
            fraction = abs(left) / (abs(left) + abs(right))
            crossings.append(float(strikes[index - 1] + fraction * (strikes[index] - strikes[index - 1])))
    gamma_flip = min(crossings, key=lambda level: abs(level - spot)) if crossings else None
    call_wall = float(calls.idxmax()) if not calls.empty and calls.max() > 0 else None
    put_wall = float(puts.idxmin()) if not puts.empty and puts.min() < 0 else None
    return {
        "available": True,
        "gamma_flip": gamma_flip,
        "call_wall": call_wall,
        "put_wall": put_wall,
        "net_gex_proxy": float(by_strike.sum()),
        "contract_count": len(data),
        "by_strike": by_strike.rename("gex_proxy").reset_index(),
        "method": "Fresh/liquid OI-based proxy; calls positive, puts negative; cumulative zero-crossing.",
    }
