"""Conservative, defined-risk SPX vertical-spread candidate evaluation.

This module ranks research candidates only. It never places orders or constructs
uncovered short options. All quotes must pass freshness and liquidity gates.
"""
from __future__ import annotations

from typing import Any

import pandas as pd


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
) -> dict[str, Any]:
    """Return conservative defined-risk credit-spread candidates or WAIT.

    Short-leg credit uses bid; long-leg debit uses ask. Spread widths are
    selected from available strikes (not fixed). Delta is treated as a rough
    probability proxy, not a calibrated probability of profit.
    """
    required = {
        "strike", "option_type", "bid", "ask", "delta",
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
        long_direction = -1
    else:
        side = "call"
        strategy = "BEAR CALL CREDIT SPREAD"
        short_mask = data["option_type"].eq("call") & data["strike"].gt(spot)
        long_direction = 1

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
        item["risk_reward"],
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
