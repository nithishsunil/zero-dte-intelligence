"""Fail-closed emergency risk actions for ZDI's Alpaca Paper account.

This module is intentionally not wired into an AWS schedule yet. It provides
reviewable, testable primitives for the independent guardian. Only positions
explicitly listed in the durable ZDI trade ledger may be liquidated.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from zdi.alpaca_execution import SPXW_SYMBOL

LOCKOUT_KEY = "zdi/risk/entry-lockout.json"
ZDI_ORDER_PREFIX = "zdi-"
DEFAULT_EMERGENCY_LOSS_FRACTION = 0.80


class RiskGuardianError(RuntimeError):
    """Raised when the guardian cannot verify broker or lockout state."""


def _is_spxw(symbol: str) -> bool:
    return SPXW_SYMBOL.fullmatch(symbol) is not None


def evaluate_emergency_triggers(
    positions: list[dict[str, Any]],
    managed_trades: list[dict[str, Any]],
    *,
    daily_pnl: float | None = None,
    daily_loss_limit: float | None = None,
    emergency_loss_fraction: float = DEFAULT_EMERGENCY_LOSS_FRACTION,
    kill_switch: bool = False,
) -> list[dict[str, Any]]:
    """Return emergency triggers using only ledger-owned positions.

    A trade ledger row must contain a ZDI client_order_id, exact SPXW symbols,
    strategy, and the original defined maximum-loss estimate.
    """
    if not 0 < emergency_loss_fraction <= 1:
        raise ValueError("emergency_loss_fraction must be in (0, 1].")
    triggers: list[dict[str, Any]] = []
    if kill_switch:
        triggers.append({"reason": "KILL_SWITCH", "scope": "ALL_ZDI"})
    if daily_loss_limit is not None:
        if daily_loss_limit <= 0 or daily_pnl is None:
            raise RiskGuardianError("Daily loss limit requires a valid daily P&L measurement.")
        if daily_pnl <= -daily_loss_limit:
            triggers.append({"reason": "DAILY_LOSS_LIMIT", "scope": "ALL_ZDI"})
    by_symbol = {str(row.get("symbol")): row for row in positions}
    for trade in managed_trades:
        client_id = str(trade.get("client_order_id", ""))
        symbols = trade.get("symbols")
        max_loss = float(trade.get("max_loss", 0))
        if not client_id.startswith(ZDI_ORDER_PREFIX):
            raise RiskGuardianError("Trade ledger contains a non-ZDI order; refusing to manage it.")
        if not isinstance(symbols, list) or not symbols or any(not _is_spxw(str(s)) for s in symbols):
            raise RiskGuardianError("Trade ledger must contain exact SPXW symbols.")
        if max_loss <= 0:
            raise RiskGuardianError("Trade ledger is missing a positive defined-risk amount.")
        live = [by_symbol[s] for s in symbols if s in by_symbol]
        if not live:
            continue
        if any(row.get("unrealized_pl") is None for row in live):
            raise RiskGuardianError("Unrealized P&L is unavailable; emergency risk cannot be measured.")
        unrealized = sum(float(row["unrealized_pl"]) for row in live)
        threshold = max_loss * emergency_loss_fraction
        if unrealized <= -threshold:
            triggers.append({
                "reason": "POSITION_LOSS_THRESHOLD",
                "scope": client_id,
                "strategy": str(trade.get("strategy", "unknown")),
                "unrealized_pl": round(unrealized, 2),
                "threshold": round(threshold, 2),
                "symbols": symbols,
            })
    return triggers


def load_entry_lockout(s3: Any, bucket: str, key: str = LOCKOUT_KEY) -> dict[str, Any]:
    """Read the persistent lockout; S3 errors fail closed."""
    try:
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as exc:  # noqa: BLE001 — fail-closed boundary for SDK and transport errors
        code = getattr(exc, "response", {}).get("Error", {}).get("Code")
        if code in {"NoSuchKey", "404", "NotFound"}:
            return {"locked": False}
        raise RiskGuardianError("Unable to verify persistent ZDI entry-lockout state.") from exc
    try:
        state = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RiskGuardianError("Persistent ZDI entry-lockout state is unreadable.") from exc
    if not isinstance(state, dict) or not isinstance(state.get("locked"), bool):
        raise RiskGuardianError("Persistent ZDI entry-lockout state has an invalid schema.")
    return state


def persist_entry_lockout(
    s3: Any,
    bucket: str,
    reasons: list[dict[str, Any]],
    *,
    key: str = LOCKOUT_KEY,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Persist an entry lockout before returning from an emergency response."""
    state = {
        "locked": True,
        "created_at": (now or datetime.now(UTC)).astimezone(UTC).isoformat(),
        "reasons": reasons,
        "trading_enabled": False,
        "requires_explicit_operator_review_to_unlock": True,
    }
    try:
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=json.dumps(state, separators=(",", ":")).encode("utf-8"),
            ContentType="application/json",
            ServerSideEncryption="AES256",
        )
    except Exception as exc:  # noqa: BLE001 — fail-closed boundary for SDK and transport errors
        raise RiskGuardianError("Unable to persist emergency lockout; all new entries must remain blocked.") from exc
    return state


def execute_emergency_response(
    client: Any,
    s3: Any,
    bucket: str,
    managed_trades: list[dict[str, Any]],
    *,
    daily_pnl: float | None = None,
    daily_loss_limit: float | None = None,
    emergency_loss_fraction: float = DEFAULT_EMERGENCY_LOSS_FRACTION,
    kill_switch: bool = False,
) -> dict[str, Any]:
    """Cancel ZDI pending orders, then liquidate ZDI positions short legs first.

    The guardian never closes positions that are not named in the ZDI trade
    ledger. Each option leg is liquidated separately because Alpaca's close-
    position API is single-symbol. Any uncertainty leaves the persistent
    entry lockout engaged.
    """
    try:
        lockout = load_entry_lockout(s3, bucket)
        positions = client.get_positions()
        open_orders = client.get_orders(status="open")
        triggers = evaluate_emergency_triggers(
            positions,
            managed_trades,
            daily_pnl=daily_pnl,
            daily_loss_limit=daily_loss_limit,
            emergency_loss_fraction=emergency_loss_fraction,
            kill_switch=kill_switch,
        )
    except Exception as exc:  # noqa: BLE001 — fail-closed boundary for SDK and transport errors
        raise RiskGuardianError("Guardian preflight failed; no new entries are permitted.") from exc

    if lockout.get("locked") and not triggers:
        return {"status": "LOCKED_OUT", "lockout": lockout, "cancelled_orders": [], "close_requests": []}
    if not triggers:
        return {"status": "NO_EMERGENCY", "cancelled_orders": [], "close_requests": []}

    reason_ids = {str(row.get("client_order_id")) for row in managed_trades}
    zdi_orders = [
        order for order in open_orders
        if str(order.get("client_order_id", "")).startswith(ZDI_ORDER_PREFIX)
        or str(order.get("client_order_id", "")) in reason_ids
    ]
    lockout_state = persist_entry_lockout(s3, bucket, triggers)
    cancelled: list[dict[str, Any]] = []
    for order in zdi_orders:
        order_id = str(order.get("id", ""))
        if not order_id:
            raise RiskGuardianError("Open ZDI order has no broker ID; refusing to continue liquidation.")
        try:
            response = client.cancel_order(order_id)
        except Exception as exc:  # noqa: BLE001 — fail-closed boundary for SDK and transport errors
            return {"status": "LOCKED_CANCEL_FAILED", "error": str(exc), "lockout": lockout_state, "cancelled_orders": cancelled, "close_requests": []}
        cancelled.append({"order_id": order_id, "status": response.get("status", "cancel_requested")})

    try:
        remaining_orders = client.get_orders(status="open")
        still_open_ids = {
            str(order.get("id")) for order in remaining_orders
            if str(order.get("client_order_id", "")).startswith(ZDI_ORDER_PREFIX)
        }
        refreshed_positions = client.get_positions()
    except Exception as exc:  # noqa: BLE001 — fail-closed boundary for SDK and transport errors
        return {"status": "LOCKED_CANCEL_UNVERIFIED", "error": str(exc), "lockout": lockout_state,
                "cancelled_orders": cancelled, "close_requests": []}
    if still_open_ids:
        return {"status": "LOCKED_CANCEL_PENDING", "remaining_order_ids": sorted(still_open_ids),
                "lockout": lockout_state, "cancelled_orders": cancelled, "close_requests": []}

    managed_symbols = {
        str(symbol)
        for trade in managed_trades
        for symbol in trade.get("symbols", [])
    }
    live_positions = [row for row in refreshed_positions if str(row.get("symbol")) in managed_symbols]
    # Buy back short options first to avoid temporarily increasing uncovered short exposure.
    live_positions.sort(key=lambda row: 0 if str(row.get("side", "")).lower() == "short" else 1)
    close_requests: list[dict[str, Any]] = []
    for position in live_positions:
        symbol = str(position.get("symbol", ""))
        if not _is_spxw(symbol):
            return {"status": "LOCKED_INVALID_POSITION", "lockout": lockout_state,
                    "cancelled_orders": cancelled, "close_requests": close_requests}
        try:
            response = client.close_position(symbol)
            close_requests.append({
                "symbol": symbol,
                "status": response.get("status", "close_requested"),
                "order_id": response.get("id"),
            })
        except Exception as exc:  # noqa: BLE001 — fail-closed boundary for SDK and transport errors
            return {"status": "LOCKED_CLOSE_FAILED", "error": str(exc), "lockout": lockout_state,
                    "cancelled_orders": cancelled, "close_requests": close_requests}

    try:
        remaining = client.get_positions()
    except Exception as exc:  # noqa: BLE001 — fail-closed boundary for SDK and transport errors
        return {"status": "LOCKED_CLOSE_UNVERIFIED", "error": str(exc), "lockout": lockout_state,
                "cancelled_orders": cancelled, "close_requests": close_requests}
    remaining_symbols = sorted(
        str(row.get("symbol")) for row in remaining if str(row.get("symbol")) in managed_symbols
    )
    if remaining_symbols:
        return {"status": "LOCKED_CLOSE_PENDING", "remaining_symbols": remaining_symbols,
                "lockout": lockout_state, "cancelled_orders": cancelled, "close_requests": close_requests}
    return {"status": "EMERGENCY_CLOSED", "lockout": lockout_state,
            "cancelled_orders": cancelled, "close_requests": close_requests}


def entry_allowed(s3: Any, bucket: str) -> bool:
    """Return False for any active lockout; storage uncertainty raises (fail closed)."""
    return not load_entry_lockout(s3, bucket).get("locked", False)
