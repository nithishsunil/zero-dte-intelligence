from scripts.run_strategy_scan import paper_auto_execution_enabled


def test_paper_auto_execution_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("ZDI_AUTO_EXECUTION_ENABLED", raising=False)
    assert paper_auto_execution_enabled() is False


def test_paper_auto_execution_requires_explicit_true(monkeypatch):
    monkeypatch.setenv("ZDI_AUTO_EXECUTION_ENABLED", "false")
    assert paper_auto_execution_enabled() is False
    monkeypatch.setenv("ZDI_AUTO_EXECUTION_ENABLED", "true")
    assert paper_auto_execution_enabled() is True
