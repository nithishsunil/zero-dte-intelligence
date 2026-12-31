import pytest

from zdi.risk_settings import load_max_risk_per_spread


def test_risk_limit_defaults_to_500(monkeypatch, tmp_path):
    monkeypatch.delenv("ZDI_MAX_RISK_PER_SPREAD", raising=False)
    monkeypatch.chdir(tmp_path)
    assert load_max_risk_per_spread() == 500.0


def test_environment_risk_limit_overrides_default(monkeypatch):
    monkeypatch.setenv("ZDI_MAX_RISK_PER_SPREAD", "350")
    assert load_max_risk_per_spread() == 350.0


def test_invalid_risk_limit_fails_closed(monkeypatch):
    monkeypatch.setenv("ZDI_MAX_RISK_PER_SPREAD", "0")
    with pytest.raises(ValueError, match="greater than zero"):
        load_max_risk_per_spread()
