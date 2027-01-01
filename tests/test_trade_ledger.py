from __future__ import annotations

import hashlib
import json

import pytest
from botocore.exceptions import ClientError

from zdi.trade_ledger import (
    TradeLedgerError,
    load_guardian_managed_trades,
    load_managed_trades,
    mark_guardian_trades_closed,
    reconcile_unresolved_orders,
    record_broker_order,
    record_order_intent,
)

CALL = "SPXW261231C07000000"
PUT = "SPXW261231P07000000"


class Body:
    def __init__(self, value: bytes):
        self.value = value

    def read(self):
        return self.value


class FakeS3:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.fail_put = False

    def get_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "missing"}}, "GetObject")
        value = self.objects[Key]
        return {"Body": Body(value), "ETag": '"' + hashlib.md5(value).hexdigest() + '"'}

    def put_object(self, *, Bucket, Key, Body, **kwargs):
        if self.fail_put:
            raise RuntimeError("S3 unavailable")
        if kwargs.get("IfNoneMatch") == "*" and Key in self.objects:
            raise RuntimeError("PreconditionFailed")
        if kwargs.get("IfMatch"):
            current = self.objects.get(Key)
            current_etag = '"' + hashlib.md5(current).hexdigest() + '"' if current is not None else None
            if current_etag != kwargs["IfMatch"]:
                raise RuntimeError("PreconditionFailed")
        self.objects[Key] = Body

    def list_objects_v2(self, *, Bucket, Prefix, **kwargs):
        return {"Contents": [{"Key": key} for key in self.objects if key.startswith(Prefix)], "IsTruncated": False}


def payload():
    return {
        "client_order_id": "zdi-20261231-unit-test",
        "qty": "1",
        "order_class": "mleg",
        "legs": [
            {"symbol": PUT, "side": "buy", "ratio_qty": "1"},
            {"symbol": CALL, "side": "sell", "ratio_qty": "1"},
        ],
    }


def test_intent_is_persisted_with_exact_legs_before_broker_ack():
    s3 = FakeS3()
    record = record_order_intent(s3, "zdi-state", strategy="bear_call_credit_spread",
                                 payload=payload(), max_loss=450)
    assert record["status"] == "SUBMISSION_INTENT"
    assert record["legs"] == [
        {"symbol": PUT, "side": "long", "ratio_qty": 1, "qty": 1, "filled_qty": 0},
        {"symbol": CALL, "side": "short", "ratio_qty": 1, "qty": 1, "filled_qty": 0},
    ]
    assert len(load_managed_trades(s3, "zdi-state")) == 1


def test_duplicate_intent_is_rejected_not_overwritten():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)
    with pytest.raises(TradeLedgerError, match="already exists"):
        record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)


def test_s3_write_failure_blocks_intent():
    s3 = FakeS3()
    s3.fail_put = True
    with pytest.raises(TradeLedgerError, match="broker submission is blocked"):
        record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)


def test_broker_response_updates_existing_intent():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)
    updated = record_broker_order(s3, "zdi-state", {
        "client_order_id": payload()["client_order_id"], "id": "alpaca-123",
        "status": "partially_filled", "filled_qty": "1", "filled_avg_price": "1.25",
    })
    assert updated["broker_order_id"] == "alpaca-123"
    assert updated["filled_quantity"] == 1
    assert updated["broker_status"] == "partially_filled"
    assert updated["status"] == "PARTIALLY_FILLED"
    assert [leg["filled_qty"] for leg in updated["legs"]] == [1, 1]


def test_fractional_broker_option_fill_is_rejected():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)
    with pytest.raises(TradeLedgerError, match="whole number"):
        record_broker_order(s3, "zdi-state", {
            "client_order_id": payload()["client_order_id"], "id": "alpaca-123",
            "status": "partially_filled", "filled_qty": "0.5",
        })

def test_ledger_read_failure_fails_closed():
    class BrokenS3(FakeS3):
        def list_objects_v2(self, *, Bucket, Prefix, **kwargs):
            raise RuntimeError("AccessDenied")

    with pytest.raises(TradeLedgerError, match="complete durable trade ledger"):
        load_managed_trades(BrokenS3(), "zdi-state")


def test_malformed_ledger_record_fails_closed():
    s3 = FakeS3()
    s3.objects["zdi/trades/zdi-20261231-unit-test.json"] = b"not-json"
    with pytest.raises(TradeLedgerError, match="complete durable trade ledger"):
        load_managed_trades(s3, "zdi-state")



def test_reconcile_attaches_existing_broker_order_without_resubmitting():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)

    class Broker:
        def __init__(self):
            self.lookups = []

        def get_order_by_client_id(self, client_order_id):
            self.lookups.append(client_order_id)
            return {
                "client_order_id": client_order_id,
                "id": "alpaca-reconciled",
                "status": "filled",
                "filled_qty": "1",
                "filled_avg_price": "1.10",
            }

    broker = Broker()
    result = reconcile_unresolved_orders(s3, "zdi-state", broker)
    assert result == {
        "reconciled": [payload()["client_order_id"]],
        "unresolved": [],
        "ambiguous": [],
    }
    assert broker.lookups == [payload()["client_order_id"]]
    record = load_managed_trades(s3, "zdi-state")[0]
    assert record["status"] == "FILLED"
    assert record["broker_order_id"] == "alpaca-reconciled"


def test_reconcile_keeps_missing_broker_order_unresolved():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)

    class Broker:
        def get_order_by_client_id(self, client_order_id):
            return None

    result = reconcile_unresolved_orders(s3, "zdi-state", Broker())
    assert result == {
        "reconciled": [],
        "unresolved": [payload()["client_order_id"]],
        "ambiguous": [payload()["client_order_id"]],
    }
    assert load_managed_trades(s3, "zdi-state")[0]["status"] == "SUBMISSION_INTENT"


def test_reconcile_updates_partial_fill_and_keeps_order_unresolved():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)

    class Broker:
        def get_order_by_client_id(self, client_order_id):
            return {
                "client_order_id": client_order_id,
                "id": "alpaca-partial",
                "status": "partially_filled",
                "filled_qty": "0",
            }

    result = reconcile_unresolved_orders(s3, "zdi-state", Broker())
    assert result["reconciled"] == []
    assert result["unresolved"] == [payload()["client_order_id"]]
    assert result["ambiguous"] == []
    assert load_managed_trades(s3, "zdi-state")[0]["status"] == "PARTIALLY_FILLED"


def test_reconcile_broker_lookup_failure_fails_closed():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)

    class Broker:
        def get_order_by_client_id(self, client_order_id):
            raise RuntimeError("broker timeout")

    with pytest.raises(TradeLedgerError, match="Broker state could not be verified"):
        reconcile_unresolved_orders(s3, "zdi-state", Broker())



def test_reconcile_rejects_broker_order_with_mismatched_client_id():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)

    class Broker:
        def get_order_by_client_id(self, client_order_id):
            return {
                "client_order_id": "zdi-20261231-another-id",
                "id": "alpaca-wrong",
                "status": "filled",
                "filled_qty": "1",
            }

    with pytest.raises(TradeLedgerError, match="different client order ID"):
        reconcile_unresolved_orders(s3, "zdi-state", Broker())
    assert load_managed_trades(s3, "zdi-state")[0]["status"] == "SUBMISSION_INTENT"


def test_terminal_broker_state_cannot_be_overwritten():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)
    record_broker_order(s3, "zdi-state", {
        "client_order_id": payload()["client_order_id"],
        "id": "alpaca-terminal",
        "status": "filled",
        "filled_qty": "1",
    })
    with pytest.raises(TradeLedgerError, match="Terminal broker state"):
        record_broker_order(s3, "zdi-state", {
            "client_order_id": payload()["client_order_id"],
            "id": "alpaca-stale",
            "status": "partially_filled",
            "filled_qty": "0",
        })



def test_guardian_projection_uses_only_filled_quantity_and_scales_partial_risk():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload={**payload(), "qty": "2"}, max_loss=450)
    record_broker_order(s3, "zdi-state", {
        "client_order_id": payload()["client_order_id"],
        "id": "alpaca-partial",
        "status": "partially_filled",
        "filled_qty": "1",
    })
    managed = load_guardian_managed_trades(s3, "zdi-state")
    assert len(managed) == 1
    assert managed[0]["max_loss"] == 225
    assert [leg["qty"] for leg in managed[0]["legs"]] == [1, 1]


def test_guardian_projection_ignores_unfilled_intents():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)
    assert load_guardian_managed_trades(s3, "zdi-state") == []


def test_guardian_projection_rejects_inconsistent_per_leg_fills():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload={**payload(), "qty": "2"}, max_loss=450)
    key = "zdi/trades/" + payload()["client_order_id"] + ".json"
    record = load_managed_trades(s3, "zdi-state")[0]
    record["filled_quantity"] = 1
    record["legs"][0]["filled_qty"] = 1
    record["legs"][1]["filled_qty"] = 0
    s3.objects[key] = json.dumps(record).encode()
    with pytest.raises(TradeLedgerError, match="Per-leg filled quantities"):
        load_guardian_managed_trades(s3, "zdi-state")



def test_verified_guardian_close_marks_filled_trade_closed_and_excludes_it():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)
    record_broker_order(s3, "zdi-state", {
        "client_order_id": payload()["client_order_id"],
        "id": "alpaca-filled",
        "status": "filled",
        "filled_qty": "1",
    })
    assert mark_guardian_trades_closed(s3, "zdi-state") == [payload()["client_order_id"]]
    record = load_managed_trades(s3, "zdi-state")[0]
    assert record["status"] == "CLOSED"
    assert record["closure_verified"] is True
    assert load_guardian_managed_trades(s3, "zdi-state") == []
    with pytest.raises(TradeLedgerError, match="Terminal broker state"):
        record_broker_order(s3, "zdi-state", {
            "client_order_id": payload()["client_order_id"],
            "id": "alpaca-stale",
            "status": "partially_filled",
            "filled_qty": "0",
        })



def test_verified_close_marks_partially_filled_canceled_order_closed():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)
    record_broker_order(s3, "zdi-state", {
        "client_order_id": payload()["client_order_id"],
        "id": "alpaca-canceled-partial",
        "status": "canceled",
        "filled_qty": "1",
    })
    assert mark_guardian_trades_closed(s3, "zdi-state") == [payload()["client_order_id"]]
    assert load_managed_trades(s3, "zdi-state")[0]["status"] == "CLOSED"


def test_stale_ack_cannot_regress_partial_fill_or_reduce_filled_quantity():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload={**payload(), "qty": "2"}, max_loss=450)
    record_broker_order(s3, "zdi-state", {
        "client_order_id": payload()["client_order_id"],
        "id": "alpaca-stable",
        "status": "partially_filled",
        "filled_qty": "1",
    })
    with pytest.raises(TradeLedgerError, match="cannot decrease"):
        record_broker_order(s3, "zdi-state", {
            "client_order_id": payload()["client_order_id"],
            "id": "alpaca-stable",
            "status": "accepted",
            "filled_qty": "0",
        })
    with pytest.raises(TradeLedgerError, match="cannot regress"):
        record_broker_order(s3, "zdi-state", {
            "client_order_id": payload()["client_order_id"],
            "id": "alpaca-stable",
            "status": "accepted",
            "filled_qty": "1",
        })
    current = load_managed_trades(s3, "zdi-state")[0]
    assert current["status"] == "PARTIALLY_FILLED"
    assert current["filled_quantity"] == 1


def test_pending_cancel_does_not_erase_a_previously_observed_partial_fill():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload={**payload(), "qty": "2"}, max_loss=450)
    partial = {
        "client_order_id": payload()["client_order_id"],
        "id": "alpaca-stable",
        "status": "partially_filled",
        "filled_qty": "1",
    }
    record_broker_order(s3, "zdi-state", partial)
    pending_cancel = {**partial, "status": "pending_cancel"}
    updated = record_broker_order(s3, "zdi-state", pending_cancel)
    assert updated["status"] == "PARTIALLY_FILLED"
    assert updated["broker_status"] == "pending_cancel"
    assert updated["filled_quantity"] == 1


def test_broker_order_id_is_immutable_after_first_acknowledgement():
    s3 = FakeS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)
    record_broker_order(s3, "zdi-state", {
        "client_order_id": payload()["client_order_id"],
        "id": "alpaca-original",
        "status": "accepted",
        "filled_qty": "0",
    })
    with pytest.raises(TradeLedgerError, match="Broker order ID cannot change"):
        record_broker_order(s3, "zdi-state", {
            "client_order_id": payload()["client_order_id"],
            "id": "alpaca-replacement",
            "status": "partially_filled",
            "filled_qty": "1",
        })
    current = load_managed_trades(s3, "zdi-state")[0]
    assert current["broker_order_id"] == "alpaca-original"
    assert current["filled_quantity"] == 0


def test_broker_update_uses_etag_compare_and_swap():
    class RacingS3(FakeS3):
        race = False

        def get_object(self, *, Bucket, Key):
            result = super().get_object(Bucket=Bucket, Key=Key)
            if self.race and Key.startswith("zdi/trades/"):
                self.race = False
                self.objects[Key] = json.dumps({**json.loads(result["Body"].read().decode("utf-8")), "concurrent_marker": True}).encode("utf-8")
            return result

    s3 = RacingS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)
    s3.race = True
    with pytest.raises(TradeLedgerError, match="changed concurrently"):
        record_broker_order(s3, "zdi-state", {
            "client_order_id": payload()["client_order_id"],
            "id": "alpaca-race",
            "status": "filled",
            "filled_qty": "1",
        })
    raced = json.loads(s3.objects["zdi/trades/" + payload()["client_order_id"] + ".json"])
    assert raced["concurrent_marker"] is True
    assert raced["broker_order_id"] is None


def test_verified_close_uses_etag_compare_and_swap():
    class RacingS3(FakeS3):
        race = False
        trade_reads = 0

        def get_object(self, *, Bucket, Key):
            result = super().get_object(Bucket=Bucket, Key=Key)
            if self.race and Key.startswith("zdi/trades/"):
                self.trade_reads += 1
                # First read is the ledger listing; mutate after the subsequent
                # conditional-update read so its captured ETag is stale.
                if self.trade_reads == 2:
                    self.race = False
                    concurrent = json.loads(result["Body"].read().decode("utf-8"))
                    self.objects[Key] = json.dumps({**concurrent, "concurrent_marker": True}).encode("utf-8")
            return result

    s3 = RacingS3()
    record_order_intent(s3, "zdi-state", strategy="test", payload=payload(), max_loss=450)
    record_broker_order(s3, "zdi-state", {
        "client_order_id": payload()["client_order_id"],
        "id": "alpaca-filled",
        "status": "filled",
        "filled_qty": "1",
    })
    s3.race = True
    with pytest.raises(TradeLedgerError, match="Broker-flat state was verified"):
        mark_guardian_trades_closed(s3, "zdi-state")
