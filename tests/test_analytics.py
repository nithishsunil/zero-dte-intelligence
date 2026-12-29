import pandas as pd
import pytest

from zdi.analytics import prepare_chain, summarize_trades
from zdi.ingestion import normalize_chain, normalize_trade_log


def test_trade_summary_metrics():
    trades = normalize_trade_log(pd.DataFrame({"pnl": [100, -50, 25, -25]}))
    result = summarize_trades(trades)
    assert result["trade_count"] == 4
    assert result["net_pnl"] == 50
    assert result["win_rate"] == 0.5
    assert result["profit_factor"] == pytest.approx(125 / 75)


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


def test_trade_log_requires_pnl():
    with pytest.raises(ValueError, match="pnl"):
        normalize_trade_log(pd.DataFrame({"status": ["win"]}))
