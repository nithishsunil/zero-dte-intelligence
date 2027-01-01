"""One-time, fail-closed initialization of the ZDI Paper entry-lockout object."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

import boto3

from zdi.alpaca_execution import (
    AlpacaPaperClient,
    load_alpaca_credentials,
    paper_account_dedicated_to_zdi,
    verify_paper_account,
)
from zdi.execution_lock import paper_execution_lock
from zdi.trade_ledger import load_managed_trades

LOCKOUT_KEY = "zdi/risk/entry-lockout.json"


class PaperBootstrapError(RuntimeError):
    """Raised when Paper state cannot be safely initialized."""


def initialize_paper_state(client: Any, s3: Any, bucket: str) -> dict[str, Any]:
    """Create an unlocked lockout object only for a verified empty, dedicated Paper account."""
    if not bucket or not bucket.strip():
        raise PaperBootstrapError("ZDI_STATE_BUCKET is required.")
    if not paper_account_dedicated_to_zdi():
        raise PaperBootstrapError("ZDI_PAPER_ACCOUNT_DEDICATED=true is required.")
    account = verify_paper_account(client)
    positions = client.get_positions()
    open_orders = client.get_orders(status="open")
    if positions:
        raise PaperBootstrapError("Paper account has positions; refusing to initialize unlocked state.")
    if open_orders:
        raise PaperBootstrapError("Paper account has open orders; refusing to initialize unlocked state.")
    records = load_managed_trades(s3, bucket.strip())
    active = [row for row in records if row.get("status") != "CLOSED"]
    if active:
        raise PaperBootstrapError("Durable ledger contains non-closed trades; refusing to initialize unlocked state.")
    state = {
        "locked": False,
        "reason": "initial_reviewed_paper_bootstrap",
        "operator_attested": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        s3.put_object(
            Bucket=bucket.strip(),
            Key=LOCKOUT_KEY,
            Body=json.dumps(state, sort_keys=True).encode("utf-8"),
            ContentType="application/json",
            ServerSideEncryption="AES256",
            IfNoneMatch="*",
        )
    except Exception as exc:  # noqa: BLE001 — existing or unverifiable state must never be overwritten
        raise PaperBootstrapError(
            "Could not create the lockout object conditionally; existing or uncertain state was not changed."
        ) from exc
    return {
        "status": "INITIALIZED_LOCKED_OFF",
        "bucket": bucket.strip(),
        "lockout_key": LOCKOUT_KEY,
        "paper_account_status": account["status"],
        "positions_checked": 0,
        "open_orders_checked": 0,
        "active_ledger_records": 0,
    }


def main() -> None:
    bucket = os.getenv("ZDI_STATE_BUCKET", "").strip()
    key, secret = load_alpaca_credentials()
    if not key or not secret:
        raise SystemExit("AL_PAPER_KEY and AL_PAPER_SECRET are required.")
    client = AlpacaPaperClient(key, secret)
    try:
        s3 = boto3.client("s3")
        with paper_execution_lock(s3, bucket):
            result = initialize_paper_state(client, s3, bucket)
        print(json.dumps(result, sort_keys=True))
    finally:
        client.close()


if __name__ == "__main__":
    main()
