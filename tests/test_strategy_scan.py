import pandas as pd

from scripts.run_strategy_scan import evaluate_regime_strategies


def _chain():
    rows = []
    for side, strikes, deltas in (
        ("put", [6990, 6995, 7000, 7005], [-0.16, -0.30, -0.50, -0.65]),
        ("call", [6995, 7000, 7005, 7010], [0.65, 0.50, 0.30, 0.16]),
    ):
        for strike, delta in zip(strikes, deltas):
            rows.append({
                "symbol": side[0].upper() + str(strike), "expiration": "2026-12-31",
                "option_type": side, "strike": strike, "bid": 8.0, "ask": 8.2,
                "delta": delta, "iv": 0.2, "gamma": 0.01, "open_interest": 100,
                "volume": 100, "quote_valid": True, "quote_fresh": True,
                "liquid_enough": True, "quote_age_seconds": 5.0, "spread_pct": 0.02,
                "bid_timestamp": "2026-12-31T15:00:00Z", "ask_timestamp": "2026-12-31T15:00:01Z",
            })
    return pd.DataFrame(rows)


def test_regime_router_selects_only_eligible_strategy_families():
    limits = {"credit_spread": 500, "iron_condor": 500, "iron_butterfly": 500, "long_call": 1000, "long_put": 1000}
    bullish = evaluate_regime_strategies(_chain(), {"regime": "BULLISH"}, 7000, limits, "2026-12-31", 5)
    bearish = evaluate_regime_strategies(_chain(), {"regime": "BEARISH"}, 7000, limits, "2026-12-31", 5)
    neutral = evaluate_regime_strategies(_chain(), {"regime": "NEUTRAL / MIXED"}, 7000, limits, "2026-12-31", 5)
    assert set(bullish) == {"bull_put_credit_spread", "long_call"}
    assert set(bearish) == {"bear_call_credit_spread", "long_put"}
    assert set(neutral) == {"iron_condor", "iron_butterfly"}
