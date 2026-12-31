import pandas as pd
import pytest

from zdi.analytics import assess_market_readiness, prepare_chain, summarize_trades
from zdi.ingestion import normalize_chain, normalize_trade_log


def test_trade_summary_metrics():
    trades = normalize_trade_log(pd.DataFrame({"pnl": [100, -50, 25, -25]}))
    result = summarize_trades(trades)
    assert result["trade_count"] == 4
    assert result["net_pnl"] == 50
    assert result["win_rate"] == 0.5
    assert result["profit_factor"] == pytest.approx(125 / 75)



def test_trade_summary_includes_reported_risk_return_and_realized_drawdown():
    trades = normalize_trade_log(pd.DataFrame({
        "pnl": [100, -150, 200],
        "risk": [400, 300, 500],
        "closeDate": [
            "2026-12-23 10:40:00",
            "2026-12-23 11:10:00",
            "2026-12-23 12:00:00",
        ],
    }))
    result = summarize_trades(trades)
    assert result["total_reported_risk"] == 1200
    assert result["return_on_reported_risk"] == pytest.approx(150 / 1200)
    assert result["max_realized_drawdown"] == 150
    assert result["average_win"] == 150
    assert result["average_loss"] == -150


def test_trade_type_breakdown_reports_return_on_reported_risk():
    from zdi.analytics import trade_type_breakdown

    trades = normalize_trade_log(pd.DataFrame({
        "type": ["putspread", "putspread"],
        "pnl": [100, -50],
        "risk": [400, 600],
    }))
    result = trade_type_breakdown(trades).iloc[0]
    assert result["total_reported_risk"] == 1000
    assert result["return_on_reported_risk"] == pytest.approx(0.05)

def test_trade_type_breakdown_reports_win_rate_profit_factor_and_risk():
    from zdi.analytics import trade_type_breakdown

    trades = normalize_trade_log(pd.DataFrame({
        "type": ["shortputspread", "shortputspread", "longput"],
        "pnl": [150, -50, 200],
        "risk": [350, 500, 1200],
    }))
    result = trade_type_breakdown(trades).set_index("type")
    assert result.loc["shortputspread", "trades"] == 2
    assert result.loc["shortputspread", "wins"] == 1
    assert result.loc["shortputspread", "win_rate"] == 0.5
    assert result.loc["shortputspread", "profit_factor"] == pytest.approx(3.0)
    assert result.loc["shortputspread", "average_risk"] == 425
    assert result.loc["longput", "profit_factor"] == float("inf")


def test_trade_entry_hour_breakdown_uses_new_york_market_time():
    from zdi.analytics import trade_entry_time_breakdown

    trades = normalize_trade_log(pd.DataFrame({
        "openDate": ["2026-12-23 10:35:00", "2026-12-23 11:05:00", "2026-12-23 12:15:00"],
        "pnl": [100, -50, 200],
    }))
    result = trade_entry_time_breakdown(trades)
    assert result["entry_hour_et"].tolist() == ["10:00–10:59", "11:00–11:59", "12:00–12:59"]
    assert result["trades"].tolist() == [1, 1, 1]
    assert result["net_pnl"].tolist() == [100, -50, 200]
    assert result["profit_factor"].tolist() == [float("inf"), 0.0, float("inf")]


def test_chain_gex_is_convention_proxy():
    frame = pd.DataFrame({
        "symbol": ["SPX", "SPX"], "expiration": ["2026-12-29"] * 2,
        "strike": [7000, 7000], "option_type": ["call", "put"],
        "bid": [10, 11], "ask": [12, 13], "iv": [.2, .2],
        "delta": [.5, -.5], "gamma": [.01, .01],
        "open_interest": [100, 100], "volume": [20, 30],
    })
    chain = normalize_chain(frame)
    result = prepare_chain(chain, spot=7000)
    assert result.loc[0, "gex_proxy"] > 0
    assert result.loc[1, "gex_proxy"] < 0
    assert result["gex_proxy"].sum() == pytest.approx(0)


def test_invalid_quote_excluded_from_gex():
    frame = pd.DataFrame({
        "symbol": ["SPX"], "expiration": ["2026-12-29"],
        "strike": [7000], "option_type": ["call"],
        "bid": [12], "ask": [10], "iv": [.2], "delta": [.5],
        "gamma": [.01], "open_interest": [100], "volume": [20],
    })
    result = prepare_chain(normalize_chain(frame), spot=7000)
    assert not bool(result.loc[0, "quote_valid"])
    assert pd.isna(result.loc[0, "gex_proxy"])


def test_freshness_uses_older_of_bid_and_ask_timestamps():
    frame = pd.DataFrame({
        "symbol": ["SPX"], "expiration": ["2026-12-29"], "strike": [7000],
        "option_type": ["call"], "bid": [10], "ask": [10.2], "iv": [.2],
        "delta": [.5], "gamma": [.01], "open_interest": [100], "volume": [20],
        "bid_timestamp": ["2026-12-29T15:59:30Z"],
        "ask_timestamp": ["2026-12-29T15:57:00Z"],
    })
    result = prepare_chain(
        normalize_chain(frame), spot=7000, now=pd.Timestamp("2026-12-29T16:00:00Z")
    )
    assert not bool(result.loc[0, "quote_fresh"])
    assert result.loc[0, "quote_age_seconds"] == 180


def test_missing_timestamps_are_never_fresh():
    frame = pd.DataFrame({
        "symbol": ["SPX"], "expiration": ["2026-12-29"], "strike": [7000],
        "option_type": ["call"], "bid": [10], "ask": [10.2], "iv": [.2],
        "delta": [.5], "gamma": [.01], "open_interest": [100], "volume": [20],
    })
    result = prepare_chain(normalize_chain(frame), spot=7000)
    assert not bool(result.loc[0, "quote_fresh"])


def test_readiness_waits_for_spot_and_liquid_fresh_atm_quotes():
    frame = pd.DataFrame({
        "symbol": ["SPX"] * 4, "expiration": ["2026-12-29"] * 4,
        "strike": [6990, 7000, 7010, 7020], "option_type": ["call", "put", "call", "put"],
        "bid": [10] * 4, "ask": [10.2] * 4, "iv": [.2] * 4,
        "delta": [.5, -.5, .4, -.4], "gamma": [.01] * 4,
        "open_interest": [100] * 4, "volume": [20] * 4,
        "bid_timestamp": ["2026-12-29T15:59:30Z"] * 4,
        "ask_timestamp": ["2026-12-29T15:59:30Z"] * 4,
    })
    chain = normalize_chain(frame)
    prepared = prepare_chain(
        chain, 7000, now=pd.Timestamp("2026-12-29T16:00:00Z")
    )
    assert assess_market_readiness(prepared, None)["status"] == "WAIT"
    assert assess_market_readiness(prepared, 7000)["status"] == "READY FOR ANALYSIS"


def test_trade_log_requires_pnl():
    with pytest.raises(ValueError, match="pnl"):
        normalize_trade_log(pd.DataFrame({"status": ["win"]}))


def test_intraday_market_analysis_identifies_bullish_trend_and_levels():
    from zdi.analytics import analyze_intraday_market
    close = [100 + i * 0.5 for i in range(30)]
    bars = pd.DataFrame({
        "timestamp": pd.date_range("2026-12-29T14:30:00Z", periods=30, freq="5min"),
        "open": close, "high": [value + 1 for value in close],
        "low": [value - 1 for value in close], "close": close,
        "volume": [1000] * 30,
    })
    result = analyze_intraday_market(bars)
    assert result["regime"] == "BULLISH"
    assert result["momentum"] == "Positive"
    assert result["support"] == pytest.approx(min(value - 1 for value in close[-20:]))
    assert result["resistance"] == pytest.approx(max(value + 1 for value in close[-20:]))
    assert result["rsi14"] is not None


def test_intraday_market_analysis_rejects_insufficient_or_bad_ohlc():
    from zdi.analytics import analyze_intraday_market
    short = pd.DataFrame({
        "timestamp": pd.date_range("2026-12-29", periods=10, freq="5min"),
        "open": [100] * 10, "high": [101] * 10, "low": [99] * 10, "close": [100] * 10,
    })
    with pytest.raises(ValueError, match="20"):
        analyze_intraday_market(short)
    bad = pd.DataFrame({
        "timestamp": pd.date_range("2026-12-29", periods=20, freq="5min"),
        "open": [100] * 20, "high": [101] * 20, "low": [99] * 20, "close": [100] * 20,
    })
    bad.loc[0, "high"] = 90
    with pytest.raises(ValueError, match="inconsistent"):
        analyze_intraday_market(bad)


def test_market_snapshot_freshness_fails_closed_for_missing_stale_or_future_bars():
    from zdi.analytics import is_market_snapshot_fresh

    now = pd.Timestamp("2026-12-29T16:00:00Z")
    assert not is_market_snapshot_fresh(None, now=now)
    assert not is_market_snapshot_fresh({}, now=now)
    assert not is_market_snapshot_fresh(
        {"last_timestamp": "2026-12-29T15:57:00Z"}, now=now
    )
    assert not is_market_snapshot_fresh(
        {"last_timestamp": "2026-12-29T16:00:01Z"}, now=now
    )
    assert is_market_snapshot_fresh(
        {"last_timestamp": "2026-12-29T15:59:00Z"}, now=now
    )


def test_atm_straddle_move_uses_nearest_common_strike():
    from zdi.analytics import estimate_atm_straddle_move
    chain = pd.DataFrame({
        "strike": [6990, 6990, 7000, 7000],
        "option_type": ["call", "put", "call", "put"],
        "bid": [12, 10, 15, 14], "ask": [14, 12, 17, 16],
    })
    result = estimate_atm_straddle_move(chain, 7001)
    assert result["available"]
    assert result["strike"] == 7000
    assert result["move_points"] == pytest.approx(31)



def test_sampled_quote_candles_aggregate_poll_prices():
    from zdi.analytics import build_sampled_candles

    samples = pd.DataFrame({
        "timestamp": pd.to_datetime([
            "2026-12-29T15:00:05Z", "2026-12-29T15:00:20Z",
            "2026-12-29T15:01:05Z",
        ]),
        "price": [7000, 7002, 7001],
    })
    candles = build_sampled_candles(samples)
    assert len(candles) == 2
    assert candles.loc[0, "open"] == 7000
    assert candles.loc[0, "high"] == 7002
    assert candles.loc[0, "low"] == 7000
    assert candles.loc[0, "close"] == 7002


def test_gamma_levels_require_fresh_liquid_quotes_and_find_walls():
    from zdi.analytics import summarize_gamma_levels

    chain = pd.DataFrame({
        "strike": [6990, 7000, 7010, 7020],
        "option_type": ["put", "call", "put", "call"],
        "gex_proxy": [-10.0, 20.0, -20.0, 5.0],
        "quote_valid": [True] * 4,
        "quote_fresh": [True, True, True, False],
        "liquid_enough": [True] * 4,
    })
    result = summarize_gamma_levels(chain, 7002)
    assert result["available"]
    assert result["call_wall"] == 7000
    assert result["put_wall"] == 7010
    assert result["gamma_flip"] == pytest.approx(7005.0)
    assert result["contract_count"] == 3


def test_gamma_levels_wait_when_quotes_are_not_fresh():
    from zdi.analytics import summarize_gamma_levels

    chain = pd.DataFrame({
        "strike": [7000], "option_type": ["call"], "gex_proxy": [1.0],
        "quote_valid": [True], "quote_fresh": [False], "liquid_enough": [True],
    })
    result = summarize_gamma_levels(chain, 7000)
    assert not result["available"]
