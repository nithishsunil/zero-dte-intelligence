"""Conservative, defined-risk SPX vertical-spread candidate evaluation.

This module ranks research candidates only. It never places orders or constructs
uncovered short options. All quotes must pass freshness and liquidity gates.
"""
from __future__ import annotations

from typing import Any

import pandas as pd


def _management_plan(credit: float, max_profit: float) -> dict[str, Any]:
    """Describe a 50%-of-credit take-profit and 16:00 ET time exit.

    These are review prompts only; no order or automated exit is created.
    """
    return {
        "profit_target_pct": 0.50,
        "profit_target_pnl": max_profit * 0.50,
        "target_close_debit": credit * 0.50,
        "time_exit_et": "16:00",
        "management_note": (
            "Research-only: consider closing when the spread debit is at or below "
            "50% of entry credit, or by 16:00 America/New_York. Recheck live quotes; "
            "fills, fees and slippage are not modeled."
        ),
    }


def evaluate_vertical_spreads(
    chain: pd.DataFrame,
    market: dict[str, Any],
    spot: float,
    *,
    target_short_delta: float = 0.16,
    min_abs_delta: float = 0.10,
    max_abs_delta: float = 0.25,
    max_risk_per_spread: float | None = None,
    contracts: int = 1,
    multiplier: int = 100,
    expected_expiration: str | None = None,
) -> dict[str, Any]:
    """Return conservative defined-risk credit-spread candidates or WAIT.

    Short-leg credit uses bid; long-leg debit uses ask. Spread widths are
    selected from available strikes (not fixed). Delta is treated as a rough
    probability proxy, not a calibrated probability of profit.
    """
    required = {
        "strike", "option_type", "bid", "ask", "delta", "expiration",
        "quote_valid", "quote_fresh", "liquid_enough",
    }
    missing = sorted(required - set(chain.columns))
    if missing:
        return {"status": "WAIT", "reason": f"Chain is missing required fields: {', '.join(missing)}", "candidates": []}
    if spot <= 0 or contracts < 1 or multiplier < 1:
        return {"status": "WAIT", "reason": "A positive spot and valid contract sizing are required.", "candidates": []}
    regime = str(market.get("regime", "NEUTRAL / MIXED")).upper()
    if regime not in {"BULLISH", "BEARISH"}:
        return {
            "status": "WAIT",
            "reason": "Market is neutral/mixed. Wait for confirmation; neutral structures are not enabled in this directional evaluator.",
            "candidates": [],
        }

    data = chain.copy()
    for col in ("strike", "bid", "ask", "delta"):
        data[col] = pd.to_numeric(data[col], errors="coerce")
    data["expiration"] = pd.to_datetime(data["expiration"], errors="coerce", utc=True).dt.strftime("%Y-%m-%d")
    data = data.loc[data["expiration"].notna()].copy()
    if expected_expiration is not None:
        data = data.loc[data["expiration"].eq(expected_expiration)].copy()
        if data.empty:
            return {
                "status": "WAIT",
                "reason": f"No contracts match required same-day expiration {expected_expiration}.",
                "candidates": [],
            }
    data = data.loc[
        data["quote_valid"].fillna(False)
        & data["quote_fresh"].fillna(False)
        & data["liquid_enough"].fillna(False)
        & data["bid"].ge(0)
        & data["ask"].ge(data["bid"])
        & data["delta"].notna()
    ].copy()
    if data.empty:
        return {"status": "WAIT", "reason": "No fresh, valid and liquid contracts are available.", "candidates": []}

    if regime == "BULLISH":
        side = "put"
        strategy = "BULL PUT CREDIT SPREAD"
        short_mask = data["option_type"].eq("put") & data["strike"].lt(spot)
    else:
        side = "call"
        strategy = "BEAR CALL CREDIT SPREAD"
        short_mask = data["option_type"].eq("call") & data["strike"].gt(spot)

    shorts = data.loc[short_mask].copy()
    shorts["abs_delta"] = shorts["delta"].abs()
    shorts = shorts.loc[shorts["abs_delta"].between(min_abs_delta, max_abs_delta)]
    if shorts.empty:
        return {
            "status": "WAIT",
            "reason": f"No fresh {side} short leg is outside spot with absolute delta between {min_abs_delta:.2f} and {max_abs_delta:.2f}.",
            "candidates": [],
        }

    candidates: list[dict[str, Any]] = []
    for _, short in shorts.iterrows():
        if side == "put":
            longs = data.loc[
                data["option_type"].eq("put") & data["strike"].lt(short["strike"])
            ]
        else:
            longs = data.loc[
                data["option_type"].eq("call") & data["strike"].gt(short["strike"])
            ]
        for _, long in longs.iterrows():
            if short["expiration"] != long["expiration"]:
                continue
            width = abs(float(short["strike"]) - float(long["strike"]))
            credit = float(short["bid"] - long["ask"])
            max_profit = credit * multiplier * contracts
            max_loss = (width - credit) * multiplier * contracts
            if width <= 0 or credit <= 0 or max_loss <= 0:
                continue
            if max_risk_per_spread is not None and max_loss > max_risk_per_spread:
                continue
            breakeven = (
                float(short["strike"]) - credit
                if side == "put"
                else float(short["strike"]) + credit
            )
            candidates.append({
                "strategy": strategy,
                "direction": "BULLISH" if side == "put" else "BEARISH",
                "expiration": str(short.get("expiration", "")),
                "short_symbol": str(short.get("symbol", "")),
                "long_symbol": str(long.get("symbol", "")),
                "short_strike": float(short["strike"]),
                "long_strike": float(long["strike"]),
                "short_delta": float(short["delta"]),
                "width_points": width,
                "estimated_credit": credit,
                "max_profit": max_profit,
                "max_loss": max_loss,
                **_management_plan(credit, max_profit),
                "breakeven": breakeven,
                "contracts": contracts,
                "risk_reward": max_profit / max_loss,
                "delta_distance_from_target": abs(float(short["abs_delta"]) - target_short_delta),
                "defined_risk": True,
                "legs": 2,
                "entry_condition": "Only consider after a fresh quote refresh and confirmation that price remains on the expected side of the short strike.",
                "invalidation": "Reassess if SPX loses the directional EMA structure or the short strike is approached; this is not an automated exit rule.",
            })

    if not candidates:
        reason = "No vertical spread met positive-credit, defined-risk and configured risk constraints."
        if max_risk_per_spread is not None:
            reason += f" Maximum allowed risk was ${max_risk_per_spread:,.0f}."
        return {"status": "WAIT", "reason": reason, "candidates": []}

    candidates.sort(key=lambda item: (
        item["delta_distance_from_target"],
        -item["risk_reward"],
        item["max_loss"],
    ))
    for index, item in enumerate(candidates, start=1):
        item["rank"] = index
        item.pop("delta_distance_from_target", None)
    return {
        "status": "CANDIDATES",
        "regime": regime,
        "reason": "Defined-risk vertical candidates passed quote, liquidity, direction and payoff checks. Estimates use displayed bid/ask and exclude fees, slippage and fill uncertainty.",
        "candidate_count": len(candidates),
        "candidates": candidates[:5],
        "guardrails": [
            "Two-leg defined-risk verticals only; no naked short options.",
            "Short-leg credit uses bid and long-leg debit uses ask.",
            "Spread width is selected dynamically from available strikes.",
            "Delta is a heuristic, not a probability guarantee.",
            "Research candidates only; no order is submitted.",
        ],
    }

def evaluate_neutral_structures(
    chain: pd.DataFrame,
    market: dict[str, Any],
    spot: float,
    *,
    min_short_abs_delta: float = 0.10,
    max_short_abs_delta: float = 0.25,
    butterfly_min_abs_delta: float = 0.35,
    butterfly_max_abs_delta: float = 0.65,
    max_risk_per_spread: float | None = None,
    contracts: int = 1,
    multiplier: int = 100,
    expected_expiration: str | None = None,
) -> dict[str, Any]:
    """Evaluate defined-risk iron condor and iron butterfly candidates."""
    required = {
        "strike", "option_type", "bid", "ask", "delta", "expiration",
        "quote_valid", "quote_fresh", "liquid_enough",
    }
    missing = sorted(required - set(chain.columns))
    if missing:
        return {"status": "WAIT", "reason": f"Chain is missing required fields: {', '.join(missing)}", "candidates": []}
    if spot <= 0 or contracts < 1 or multiplier < 1:
        return {"status": "WAIT", "reason": "A positive spot and valid contract sizing are required.", "candidates": []}
    regime = str(market.get("regime", "NEUTRAL / MIXED")).upper()
    if regime not in {"NEUTRAL", "NEUTRAL / MIXED"}:
        return {"status": "WAIT", "reason": "Neutral structures are suppressed outside a neutral/mixed market regime.", "candidates": []}

    data = chain.copy()
    for col in ("strike", "bid", "ask", "delta"):
        data[col] = pd.to_numeric(data[col], errors="coerce")
    data["expiration"] = pd.to_datetime(data["expiration"], errors="coerce", utc=True).dt.strftime("%Y-%m-%d")
    data = data.loc[data["expiration"].notna()].copy()
    if expected_expiration is not None:
        data = data.loc[data["expiration"].eq(expected_expiration)].copy()
        if data.empty:
            return {
                "status": "WAIT",
                "reason": f"No contracts match required same-day expiration {expected_expiration}.",
                "candidates": [],
            }
    data = data.loc[
        data["quote_valid"].fillna(False)
        & data["quote_fresh"].fillna(False)
        & data["liquid_enough"].fillna(False)
        & data["bid"].ge(0)
        & data["ask"].ge(data["bid"])
        & data["delta"].notna()
    ].copy()
    puts = data.loc[data["option_type"].eq("put")].copy()
    calls = data.loc[data["option_type"].eq("call")].copy()
    if puts.empty or calls.empty:
        return {"status": "WAIT", "reason": "Fresh, valid and liquid quotes are required on both put and call sides.", "candidates": []}

    candidates: list[dict[str, Any]] = []

    def add_candidate(name: str, sp: pd.Series, lp: pd.Series,
                      sc: pd.Series, lc: pd.Series) -> None:
        put_width = float(sp["strike"] - lp["strike"])
        call_width = float(lc["strike"] - sc["strike"])
        credit = float(sp["bid"] + sc["bid"] - lp["ask"] - lc["ask"])
        max_profit = credit * multiplier * contracts
        max_loss = (max(put_width, call_width) - credit) * multiplier * contracts
        if put_width <= 0 or call_width <= 0 or credit <= 0 or max_loss <= 0:
            return
        if max_risk_per_spread is not None and max_loss > max_risk_per_spread:
            return
        candidates.append({
            "strategy": name, "direction": "NEUTRAL",
            "expiration": str(sp.get("expiration", "")),
            "short_put_symbol": str(sp.get("symbol", "")),
            "long_put_symbol": str(lp.get("symbol", "")),
            "short_call_symbol": str(sc.get("symbol", "")),
            "long_call_symbol": str(lc.get("symbol", "")),
            "short_put_strike": float(sp["strike"]),
            "long_put_strike": float(lp["strike"]),
            "short_call_strike": float(sc["strike"]),
            "long_call_strike": float(lc["strike"]),
            "put_width_points": put_width, "call_width_points": call_width,
            "estimated_credit": credit, "max_profit": max_profit,
            "max_loss": max_loss,
            **_management_plan(credit, max_profit),
            "lower_breakeven": float(sp["strike"] - credit),
            "upper_breakeven": float(sc["strike"] + credit),
            "contracts": contracts, "risk_reward": max_profit / max_loss,
            "defined_risk": True, "legs": 4,
            "entry_condition": "Only consider while the sampled regime remains neutral and all four quotes remain fresh; avoid entering into a directional breakout.",
            "invalidation": "Reassess on a confirmed directional regime shift or approach to either short strike; this is not an automated exit rule.",
        })

    short_puts = puts.loc[
        puts["strike"].lt(spot)
        & puts["delta"].abs().between(min_short_abs_delta, max_short_abs_delta)
    ].sort_values("strike", ascending=False)
    short_calls = calls.loc[
        calls["strike"].gt(spot)
        & calls["delta"].abs().between(min_short_abs_delta, max_short_abs_delta)
    ].sort_values("strike", ascending=True)

    for _, sp in short_puts.iterrows():
        p_wings = puts.loc[puts["strike"].lt(sp["strike"])].copy()
        p_wings["width"] = sp["strike"] - p_wings["strike"]
        p_wings = p_wings.sort_values("width").head(4)
        for _, sc in short_calls.iterrows():
            if "expiration" in data.columns and sp.get("expiration") != sc.get("expiration"):
                continue
            c_wings = calls.loc[calls["strike"].gt(sc["strike"])].copy()
            c_wings["width"] = c_wings["strike"] - sc["strike"]
            c_wings = c_wings.sort_values("width").head(4)
            for _, lp in p_wings.iterrows():
                for _, lc in c_wings.iterrows():
                    if "expiration" in data.columns and not (sp.get("expiration") == lp.get("expiration") == sc.get("expiration") == lc.get("expiration")):
                        continue
                    add_candidate("IRON CONDOR", sp, lp, sc, lc)

    atm_puts = puts.loc[
        puts["strike"].sub(spot).abs().le(max(1.0, spot * 0.001))
        & puts["delta"].abs().between(butterfly_min_abs_delta, butterfly_max_abs_delta)
    ]
    atm_calls = calls.loc[
        calls["strike"].sub(spot).abs().le(max(1.0, spot * 0.001))
        & calls["delta"].abs().between(butterfly_min_abs_delta, butterfly_max_abs_delta)
    ]
    for _, sp in atm_puts.iterrows():
        for _, sc in atm_calls.loc[atm_calls["strike"].eq(sp["strike"])].iterrows():
            if "expiration" in data.columns and sp.get("expiration") != sc.get("expiration"):
                continue
            p_wings = puts.loc[puts["strike"].lt(sp["strike"])].copy()
            c_wings = calls.loc[calls["strike"].gt(sc["strike"])].copy()
            p_wings["width"] = sp["strike"] - p_wings["strike"]
            c_wings["width"] = c_wings["strike"] - sc["strike"]
            for _, lp in p_wings.sort_values("width").head(4).iterrows():
                for _, lc in c_wings.sort_values("width").head(4).iterrows():
                    if "expiration" in data.columns and not (sp.get("expiration") == lp.get("expiration") == sc.get("expiration") == lc.get("expiration")):
                        continue
                    add_candidate("IRON BUTTERFLY", sp, lp, sc, lc)

    if not candidates:
        reason = "No neutral defined-risk structure met positive-credit and payoff constraints."
        if max_risk_per_spread is not None:
            reason += f" Maximum allowed risk was ${max_risk_per_spread:,.0f}."
        return {"status": "WAIT", "reason": reason, "candidates": []}
    candidates.sort(key=lambda item: (-item["risk_reward"], item["max_loss"], -item["max_profit"]))
    for rank, item in enumerate(candidates, start=1):
        item["rank"] = rank
    return {
        "status": "CANDIDATES", "regime": regime,
        "reason": "Neutral defined-risk structures passed quote, liquidity and payoff checks. Bid/ask estimates exclude fills, fees and slippage.",
        "candidate_count": len(candidates), "candidates": candidates[:5],
        "guardrails": [
            "Four-leg defined-risk iron condor/iron butterfly only.",
            "No uncovered short options.",
            "Short legs use bid; protective wings use ask.",
            "Neutral structures are blocked in bullish/bearish regimes.",
            "Research candidates only; no order is submitted.",
        ],
    }
