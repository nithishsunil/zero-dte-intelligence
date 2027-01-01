from __future__ import annotations

import json
from typing import ClassVar

import pytest

from zdi.paper_risk_guardian import (
    RiskGuardianError,
    entry_allowed,
    evaluate_emergency_triggers,
    execute_emergency_response,
    load_entry_lockout,
)

PUT_LONG = "SPXW261231P06995000"
PUT_SHORT = "SPXW261231P07000000"


class Body:
    def __init__(self, value):
        self.value = value

    def read(self):
        return self.value


class FakeS3:
    def __init__(self):
        self.objects = {}

    def get_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise FakeS3Error()
        return {"Body": Body(self.objects[Key])}

    def put_object(self, *, Bucket, Key, Body, **kwargs):
        self.objects[Key] = Body


class FakeS3Error(Exception):
    response: ClassVar[dict[str, dict[str, str]]] = {"Error": {"Code": "NoSuchKey"}}


class FakeClient:
    def __init__(self, positions=None, orders=None):
        self.positions = positions or []
        self.orders = orders or []
        self.cancelled = []
        self.closed = []

    def get_positions(self):
        return list(self.positions)

    def get_orders(self, *, status, after=None):
        return list(self.orders) if status == "open" else []

    def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        self.orders = [row for row in self.orders if row["id"] != order_id]
        return {"id": order_id, "status": "canceled"}

    def close_position(self, symbol):
        self.closed.append(symbol)
        self.positions = [row for row in self.positions if row["symbol"] != symbol]
        return {"id": f"close-{symbol}", "status": "accepted"}


def managed_trade():
    return {
        "client_order_id": "zdi-20261231-sample",
        "strategy": "bull_put_credit_spread",
        "symbols": [PUT_LONG, PUT_SHORT],
        "max_loss": 375,
    }


def test_loss_threshold_triggers_only_for_ledger_managed_spxw_position():
    positions = [
        {"symbol": PUT_SHORT, "side": "short", "unrealized_pl": "-310"},
        {"symbol": "SPY261231P00600000", "side": "long", "unrealized_pl": "-900"},
    ]
    triggers = evaluate_emergency_triggers(positions, [managed_trade()])
    assert [row["reason"] for row in triggers] == ["POSITION_LOSS_THRESHOLD"]
    assert triggers[0]["unrealized_pl"] == -310


def test_unverifiable_pnl_and_non_zdi_ledger_fail_closed():
    with pytest.raises(RiskGuardianError, match="P&L"):
        evaluate_emergency_triggers(
            [{"symbol": PUT_SHORT, "side": "short"}], [managed_trade()]
        )
    trade = managed_trade()
    trade["client_order_id"] = "manual-order"
    with pytest.raises(RiskGuardianError, match="non-ZDI"):
        evaluate_emergency_triggers([], [trade])


def test_daily_loss_and_kill_switch_are_emergency_triggers():
    triggers = evaluate_emergency_triggers(
        [], [], daily_pnl=-2000, daily_loss_limit=2000, kill_switch=True
    )
    assert {row["reason"] for row in triggers} == {"DAILY_LOSS_LIMIT", "KILL_SWITCH"}


def test_emergency_response_cancels_then_closes_short_before_long_and_locks_out():
    s3 = FakeS3()
    client = FakeClient(
        positions=[
            {"symbol": PUT_LONG, "side": "long", "unrealized_pl": "-180"},
            {"symbol": PUT_SHORT, "side": "short", "unrealized_pl": "-130"},
        ],
        orders=[{"id": "open-zdi", "client_order_id": "zdi-20261231-pending"}],
    )
    result = execute_emergency_response(client, s3, "zdinithish", [managed_trade()])
    assert result["status"] == "EMERGENCY_CLOSED"
    assert client.cancelled == ["open-zdi"]
    assert client.closed == [PUT_SHORT, PUT_LONG]
    assert entry_allowed(s3, "zdinithish") is False
    assert json.loads(s3.objects["zdi/risk/entry-lockout.json"])["locked"] is True


def test_unrelated_positions_and_orders_are_never_touched():
    s3 = FakeS3()
    client = FakeClient(
        positions=[{"symbol": "SPY261231P00600000", "side": "short", "unrealized_pl": "-999"}],
        orders=[{"id": "manual", "client_order_id": "manual-order"}],
    )
    result = execute_emergency_response(client, s3, "zdinith", [managed_trade()], kill_switch=True)
    assert result["status"] == "EMERGENCY_CLOSED"
    assert client.cancelled == []
    assert client.closed == []


def test_close_failure_leaves_persistent_lockout():
    s3 = FakeS3()

    class FailingClient(FakeClient):
        def close_position(self, symbol):
            raise RuntimeError("broker unavailable")

    client = FailingClient(
        positions=[{"symbol": PUT_SHORT, "side": "short", "unrealized_pl": "-400"}]
    )
    result = execute_emergency_response(client, s3, "zdinithish", [managed_trade()])
    assert result["status"] == "LOCKED_CLOSE_FAILED"
    assert entry_allowed(s3, "zdinithish") is False


def test_lockout_storage_errors_fail_closed():
    class BrokenS3:
        def get_object(self, **kwargs):
            raise RuntimeError("S3 unavailable")

    with pytest.raises(RiskGuardianError, match="lockout"):
        load_entry_lockout(BrokenS3(), "zdinithish")
    with pytest.raises(RiskGuardianError):
        entry_allowed(BrokenS3(), "zdinithish")
