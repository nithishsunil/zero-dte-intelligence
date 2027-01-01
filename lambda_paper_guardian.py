"""Scheduled, Paper-only ZDI emergency guardian Lambda entrypoint."""
from __future__ import annotations

import os
from typing import Any

import boto3

from zdi.alpaca_execution import (
    AlpacaPaperClient,
    calculate_daily_pnl,
    load_alpaca_credentials,
    paper_account_dedicated_to_zdi,
)
from zdi.execution_lock import paper_execution_lock
from zdi.paper_risk_guardian import (
    DEFAULT_EMERGENCY_LOSS_FRACTION,
    execute_emergency_response,
    persist_entry_lockout,
)
from zdi.trade_ledger import (
    load_guardian_managed_trades,
    mark_guardian_trades_closed,
    reconcile_unresolved_orders,
)


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Reconcile durable Paper orders, then run emergency-only position checks."""
    bucket = os.getenv("ZDI_STATE_BUCKET", "").strip()
    if not bucket:
        return {"status": "LOCKED_CONFIGURATION_ERROR", "reason": "ZDI_STATE_BUCKET is required."}
    if not paper_account_dedicated_to_zdi():
        return {
            "status": "LOCKED_CONFIGURATION_ERROR",
            "reason": "ZDI_PAPER_ACCOUNT_DEDICATED=true is required; do not liquidate positions in a shared/manual Paper account.",
        }
    try:
        key, secret = load_alpaca_credentials()
        if not key or not secret:
            key, secret = load_alpaca_credentials(ssm_client=boto3.client("ssm"))
    except Exception as exc:  # noqa: BLE001 — credential uncertainty blocks guardian actions
        return {"status": "LOCKED_CONFIGURATION_ERROR", "reason": str(exc)}
    if not key or not secret:
        return {"status": "LOCKED_CONFIGURATION_ERROR", "reason": "Alpaca Paper credentials are unavailable."}

    s3 = boto3.client("s3")
    client = AlpacaPaperClient(key, secret)
    try:
        with paper_execution_lock(s3, bucket):
            try:
                reconciliation = reconcile_unresolved_orders(s3, bucket, client)
                if reconciliation["ambiguous"]:
                    state = persist_entry_lockout(
                        s3, bucket,
                        [{"reason": "BROKER_ORDER_STATE_AMBIGUOUS", "client_order_ids": reconciliation["ambiguous"]}],
                    )
                    # An ambiguous intent must never authorize position liquidation.
                    # Still cancel any independently visible ZDI open orders so a known
                    # pending order cannot remain working while entries are locked.
                    visible_orders = client.get_orders(status="open")
                    zdi_orders = [
                        order for order in visible_orders
                        if str(order.get("client_order_id", "")).startswith("zdi-")
                    ]
                    cancelled = []
                    for order in zdi_orders:
                        order_id = str(order.get("id", "")).strip()
                        if not order_id:
                            return {"status": "LOCKED_AMBIGUOUS_ORDER_CANCEL_FAILED",
                                    "reason": "Visible ZDI open order has no broker ID.",
                                    "lockout": state, "unresolved": reconciliation["ambiguous"],
                                    "cancelled_orders": cancelled}
                        response = client.cancel_order(order_id)
                        cancelled.append({"order_id": order_id,
                                          "status": response.get("status", "cancel_requested")})
                    remaining = client.get_orders(status="open")
                    remaining_zdi = [
                        order for order in remaining
                        if str(order.get("client_order_id", "")).startswith("zdi-")
                    ]
                    if remaining_zdi:
                        return {"status": "LOCKED_AMBIGUOUS_ORDER_CANCEL_PENDING",
                                "lockout": state, "unresolved": reconciliation["ambiguous"],
                                "cancelled_orders": cancelled,
                                "remaining_order_ids": [str(order.get("id", "unknown")) for order in remaining_zdi]}
                    return {"status": "LOCKED_UNRESOLVED_ORDERS", "lockout": state,
                            "unresolved": reconciliation["ambiguous"], "cancelled_orders": cancelled}
                trades = load_guardian_managed_trades(s3, bucket)
                if reconciliation["unresolved"]:
                    state = persist_entry_lockout(
                        s3, bucket,
                        [{"reason": "PENDING_ZDI_ORDER_REQUIRES_CANCELLATION", "client_order_ids": reconciliation["unresolved"]}],
                    )
                    cleanup = execute_emergency_response(client, s3, bucket, trades, kill_switch=True)
                    if cleanup.get("status") == "EMERGENCY_CLOSED":
                        try:
                            closed = mark_guardian_trades_closed(s3, bucket)
                        except Exception as exc:  # noqa: BLE001 — retain lockout if closure persistence fails
                            state = persist_entry_lockout(
                                s3, bucket, [{"reason": "CLOSED_LEDGER_PERSIST_FAILED", "detail": str(exc)[:300]}]
                            )
                            return {"status": "LOCKED_CLOSED_LEDGER_PERSIST_FAILED", "lockout": state,
                                    "ledger_error": str(exc), "reconciliation": reconciliation,
                                    "emergency": cleanup}
                        return {"status": "LOCKED_PENDING_ORDER_CANCELLED", "lockout": state,
                                "reconciliation": reconciliation, "emergency": cleanup,
                                "closed_ledger_records": closed}
                    return {"status": cleanup.get("status", "LOCKED_PENDING_ORDER_CLEANUP_FAILED"),
                            "lockout": state, "reconciliation": reconciliation, "emergency": cleanup}
            except Exception as exc:  # noqa: BLE001 — fail closed on any reconciliation/ledger uncertainty
                try:
                    state = persist_entry_lockout(
                        s3, bucket, [{"reason": "LEDGER_RECONCILIATION_FAILED", "detail": str(exc)[:300]}],
                    )
                except Exception:  # noqa: BLE001 — inability to persist lockout must still return locked
                    state = {"locked": True, "persisted": False}
                return {"status": "LOCKED_LEDGER_ERROR", "reason": str(exc), "lockout": state}

            try:
                fraction = float(os.getenv("ZDI_EMERGENCY_LOSS_FRACTION", str(DEFAULT_EMERGENCY_LOSS_FRACTION)))
            except ValueError:
                fraction = float("nan")
            kill_switch = os.getenv("ZDI_PAPER_KILL_SWITCH", "").strip().lower() == "true"
            daily_loss_limit = None
            daily_pnl = None
            raw_daily_limit = os.getenv("ZDI_DAILY_LOSS_LIMIT", "").strip()
            if raw_daily_limit:
                try:
                    daily_loss_limit = float(raw_daily_limit)
                    if not daily_loss_limit > 0:
                        raise ValueError("ZDI_DAILY_LOSS_LIMIT must be positive.")
                    daily_pnl = calculate_daily_pnl(client.get_account())
                except Exception as exc:  # noqa: BLE001 — configured daily guard must never run without trusted P&L
                    try:
                        state = persist_entry_lockout(
                            s3, bucket, [{"reason": "DAILY_PNL_UNVERIFIED", "detail": str(exc)[:300]}]
                        )
                    except Exception:  # noqa: BLE001 — report fail-closed state even if S3 is unavailable
                        state = {"locked": True, "persisted": False}
                    return {"status": "LOCKED_DAILY_PNL_UNVERIFIED", "reason": str(exc), "lockout": state}

            result = execute_emergency_response(
                client, s3, bucket, trades,
                daily_pnl=daily_pnl,
                daily_loss_limit=daily_loss_limit,
                emergency_loss_fraction=fraction,
                kill_switch=kill_switch,
            )
            if result.get("status") == "EMERGENCY_CLOSED":
                try:
                    result["closed_ledger_records"] = mark_guardian_trades_closed(s3, bucket)
                except Exception as exc:  # noqa: BLE001 — closure persistence failure must retain lockout
                    # Broker-flat was verified, but stale ledger ownership must not be
                    # reused until the durable closure transition succeeds.
                    state = persist_entry_lockout(
                        s3, bucket, [{"reason": "CLOSED_LEDGER_PERSIST_FAILED", "detail": str(exc)[:300]}]
                    )
                    result["status"] = "LOCKED_CLOSED_LEDGER_PERSIST_FAILED"
                    result["lockout"] = state
                    result["ledger_error"] = str(exc)
            return result
    finally:
        client.close()
