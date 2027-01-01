"""Durable, intent-first S3 ledger for ZDI Alpaca Paper orders.

Each deterministic ZDI client_order_id maps to one object. The intent is persisted
before broker submission, so an interrupted submission can be reconciled by ID.
"""
from __future__ import annotations

import json
import math
import re
from datetime import UTC, datetime
from typing import Any

from botocore.exceptions import ClientError

SPXW_SYMBOL = re.compile(r"^SPXW(\d{6})([CP])\d{8}$")

LEDGER_PREFIX = "zdi/trades/"
CLIENT_ID = re.compile(r"^zdi-[A-Za-z0-9-]{8,80}$")


class TradeLedgerError(RuntimeError):
    """Raised when durable order ownership cannot be safely recorded or read."""


def _key(client_order_id: str) -> str:
    if not CLIENT_ID.fullmatch(client_order_id):
        raise TradeLedgerError("Invalid ZDI client order ID for durable ledger.")
    return f"{LEDGER_PREFIX}{client_order_id}.json"


def _legs_from_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    quantity = int(payload.get("qty", 0))
    if quantity <= 0:
        raise TradeLedgerError("Order quantity must be positive before ledger persistence.")
    raw = payload.get("legs")
    if raw is None:
        raw = [{
            "symbol": payload.get("symbol"),
            "side": payload.get("side"),
            "ratio_qty": 1,
        }]
    if not isinstance(raw, list) or not raw:
        raise TradeLedgerError("Order payload has no auditable option legs.")
    legs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for leg in raw:
        symbol = str(leg.get("symbol", ""))
        side = str(leg.get("side", "")).lower()
        ratio = int(leg.get("ratio_qty", 1))
        if not SPXW_SYMBOL.fullmatch(symbol) or side not in {"buy", "sell"} or ratio <= 0:
            raise TradeLedgerError("Every ledger leg must be a valid SPXW symbol, side and ratio.")
        if symbol in seen:
            raise TradeLedgerError("Duplicate symbols in one order are ambiguous for ownership tracking.")
        seen.add(symbol)
        legs.append({
            "symbol": symbol,
            "side": "long" if side == "buy" else "short",
            "ratio_qty": ratio,
            "qty": quantity * ratio,
            "filled_qty": 0,
        })
    return legs


def record_order_intent(
    s3: Any,
    bucket: str,
    *,
    strategy: str,
    payload: dict[str, Any],
    max_loss: float,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Persist exact intended legs before submitting the matching broker order."""
    if not bucket or not bucket.strip():
        raise TradeLedgerError("ZDI_STATE_BUCKET is required for the durable trade ledger.")
    client_id = str(payload.get("client_order_id", ""))
    key = _key(client_id)
    if not strategy.strip() or not math.isfinite(max_loss) or max_loss <= 0:
        raise TradeLedgerError("Strategy and positive finite maximum loss are required.")
    record = {
        "schema_version": 1,
        "client_order_id": client_id,
        "strategy": strategy,
        "status": "SUBMISSION_INTENT",
        "max_loss": round(float(max_loss), 2),
        "quantity": int(payload["qty"]),
        "legs": _legs_from_payload(payload),
        "created_at": (now or datetime.now(UTC)).astimezone(UTC).isoformat(),
        "broker_order_id": None,
        "broker_status": None,
        "filled_quantity": 0,
        "filled_average_price": None,
    }
    try:
        s3.get_object(Bucket=bucket.strip(), Key=key)
    except ClientError as exc:
        error_code = str(exc.response.get("Error", {}).get("Code", ""))
        if error_code not in {"NoSuchKey", "NotFound", "404"}:
            raise TradeLedgerError("Unable to verify whether this client order ID already exists.") from exc
    else:
        raise TradeLedgerError("A ledger record already exists for this client order ID; reconcile before retrying.")
    try:
        s3.put_object(
            Bucket=bucket.strip(),
            Key=key,
            Body=json.dumps(record, separators=(",", ":")).encode("utf-8"),
            ContentType="application/json",
            ServerSideEncryption="AES256",
            IfNoneMatch="*",
        )
    except Exception as exc:
        raise TradeLedgerError("Could not durably persist order intent; broker submission is blocked.") from exc
    return record


def record_broker_order(s3: Any, bucket: str, response: dict[str, Any]) -> dict[str, Any]:
    """Attach Alpaca's response to a previously persisted intent record."""
    client_id = str(response.get("client_order_id", ""))
    key = _key(client_id)
    try:
        current_object = s3.get_object(Bucket=bucket, Key=key)
        etag = current_object.get("ETag")
        if not etag:
            raise TradeLedgerError("Ledger object ETag is missing; conditional update is not safe.")
        body = current_object["Body"].read()
        record = json.loads(body.decode("utf-8"))
    except Exception as exc:
        raise TradeLedgerError("Cannot update broker state without the matching durable intent.") from exc
    if not isinstance(record, dict) or record.get("client_order_id") != client_id:
        raise TradeLedgerError("Durable intent record is malformed or mismatched.")
    if record.get("status") in {"FILLED", "CANCELED", "REJECTED", "EXPIRED", "CLOSED"}:
        raise TradeLedgerError("Terminal broker state cannot be overwritten by a later or stale response.")
    try:
        raw_filled_quantity = float(response.get("filled_qty") or 0)
        if not math.isfinite(raw_filled_quantity) or not raw_filled_quantity.is_integer():
            raise ValueError("Broker filled quantity must be a finite whole number.")
        filled_quantity = int(raw_filled_quantity)
        order_quantity = int(record["quantity"])
        if filled_quantity < 0 or filled_quantity > order_quantity:
            raise ValueError("Broker filled quantity is outside the original order quantity.")
        broker_status = str(response.get("status") or "").lower()
        lifecycle = {
            "filled": "FILLED",
            "partially_filled": "PARTIALLY_FILLED",
            "canceled": "CANCELED",
            "cancelled": "CANCELED",
            "rejected": "REJECTED",
            "expired": "EXPIRED",
        }.get(broker_status, "BROKER_ACKNOWLEDGED" if broker_status else "BROKER_STATE_UNKNOWN")
        prior_filled = int(record.get("filled_quantity", 0))
        if filled_quantity < prior_filled:
            raise ValueError("Broker filled quantity cannot decrease across lifecycle updates.")
        prior_broker_id = record.get("broker_order_id")
        incoming_broker_id = response.get("id")
        if prior_broker_id and incoming_broker_id and str(prior_broker_id) != str(incoming_broker_id):
            raise ValueError("Broker order ID cannot change for a deterministic ZDI client order ID.")
        lifecycle_rank = {
            "SUBMISSION_INTENT": 0,
            "BROKER_STATE_UNKNOWN": 1,
            "BROKER_ACKNOWLEDGED": 1,
            "PARTIALLY_FILLED": 2,
            "FILLED": 3,
            "CANCELED": 3,
            "REJECTED": 3,
            "EXPIRED": 3,
            "CLOSED": 4,
        }
        prior_status = str(record.get("status"))
        if lifecycle_rank.get(lifecycle, 1) < lifecycle_rank.get(prior_status, 0):
            if broker_status in {"pending_cancel", "pending_replace"}:
                # These are in-flight broker transitions, not evidence that a
                # previously observed partial fill has disappeared.
                lifecycle = prior_status
            else:
                raise ValueError("Broker lifecycle update cannot regress to an earlier state.")
        for leg in record["legs"]:
            leg["filled_qty"] = filled_quantity * int(leg["ratio_qty"])
        record.update({
            "status": lifecycle,
            "broker_order_id": response.get("id"),
            "broker_status": broker_status or None,
            "filled_quantity": filled_quantity,
            "filled_average_price": response.get("filled_avg_price"),
            "updated_at": datetime.now(UTC).isoformat(),
        })
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise TradeLedgerError(f"Broker fill metadata is invalid; ledger state is not updated: {exc}") from exc
    try:
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=json.dumps(record, separators=(",", ":")).encode("utf-8"),
            ContentType="application/json",
            ServerSideEncryption="AES256",
            IfMatch=etag,
        )
    except Exception as exc:
        raise TradeLedgerError("Broker response could not be attached safely; ledger changed concurrently or S3 update failed.") from exc
    return record


def load_managed_trades(s3: Any, bucket: str) -> list[dict[str, Any]]:
    """Load every ledger object; any pagination/read/schema failure fails closed."""
    if not bucket or not bucket.strip():
        raise TradeLedgerError("ZDI_STATE_BUCKET is required to read the durable trade ledger.")
    records: list[dict[str, Any]] = []
    token: str | None = None
    try:
        while True:
            args: dict[str, Any] = {"Bucket": bucket.strip(), "Prefix": LEDGER_PREFIX}
            if token:
                args["ContinuationToken"] = token
            page = s3.list_objects_v2(**args)
            for item in page.get("Contents", []):
                key = str(item.get("Key", ""))
                if not key.endswith(".json"):
                    continue
                row = json.loads(s3.get_object(Bucket=bucket.strip(), Key=key)["Body"].read().decode("utf-8"))
                if not isinstance(row, dict) or row.get("schema_version") != 1:
                    raise TradeLedgerError("Durable trade ledger contains an unsupported or malformed record.")
                if _key(str(row.get("client_order_id", ""))) != key:
                    raise TradeLedgerError("Durable trade ledger key and client order ID do not match.")
                if not isinstance(row.get("legs"), list) or not row["legs"]:
                    raise TradeLedgerError("Durable trade ledger record has no exact option legs.")
                if row.get("status") not in {
                    "SUBMISSION_INTENT", "BROKER_ACKNOWLEDGED", "BROKER_STATE_UNKNOWN",
                    "PARTIALLY_FILLED", "FILLED", "CANCELED", "REJECTED", "EXPIRED", "CLOSED",
                }:
                    raise TradeLedgerError("Durable trade ledger record has an unknown lifecycle status.")
                for leg in row["legs"]:
                    if (
                        not isinstance(leg, dict)
                        or not SPXW_SYMBOL.fullmatch(str(leg.get("symbol", "")))
                        or leg.get("side") not in {"long", "short"}
                        or int(leg.get("ratio_qty", 0)) <= 0
                        or int(leg.get("qty", 0)) <= 0
                        or int(leg.get("filled_qty", -1)) < 0
                        or int(leg.get("filled_qty", -1)) > int(leg.get("qty", 0))
                    ):
                        raise TradeLedgerError("Durable trade ledger contains an invalid option leg.")
                records.append(row)
            if not page.get("IsTruncated"):
                break
            token = page.get("NextContinuationToken")
            if not token:
                raise TradeLedgerError("S3 ledger pagination is incomplete.")
    except TradeLedgerError:
        raise
    except Exception as exc:
        raise TradeLedgerError("Unable to read the complete durable trade ledger.") from exc
    return records

def reconcile_unresolved_orders(s3: Any, bucket: str, broker: Any) -> dict[str, list[str]]:
    """Reconcile nonterminal intents by exact client_order_id; never resubmit.

    An intent missing at the broker remains unresolved because a timed-out POST
    may still have been accepted. Callers must block new entries while any such
    record remains unresolved.
    """
    unresolved: list[str] = []
    ambiguous: list[str] = []
    reconciled: list[str] = []
    active = {
        "SUBMISSION_INTENT",
        "BROKER_ACKNOWLEDGED",
        "BROKER_STATE_UNKNOWN",
        "PARTIALLY_FILLED",
    }
    for record in load_managed_trades(s3, bucket):
        if record["status"] not in active:
            continue
        client_id = str(record["client_order_id"])
        try:
            order = broker.get_order_by_client_id(client_id)
        except Exception as exc:
            raise TradeLedgerError(
                "Broker state could not be verified for an unresolved ZDI order; entries remain blocked."
            ) from exc
        if not order:
            unresolved.append(client_id)
            ambiguous.append(client_id)
            continue
        if str(order.get("client_order_id", "")) != client_id:
            raise TradeLedgerError(
                "Broker lookup returned an order with a different client order ID; reconciliation is blocked."
            )
        updated = record_broker_order(s3, bucket, order)
        if updated["status"] in active:
            unresolved.append(client_id)
        else:
            reconciled.append(client_id)
    return {"reconciled": reconciled, "unresolved": unresolved, "ambiguous": ambiguous}



def load_guardian_managed_trades(s3: Any, bucket: str) -> list[dict[str, Any]]:
    """Return only actually filled SPXW legs with quantities safe for guardian reconciliation.

    Intended quantities are never treated as positions. Partial fills are scaled
    from Alpaca's filled combo quantity; inconsistent per-leg quantities fail closed.
    """
    managed: list[dict[str, Any]] = []
    for record in load_managed_trades(s3, bucket):
        if record.get("status") == "CLOSED":
            continue
        filled_quantity = int(record.get("filled_quantity", 0))
        if filled_quantity <= 0:
            continue
        quantity = int(record.get("quantity", 0))
        if quantity <= 0 or filled_quantity > quantity:
            raise TradeLedgerError("Filled trade quantity is inconsistent with the original intent.")
        legs: list[dict[str, Any]] = []
        for leg in record["legs"]:
            expected_filled = filled_quantity * int(leg["ratio_qty"])
            if int(leg.get("filled_qty", -1)) != expected_filled:
                raise TradeLedgerError(
                    "Per-leg filled quantities do not reconcile to the broker's filled combo quantity."
                )
            if expected_filled > 0:
                legs.append({**leg, "qty": expected_filled})
        if not legs:
            continue
        managed.append({
            **record,
            "max_loss": round(float(record["max_loss"]) * filled_quantity / quantity, 2),
            "legs": legs,
        })
    return managed



def mark_guardian_trades_closed(s3: Any, bucket: str) -> list[str]:
    """Persist CLOSED only after the caller has independently verified all SPXW positions flat."""
    closed: list[str] = []
    for record in load_managed_trades(s3, bucket):
        if record.get("status") not in {"FILLED", "PARTIALLY_FILLED", "CANCELED", "REJECTED", "EXPIRED"}:
            continue
        if int(record.get("filled_quantity", 0)) <= 0:
            continue
        client_id = str(record["client_order_id"])
        key = _key(client_id)
        try:
            current_object = s3.get_object(Bucket=bucket, Key=key)
            etag = current_object.get("ETag")
            if not etag:
                raise TradeLedgerError("Ledger object ETag is missing; conditional close update is not safe.")
            body = current_object["Body"].read()
            current = json.loads(body.decode("utf-8"))
            if current.get("status") not in {"FILLED", "PARTIALLY_FILLED", "CANCELED", "REJECTED", "EXPIRED"}:
                raise TradeLedgerError("Trade lifecycle changed during verified-close persistence.")
            current["status"] = "CLOSED"
            current["closed_at"] = datetime.now(UTC).isoformat()
            current["closure_verified"] = True
            s3.put_object(
                Bucket=bucket,
                Key=key,
                Body=json.dumps(current, separators=(",", ":")).encode("utf-8"),
                ContentType="application/json",
                ServerSideEncryption="AES256",
                IfMatch=etag,
            )
        except TradeLedgerError:
            raise
        except Exception as exc:
            raise TradeLedgerError(
                "Broker-flat state was verified but durable CLOSED state could not be persisted; keep lockout active."
            ) from exc
        closed.append(client_id)
    return closed
