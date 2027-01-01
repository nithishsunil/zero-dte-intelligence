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


from zdi.risk_settings import DEFAULT_RISK_LIMITS, load_strategy_risk_limits


def _clear_risk_env(monkeypatch):
    for name in (
        "ZDI_MAX_RISK_PER_SPREAD",
        "ZDI_MAX_RISK_PER_CREDIT_SPREAD",
        "ZDI_MAX_RISK_PER_IRON_CONDOR",
        "ZDI_MAX_RISK_PER_IRON_BUTTERFLY",
        "ZDI_MAX_RISK_PER_LONG_CALL",
        "ZDI_MAX_RISK_PER_LONG_PUT",
    ):
        monkeypatch.delenv(name, raising=False)


def test_per_strategy_defaults(monkeypatch):
    _clear_risk_env(monkeypatch)
    assert load_strategy_risk_limits() == DEFAULT_RISK_LIMITS
    assert DEFAULT_RISK_LIMITS["long_call"] is None
    assert DEFAULT_RISK_LIMITS["long_put"] is None


def test_legacy_setting_is_fallback_for_credit_and_neutral(monkeypatch):
    _clear_risk_env(monkeypatch)
    monkeypatch.setenv("ZDI_MAX_RISK_PER_SPREAD", "750")
    limits = load_strategy_risk_limits()
    assert [limits[key] for key in ("credit_spread", "iron_condor", "iron_butterfly")] == [750] * 3
    assert limits["long_call"] is None
    assert limits["long_put"] is None


def test_strategy_override_takes_precedence(monkeypatch):
    _clear_risk_env(monkeypatch)
    monkeypatch.setenv("ZDI_MAX_RISK_PER_SPREAD", "750")
    monkeypatch.setenv("ZDI_MAX_RISK_PER_IRON_CONDOR", "600")
    monkeypatch.setenv("ZDI_MAX_RISK_PER_LONG_CALL", "1800")
    limits = load_strategy_risk_limits()
    assert limits["credit_spread"] == 750
    assert limits["iron_condor"] == 600
    assert limits["iron_butterfly"] == 750
    assert limits["long_call"] == 1800


def test_invalid_strategy_limit_fails_closed(monkeypatch):
    _clear_risk_env(monkeypatch)
    monkeypatch.setenv("ZDI_MAX_RISK_PER_LONG_CALL", "0")
    with pytest.raises(ValueError, match="greater than zero"):
        load_strategy_risk_limits()
