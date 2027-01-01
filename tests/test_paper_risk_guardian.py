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
    def __init__(self, *, initialized=True):
        self.objects = {}
        if initialized:
            self.objects["zdi/risk/entry-lockout.json"] = json.dumps({"locked": False}).encode()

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
        "legs": [
            {"symbol": PUT_LONG, "side": "long", "qty": "1"},
            {"symbol": PUT_SHORT, "side": "short", "qty": "1"},
        ],
        "max_loss": 375,
    }


def position(symbol, side, pnl, qty="1"):
    return {"symbol": symbol, "side": side, "qty": qty, "unrealized_pl": str(pnl)}


def test_loss_threshold_triggers_only_for_quantity_reconciled_ledger_positions():
    positions = [
        position(PUT_LONG, "long", 0),
        position(PUT_SHORT, "short", -310),
        position("SPY261231P00600000", "long", -900),
    ]
    triggers = evaluate_emergency_triggers(positions, [managed_trade()])
    assert [row["reason"] for row in triggers] == ["POSITION_LOSS_THRESHOLD"]
    assert triggers[0]["unrealized_pl"] == -310


def test_unverifiable_pnl_non_zdi_ledger_and_mixed_quantity_fail_closed():
    with pytest.raises(RiskGuardianError, match="P&L"):
        evaluate_emergency_triggers([{"symbol": PUT_SHORT, "side": "short", "qty": "1"}], [managed_trade()])
    trade = managed_trade()
    trade["client_order_id"] = "manual-order"
    with pytest.raises(RiskGuardianError, match="client order ID"):
        evaluate_emergency_triggers([], [trade])
    with pytest.raises(RiskGuardianError, match="Aggregated broker quantity"):
        evaluate_emergency_triggers([position(PUT_SHORT, "short", -300, qty="2")], [managed_trade()])


def test_daily_loss_and_kill_switch_are_emergency_triggers():
    triggers = evaluate_emergency_triggers([], [], daily_pnl=-2000, daily_loss_limit=2000, kill_switch=True)
    assert {row["reason"] for row in triggers} == {"DAILY_LOSS_LIMIT", "KILL_SWITCH"}


def test_persistent_lockout_retries_verified_zdi_liquidation_until_flat():
    s3 = FakeS3()
    s3.objects["zdi/risk/entry-lockout.json"] = json.dumps({"locked": True}).encode()
    client = FakeClient(
        positions=[
            position(PUT_LONG, "long", -40),
            position(PUT_SHORT, "short", -30),
        ]
    )
    result = execute_emergency_response(client, s3, "zdinithish", [managed_trade()])
    assert result["status"] == "EMERGENCY_CLOSED"
    assert client.closed == [PUT_SHORT, PUT_LONG]
    assert entry_allowed(s3, "zdinithish") is False


def test_emergency_response_cancels_then_closes_short_before_long_and_locks_out():
    s3 = FakeS3()
    client = FakeClient(
        positions=[
            position(PUT_LONG, "long", -180),
            position(PUT_SHORT, "short", -130),
        ],
        orders=[{"id": "open-zdi", "client_order_id": "zdi-20261231-pending"}],
    )
    result = execute_emergency_response(client, s3, "zdinithish", [managed_trade()])
    assert result["status"] == "EMERGENCY_CLOSED"
    assert client.cancelled == ["open-zdi"]
    assert client.closed == [PUT_SHORT, PUT_LONG]
    assert entry_allowed(s3, "zdinithish") is False
    assert json.loads(s3.objects["zdi/risk/entry-lockout.json"])["locked"] is True


def test_untracked_spxw_order_blocks_liquidation_but_cancels_known_zdi_orders():
    s3 = FakeS3()
    manual_order = {
        "id": "manual-spxw-order",
        "client_order_id": "manual-order",
        "symbol": "SPXW261231P07000000",
    }
    zdi_order = {"id": "open-zdi", "client_order_id": "zdi-20261231-pending"}
    client = FakeClient(
        positions=[
            position(PUT_LONG, "long", -180),
            position(PUT_SHORT, "short", -130),
        ],
        orders=[manual_order, zdi_order],
    )
    result = execute_emergency_response(client, s3, "zdinithish", [managed_trade()])
    assert result["status"] == "LOCKED_CANCEL_PENDING"
    assert client.cancelled == ["open-zdi"]
    assert client.closed == []
    assert entry_allowed(s3, "zdinithish") is False


def test_unrelated_positions_and_orders_are_never_touched():
    s3 = FakeS3()
    client = FakeClient(
        positions=[position("SPY261231P00600000", "short", -999)],
        orders=[{"id": "manual", "client_order_id": "manual-order"}],
    )
    result = execute_emergency_response(client, s3, "zdinith", [managed_trade()], kill_switch=True)
    assert result["status"] == "LOCKED_CANCEL_UNVERIFIED"
    assert client.cancelled == []
    assert client.closed == []
    assert entry_allowed(s3, "zdinith") is False


def test_protective_longs_wait_until_short_buybacks_are_confirmed_flat():
    s3 = FakeS3()

    class SlowShortCloseClient(FakeClient):
        def close_position(self, symbol):
            self.closed.append(symbol)
            if symbol == PUT_SHORT:
                return {"id": "close-short", "status": "accepted"}
            self.positions = [row for row in self.positions if row["symbol"] != symbol]
            return {"id": f"close-{symbol}", "status": "accepted"}

    client = SlowShortCloseClient(
        positions=[
            position(PUT_LONG, "long", -180),
            position(PUT_SHORT, "short", -130),
        ]
    )
    result = execute_emergency_response(client, s3, "zdinithish", [managed_trade()])
    assert result["status"] == "LOCKED_CLOSE_PENDING"
    assert result["remaining_symbols"] == [PUT_SHORT]
    assert client.closed == [PUT_SHORT]
    assert entry_allowed(s3, "zdinithish") is False


def test_cancel_fill_race_keeps_lockout_and_defers_liquidation():
    s3 = FakeS3()

    class CancelFillRaceClient(FakeClient):
        def cancel_order(self, order_id):
            raise RuntimeError("order filled while cancellation was in flight")

    client = CancelFillRaceClient(
        positions=[
            position(PUT_LONG, "long", -180),
            position(PUT_SHORT, "short", -130),
        ],
        orders=[{"id": "open-zdi", "client_order_id": "zdi-20261231-pending"}],
    )
    result = execute_emergency_response(client, s3, "zdinithish", [managed_trade()])
    assert result["status"] == "LOCKED_CANCEL_FAILED"
    assert client.closed == []
    assert entry_allowed(s3, "zdinithish") is False


def test_close_failure_leaves_persistent_lockout():
    s3 = FakeS3()

    class FailingClient(FakeClient):
        def close_position(self, symbol):
            raise RuntimeError("broker unavailable")

    client = FailingClient(positions=[position(PUT_SHORT, "short", -400)])
    result = execute_emergency_response(client, s3, "zdinith", [managed_trade()])
    assert result["status"] == "LOCKED_CLOSE_FAILED"
    assert entry_allowed(s3, "zdinith") is False


def test_missing_or_unreadable_lockout_state_fails_closed():
    with pytest.raises(RiskGuardianError, match="lockout"):
        load_entry_lockout(FakeS3(initialized=False), "zdinith")
    class BrokenS3:
        def get_object(self, **kwargs):
            raise RuntimeError("S3 unavailable")
    with pytest.raises(RiskGuardianError, match="lockout"):
        entry_allowed(BrokenS3(), "zdinith")



def test_incomplete_spread_leg_set_triggers_emergency_close_of_remaining_leg():
    s3 = FakeS3()
    client = FakeClient(positions=[position(PUT_SHORT, "short", -20)])
    result = execute_emergency_response(client, s3, "zdinithish", [managed_trade()])
    assert result["status"] == "EMERGENCY_CLOSED"
    assert client.closed == [PUT_SHORT]


def test_missing_all_filled_positions_fails_closed_instead_of_marking_trade_flat():
    s3 = FakeS3()
    client = FakeClient(positions=[])
    result = execute_emergency_response(client, s3, "zdinith", [managed_trade()], kill_switch=True)
    assert result["status"] == "LOCKED_CANCEL_UNVERIFIED"
    assert client.closed == []
    assert entry_allowed(s3, "zdinith") is False


def test_broker_quantity_mismatch_persists_lockout_without_closing_symbol():
    s3 = FakeS3()
    client = FakeClient(positions=[position(PUT_SHORT, "short", -400, qty="2")])
    result = execute_emergency_response(client, s3, "zdinithish", [managed_trade()])
    assert result["status"] == "LOCKED_PREFLIGHT_FAILED"
    assert client.closed == []
    assert entry_allowed(s3, "zdinithish") is False



def test_untracked_spxw_position_blocks_emergency_close_and_keeps_lockout():
    s3 = FakeS3()
    manual_spxw = "SPXW261231C07100000"
    client = FakeClient(positions=[position(manual_spxw, "long", -50)])
    result = execute_emergency_response(client, s3, "zdinith", [], kill_switch=True)
    assert result["status"] == "LOCKED_PREFLIGHT_FAILED"
    assert client.closed == []
    assert entry_allowed(s3, "zdinith") is False
