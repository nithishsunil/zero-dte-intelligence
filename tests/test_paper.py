import pytest

from zdi.paper import close_paper_trade, create_paper_trade


def _candidate():
    return {
        "defined_risk": True,
        "strategy": "BULL PUT CREDIT SPREAD",
        "direction": "BULLISH",
        "expiration": "2026-12-30",
        "legs": 2,
        "short_symbol": "SPXW-P7000",
        "long_symbol": "SPXW-P6995",
        "short_strike": 7000,
        "long_strike": 6995,
        "contracts": 1,
        "max_profit": 150,
        "max_loss": 350,
        "estimated_credit": 1.5,
        "profit_target_pct": 0.5,
        "profit_target_pnl": 75,
        "target_close_debit": 0.75,
        "time_exit_et": "16:00",
    }


def test_manual_paper_trade_records_candidate_and_actual_entry_credit():
    trade = create_paper_trade(
        _candidate(), entry_credit=1.42, contracts=2, fees=2.60,
        market_context={"spot": 7001.5, "regime": "BULLISH", "rsi14": 54.2},
    )
    assert trade["status"] == "OPEN"
    assert trade["entry_time_et"]
    assert trade["entry_spot"] == 7001.5
    assert trade["entry_regime"] == "BULLISH"
    assert trade["entry_rsi14"] == 54.2
    assert trade["entry_credit"] == 1.42
    assert trade["contracts"] == 2
    assert trade["estimated_max_loss"] == 700
    assert trade["realized_pnl"] is None
    assert trade["paper_fill_source"] == "MANUAL PAPER-ACCOUNT ENTRY"
    assert trade["target_close_debit"] == 0.75
    assert trade["time_exit_et"] == "16:00"
    with pytest.raises(ValueError, match="exceeds the configured"):
        create_paper_trade(_candidate(), entry_credit=1.0, contracts=2, max_risk=500)


def test_close_paper_trade_calculates_realized_pnl_after_fees():
    trade = create_paper_trade(_candidate(), entry_credit=1.50, contracts=1, fees=1.30)
    closed = close_paper_trade(trade, exit_debit=0.50, fees=2.60)
    assert closed["status"] == "CLOSED"
    assert closed["exit_time_et"]
    assert closed["realized_pnl"] == 97.4
    assert closed["exit_debit"] == 0.50
    assert trade["status"] == "OPEN"


def test_losing_paper_trade_records_negative_realized_pnl():
    trade = create_paper_trade(_candidate(), entry_credit=1.0)
    closed = close_paper_trade(trade, exit_debit=4.0)
    assert closed["realized_pnl"] == -300


def test_paper_trade_rejects_undefined_risk_candidate():
    candidate = _candidate()
    candidate["defined_risk"] = False
    with pytest.raises(ValueError, match="defined-risk"):
        create_paper_trade(candidate, entry_credit=1.0)


def test_paper_trade_rejects_invalid_fills_and_quantities():
    with pytest.raises(ValueError, match="credit"):
        create_paper_trade(_candidate(), entry_credit=0)
    with pytest.raises(ValueError, match="Contracts"):
        create_paper_trade(_candidate(), entry_credit=1.0, contracts=0)
    trade = create_paper_trade(_candidate(), entry_credit=1.0)
    with pytest.raises(ValueError, match="negative"):
        close_paper_trade(trade, exit_debit=-0.1)
    closed = close_paper_trade(trade, exit_debit=0.5)
    with pytest.raises(ValueError, match="OPEN"):
        close_paper_trade(closed, exit_debit=0.25)
