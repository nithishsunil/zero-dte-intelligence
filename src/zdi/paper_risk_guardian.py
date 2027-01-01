"""Fail-closed emergency risk actions for ZDI's Alpaca Paper account.

Not wired to AWS scheduling yet. The durable ledger must identify exact option
legs and quantities because Alpaca positions are aggregated by symbol.
"""
from __future__ import annotations

import json
import math
import re
from datetime import UTC, datetime
from typing import Any

SPXW_SYMBOL = re.compile(r"^SPXW(\d{6})([CP])\d{8}$")

LOCKOUT_KEY = "zdi/risk/entry-lockout.json"
ZDI_ORDER_PREFIX = "zdi-"
DEFAULT_EMERGENCY_LOSS_FRACTION = 0.80


class RiskGuardianError(RuntimeError):
    """Raised when broker ownership or persistent safety state is unverifiable."""


def _is_spxw(symbol: str) -> bool:
    return SPXW_SYMBOL.fullmatch(symbol) is not None


def _contains_spxw_order(order: dict[str, Any]) -> bool:
    """Return true when a top-level or multi-leg order references an SPXW contract."""
    if _is_spxw(str(order.get("symbol", ""))):
        return True
    return any(
        _is_spxw(str(leg.get("symbol", "")))
        for leg in (order.get("legs") or [])
        if isinstance(leg, dict)
    )


def _validated_legs(trades: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Build a unique symbol map; reject ambiguous/overlapping ownership."""
    expected: dict[str, dict[str, Any]] = {}
    order_ids: set[str] = set()
    for trade in trades:
        client_id = str(trade.get("client_order_id", ""))
        if not client_id.startswith(ZDI_ORDER_PREFIX) or client_id in order_ids:
            raise RiskGuardianError("Trade ledger has an invalid or duplicate ZDI client order ID.")
        order_ids.add(client_id)
        legs = trade.get("legs")
        if not isinstance(legs, list) or not legs:
            raise RiskGuardianError("Trade ledger must include exact option legs, sides, and quantities.")
        max_loss = float(trade.get("max_loss", 0))
        if not math.isfinite(max_loss) or max_loss <= 0:
            raise RiskGuardianError("Trade ledger is missing a finite positive maximum-loss estimate.")
        for leg in legs:
            symbol = str(leg.get("symbol", ""))
            side = str(leg.get("side", "")).lower()
            try:
                qty = float(leg.get("qty", 0))
            except (TypeError, ValueError) as exc:
                raise RiskGuardianError("Trade ledger leg quantity is invalid.") from exc
            if not _is_spxw(symbol) or side not in {"long", "short"} or not math.isfinite(qty) or qty <= 0:
                raise RiskGuardianError("Trade ledger leg must be an exact SPXW symbol with side and positive quantity.")
            if symbol in expected:
                raise RiskGuardianError("Duplicate option symbols make trade-level ownership ambiguous.")
            expected[symbol] = {"side": side, "qty": qty, "client_order_id": client_id}
    return expected


def _reconcile_managed_positions(
    positions: list[dict[str, Any]], expected: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Verify each live managed symbol's full aggregated position belongs to ZDI."""
    live_by_symbol = {str(row.get("symbol")): row for row in positions}
    unknown_spxw = sorted(
        symbol for symbol in live_by_symbol
        if _is_spxw(symbol) and symbol not in expected
    )
    if unknown_spxw:
        raise RiskGuardianError(
            "Untracked SPXW positions exist outside the durable ZDI ledger; refusing to claim safe ownership: "
            + ", ".join(unknown_spxw)
        )
    reconciled: dict[str, dict[str, Any]] = {}
    for symbol, ownership in expected.items():
        row = live_by_symbol.get(symbol)
        if row is None:
            continue
        try:
            actual_qty = abs(float(row.get("qty", 0)))
            unrealized = float(row["unrealized_pl"]) if row.get("unrealized_pl") is not None else None
        except (TypeError, ValueError, KeyError) as exc:
            raise RiskGuardianError("Broker position quantity or unrealized P&L is invalid.") from exc
        actual_side = str(row.get("side", "")).lower()
        if not math.isfinite(actual_qty) or actual_qty <= 0 or actual_side != ownership["side"]:
            raise RiskGuardianError("Broker position side/quantity does not match the ZDI trade ledger.")
        if not math.isclose(actual_qty, ownership["qty"], rel_tol=0, abs_tol=1e-8):
            raise RiskGuardianError(
                "Aggregated broker quantity differs from the ZDI ledger; refusing to liquidate a possibly mixed-owned symbol."
            )
        if unrealized is None or not math.isfinite(unrealized):
            raise RiskGuardianError("Unrealized P&L is unavailable; emergency risk cannot be measured.")
        reconciled[symbol] = row
    return reconciled


def evaluate_emergency_triggers(
    positions: list[dict[str, Any]],
    managed_trades: list[dict[str, Any]],
    *,
    daily_pnl: float | None = None,
    daily_loss_limit: float | None = None,
    emergency_loss_fraction: float = DEFAULT_EMERGENCY_LOSS_FRACTION,
    kill_switch: bool = False,
) -> list[dict[str, Any]]:
    """Evaluate emergency triggers only after exact symbol/side/quantity reconciliation."""
    if not math.isfinite(emergency_loss_fraction) or not 0 < emergency_loss_fraction <= 1:
        raise ValueError("emergency_loss_fraction must be in (0, 1].")
    triggers: list[dict[str, Any]] = []
    if kill_switch:
        triggers.append({"reason": "KILL_SWITCH", "scope": "ALL_ZDI"})
    if daily_loss_limit is not None:
        if not math.isfinite(daily_loss_limit) or daily_loss_limit <= 0 or daily_pnl is None:
            raise RiskGuardianError("Daily loss limit requires a valid daily P&L measurement.")
        if not math.isfinite(daily_pnl):
            raise RiskGuardianError("Daily P&L measurement is invalid.")
        if daily_pnl <= -daily_loss_limit:
            triggers.append({"reason": "DAILY_LOSS_LIMIT", "scope": "ALL_ZDI"})

    expected = _validated_legs(managed_trades)
    live = _reconcile_managed_positions(positions, expected)
    if managed_trades and live:
        missing_symbols = sorted(set(expected) - set(live))
        if missing_symbols:
            triggers.append({
                "reason": "INCOMPLETE_LEG_SET",
                "scope": "ALL_MANAGED_ZDI",
                "missing_symbols": missing_symbols,
                "live_symbols": sorted(live),
            })
        unrealized = sum(float(row["unrealized_pl"]) for row in live.values())
        max_loss = sum(float(trade["max_loss"]) for trade in managed_trades)
        threshold = max_loss * emergency_loss_fraction
        if unrealized <= -threshold:
            triggers.append({
                "reason": "POSITION_LOSS_THRESHOLD",
                "scope": "ALL_MANAGED_ZDI",
                "unrealized_pl": round(unrealized, 2),
                "threshold": round(threshold, 2),
                "symbols": sorted(live),
            })
    return triggers


def load_entry_lockout(s3: Any, bucket: str, key: str = LOCKOUT_KEY) -> dict[str, Any]:
    """Read persistent lockout; missing, malformed, or inaccessible state fails closed."""
    try:
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as exc:
        raise RiskGuardianError("Unable to verify persistent ZDI entry-lockout state; entries must remain blocked.") from exc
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
    """Persist an entry lockout before broker cancellation/liquidation."""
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
    except Exception as exc:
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
    """Cancel ZDI pending orders, then close only quantity-reconciled ZDI legs."""
    lockout = load_entry_lockout(s3, bucket)
    try:
        positions = client.get_positions()
        open_orders = client.get_orders(status="open")
        untracked_spxw_orders = [
            order for order in open_orders
            if _contains_spxw_order(order)
            and not str(order.get("client_order_id", "")).startswith(ZDI_ORDER_PREFIX)
        ]
        triggers = evaluate_emergency_triggers(
            positions,
            managed_trades,
            daily_pnl=daily_pnl,
            daily_loss_limit=daily_loss_limit,
            emergency_loss_fraction=emergency_loss_fraction,
            kill_switch=kill_switch,
        )
        if untracked_spxw_orders:
            triggers.append({
                "reason": "UNTRACKED_SPXW_OPEN_ORDERS",
                "scope": "ACCOUNT",
                "order_ids": sorted(str(order.get("id", "unknown")) for order in untracked_spxw_orders),
            })
    except Exception as exc:  # noqa: BLE001 — fail-closed guardian preflight boundary
        lockout_state = persist_entry_lockout(
            s3, bucket, [{"reason": "GUARDIAN_PREFLIGHT_FAILED", "detail": str(exc)[:300]}]
        )
        return {"status": "LOCKED_PREFLIGHT_FAILED", "error": str(exc),
                "lockout": lockout_state, "cancelled_orders": [], "close_requests": []}

    if lockout.get("locked") and not triggers:
        # A prior emergency may have stopped midway through a cancel/fill/close
        # race. Keep reconciling and liquidating verified ZDI-owned exposure on
        # every guardian run until the broker is confirmed flat. Never unlock.
        triggers.append({"reason": "PERSISTENT_LOCKOUT_RECOVERY", "scope": "ALL_ZDI"})
    if not triggers:
        return {"status": "NO_EMERGENCY", "cancelled_orders": [], "close_requests": []}

    zdi_orders = [
        order for order in open_orders
        if str(order.get("client_order_id", "")).startswith(ZDI_ORDER_PREFIX)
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
            return {"status": "LOCKED_CANCEL_FAILED", "error": str(exc), "lockout": lockout_state,
                    "cancelled_orders": cancelled, "close_requests": []}
        cancelled.append({"order_id": order_id, "status": response.get("status", "cancel_requested")})

    try:
        remaining_orders = client.get_orders(status="open")
        still_open_spxw = [
            order for order in remaining_orders if _contains_spxw_order(order)
        ]
        refreshed_positions = client.get_positions()
        expected = _validated_legs(managed_trades)
        reconciled = _reconcile_managed_positions(refreshed_positions, expected)
        if expected and not reconciled:
            raise RiskGuardianError(
                "No broker positions are visible for the filled ZDI ledger; refusing to mark the trade flat."
            )
    except Exception as exc:  # noqa: BLE001 — fail-closed boundary for SDK and transport errors
        return {"status": "LOCKED_CANCEL_UNVERIFIED", "error": str(exc), "lockout": lockout_state,
                "cancelled_orders": cancelled, "close_requests": []}
    if still_open_spxw:
        remaining_order_ids = sorted(str(order.get("id", "unknown")) for order in still_open_spxw)
        return {"status": "LOCKED_CANCEL_PENDING", "remaining_order_ids": remaining_order_ids,
                "lockout": lockout_state, "cancelled_orders": cancelled, "close_requests": []}

    # Submit short-leg buybacks first, then verify they are gone before touching
    # protective longs. Merely issuing the short close request is not sufficient.
    close_requests: list[dict[str, Any]] = []
    short_positions = [row for row in reconciled.values() if str(row.get("side", "")).lower() == "short"]
    for position in short_positions:
        symbol = str(position.get("symbol", ""))
        try:
            response = client.close_position(symbol)
            close_requests.append({
                "symbol": symbol,
                "qty": abs(float(position["qty"])),
                "status": response.get("status", "close_requested"),
                "order_id": response.get("id"),
            })
        except Exception as exc:  # noqa: BLE001 — fail-closed boundary for SDK and transport errors
            return {"status": "LOCKED_CLOSE_FAILED", "error": str(exc), "lockout": lockout_state,
                    "cancelled_orders": cancelled, "close_requests": close_requests}

    try:
        after_short_closes = client.get_positions()
        reconciled_after_shorts = _reconcile_managed_positions(after_short_closes, expected)
    except Exception as exc:  # noqa: BLE001 — fail-closed boundary for SDK and transport errors
        return {"status": "LOCKED_CLOSE_UNVERIFIED", "error": str(exc), "lockout": lockout_state,
                "cancelled_orders": cancelled, "close_requests": close_requests}
    remaining_shorts = sorted(
        symbol for symbol, row in reconciled_after_shorts.items()
        if str(row.get("side", "")).lower() == "short"
    )
    if remaining_shorts:
        return {"status": "LOCKED_CLOSE_PENDING", "remaining_symbols": remaining_shorts,
                "lockout": lockout_state, "cancelled_orders": cancelled, "close_requests": close_requests}

    # Only after every managed short is confirmed flat may protective long legs close.
    long_positions = [
        row for row in reconciled_after_shorts.values()
        if str(row.get("side", "")).lower() == "long"
    ]
    for position in long_positions:
        symbol = str(position.get("symbol", ""))
        try:
            response = client.close_position(symbol)
            close_requests.append({
                "symbol": symbol,
                "qty": abs(float(position["qty"])),
                "status": response.get("status", "close_requested"),
                "order_id": response.get("id"),
            })
        except Exception as exc:  # noqa: BLE001 — fail-closed boundary for SDK and transport errors
            return {"status": "LOCKED_CLOSE_FAILED", "error": str(exc), "lockout": lockout_state,
                    "cancelled_orders": cancelled, "close_requests": close_requests}

    try:
        remaining = client.get_positions()
        remaining_by_symbol = {str(row.get("symbol")): row for row in remaining}
    except Exception as exc:  # noqa: BLE001 — fail-closed boundary for SDK and transport errors
        return {"status": "LOCKED_CLOSE_UNVERIFIED", "error": str(exc), "lockout": lockout_state,
                "cancelled_orders": cancelled, "close_requests": close_requests}
    residual = sorted(
        symbol for symbol in remaining_by_symbol
        if _is_spxw(symbol)
    )
    if residual:
        return {"status": "LOCKED_CLOSE_PENDING", "remaining_symbols": residual,
                "lockout": lockout_state, "cancelled_orders": cancelled, "close_requests": close_requests}
    return {"status": "EMERGENCY_CLOSED", "lockout": lockout_state,
            "cancelled_orders": cancelled, "close_requests": close_requests}


def entry_allowed(s3: Any, bucket: str) -> bool:
    """Return False for active lockout; any missing/unreadable state raises (fail closed)."""
    return not load_entry_lockout(s3, bucket).get("locked", False)
