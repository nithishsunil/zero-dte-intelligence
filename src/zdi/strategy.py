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



def _vertical_candidate_score(
    *,
    delta: float,
    target_delta: float,
    min_delta: float,
    max_delta: float,
    distance_pct: float,
    credit: float,
    width: float,
    max_profit: float,
    max_loss: float,
    quote_age_seconds: float | None,
    spot_quote_age_seconds: float | None,
    spread_pct: float | None,
) -> tuple[float, dict[str, float], str]:
    """Score candidate quality transparently; component scores are heuristics."""
    delta_span = max(target_delta - min_delta, max_delta - target_delta, 0.01)
    components = {
        "delta_fit": max(0.0, 100.0 * (1.0 - abs(abs(delta) - target_delta) / delta_span)),
        "distance": min(100.0, max(0.0, distance_pct / 0.01 * 100.0)),
        "credit_efficiency": min(100.0, max(0.0, credit / width / 0.30 * 100.0)),
        "risk_efficiency": min(100.0, max(0.0, max_profit / max_loss / 0.25 * 100.0)),
        "quote_freshness": (
            max(0.0, 100.0 * (1.0 - quote_age_seconds / 120.0))
            if quote_age_seconds is not None else 0.0
        ),
        "spot_freshness": (
            max(0.0, 100.0 * (1.0 - spot_quote_age_seconds / 120.0))
            if spot_quote_age_seconds is not None else 0.0
        ),
        "liquidity": (
            max(0.0, 100.0 * (1.0 - spread_pct / 0.10))
            if spread_pct is not None else 0.0
        ),
    }
    # Weight option quote integrity more than premium while retaining balanced payoff.
    score = (
        components["delta_fit"] * 0.22
        + components["distance"] * 0.16
        + components["credit_efficiency"] * 0.12
        + components["risk_efficiency"] * 0.20
        + components["quote_freshness"] * 0.12
        + components["spot_freshness"] * 0.08
        + components["liquidity"] * 0.10
    )
    reason = (
        f"Composite {score:.1f}/100: delta fit {components['delta_fit']:.0f}, "
        f"distance {components['distance']:.0f}, credit efficiency "
        f"{components['credit_efficiency']:.0f}, risk efficiency "
        f"{components['risk_efficiency']:.0f}, option freshness "
        f"{components['quote_freshness']:.0f}, spot freshness "
        f"{components['spot_freshness']:.0f}, liquidity {components['liquidity']:.0f}."
    )
    return score, components, reason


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
    spot_quote_age_seconds: float | None = None,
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
    evaluated_at_et = pd.Timestamp.now(tz="America/New_York")
    entry_start = evaluated_at_et.normalize() + pd.Timedelta(hours=9, minutes=45)
    entry_end = evaluated_at_et.normalize() + pd.Timedelta(hours=14, minutes=30)
    entry_window_open = entry_start <= evaluated_at_et < entry_end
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
            short_age = pd.to_numeric(short.get("quote_age_seconds"), errors="coerce")
            long_age = pd.to_numeric(long.get("quote_age_seconds"), errors="coerce")
            leg_ages = [float(age) for age in (short_age, long_age) if pd.notna(age)]
            max_leg_age = max(leg_ages) if len(leg_ages) == 2 else None
            short_distance = abs(float(short["strike"]) - spot)
            short_distance_pct = short_distance / spot
            leg_spreads = [
                pd.to_numeric(short.get("spread_pct"), errors="coerce"),
                pd.to_numeric(long.get("spread_pct"), errors="coerce"),
            ]
            valid_spreads = [float(value) for value in leg_spreads if pd.notna(value)]
            worst_spread_pct = max(valid_spreads) if len(valid_spreads) == 2 else None
            score, score_components, ranking_reason = _vertical_candidate_score(
                delta=float(short["delta"]),
                target_delta=target_short_delta,
                min_delta=min_abs_delta,
                max_delta=max_abs_delta,
                distance_pct=short_distance_pct,
                credit=credit,
                width=width,
                max_profit=max_profit,
                max_loss=max_loss,
                quote_age_seconds=max_leg_age,
                spot_quote_age_seconds=spot_quote_age_seconds,
                spread_pct=worst_spread_pct,
            )
            quote_times = pd.to_datetime(
                [short.get("bid_timestamp"), short.get("ask_timestamp"),
                 long.get("bid_timestamp"), long.get("ask_timestamp")],
                errors="coerce", utc=True,
            )
            valid_quote_times = [value for value in quote_times if not pd.isna(value)]
            oldest_quote = min(valid_quote_times).isoformat() if len(valid_quote_times) == 4 else None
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
                "profit_to_risk_ratio": max_profit / max_loss,
                "risk_to_reward": max_loss / max_profit,
                "risk_reward": max_profit / max_loss,
                "spx_spot": float(spot),
                "short_distance_points": short_distance,
                "short_distance_pct": short_distance_pct,
                "quote_age_seconds": max_leg_age,
                "quote_timestamp_oldest": oldest_quote,
                "spot_quote_age_seconds": spot_quote_age_seconds,
                "profit_width_ratio": credit / width,
                "ranking_score": round(score, 2),
                "ranking_components": score_components,
                "ranking_reason": ranking_reason,
                "defined_risk": True,
                "legs": 2,
                "evaluated_at_et": evaluated_at_et.isoformat(),
                "entry_window_et": "09:45-14:30",
                "latest_entry_et": "14:30",
                "entry_window_status": "OPEN" if entry_window_open else "CLOSED",
                "entry_eligible_now": entry_window_open,
                "spot_quote_status": (
                    "FRESH" if spot_quote_age_seconds is not None else "UNKNOWN / NOT VERIFIED"
                ),
                "entry_trigger": (
                    f"During 09:45-14:30 ET only: refresh all quotes; confirm SPX remains "
                    f"below the {short['strike']:,.0f} short call, the sampled regime is "
                    "still BEARISH, and EMA9 remains below EMA20. Recheck the complete "
                    "spread credit and risk before any manual paper entry."
                    if side == "call" else
                    f"During 09:45-14:30 ET only: refresh all quotes; confirm SPX remains "
                    f"above the {short['strike']:,.0f} short put, the sampled regime is "
                    "still BULLISH, and EMA9 remains above EMA20. Recheck the complete "
                    "spread credit and risk before any manual paper entry."
                ),
                "entry_condition": "Research-only trigger; no entry is automatic. Skip if any leg or the SPX quote is stale, the regime changes, or the spread no longer meets the risk cap.",
                "invalidation": "Reassess if the sampled directional regime/EMA structure reverses or SPX approaches the short strike; not an automated stop or exit.",

            })

    if not candidates:
        reason = "No vertical spread met positive-credit, defined-risk and configured risk constraints."
        if max_risk_per_spread is not None:
            reason += f" Maximum allowed risk was ${max_risk_per_spread:,.0f}."
        return {"status": "WAIT", "reason": reason, "candidates": []}

    candidates.sort(key=lambda item: (
        -item["ranking_score"],
        item["max_loss"],
        -item["max_profit"],
    ))
    for index, item in enumerate(candidates, start=1):
        item["rank"] = index
        item["ranking_reason"] = (
            f"Rank {index} of {len(candidates)} by transparent composite score. "
            + item["ranking_reason"]
        )
    return {
        "status": "CANDIDATES",
        "regime": regime,
        "reason": "Candidates passed defined-risk, direction, quote and liquidity gates. Ranking balances delta fit, distance from spot, credit efficiency, max-profit/max-loss efficiency, option/spot quote freshness and displayed spread quality. Scores are heuristics, not probabilities or trade signals. Estimates exclude fees, slippage and fill uncertainty.",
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
    max_risk_per_condor: float | None = None,
    max_risk_per_butterfly: float | None = None,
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
        risk_cap = (
            max_risk_per_butterfly if name == "IRON BUTTERFLY" else max_risk_per_condor
        )
        if risk_cap is None:
            risk_cap = max_risk_per_spread
        if risk_cap is not None and max_loss > risk_cap:
            return

        # Explicit execution-side leg marks make the four-leg estimate auditable.
        # Short options are conservatively sold at bid; protective wings are
        # conservatively bought at ask. These are estimates, not combo fills.
        leg_rows = (
            ("BUY", "put", lp, "ask"),
            ("SELL", "put", sp, "bid"),
            ("SELL", "call", sc, "bid"),
            ("BUY", "call", lc, "ask"),
        )
        leg_details = [
            {
                "action": action,
                "option_type": option_type,
                "symbol": str(row.get("symbol", "")),
                "strike": float(row["strike"]),
                "quantity": contracts,
                "quote_side": quote_side,
                "estimated_price": float(row[quote_side]),
                "bid": float(row["bid"]),
                "ask": float(row["ask"]),
                "bid_timestamp": row.get("bid_timestamp"),
                "ask_timestamp": row.get("ask_timestamp"),
            }
            for action, option_type, row, quote_side in leg_rows
        ]
        quote_ages = pd.to_numeric(
            pd.Series([row.get("quote_age_seconds") for _, _, row, _ in leg_rows]),
            errors="coerce",
        ).dropna()
        quote_times = pd.to_datetime(
            [
                value
                for _, _, row, _ in leg_rows
                for value in (row.get("bid_timestamp"), row.get("ask_timestamp"))
            ],
            errors="coerce",
            utc=True,
        )
        valid_quote_times = [value for value in quote_times if not pd.isna(value)]
        oldest_quote = min(valid_quote_times).isoformat() if len(valid_quote_times) == 8 else None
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
            "estimated_credit": credit,
            "net_credit_per_share": credit,
            "estimated_net_credit_dollars": max_profit,
            "max_profit": max_profit,
            "max_profit_per_contract": credit * multiplier,
            "max_loss": max_loss,
            "max_loss_per_contract": (max(put_width, call_width) - credit) * multiplier,
            **_management_plan(credit, max_profit),
            "lower_breakeven": float(sp["strike"] - credit),
            "upper_breakeven": float(sc["strike"] + credit),
            "contracts": contracts,
            "profit_to_risk_ratio": max_profit / max_loss,
            "risk_to_reward": max_loss / max_profit,
            "risk_reward": max_profit / max_loss,
            "max_risk_per_spread": risk_cap,
            "risk_cap_passed": risk_cap is None or max_loss <= risk_cap,
            "quote_age_seconds": float(quote_ages.max()) if len(quote_ages) == 4 else None,
            "quote_timestamp_oldest": oldest_quote,
            "legs_detail": leg_details,
            "defined_risk": True, "legs": 4,
            "entry_condition": "Only consider while the sampled regime remains neutral and all four quotes remain fresh; verify the complete combo quote and all four legs before any manual paper entry.",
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

def evaluate_long_options(
    chain: pd.DataFrame,
    market: dict[str, Any],
    spot: float,
    *,
    max_risk_per_call: float | None = None,
    max_risk_per_put: float | None = None,
    contracts: int = 1,
    multiplier: int = 100,
    expected_expiration: str | None = None,
    spot_quote_age_seconds: float | None = None,
    min_abs_delta: float = 0.30,
    max_abs_delta: float = 0.70,
    target_abs_delta: float = 0.50,
) -> dict[str, Any]:
    """Rank outright long calls/puts as debit candidates; never creates short legs."""
    required = {"strike", "option_type", "bid", "ask", "delta", "expiration", "quote_valid", "quote_fresh", "liquid_enough"}
    missing = sorted(required - set(chain.columns))
    if missing:
        return {"status": "WAIT", "reason": "Missing chain fields: " + ", ".join(missing), "candidates": []}
    if spot <= 0 or contracts < 1 or multiplier < 1:
        return {"status": "WAIT", "reason": "Positive spot and valid contract sizing are required.", "candidates": []}
    regime = str(market.get("regime", "")).upper()
    if regime not in {"BULLISH", "BEARISH"}:
        return {"status": "WAIT", "reason": "Long calls/puts require a confirmed bullish/bearish regime; neutral/mixed is not eligible.", "candidates": []}
    side = "call" if regime == "BULLISH" else "put"
    strategy = "LONG CALL" if side == "call" else "LONG PUT"
    risk_cap = max_risk_per_call if side == "call" else max_risk_per_put
    if risk_cap is not None and (not pd.notna(risk_cap) or risk_cap <= 0):
        return {"status": "WAIT", "reason": "Configured per-strategy premium-risk cap is invalid.", "candidates": []}
    data = chain.copy()
    for col in ("strike", "bid", "ask", "delta"):
        data[col] = pd.to_numeric(data[col], errors="coerce")
    data["expiration"] = pd.to_datetime(data["expiration"], errors="coerce", utc=True).dt.strftime("%Y-%m-%d")
    data = data.loc[data["expiration"].notna()].copy()
    if expected_expiration is not None:
        data = data.loc[data["expiration"].eq(expected_expiration)].copy()
        if data.empty:
            return {"status": "WAIT", "reason": "No contracts match required same-day expiration " + expected_expiration + ".", "candidates": []}
    data = data.loc[
        data["option_type"].eq(side) & data["quote_valid"].fillna(False)
        & data["quote_fresh"].fillna(False) & data["liquid_enough"].fillna(False)
        & data["bid"].ge(0) & data["ask"].gt(0) & data["ask"].ge(data["bid"])
        & data["delta"].notna()
    ].copy()
    data["abs_delta"] = data["delta"].abs()
    data = data.loc[data["abs_delta"].between(min_abs_delta, max_abs_delta)].copy()
    if data.empty:
        return {"status": "WAIT", "reason": "No fresh, valid, liquid " + side + " quotes meet the delta range.", "candidates": []}
    now_et = pd.Timestamp.now(tz="America/New_York")
    window_open = now_et.normalize() + pd.Timedelta(hours=9, minutes=45) <= now_et < now_et.normalize() + pd.Timedelta(hours=14, minutes=30)
    candidates: list[dict[str, Any]] = []
    for _, row in data.iterrows():
        debit = float(row["ask"])
        premium_risk = round(debit * multiplier * contracts, 2)
        if risk_cap is not None and premium_risk > risk_cap:
            continue
        strike = float(row["strike"])
        distance = abs(strike - spot)
        distance_pct = distance / spot
        age_raw = pd.to_numeric(row.get("quote_age_seconds"), errors="coerce")
        quote_age = float(age_raw) if pd.notna(age_raw) else None
        spread_raw = pd.to_numeric(row.get("spread_pct"), errors="coerce")
        spread_pct = float(spread_raw) if pd.notna(spread_raw) else None
        signed_target = target_abs_delta if side == "call" else -target_abs_delta
        delta_score = max(0.0, 100.0 * (1.0 - abs(float(row["delta"]) - signed_target) / 0.40))
        atm_score = max(0.0, 100.0 * (1.0 - distance_pct / 0.015))
        freshness_score = max(0.0, 100.0 * (1.0 - quote_age / 120.0)) if quote_age is not None else 0.0
        spread_score = max(0.0, 100.0 * (1.0 - spread_pct / 0.10)) if spread_pct is not None else 0.0
        # Without an optional debit ceiling, do not penalize a long option for
        # premium size: its full debit is explicitly the maximum acceptable loss.
        risk_score = (
            max(0.0, 100.0 * (1.0 - abs(premium_risk / risk_cap - 0.60) / 0.60))
            if risk_cap is not None else 100.0
        )
        score = delta_score * 0.30 + atm_score * 0.20 + freshness_score * 0.20 + spread_score * 0.15 + risk_score * 0.15
        times = pd.to_datetime([row.get("bid_timestamp"), row.get("ask_timestamp")], errors="coerce", utc=True)
        valid_times = [stamp for stamp in times if not pd.isna(stamp)]
        iv_raw = pd.to_numeric(row.get("iv"), errors="coerce")
        breakeven = strike + debit if side == "call" else strike - debit
        candidates.append({
            "strategy": strategy, "direction": regime, "option_symbol": str(row.get("symbol", "")),
            "option_type": side, "strike": strike, "expiration": str(row["expiration"]),
            "bid": float(row["bid"]), "ask": debit, "estimated_debit": debit,
            "premium_risk": premium_risk, "max_loss": premium_risk,
            "max_profit": None if side == "call" else max(0.0, strike - debit) * multiplier * contracts,
            "max_profit_description": "Theoretically unlimited" if side == "call" else "Capped at strike value if SPX settles at zero; excludes fees",
            "breakeven": breakeven, "contracts": contracts, "multiplier": multiplier,
            "delta": float(row["delta"]), "iv": float(iv_raw) if pd.notna(iv_raw) else None,
            "spx_spot": float(spot), "distance_points": distance, "distance_pct": distance_pct,
            "quote_age_seconds": quote_age,
            "quote_timestamp_oldest": min(valid_times).isoformat() if len(valid_times) == 2 else None,
            "spot_quote_age_seconds": spot_quote_age_seconds,
            "risk_cap": float(risk_cap) if risk_cap is not None else None,
            "risk_cap_policy": "CONFIGURED_CEILING" if risk_cap is not None else "FULL_PREMIUM_ACCEPTED",
            "risk_cap_passed": risk_cap is None or premium_risk <= risk_cap,
            "ranking_score": round(score, 2),
            "ranking_components": {"delta_fit": delta_score, "atm_proximity": atm_score, "quote_freshness": freshness_score, "spread_quality": spread_score, "risk_budget_fit": risk_score},
            "ranking_reason": "Composite " + format(score, ".1f") + "/100: delta fit " + format(delta_score, ".0f") + ", ATM proximity " + format(atm_score, ".0f") + ", quote freshness " + format(freshness_score, ".0f") + ", spread quality " + format(spread_score, ".0f") + ", risk-budget fit " + format(risk_score, ".0f") + ".",
            "evaluated_at_et": now_et.isoformat(), "entry_window_et": "09:45-14:30",
            "entry_window_status": "OPEN" if window_open else "CLOSED", "entry_eligible_now": window_open,
            "time_exit_reference_et": "16:00", "research_only": True, "paper_journal_supported": False,
            "entry_condition": (
                "Research only: refresh option and SPX quotes during 09:45-14:30 ET; "
                "confirm the sampled " + regime + " regime remains intact, recheck the ask debit "
                "and ensure sufficient Paper buying power. Full debit is the maximum loss; "
                "no arbitrary default premium ceiling applies. No entry is automatic."
                if risk_cap is None else
                "Research only: refresh option and SPX quotes during 09:45-14:30 ET; "
                "confirm the sampled " + regime + " regime remains intact, recheck ask debit "
                "and total premium risk against the configured cap, and independently review liquidity. "
                "No entry is automatic."
            ),
        })
    if not candidates:
        reason = (
            strategy + " candidates exceeded the configured total premium-risk cap of "
            + format(risk_cap, ",.0f") + "."
            if risk_cap is not None else
            "No eligible " + side + " contracts remain after quote, liquidity and delta filters."
        )
        return {"status": "WAIT", "reason": reason, "candidates": []}
    candidates.sort(key=lambda item: (-item["ranking_score"], item["premium_risk"], item["distance_points"]))
    for rank, item in enumerate(candidates, start=1):
        item["rank"] = rank
        item["ranking_reason"] = "Rank " + str(rank) + " of " + str(len(candidates)) + ". " + item["ranking_reason"]
    return {
        "status": "CANDIDATES", "regime": regime, "candidate_count": len(candidates),
        "candidates": candidates[:5],
        "reason": strategy + " candidates passed exact-expiry, quote, liquidity, delta and risk gates. Ask is the conservative debit estimate; fees, slippage and fills are not modeled. Scores are heuristics, not probabilities.",
        "guardrails": ["Long options only; no short legs.", "Maximum loss is premium paid plus fees.", "Call profit is theoretically unlimited; put profit is capped.", "Research-only; no order is submitted.", "Not supported by the credit-based paper journal."],
    }
