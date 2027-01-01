from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import lambda_paper_guardian


def test_guardian_lambda_fails_closed_without_state_bucket(monkeypatch):
    monkeypatch.delenv("ZDI_STATE_BUCKET", raising=False)
    result = lambda_paper_guardian.lambda_handler({}, None)
    assert result["status"] == "LOCKED_CONFIGURATION_ERROR"


def test_guardian_lambda_requires_dedicated_paper_account(monkeypatch):
    monkeypatch.setenv("ZDI_STATE_BUCKET", "zdinithish")
    monkeypatch.setenv("ZDI_PAPER_ACCOUNT_DEDICATED", "false")
    monkeypatch.setattr(lambda_paper_guardian, "load_alpaca_credentials", lambda: ("paper-key", "paper-secret"))
    result = lambda_paper_guardian.lambda_handler({}, None)
    assert result["status"] == "LOCKED_CONFIGURATION_ERROR"
    assert "ZDI_PAPER_ACCOUNT_DEDICATED=true" in result["reason"]


def test_guardian_cancels_visible_zdi_orders_but_does_not_liquidate_on_ambiguous_intent(monkeypatch):
    _configure_guardian_lambda(monkeypatch)
    calls = {"cancelled": [], "closed": False}
    client = SimpleNamespace(
        close=lambda: None,
        get_orders=lambda status: (
            [{"id": "known-pending", "client_order_id": "zdi-known-12345678"}]
            if status == "open" and not calls["cancelled"] else []
        ),
        cancel_order=lambda order_id: calls["cancelled"].append(order_id) or {"status": "cancel_requested"},
    )
    monkeypatch.setattr(lambda_paper_guardian, "AlpacaPaperClient", lambda key, secret: client)
    monkeypatch.setattr(lambda_paper_guardian, "reconcile_unresolved_orders", lambda *args: {
        "reconciled": [], "unresolved": ["zdi-ambiguous-12345678"],
        "ambiguous": ["zdi-ambiguous-12345678"],
    })
    monkeypatch.setattr(lambda_paper_guardian, "persist_entry_lockout", lambda *args: {"locked": True})
    monkeypatch.setattr(lambda_paper_guardian, "execute_emergency_response",
                        lambda *args, **kwargs: calls.update(closed=True))
    result = lambda_paper_guardian.lambda_handler({}, None)
    assert result["status"] == "LOCKED_UNRESOLVED_ORDERS"
    assert calls["cancelled"] == ["known-pending"]
    assert calls["closed"] is False
    assert result["cancelled_orders"][0]["order_id"] == "known-pending"


def test_guardian_lambda_fails_closed_without_paper_credentials(monkeypatch):
    monkeypatch.setenv("ZDI_STATE_BUCKET", "zdinithish")
    monkeypatch.setenv("ZDI_PAPER_ACCOUNT_DEDICATED", "true")
    monkeypatch.setattr(lambda_paper_guardian, "load_alpaca_credentials", lambda *args, **kwargs: ("", ""))
    monkeypatch.setattr(lambda_paper_guardian.boto3, "client", lambda service: SimpleNamespace(
        get_parameter=lambda **kwargs: (_ for _ in ()).throw(RuntimeError("ParameterNotFound"))
    ))
    result = lambda_paper_guardian.lambda_handler({}, None)
    assert result["status"] == "LOCKED_CONFIGURATION_ERROR"


def _configure_guardian_lambda(monkeypatch):
    monkeypatch.setenv("ZDI_STATE_BUCKET", "zdinithish")
    monkeypatch.setenv("ZDI_PAPER_ACCOUNT_DEDICATED", "true")
    monkeypatch.setattr(lambda_paper_guardian, "load_alpaca_credentials", lambda: ("paper-key", "paper-secret"))
    client = SimpleNamespace(
        close=lambda: None,
        get_account=lambda: {"equity": "98000", "last_equity": "100000"},
        get_orders=lambda status: [],
    )
    monkeypatch.setattr(lambda_paper_guardian, "AlpacaPaperClient", lambda key, secret: client)
    monkeypatch.setattr(lambda_paper_guardian.boto3, "client", lambda service: object())
    monkeypatch.setattr(lambda_paper_guardian, "paper_execution_lock", lambda s3, bucket: nullcontext())
    return client


def test_guardian_cancels_broker_confirmed_pending_order_and_closes_partial_trade(monkeypatch):
    _configure_guardian_lambda(monkeypatch)
    calls = {}
    monkeypatch.setattr(lambda_paper_guardian, "reconcile_unresolved_orders", lambda *args: {
        "reconciled": [], "unresolved": ["zdi-pending-12345678"], "ambiguous": []
    })
    monkeypatch.setattr(lambda_paper_guardian, "load_guardian_managed_trades", lambda *args: [{"client_order_id": "zdi-partial"}])
    monkeypatch.setattr(lambda_paper_guardian, "persist_entry_lockout", lambda *args: {"locked": True})
    def emergency(*args, **kwargs):
        calls["kill_switch"] = kwargs.get("kill_switch")
        return {"status": "EMERGENCY_CLOSED"}
    monkeypatch.setattr(lambda_paper_guardian, "execute_emergency_response", emergency)
    monkeypatch.setattr(lambda_paper_guardian, "mark_guardian_trades_closed", lambda *args: ["zdi-partial"])
    result = lambda_paper_guardian.lambda_handler({}, None)
    assert calls["kill_switch"] is True
    assert result["status"] == "LOCKED_PENDING_ORDER_CANCELLED"
    assert result["closed_ledger_records"] == ["zdi-partial"]


def test_guardian_does_not_assume_missing_broker_order_is_safe(monkeypatch):
    _configure_guardian_lambda(monkeypatch)
    calls = {"emergency": False}
    monkeypatch.setattr(lambda_paper_guardian, "reconcile_unresolved_orders", lambda *args: {
        "reconciled": [], "unresolved": ["zdi-unknown-12345678"], "ambiguous": ["zdi-unknown-12345678"]
    })
    monkeypatch.setattr(lambda_paper_guardian, "persist_entry_lockout", lambda *args: {"locked": True})
    monkeypatch.setattr(lambda_paper_guardian, "execute_emergency_response", lambda *args, **kwargs: calls.update(emergency=True))
    result = lambda_paper_guardian.lambda_handler({}, None)
    assert result["status"] == "LOCKED_UNRESOLVED_ORDERS"
    assert calls["emergency"] is False


def test_guardian_passes_account_daily_pnl_when_limit_is_explicitly_configured(monkeypatch):
    _configure_guardian_lambda(monkeypatch)
    monkeypatch.setenv("ZDI_DAILY_LOSS_LIMIT", "2000")
    captured = {}
    monkeypatch.setattr(lambda_paper_guardian, "reconcile_unresolved_orders", lambda *args: {
        "reconciled": [], "unresolved": [], "ambiguous": []
    })
    monkeypatch.setattr(lambda_paper_guardian, "load_guardian_managed_trades", lambda *args: [])
    def emergency(*args, **kwargs):
        captured["daily_pnl"] = kwargs.get("daily_pnl")
        captured["daily_loss_limit"] = kwargs.get("daily_loss_limit")
        return {"status": "NO_EMERGENCY"}
    monkeypatch.setattr(lambda_paper_guardian, "execute_emergency_response", emergency)
    result = lambda_paper_guardian.lambda_handler({}, None)
    assert result["status"] == "NO_EMERGENCY"
    assert captured == {"daily_pnl": -2000.0, "daily_loss_limit": 2000.0}


def test_guardian_locks_out_if_configured_daily_pnl_cannot_be_verified(monkeypatch):
    _configure_guardian_lambda(monkeypatch)
    monkeypatch.setenv("ZDI_DAILY_LOSS_LIMIT", "2000")
    monkeypatch.setattr(lambda_paper_guardian, "reconcile_unresolved_orders", lambda *args: {
        "reconciled": [], "unresolved": [], "ambiguous": []
    })
    monkeypatch.setattr(lambda_paper_guardian, "load_guardian_managed_trades", lambda *args: [])
    monkeypatch.setattr(lambda_paper_guardian, "persist_entry_lockout", lambda *args: {"locked": True})
    calls = {"emergency": False}
    monkeypatch.setattr(lambda_paper_guardian, "execute_emergency_response", lambda *args, **kwargs: calls.update(emergency=True))
    client = SimpleNamespace(close=lambda: None, get_account=lambda: {"equity": "98000"})
    monkeypatch.setattr(lambda_paper_guardian, "AlpacaPaperClient", lambda key, secret: client)
    result = lambda_paper_guardian.lambda_handler({}, None)
    assert result["status"] == "LOCKED_DAILY_PNL_UNVERIFIED"
    assert calls["emergency"] is False
