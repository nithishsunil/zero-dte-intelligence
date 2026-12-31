import pandas as pd

from zdi.strategy import evaluate_neutral_structures


def _neutral_chain():
    return pd.DataFrame({
        "symbol": ["P6990", "P6980", "C7010", "C7020", "P7000", "C7000"],
        "expiration": ["2026-12-29"] * 6,
        "option_type": ["put", "put", "call", "call", "put", "call"],
        "strike": [6990, 6980, 7010, 7020, 7000, 7000],
        "bid": [10.0, 7.0, 10.0, 7.0, 12.0, 12.0],
        "ask": [10.5, 7.5, 10.5, 7.5, 12.5, 12.5],
        "delta": [-0.16, -0.08, 0.16, 0.08, -0.50, 0.50],
        "quote_valid": [True] * 6,
        "quote_fresh": [True] * 6,
        "liquid_enough": [True] * 6,
    })


def test_neutral_market_builds_defined_risk_iron_condor():
    result = evaluate_neutral_structures(_neutral_chain(), {"regime": "NEUTRAL / MIXED"}, 7000)
    assert result["status"] == "CANDIDATES"
    condors = [item for item in result["candidates"] if item["strategy"] == "IRON CONDOR"]
    assert condors
    item = condors[0]
    assert item["long_put_strike"] < item["short_put_strike"] < 7000
    assert item["short_call_strike"] < item["long_call_strike"]
    assert item["max_profit"] > 0 and item["max_loss"] > 0
    assert item["defined_risk"] is True and item["legs"] == 4


def test_neutral_market_can_build_iron_butterfly():
    result = evaluate_neutral_structures(_neutral_chain(), {"regime": "NEUTRAL"}, 7000)
    butterflies = [item for item in result["candidates"] if item["strategy"] == "IRON BUTTERFLY"]
    assert butterflies
    item = butterflies[0]
    assert item["short_put_strike"] == item["short_call_strike"] == 7000
    assert item["long_put_strike"] < 7000 < item["long_call_strike"]


def test_neutral_structures_respect_configured_max_risk():
    result = evaluate_neutral_structures(
        _neutral_chain(),
        {"regime": "NEUTRAL / MIXED"},
        7000,
        max_risk_per_spread=499,
    )
    assert result["status"] == "WAIT"
    assert result["candidates"] == []


def test_neutral_structures_are_blocked_in_directional_regimes():
    result = evaluate_neutral_structures(_neutral_chain(), {"regime": "BULLISH"}, 7000)
    assert result["status"] == "WAIT"
    assert not result["candidates"]


def test_neutral_structures_reject_stale_quotes():
    chain = _neutral_chain()
    chain["quote_fresh"] = False
    result = evaluate_neutral_structures(chain, {"regime": "NEUTRAL"}, 7000)
    assert result["status"] == "WAIT"

def test_iron_butterfly_exposes_four_auditable_legs_and_conservative_payoff():
    result = evaluate_neutral_structures(
        _neutral_chain(), {"regime": "NEUTRAL"}, 7000
    )
    butterflies = [
        item for item in result["candidates"]
        if item["strategy"] == "IRON BUTTERFLY"
        and item["put_width_points"] == 10
        and item["call_width_points"] == 10
    ]
    assert butterflies
    item = butterflies[0]

    # Sell the 7000 put/call at bid; buy the 6990/7010 wings at ask.
    assert item["estimated_credit"] == 3.0
    assert item["estimated_net_credit_dollars"] == 300.0
    assert item["max_profit"] == 300.0
    assert item["max_loss"] == 700.0
    assert item["lower_breakeven"] == 6997.0
    assert item["upper_breakeven"] == 7003.0
    assert item["legs"] == 4
    assert [
        (leg["action"], leg["option_type"], leg["strike"], leg["quote_side"])
        for leg in item["legs_detail"]
    ] == [
        ("BUY", "put", 6990.0, "ask"),
        ("SELL", "put", 7000.0, "bid"),
        ("SELL", "call", 7000.0, "bid"),
        ("BUY", "call", 7010.0, "ask"),
    ]
    assert item["risk_cap_passed"] is True


def test_iron_butterfly_uses_wider_wing_for_worst_case_risk():
    result = evaluate_neutral_structures(
        _neutral_chain(), {"regime": "NEUTRAL"}, 7000
    )
    item = next(
        candidate for candidate in result["candidates"]
        if candidate["strategy"] == "IRON BUTTERFLY"
        and candidate["put_width_points"] == 10
        and candidate["call_width_points"] == 20
    )
    assert item["estimated_credit"] == 6.0
    assert item["max_loss"] == 1400.0
    assert item["max_loss_per_contract"] == 1400.0

