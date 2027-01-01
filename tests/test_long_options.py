import pandas as pd

from zdi.strategy import evaluate_long_options


def _chain():
    return pd.DataFrame({
        "symbol": ["C7000", "C7005", "C7010", "P7000", "P6995", "P6990"],
        "expiration": ["2026-12-31"] * 6,
        "option_type": ["call", "call", "call", "put", "put", "put"],
        "strike": [7000, 7005, 7010, 7000, 6995, 6990],
        "bid": [10.0, 8.0, 6.0, 10.0, 8.0, 6.0],
        "ask": [10.2, 8.2, 6.2, 10.2, 8.2, 6.2],
        "delta": [0.50, 0.42, 0.34, -0.50, -0.42, -0.34],
        "iv": [0.20] * 6, "quote_age_seconds": [5.0] * 6,
        "spread_pct": [0.02] * 6,
        "bid_timestamp": ["2026-12-31T15:00:00Z"] * 6,
        "ask_timestamp": ["2026-12-31T15:00:01Z"] * 6,
        "quote_valid": [True] * 6, "quote_fresh": [True] * 6,
        "liquid_enough": [True] * 6,
    })


def test_bullish_regime_returns_long_calls_with_premium_risk():
    result = evaluate_long_options(_chain(), {"regime": "BULLISH"}, 7000, max_risk_per_call=1100, max_risk_per_put=1000, expected_expiration="2026-12-31")
    assert result["status"] == "CANDIDATES"
    best = result["candidates"][0]
    assert best["strategy"] == "LONG CALL" and best["option_type"] == "call"
    assert best["premium_risk"] == 1020 and best["max_loss"] == 1020
    assert best["breakeven"] == 7010.2 and best["max_profit"] is None
    assert best["risk_cap_passed"] and not best["paper_journal_supported"]


def test_bearish_regime_returns_long_puts_with_capped_payoff():
    result = evaluate_long_options(_chain(), {"regime": "BEARISH"}, 7000, max_risk_per_put=1100, expected_expiration="2026-12-31")
    assert result["status"] == "CANDIDATES"
    best = result["candidates"][0]
    assert best["strategy"] == "LONG PUT" and best["option_type"] == "put"
    assert best["premium_risk"] == 1020 and best["breakeven"] == 6989.8
    assert best["max_profit"] == 698980 and best["max_profit_description"].startswith("Capped")


def test_long_options_reject_future_expiry_and_neutral_regime():
    future = evaluate_long_options(_chain(), {"regime": "BULLISH"}, 7000, max_risk_per_call=1100, expected_expiration="2027-01-02")
    neutral = evaluate_long_options(_chain(), {"regime": "NEUTRAL / MIXED"}, 7000, max_risk_per_call=1100)
    assert future["status"] == "WAIT" and "same-day expiration" in future["reason"]
    assert neutral["status"] == "WAIT"


def test_long_options_fail_closed_on_stale_quotes_and_risk_cap():
    chain = _chain()
    chain["quote_fresh"] = False
    stale = evaluate_long_options(chain, {"regime": "BULLISH"}, 7000, max_risk_per_call=1100)
    capped = evaluate_long_options(_chain(), {"regime": "BULLISH"}, 7000, max_risk_per_call=500)
    assert stale["status"] == "WAIT" and capped["status"] == "WAIT"
    assert "risk cap" in capped["reason"]

def test_long_option_defaults_to_full_premium_without_arbitrary_ceiling():
    result = evaluate_long_options(
        _chain(),
        {"regime": "BULLISH"},
        7000,
        expected_expiration="2026-12-31",
    )
    assert result["status"] == "CANDIDATES"
    best = result["candidates"][0]
    assert best["premium_risk"] == 1020
    assert best["max_loss"] == 1020
    assert best["risk_cap"] is None
    assert best["risk_cap_policy"] == "FULL_PREMIUM_ACCEPTED"
    assert best["risk_cap_passed"] is True
