from __future__ import annotations

import json

import pandas as pd
import pytest

from zdi.trade_history import TradeHistoryError, analyze_trade_logs


def test_analyzer_combines_exports_and_reports_strategy_metrics(tmp_path):
    columns = {
        "type": ["longput", "ironcondor", "longput"],
        "pnl": [250, -100, -50],
        "openDate": [
            "2026-12-01 09:50:00",
            "2026-12-01 10:05:00",
            "2026-12-02 09:55:00",
        ],
        "closeDate": [
            "2026-12-01 10:20:00",
            "2026-12-01 15:55:00",
            "2026-12-02 10:10:00",
        ],
        "status": ["closed", "expired", "closed"],
        "premium": [200, -150, 100],
        "risk": [200, 850, 100],
    }
    first = tmp_path / "first.csv"
    second = tmp_path / "second.csv"
    pd.DataFrame({key: [value[0], value[1]] for key, value in columns.items()}).to_csv(first, index=False)
    pd.DataFrame({key: [value[2]] for key, value in columns.items()}).to_csv(second, index=False)

    result = analyze_trade_logs([first, second])

    assert result["scope"]["records"] == 3
    assert result["overall"]["net_pnl"] == 100
    assert result["overall"]["wins"] == 1
    assert result["strategies"]["long_put"]["trades"] == 2
    assert result["strategies"]["iron_condor"]["worst_trade"] == -100
    assert result["daily"]["losing_days"] == 1
    assert result["interpretation"]["execution_policy_changed"] is False
    json.dumps(result)


def test_analyzer_rejects_unknown_strategy(tmp_path):
    path = tmp_path / "unknown.csv"
    pd.DataFrame({
        "type": ["mystery"], "pnl": [1],
        "openDate": ["2026-12-01 09:50:00"],
        "closeDate": ["2026-12-01 10:00:00"], "status": ["closed"],
    }).to_csv(path, index=False)

    with pytest.raises(TradeHistoryError, match="Unsupported strategy"):
        analyze_trade_logs([path])


def test_analyzer_rejects_missing_pnl(tmp_path):
    path = tmp_path / "missing.csv"
    pd.DataFrame({
        "type": ["longput"], "pnl": [None],
        "openDate": ["2026-12-01 09:50:00"],
        "closeDate": ["2026-12-01 10:00:00"], "status": ["closed"],
    }).to_csv(path, index=False)

    with pytest.raises(TradeHistoryError, match="P&L"):
        analyze_trade_logs([path])
