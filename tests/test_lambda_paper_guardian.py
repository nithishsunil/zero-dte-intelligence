from __future__ import annotations

import lambda_paper_guardian


def test_guardian_lambda_fails_closed_without_state_bucket(monkeypatch):
    monkeypatch.delenv("ZDI_STATE_BUCKET", raising=False)
    result = lambda_paper_guardian.lambda_handler({}, None)
    assert result["status"] == "LOCKED_CONFIGURATION_ERROR"


def test_guardian_lambda_fails_closed_without_paper_credentials(monkeypatch):
    monkeypatch.setenv("ZDI_STATE_BUCKET", "zdinithish")
    monkeypatch.setattr(lambda_paper_guardian, "load_alpaca_credentials", lambda: ("", ""))
    result = lambda_paper_guardian.lambda_handler({}, None)
    assert result["status"] == "LOCKED_CONFIGURATION_ERROR"
