import pandas as pd

from zdi.strategy import evaluate_vertical_spreads


def _chain():
    return pd.DataFrame({
        "symbol": ["P6990", "P6980", "P6985", "C7010", "C7020"],
        "expiration": ["2026-12-29"] * 5,
        "option_type": ["put", "put", "put", "call", "call"],
        "strike": [6990, 6980, 6985, 7010, 7020],
        "bid": [10.0, 7.0, 8.0, 10.0, 7.0],
        "ask": [10.5, 7.5, 8.5, 10.5, 7.5],
        "delta": [-0.16, -0.08, -0.11, 0.16, 0.08],
        "quote_valid": [True] * 5,
        "quote_fresh": [True] * 5,
        "liquid_enough": [True] * 5,
    })


def test_bullish_market_builds_defined_risk_put_credit_spread():
    result = evaluate_vertical_spreads(_chain(), {"regime": "BULLISH"}, 7000)
    assert result["status"] == "CANDIDATES"
    candidate = result["candidates"][0]
    assert candidate["strategy"] == "BULL PUT CREDIT SPREAD"
    assert candidate["short_strike"] > candidate["long_strike"]
    assert candidate["max_profit"] > 0
    assert candidate["max_loss"] > 0
    assert candidate["defined_risk"] is True
    assert candidate["legs"] == 2
    assert candidate["profit_target_pct"] == 0.5
    assert candidate["profit_target_pnl"] == 75.0
    assert candidate["target_close_debit"] == 0.75
    assert candidate["time_exit_et"] == "16:00"


def test_bearish_market_builds_defined_risk_call_credit_spread():
    result = evaluate_vertical_spreads(_chain(), {"regime": "BEARISH"}, 7000)
    assert result["status"] == "CANDIDATES"
    candidate = result["candidates"][0]
    assert candidate["strategy"] == "BEAR CALL CREDIT SPREAD"
    assert candidate["short_strike"] < candidate["long_strike"]
    assert candidate["max_loss"] > 0


def test_neutral_market_waits_without_directional_confirmation():
    result = evaluate_vertical_spreads(_chain(), {"regime": "NEUTRAL / MIXED"}, 7000)
    assert result["status"] == "WAIT"
    assert result["candidates"] == []


def test_vertical_spread_rejects_mismatched_expirations():
    chain = _chain()
    chain.loc[chain["symbol"] == "P6980", "expiration"] = "2026-12-30"
    result = evaluate_vertical_spreads(chain, {"regime": "BULLISH"}, 7000)
    assert result["status"] == "CANDIDATES"
    assert all(
        candidate["expiration"] == "2026-12-29"
        for candidate in result["candidates"]
    )


def test_missing_expiration_field_fails_closed():
    chain = _chain().drop(columns=["expiration"])
    result = evaluate_vertical_spreads(chain, {"regime": "BULLISH"}, 7000)
    assert result["status"] == "WAIT"
    assert "expiration" in result["reason"]


def test_stale_or_illiquid_contracts_are_never_used():
    chain = _chain()
    chain["quote_fresh"] = False
    result = evaluate_vertical_spreads(chain, {"regime": "BULLISH"}, 7000)
    assert result["status"] == "WAIT"


def test_risk_cap_filters_wide_or_expensive_spreads():
    result = evaluate_vertical_spreads(
        _chain(), {"regime": "BULLISH"}, 7000, max_risk_per_spread=100
    )
    assert result["status"] == "WAIT"


def test_spreads_use_conservative_bid_ask_and_dynamic_width():
    result = evaluate_vertical_spreads(_chain(), {"regime": "BULLISH"}, 7000)
    candidate = result["candidates"][0]
    assert candidate["estimated_credit"] == 1.5
    assert candidate["width_points"] == 5.0
    assert candidate["max_profit"] == 150.0
    assert candidate["max_loss"] == 350.0



def test_vertical_spreads_reject_non_today_expiration_when_required():
    result = evaluate_vertical_spreads(
        _chain(),
        {"regime": "BULLISH"},
        7000,
        expected_expiration="2026-12-30",
    )
    assert result["status"] == "WAIT"
    assert "same-day expiration" in result["reason"]


def test_neutral_structures_reject_non_today_expiration_when_required():
    from zdi.strategy import evaluate_neutral_structures

    result = evaluate_neutral_structures(
        _chain(),
        {"regime": "NEUTRAL / MIXED"},
        7000,
        expected_expiration="2026-12-30",
    )
    assert result["status"] == "WAIT"
    assert "same-day expiration" in result["reason"]
