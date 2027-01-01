"""Analyze exported SPX option trade logs without embedding private logs in the repo.

The analyzer is descriptive only: it does not infer strategy safety, reconstruct
fills, or turn a small historical sample into an execution rule.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

import pandas as pd

REQUIRED_COLUMNS = {"type", "pnl", "openDate", "closeDate", "status"}
STRATEGY_LABELS = {
    "ironcondor": "iron_condor",
    "ironbutterfly": "iron_butterfly",
    "longcall": "long_call",
    "longput": "long_put",
    "longcallspread": "long_call_spread",
    "longputspread": "long_put_spread",
    "shortcallspread": "short_call_spread",
    "shortputspread": "short_put_spread",
}


class TradeHistoryError(ValueError):
    """Raised when one or more trade exports cannot be analyzed safely."""


def _number(value: Any) -> float | None:
    if pd.isna(value):
        return None
    return float(value)


def _summary(group: pd.DataFrame) -> dict[str, Any]:
    pnl = group["pnl"].astype(float)
    wins = int((pnl > 0).sum())
    losses = int((pnl < 0).sum())
    count = int(len(group))
    holds = group["hold_minutes"].dropna()
    return {
        "trades": count,
        "wins": wins,
        "losses": losses,
        "flat": int((pnl == 0).sum()),
        "win_rate": round(wins / count, 4) if count else 0.0,
        "net_pnl": round(float(pnl.sum()), 2),
        "average_pnl": round(float(pnl.mean()), 2) if count else 0.0,
        "median_pnl": round(float(pnl.median()), 2) if count else 0.0,
        "best_trade": round(float(pnl.max()), 2) if count else None,
        "worst_trade": round(float(pnl.min()), 2) if count else None,
        "median_hold_minutes": round(float(holds.median()), 1) if not holds.empty else None,
        "average_hold_minutes": round(float(holds.mean()), 1) if not holds.empty else None,
    }


def analyze_trade_logs(paths: Iterable[str | Path]) -> dict[str, Any]:
    """Load one or more CSV exports and return aggregate strategy/timing metrics."""
    files = [Path(path) for path in paths]
    if not files:
        raise TradeHistoryError("At least one CSV path is required.")
    frames: list[pd.DataFrame] = []
    for path in files:
        try:
            frame = pd.read_csv(path)
        except (OSError, pd.errors.ParserError, UnicodeDecodeError) as exc:
            raise TradeHistoryError(f"Unable to read trade export: {path.name}") from exc
        missing = REQUIRED_COLUMNS - set(frame.columns)
        if missing:
            raise TradeHistoryError(
                f"Trade export {path.name} is missing required columns: {', '.join(sorted(missing))}"
            )
        frame["source_file"] = path.name
        frames.append(frame)

    trades = pd.concat(frames, ignore_index=True)
    if trades.empty:
        raise TradeHistoryError("Trade exports contain no records.")
    trades["pnl"] = pd.to_numeric(trades["pnl"], errors="coerce")
    if trades["pnl"].isna().any():
        raise TradeHistoryError("One or more trade records have missing or invalid P&L.")
    trades["strategy"] = (
        trades["type"].astype(str).str.strip().str.lower().map(STRATEGY_LABELS)
    )
    if trades["strategy"].isna().any():
        unknown = sorted(trades.loc[trades["strategy"].isna(), "type"].astype(str).unique())
        raise TradeHistoryError(f"Unsupported strategy types: {', '.join(unknown)}")

    trades["open_dt"] = pd.to_datetime(trades["openDate"], errors="coerce")
    trades["close_dt"] = pd.to_datetime(trades["closeDate"], errors="coerce")
    trades["hold_minutes"] = (
        trades["close_dt"] - trades["open_dt"]
    ).dt.total_seconds() / 60
    if trades["open_dt"].isna().any():
        raise TradeHistoryError("One or more trade records have invalid entry timestamps.")
    if (trades["hold_minutes"].dropna() < 0).any():
        raise TradeHistoryError("One or more trades close before their recorded entry.")

    strategy_summary = {
        str(strategy): _summary(group)
        for strategy, group in trades.groupby("strategy", sort=True)
    }
    entry_hour_summary = {
        str(int(hour)): _summary(group)
        for hour, group in trades.groupby(trades["open_dt"].dt.hour, sort=True)
    }
    daily = trades.assign(trade_date=trades["open_dt"].dt.date).groupby("trade_date")["pnl"].sum()
    daily_sorted = daily.sort_values()
    status_summary = {
        str(status).lower(): _summary(group)
        for status, group in trades.groupby(trades["status"].astype(str).str.lower(), sort=True)
    }

    premium = pd.to_numeric(trades.get("premium"), errors="coerce") if "premium" in trades else pd.Series(dtype=float)
    risk = pd.to_numeric(trades.get("risk"), errors="coerce") if "risk" in trades else pd.Series(dtype=float)
    return {
        "scope": {
            "files": [path.name for path in files],
            "records": int(len(trades)),
            "duplicate_rows": int(trades.duplicated(subset=[c for c in trades.columns if c != "source_file"]).sum()),
            "first_entry": trades["open_dt"].min().isoformat(),
            "last_entry": trades["open_dt"].max().isoformat(),
            "trading_dates": int(daily.size),
        },
        "overall": _summary(trades),
        "strategies": strategy_summary,
        "entry_hour_local_export_time": entry_hour_summary,
        "statuses": status_summary,
        "daily": {
            "profitable_days": int((daily > 0).sum()),
            "losing_days": int((daily < 0).sum()),
            "flat_days": int((daily == 0).sum()),
            "best_day_pnl": round(float(daily.max()), 2),
            "worst_day_pnl": round(float(daily.min()), 2),
            "worst_day": str(daily.idxmin()),
            "best_day": str(daily.idxmax()),
        },
        "export_fields": {
            "premium_present": bool(not premium.empty and premium.notna().any()),
            "risk_present": bool(not risk.empty and risk.notna().any()),
            "premium_min": round(float(premium.min()), 2) if premium.notna().any() else None,
            "premium_max": round(float(premium.max()), 2) if premium.notna().any() else None,
            "risk_min": round(float(risk.min()), 2) if risk.notna().any() else None,
            "risk_max": round(float(risk.max()), 2) if risk.notna().any() else None,
            "warning": (
                "Exported premium/risk fields are reported as supplied; verify leg-level "
                "payoff and broker fills before using them as maximum-loss controls."
            ),
        },
        "interpretation": {
            "execution_policy_changed": False,
            "use": "Historical descriptive analysis and shadow-evaluation calibration only.",
            "caveats": [
                "Historical outcomes do not establish future expectancy.",
                "Entry-hour groups may have small samples and overlapping exposure.",
                "CSV exports do not by themselves prove fills, fees, or leg-level risk.",
                "Daily P&L is the sum of exported records, not necessarily account-level P&L.",
            ],
        },
    }
