"""Tests for the GitHub-hosted full-scan helpers."""
import pandas as pd

from scripts.run_full_scan import chain_diagnostics, quote_age_seconds


def test_quote_age_seconds_accepts_recent_utc_timestamp():
    now = pd.Timestamp("2026-12-31T20:00:00Z")
    assert quote_age_seconds("2026-12-31T19:59:50Z", now) == 10.0


def test_quote_age_seconds_fails_closed_for_unknown_or_future_timestamp():
    now = pd.Timestamp("2026-12-31T20:00:00Z")
    assert quote_age_seconds(None, now) is None
    assert quote_age_seconds("2026-12-31T20:00:01Z", now) is None


def test_chain_diagnostics_explains_failed_contract_gates():
    chain = pd.DataFrame([
        {"quote_valid": True, "quote_fresh": True, "liquid_enough": True},
        {"quote_valid": True, "quote_fresh": False, "liquid_enough": False},
    ])
    result = chain_diagnostics(chain)
    assert result["gate_result"].tolist() == [
        "PASSED_CONTRACT_GATES",
        "STALE_OR_UNKNOWN_TIMESTAMP;LIQUIDITY_GATE_FAILED",
    ]
