"""Manual paper-trade journal for defined-risk 0DTE candidates.

This module never connects to a broker or submits orders. Users manually enter
paper-account fills and record exits from their simulator.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo


def create_paper_trade(
    candidate: dict[str, Any],
    *,
    entry_credit: float,
    contracts: int = 1,
    fees: float = 0.0,
    entry_time: str | None = None,
    max_risk: float | None = None,
    market_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create an OPEN journal row from a manually confirmed paper fill."""
    if not candidate.get("defined_risk"):
        raise ValueError("Only defined-risk candidates can be journaled.")
    if entry_credit <= 0:
        raise ValueError("Entry credit must be greater than zero.")
    if contracts < 1:
        raise ValueError("Contracts must be at least one.")
    if fees < 0:
        raise ValueError("Fees cannot be negative.")
    timestamp = datetime.fromisoformat(entry_time) if entry_time else datetime.now(UTC)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    base_contracts = int(candidate.get("contracts", 1) or 1)
    if base_contracts < 1:
        raise ValueError("Candidate contract sizing is invalid.")
    max_loss_per_contract = float(candidate["max_loss"]) / base_contracts
    max_profit_per_contract = float(candidate["max_profit"]) / base_contracts
    estimated_max_loss = max_loss_per_contract * contracts
    context = market_context or {}
    if max_risk is not None and estimated_max_loss > max_risk:
        raise ValueError(f"Estimated paper position risk ${estimated_max_loss:,.2f} exceeds the configured ${max_risk:,.2f} cap.")
    return {
        "trade_id": uuid4().hex[:12],
        "status": "OPEN",
        "created_at": datetime.now(UTC).isoformat(),
        "entry_time": timestamp.astimezone(UTC).isoformat(),
        "entry_time_et": timestamp.astimezone(ZoneInfo("America/New_York")).isoformat(),
        "exit_time": None,
        "strategy": str(candidate.get("strategy", "UNKNOWN")),
        "direction": str(candidate.get("direction", "UNKNOWN")),
        "expiration": str(candidate.get("expiration", "")),
        "entry_spot": context.get("spot"),
        "entry_regime": context.get("regime"),
        "entry_market_timestamp": context.get("last_timestamp"),
        "entry_rsi14": context.get("rsi14"),
        "entry_ema9": context.get("ema9"),
        "entry_ema20": context.get("ema20"),
        "entry_ema50": context.get("ema50"),
        "entry_atr14": context.get("atr14"),
        "legs": int(candidate.get("legs", 0)),
        "short_symbol": candidate.get("short_symbol"),
        "long_symbol": candidate.get("long_symbol"),
        "short_put_symbol": candidate.get("short_put_symbol"),
        "long_put_symbol": candidate.get("long_put_symbol"),
        "short_call_symbol": candidate.get("short_call_symbol"),
        "long_call_symbol": candidate.get("long_call_symbol"),
        "short_strike": candidate.get("short_strike"),
        "long_strike": candidate.get("long_strike"),
        "short_put_strike": candidate.get("short_put_strike"),
        "long_put_strike": candidate.get("long_put_strike"),
        "short_call_strike": candidate.get("short_call_strike"),
        "long_call_strike": candidate.get("long_call_strike"),
        "estimated_entry_credit": candidate.get("estimated_credit"),
        "profit_target_pct": candidate.get("profit_target_pct"),
        "profit_target_pnl": candidate.get("profit_target_pnl"),
        "target_close_debit": candidate.get("target_close_debit"),
        "time_exit_et": candidate.get("time_exit_et"),
        "entry_condition": candidate.get("entry_condition"),
        "invalidation": candidate.get("invalidation"),
        "entry_credit": float(entry_credit),
        "exit_debit": None,
        "contracts": int(contracts),
        "multiplier": 100,
        "fees": float(fees),
        "estimated_max_profit": max_profit_per_contract * contracts,
        "estimated_max_loss": estimated_max_loss,
        "realized_pnl": None,
        "paper_fill_source": "MANUAL PAPER-ACCOUNT ENTRY",
        "notes": "Manual paper fill; verify all legs and quantities in the broker simulator.",
    }


def close_paper_trade(
    trade: dict[str, Any],
    *,
    exit_debit: float,
    fees: float | None = None,
    exit_time: str | None = None,
) -> dict[str, Any]:
    """Close a journal row using the manually observed debit to close."""
    if str(trade.get("status", "")).upper() != "OPEN":
        raise ValueError("Only OPEN paper trades can be closed.")
    if exit_debit < 0:
        raise ValueError("Exit debit cannot be negative.")
    total_fees = float(trade.get("fees", 0.0) if fees is None else fees)
    if total_fees < 0:
        raise ValueError("Fees cannot be negative.")
    exit_timestamp = datetime.fromisoformat(exit_time) if exit_time else datetime.now(UTC)
    if exit_timestamp.tzinfo is None:
        exit_timestamp = exit_timestamp.replace(tzinfo=UTC)
    closed = dict(trade)
    closed.update({
        "status": "CLOSED",
        "exit_time": exit_timestamp.astimezone(UTC).isoformat(),
        "exit_time_et": exit_timestamp.astimezone(ZoneInfo("America/New_York")).isoformat(),
        "exit_debit": float(exit_debit),
        "fees": total_fees,
        "realized_pnl": (
            (float(trade["entry_credit"]) - float(exit_debit))
            * int(trade["contracts"])
            * int(trade.get("multiplier", 100))
            - total_fees
        ),
    })
    return closed



def summarize_paper_trades(trades: list[dict[str, Any]]):
    """Summarize closed paper outcomes by entry regime and strategy."""
    import pandas as pd

    frame = pd.DataFrame(trades)
    required = {"status", "realized_pnl", "entry_regime", "strategy"}
    if frame.empty or not required.issubset(frame.columns):
        return pd.DataFrame(columns=[
            "entry_regime", "strategy", "trades", "net_pnl",
            "win_rate", "profit_factor", "average_pnl",
        ])
    closed = frame.loc[frame["status"].astype(str).str.upper().eq("CLOSED")].copy()
    if closed.empty:
        return pd.DataFrame(columns=[
            "entry_regime", "strategy", "trades", "net_pnl",
            "win_rate", "profit_factor", "average_pnl",
        ])
    closed["realized_pnl"] = pd.to_numeric(closed["realized_pnl"], errors="coerce")
    closed = closed.dropna(subset=["realized_pnl"])
    if closed.empty:
        return pd.DataFrame(columns=[
            "entry_regime", "strategy", "trades", "net_pnl",
            "win_rate", "profit_factor", "average_pnl",
        ])
    closed["entry_regime"] = closed["entry_regime"].fillna("UNKNOWN")
    closed["strategy"] = closed["strategy"].fillna("UNKNOWN")
    rows = []
    for (regime, strategy), group in closed.groupby(
        ["entry_regime", "strategy"], dropna=False
    ):
        pnl = group["realized_pnl"]
        gross_profit = float(pnl[pnl > 0].sum())
        gross_loss = float(-pnl[pnl < 0].sum())
        profit_factor = (
            gross_profit / gross_loss if gross_loss > 0
            else (float("inf") if gross_profit > 0 else None)
        )
        rows.append({
            "entry_regime": regime,
            "strategy": strategy,
            "trades": int(len(group)),
            "net_pnl": float(pnl.sum()),
            "win_rate": float((pnl > 0).mean()),
            "profit_factor": profit_factor,
            "average_pnl": float(pnl.mean()),
        })
    return pd.DataFrame(rows).sort_values(
        ["entry_regime", "strategy"]
    ).reset_index(drop=True)
