from __future__ import annotations

import json

import pytest

from scripts.bootstrap_paper_state import (
    LOCKOUT_KEY,
    PaperBootstrapError,
    initialize_paper_state,
)


class FakeS3:
    def __init__(self):
        self.objects = {}

    def list_objects_v2(self, *, Bucket, Prefix, **kwargs):
        return {"Contents": [], "IsTruncated": False}

    def put_object(self, *, Bucket, Key, Body, **kwargs):
        if kwargs.get("IfNoneMatch") == "*" and Key in self.objects:
            raise RuntimeError("PreconditionFailed")
        self.objects[Key] = Body


class FakePaperClient:
    def __init__(self, *, positions=None, orders=None):
        self.account = {
            "status": "ACTIVE",
            "trading_blocked": False,
            "account_blocked": False,
            "trade_suspended_by_user": False,
            "options_trading_level": 3,
            "options_buying_power": "100000",
        }
        self.positions = positions or []
        self.orders = orders or []

    def get_account(self):
        return self.account

    def get_positions(self):
        return self.positions

    def get_orders(self, *, status, after=None):
        return self.orders if status == "open" else []


def test_bootstrap_creates_unlocked_state_only_for_empty_dedicated_account(monkeypatch):
    monkeypatch.setenv("ZDI_PAPER_ACCOUNT_DEDICATED", "true")
    s3 = FakeS3()
    result = initialize_paper_state(FakePaperClient(), s3, "zdi-state")
    state = json.loads(s3.objects[LOCKOUT_KEY])
    assert result["status"] == "INITIALIZED_LOCKED_OFF"
    assert state["locked"] is False
    assert state["operator_attested"] is True


def test_bootstrap_refuses_shared_account_and_existing_state(monkeypatch):
    monkeypatch.setenv("ZDI_PAPER_ACCOUNT_DEDICATED", "false")
    s3 = FakeS3()
    with pytest.raises(PaperBootstrapError, match="DEDICATED=true"):
        initialize_paper_state(FakePaperClient(), s3, "zdi-state")
    monkeypatch.setenv("ZDI_PAPER_ACCOUNT_DEDICATED", "true")
    s3.objects[LOCKOUT_KEY] = b'{"locked":true}'
    with pytest.raises(PaperBootstrapError, match="conditionally"):
        initialize_paper_state(FakePaperClient(), s3, "zdi-state")
    assert s3.objects[LOCKOUT_KEY] == b'{"locked":true}'


def test_bootstrap_refuses_any_existing_position_or_open_order(monkeypatch):
    monkeypatch.setenv("ZDI_PAPER_ACCOUNT_DEDICATED", "true")
    for client in (
        FakePaperClient(positions=[{"symbol": "SPY", "qty": "1"}]),
        FakePaperClient(orders=[{"id": "manual-order"}]),
    ):
        s3 = FakeS3()
        with pytest.raises(PaperBootstrapError):
            initialize_paper_state(client, s3, "zdi-state")
        assert LOCKOUT_KEY not in s3.objects
