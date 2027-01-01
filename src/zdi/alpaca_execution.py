"""Strictly paper-only Alpaca execution for ZDI SPX options candidates.

The API host is intentionally hard-coded to Alpaca's paper endpoint. There is no
live endpoint override or market-order entry path. Emergency liquidation uses
Alpaca's position-close endpoint and is separate from opening-order submission.
"""
from __future__ import annotations

import configparser
import hashlib
import math
import os
import re
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from zdi.trade_ledger import (
    TradeLedgerError,
    reconcile_unresolved_orders,
    record_broker_order,
    record_order_intent,
)

PAPER_API_URL = "https://paper-api.alpaca.markets"
NEW_YORK = ZoneInfo("America/New_York")
SPXW_SYMBOL = re.compile(r"^SPXW(\d{6})([CP])\d{8}$")


class AlpacaExecutionError(RuntimeError):
    """Raised when Alpaca Paper cannot safely accept an order."""


def paper_guardian_ready() -> bool:
    """Require an explicit operator attestation that the emergency guardian is live."""
    return os.getenv("ZDI_GUARDIAN_READY", "false").strip().lower() == "true"


def paper_account_dedicated_to_zdi() -> bool:
    """Require an explicit attestation that this Paper account is reserved for ZDI."""
    return os.getenv("ZDI_PAPER_ACCOUNT_DEDICATED", "false").strip().lower() == "true"


def load_alpaca_credentials(ssm_client: Any | None = None) -> tuple[str, str]:
    """Load Paper keys from environment/file, optionally falling back to SSM SecureString."""
    properties_path = Path(__file__).resolve().parents[2] / "auth.properties"
    parser = configparser.ConfigParser()
    if properties_path.is_file():
        parser.read(properties_path, encoding="utf-8")
    key = os.getenv("AL_PAPER_KEY") or parser.get("ALPACA", "AL_PAPER_KEY", fallback="")
    secret = os.getenv("AL_PAPER_SECRET") or parser.get("ALPACA", "AL_PAPER_SECRET", fallback="")
    if ssm_client is not None:
        try:
            if not key:
                key = ssm_client.get_parameter(
                    Name="/zdi/alpaca/paper-key", WithDecryption=True
                )["Parameter"]["Value"]
            if not secret:
                secret = ssm_client.get_parameter(
                    Name="/zdi/alpaca/paper-secret", WithDecryption=True
                )["Parameter"]["Value"]
        except Exception as exc:
            raise AlpacaExecutionError("Unable to retrieve Alpaca Paper credentials from SSM SecureString parameters.") from exc
    return key.strip().strip('"').strip("'"), secret.strip().strip('"').strip("'")


def _is_spx_option(symbol: str) -> bool:
    return symbol.startswith(("SPXW", "SPX"))


def _expiry_from_symbol(symbol: str) -> date:
    match = SPXW_SYMBOL.fullmatch(symbol)
    if not match:
        raise AlpacaExecutionError(
            f"Only PM-settled SPXW contracts are eligible for automated 0DTE orders: {symbol}"
        )
    return datetime.strptime(match.group(1), "%y%m%d").date()


def _option_type_from_symbol(symbol: str) -> str:
    match = SPXW_SYMBOL.fullmatch(symbol)
    if not match:
        raise AlpacaExecutionError(f"Invalid SPXW option symbol: {symbol}")
    return "call" if match.group(2) == "C" else "put"


def _order_identity(strategy: str, expiry: str, legs: list[dict[str, str]]) -> str:
    signature = "|".join(
        [strategy, expiry]
        + sorted(f"{leg['symbol']}:{leg['side']}" for leg in legs)
    )
    digest = hashlib.sha256(signature.encode("utf-8")).hexdigest()[:24]
    return f"zdi-{expiry.replace('-', '')}-{digest}"


def build_order_payload(
    strategy_key: str,
    candidate: dict[str, Any],
    expected_expiration: str,
    *,
    max_contracts: int = 1,
) -> tuple[dict[str, Any], float]:
    """Build a conservative Alpaca order payload and return its estimated max loss."""
    quantity = int(candidate.get("contracts", 1))
    if quantity < 1 or quantity > max_contracts:
        raise AlpacaExecutionError(
            f"Contract quantity {quantity} exceeds the configured maximum {max_contracts}."
        )

    expiry_date = date.fromisoformat(expected_expiration)
    candidate_expiry = candidate.get("expiration")
    if candidate_expiry and str(candidate_expiry) != expected_expiration:
        raise AlpacaExecutionError("Candidate expiry metadata does not match the scan expiry.")
    raw_legs: list[dict[str, str]] = []
    is_long = strategy_key in {"long_call", "long_put"}

    if is_long:
        symbol = str(candidate.get("option_symbol", ""))
        expected_type = "call" if strategy_key == "long_call" else "put"
        if _option_type_from_symbol(symbol) != expected_type:
            raise AlpacaExecutionError(f"{strategy_key} candidate has the wrong option type.")
        raw_legs = [{"symbol": symbol, "side": "buy", "position_intent": "buy_to_open"}]
        limit_price = round(float(candidate.get("ask", candidate.get("estimated_debit", 0))), 2)
        if limit_price <= 0:
            raise AlpacaExecutionError("Long-option limit debit must be positive.")
        order: dict[str, Any] = {
            "symbol": symbol,
            "qty": str(quantity),
            "side": "buy",
            "type": "limit",
            "limit_price": f"{limit_price:.2f}",
            "time_in_force": "day",
        }
    else:
        if strategy_key in {"bull_put_credit_spread", "bear_call_credit_spread"}:
            short_symbol = str(candidate.get("short_symbol", ""))
            long_symbol = str(candidate.get("long_symbol", ""))
            if not short_symbol or not long_symbol:
                raise AlpacaExecutionError("Vertical spread is missing a protective or short leg.")
            if _option_type_from_symbol(long_symbol) != _option_type_from_symbol(short_symbol):
                raise AlpacaExecutionError("Vertical spread legs must use the same option type.")
            expected_type = "put" if strategy_key == "bull_put_credit_spread" else "call"
            if _option_type_from_symbol(short_symbol) != expected_type:
                raise AlpacaExecutionError("Vertical spread option type does not match its strategy.")
            raw_legs = [
                {"symbol": long_symbol, "side": "buy", "position_intent": "buy_to_open"},
                {"symbol": short_symbol, "side": "sell", "position_intent": "sell_to_open"},
            ]
            if strategy_key == "bull_put_credit_spread":
                if float(candidate["long_strike"]) >= float(candidate["short_strike"]):
                    raise AlpacaExecutionError("Bull put spread must buy the lower-strike protective put.")
            else:
                if float(candidate["long_strike"]) <= float(candidate["short_strike"]):
                    raise AlpacaExecutionError("Bear call spread must buy the higher-strike protective call.")
        elif strategy_key in {"iron_condor", "iron_butterfly"}:
            details = candidate.get("legs_detail")
            if not isinstance(details, list) or len(details) != 4:
                raise AlpacaExecutionError("Neutral strategy must contain exactly four auditable legs.")
            for detail in details:
                action = str(detail.get("action", "")).upper()
                symbol = str(detail.get("symbol", ""))
                if action not in {"BUY", "SELL"} or not symbol:
                    raise AlpacaExecutionError("Neutral strategy has an invalid leg action or symbol.")
                raw_legs.append({
                    "symbol": symbol,
                    "side": "buy" if action == "BUY" else "sell",
                    "position_intent": "buy_to_open" if action == "BUY" else "sell_to_open",
                })
            if sum(leg["side"] == "buy" for leg in raw_legs) != 2 or sum(
                leg["side"] == "sell" for leg in raw_legs
            ) != 2:
                raise AlpacaExecutionError("Iron condor/butterfly must have two long and two short legs.")
            option_types = [str(detail.get("option_type", "")).lower() for detail in details]
            if option_types.count("put") != 2 or option_types.count("call") != 2:
                raise AlpacaExecutionError("Neutral strategy must have exactly two puts and two calls.")
            for detail in details:
                if _option_type_from_symbol(str(detail["symbol"])) != str(detail["option_type"]).lower():
                    raise AlpacaExecutionError("Neutral leg metadata does not match its option symbol.")
            for option_type in ("put", "call"):
                typed = [d for d in details if str(d.get("option_type")).lower() == option_type]
                if sum(str(d.get("action")).upper() == "BUY" for d in typed) != 1 or sum(
                    str(d.get("action")).upper() == "SELL" for d in typed
                ) != 1:
                    raise AlpacaExecutionError("Each neutral option type must have one long and one short leg.")
            short_put = next(d for d in details if str(d.get("option_type")).lower() == "put" and str(d.get("action")).upper() == "SELL")
            long_put = next(d for d in details if str(d.get("option_type")).lower() == "put" and str(d.get("action")).upper() == "BUY")
            short_call = next(d for d in details if str(d.get("option_type")).lower() == "call" and str(d.get("action")).upper() == "SELL")
            long_call = next(d for d in details if str(d.get("option_type")).lower() == "call" and str(d.get("action")).upper() == "BUY")
            if float(long_put["strike"]) >= float(short_put["strike"]) or float(long_call["strike"]) <= float(short_call["strike"]):
                raise AlpacaExecutionError("Neutral strategy protective wings must be outside the short strikes.")
            if strategy_key == "iron_butterfly" and float(short_put["strike"]) != float(short_call["strike"]):
                raise AlpacaExecutionError("Short iron butterfly requires the put and call shorts at one center strike.")
            if strategy_key == "iron_condor" and float(short_put["strike"]) >= float(short_call["strike"]):
                raise AlpacaExecutionError("Iron condor short put must be below the short call.")
        else:
            raise AlpacaExecutionError(f"Unsupported strategy for automated execution: {strategy_key}")

        credit = round(float(candidate.get("estimated_credit", 0)), 2)
        if credit <= 0:
            raise AlpacaExecutionError("Credit strategy must have a positive conservative net credit.")
        order = {
            "order_class": "mleg",
            "qty": str(quantity),
            "type": "limit",
            # Alpaca MLeg convention: negative limit price means credit received.
            "limit_price": f"-{credit:.2f}",
            "time_in_force": "day",
            "legs": [
                {
                    "symbol": leg["symbol"],
                    "ratio_qty": "1",
                    "side": leg["side"],
                    "position_intent": leg["position_intent"],
                }
                for leg in raw_legs
            ],
        }

    for leg in raw_legs:
        symbol_expiry = _expiry_from_symbol(leg["symbol"])
        if symbol_expiry != expiry_date:
            raise AlpacaExecutionError("Every leg must be a same-day SPXW contract matching the scan expiry.")
    if not raw_legs:
        raise AlpacaExecutionError("Order contains no option legs.")

    order["client_order_id"] = _order_identity(strategy_key, expected_expiration, raw_legs)
    max_loss = float(candidate.get("max_loss", candidate.get("premium_risk", 0)))
    if max_loss <= 0:
        raise AlpacaExecutionError("Candidate has no valid positive maximum-loss estimate.")
    return order, max_loss


class AlpacaPaperClient:
    """Small REST client permanently pinned to Alpaca's paper-trading host."""

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not api_key or not api_secret:
            raise AlpacaExecutionError("AL_PAPER_KEY and AL_PAPER_SECRET are required.")
        self._http = httpx.Client(
            base_url=PAPER_API_URL,
            headers={
                "APCA-API-KEY-ID": api_key,
                "APCA-API-SECRET-KEY": api_secret,
                "Accept": "application/json",
            },
            timeout=20.0,
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise AlpacaExecutionError(f"Alpaca Paper request failed: {exc}") from exc
        if response.status_code == 404 and path.startswith("/v2/orders:by_client_order_id"):
            return None
        if response.is_error:
            detail = response.text[:500]
            raise AlpacaExecutionError(
                f"Alpaca Paper {method} {path} failed ({response.status_code}): {detail}"
            )
        if not response.content:
            return {}
        return response.json()

    def get_account(self) -> dict[str, Any]:
        return self._request("GET", "/v2/account")

    def get_contract(self, symbol: str) -> dict[str, Any]:
        return self._request("GET", f"/v2/options/contracts/{symbol}")

    def get_positions(self) -> list[dict[str, Any]]:
        return self._request("GET", "/v2/positions")

    def get_orders(self, *, status: str, after: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"status": status, "limit": 500, "nested": "true"}
        if after:
            params["after"] = after
        return self._request("GET", "/v2/orders", params=params)

    def get_order_by_client_id(self, client_order_id: str) -> dict[str, Any] | None:
        return self._request(
            "GET",
            "/v2/orders:by_client_order_id",
            params={"client_order_id": client_order_id},
        )

    def submit_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/v2/orders", json=payload)

    def cancel_order(self, order_id: str) -> dict[str, Any]:
        """Request cancellation of one broker order; caller must verify ZDI ownership."""
        identifier = str(order_id).strip()
        if not identifier:
            raise AlpacaExecutionError("A broker order ID is required for cancellation.")
        return self._request("DELETE", f"/v2/orders/{quote(identifier, safe='')}")

    def close_position(self, symbol: str) -> dict[str, Any]:
        """Close one exact SPXW position through the pinned Paper endpoint only."""
        contract = str(symbol).strip().upper()
        if not SPXW_SYMBOL.fullmatch(contract):
            raise AlpacaExecutionError("Emergency position closing is restricted to exact SPXW contracts.")
        return self._request("DELETE", f"/v2/positions/{quote(contract, safe='')}")


def _validate_account(account: dict[str, Any], required_level: int) -> None:
    if account.get("status") not in {"ACTIVE", "PAPER_ONLY"}:
        raise AlpacaExecutionError(f"Alpaca Paper account status is not active: {account.get('status')!r}.")
    if any(account.get(flag) is True for flag in ("trading_blocked", "account_blocked", "trade_suspended_by_user")):
        raise AlpacaExecutionError("Alpaca Paper account is blocked or suspended from trading.")
    level = int(account.get("options_trading_level", 0))
    if level < required_level:
        raise AlpacaExecutionError(
            f"Alpaca Paper options level {level} is below required level {required_level}."
        )


def calculate_daily_pnl(account: dict[str, Any]) -> float:
    """Calculate account-wide daily P&L from Alpaca equity and prior-close equity."""
    try:
        equity = float(account["equity"])
        last_equity = float(account["last_equity"])
    except (KeyError, TypeError, ValueError) as exc:
        raise AlpacaExecutionError("Alpaca account equity and last_equity are required for daily P&L.") from exc
    if not math.isfinite(equity) or not math.isfinite(last_equity):
        raise AlpacaExecutionError("Alpaca account equity values are not finite.")
    return round(equity - last_equity, 2)


def verify_paper_account(client: AlpacaPaperClient) -> dict[str, Any]:
    """Verify paper credentials/account state without exposing account identifiers."""
    account = client.get_account()
    _validate_account(account, 2)
    return {
        "status": account.get("status"),
        "trading_blocked": bool(account.get("trading_blocked", False)),
        "account_blocked": bool(account.get("account_blocked", False)),
        "options_trading_level": int(account.get("options_trading_level", 0)),
        "options_buying_power": float(account.get("options_buying_power", 0)),
    }

def _is_spx_position(position: dict[str, Any]) -> bool:
    return _is_spx_option(str(position.get("symbol", "")))


def _contains_spx_order(order: dict[str, Any]) -> bool:
    if _is_spx_option(str(order.get("symbol", ""))):
        return True
    return any(
        _is_spx_option(str(leg.get("symbol", "")))
        for leg in (order.get("legs") or [])
        if isinstance(leg, dict)
    )


def _et_day_start_utc(now_et: datetime) -> str:
    start = datetime.combine(now_et.date(), time.min, tzinfo=NEW_YORK)
    return start.astimezone(ZoneInfo("UTC")).isoformat().replace("+00:00", "Z")


def execute_qualifying_candidates(
    results: dict[str, dict[str, Any]],
    client: AlpacaPaperClient,
    expected_expiration: str,
    risk_limits: dict[str, float],
    *,
    spot_quote_age_seconds: float | None,
    min_score: float = 70.0,
    max_orders_per_scan: int = 1,
    max_orders_per_day: int = 1,
    max_contracts: int = 1,
    now_et: datetime | None = None,
    account_snapshot: dict[str, Any] | None = None,
    ledger_s3: Any | None = None,
    ledger_bucket: str | None = None,
) -> dict[str, Any]:
    """Automatically submit only the top eligible candidate(s) to Alpaca Paper."""
    # These are hard project safety limits, not operator-tunable defaults.
    # Caller overrides must never permit multiple orders or contracts.
    if min(max_orders_per_scan, max_orders_per_day, max_contracts) < 1:
        return {
            "status": "BLOCKED",
            "reason": "Paper execution limits must all be positive.",
            "orders": [],
        }
    max_orders_per_scan = 1
    max_orders_per_day = 1
    max_contracts = 1

    now = now_et or datetime.now(NEW_YORK)
    if now.tzinfo is None:
        now = now.replace(tzinfo=NEW_YORK)
    else:
        now = now.astimezone(NEW_YORK)
    if expected_expiration != now.date().isoformat():
        return {"status": "BLOCKED", "reason": "Scan expiry is not the current New York trading date.", "orders": []}
    if not (time(9, 45) <= now.timetz().replace(tzinfo=None) < time(14, 30)):
        return {"status": "OUTSIDE_ENTRY_WINDOW", "reason": "Outside the 09:45–14:30 America/New_York entry window.", "orders": []}
    if spot_quote_age_seconds is None or spot_quote_age_seconds > 120:
        return {"status": "SPOT_QUOTE_STALE", "reason": "SPX spot quote freshness is unknown or older than 120 seconds.", "orders": []}

    candidates: list[tuple[float, str, dict[str, Any]]] = []
    for strategy_key, result in results.items():
        if result.get("status") != "CANDIDATES":
            continue
        for candidate in result.get("candidates", []):
            score = float(candidate.get("ranking_score", -1))
            if score < min_score:
                continue
            age = candidate.get("quote_age_seconds")
            if age is None or float(age) < 0 or float(age) > 120:
                continue
            if candidate.get("entry_eligible_now") is False:
                continue
            if candidate.get("risk_cap_passed") is False:
                continue
            candidates.append((score, strategy_key, candidate))
    candidates.sort(key=lambda item: (-item[0], float(item[2].get("max_loss", 0))))
    if not candidates:
        return {
            "status": "NO_QUALIFYING_CANDIDATE",
            "reason": f"No candidate passed score >= {min_score:.1f}, quote freshness and risk checks.",
            "orders": [],
        }

    if ledger_s3 is None or not ledger_bucket:
        raise AlpacaExecutionError("Durable S3 trade ledger is unavailable; Paper submission is blocked.")
    try:
        reconciliation = reconcile_unresolved_orders(ledger_s3, ledger_bucket, client)
    except TradeLedgerError as exc:
        raise AlpacaExecutionError("Unresolved ZDI orders could not be reconciled; new entries are blocked.") from exc
    if reconciliation["unresolved"]:
        raise AlpacaExecutionError(
            "Unresolved ZDI order intents remain; no new order may be submitted: "
            + ", ".join(reconciliation["unresolved"])
        )

    account = account_snapshot or client.get_account()
    _validate_account(account, 2)
    account_level = int(account.get("options_trading_level", 0))
    options_buying_power = float(account.get("options_buying_power", 0))
    positions = client.get_positions()
    spx_positions = [position for position in positions if _is_spx_position(position)]
    if spx_positions:
        return {
            "status": "POSITION_EXISTS",
            "reason": "An SPX/SPXW option position is already open in Alpaca Paper.",
            "positions": spx_positions,
            "orders": [],
        }
    open_orders = client.get_orders(status="open")
    spx_open_orders = [order for order in open_orders if _contains_spx_order(order)]
    if spx_open_orders:
        return {
            "status": "OPEN_ORDER_EXISTS",
            "reason": "An SPX/SPXW option order is already open in Alpaca Paper.",
            "orders": spx_open_orders,
        }

    day_orders = client.get_orders(status="all", after=_et_day_start_utc(now))
    submitted_today = [
        order for order in day_orders
        if str(order.get("client_order_id", "")).startswith("zdi-")
    ]
    if len(submitted_today) >= max_orders_per_day:
        return {
            "status": "DAILY_LIMIT_REACHED",
            "reason": f"Daily ZDI paper-order limit reached ({max_orders_per_day}); existing broker order state is included below.",
            "orders": [
                {
                    "client_order_id": order.get("client_order_id"),
                    "order_id": order.get("id"),
                    "broker_status": order.get("status"),
                    "quantity": order.get("qty"),
                    "filled_quantity": order.get("filled_qty"),
                    "filled_average_price": order.get("filled_avg_price"),
                    "limit_price": order.get("limit_price"),
                    "symbols": [leg.get("symbol") for leg in order.get("legs", []) if isinstance(leg, dict)],
                }
                for order in submitted_today
            ],
        }

    submitted: list[dict[str, Any]] = []
    for _, strategy_key, candidate in candidates:
        if len(submitted) >= max_orders_per_scan:
            break
        required_level = 2 if strategy_key in {"long_call", "long_put"} else 3
        if account_level < required_level:
            continue
        payload, max_loss = build_order_payload(
            strategy_key, candidate, expected_expiration, max_contracts=max_contracts
        )
        risk_cap = risk_limits.get(strategy_key)
        if risk_cap is None and strategy_key not in {"long_call", "long_put"}:
            risk_cap = risk_limits.get("credit_spread")
        if risk_cap is not None and max_loss > float(risk_cap):
            continue
        if max_loss > options_buying_power:
            continue
        symbols = [leg["symbol"] for leg in payload.get("legs", [])]
        if "symbol" in payload:
            symbols.append(payload["symbol"])
        # Contract lookup confirms Alpaca Paper recognizes each SPXW leg before order entry.
        for symbol in symbols:
            contract = client.get_contract(symbol)
            if str(contract.get("status", "active")).lower() not in {"active", "tradable"}:
                raise AlpacaExecutionError(f"Alpaca reports SPXW contract {symbol} is not active.")
        client_id = str(payload["client_order_id"])
        if ledger_s3 is None or not ledger_bucket:
            raise AlpacaExecutionError("Durable S3 trade ledger is unavailable; Paper submission is blocked.")
        existing = client.get_order_by_client_id(client_id)
        if existing:
            raise AlpacaExecutionError(
                "A broker order already exists for this deterministic client ID; reconcile it with the durable ledger before proceeding."
            )
        try:
            record_order_intent(
                ledger_s3, ledger_bucket, strategy=strategy_key,
                payload=payload, max_loss=max_loss,
            )
        except TradeLedgerError as exc:
            raise AlpacaExecutionError(
                "Durable order intent could not be verified; no broker order was submitted."
            ) from exc
        response = client.submit_order(payload)
        try:
            record_broker_order(ledger_s3, ledger_bucket, response)
        except TradeLedgerError as exc:
            raise AlpacaExecutionError(
                "Alpaca may have accepted the order, but its response could not be persisted; reconciliation is mandatory and further entries are blocked."
            ) from exc
        submitted.append({
            "strategy": strategy_key, "status": "SUBMITTED",
            "client_order_id": client_id, "order_id": response.get("id"),
            "broker_status": response.get("status"),
            "limit_price": response.get("limit_price"),
            "quantity": response.get("qty"),
            "filled_quantity": response.get("filled_qty"),
            "filled_average_price": response.get("filled_avg_price"),
            "max_loss_estimate": round(max_loss, 2),
            "symbols": symbols,
        })
        # Re-read buying power before any additional order in the same run.
        options_buying_power = max(0.0, options_buying_power - max_loss)

    if not submitted:
        return {
            "status": "NO_ORDER_SUBMITTED",
            "reason": "Candidates did not pass the broker contract, buying-power or risk checks.",
            "orders": [],
        }
    return {"status": "PAPER_ORDERS_SUBMITTED", "reason": "Orders submitted to Alpaca Paper as limit orders only.", "orders": submitted}
