"""Transparent descriptive analytics; no trade signals are generated here."""
from __future__ import annotations

import numpy as np
import pandas as pd


def summarize_trades(trades: pd.DataFrame) -> dict[str, float | int | None]:
    pnl = pd.to_numeric(trades["pnl"], errors="coerce").dropna()
    wins = pnl[pnl > 0]
    losses = pnl[pnl < 0]
    gross_profit = float(wins.sum())
    gross_loss = float(abs(losses.sum()))
    if gross_loss:
        profit_factor = gross_profit / gross_loss
    else:
        profit_factor = float("inf") if gross_profit else None
    return {
        "trade_count": int(pnl.size),
        "net_pnl": float(pnl.sum()),
        "win_rate": float((pnl > 0).mean()) if pnl.size else None,
        "profit_factor": float(profit_factor) if profit_factor is not None else None,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
    }


def trade_type_breakdown(trades: pd.DataFrame) -> pd.DataFrame:
    if "type" not in trades.columns:
        return pd.DataFrame()
    return trades.groupby("type", dropna=False)["pnl"].agg(
        trades="count", net_pnl="sum", average_pnl="mean"
    ).reset_index()


def prepare_chain(chain: pd.DataFrame, spot: float | None = None) -> pd.DataFrame:
    data = chain.copy()
    data["mid"] = (data["bid"] + data["ask"]) / 2.0
    data["spread"] = data["ask"] - data["bid"]
    data["spread_pct"] = np.where(data["mid"] > 0, data["spread"] / data["mid"], np.nan)
    valid = (
        data["gamma"].ge(0) & data["open_interest"].ge(0)
        & data["bid"].ge(0) & data["ask"].ge(data["bid"])
    )
    data["quote_valid"] = valid
    if spot is not None and spot > 0:
        absolute = data["gamma"] * data["open_interest"] * 100.0 * spot**2 * 0.01
        data["gex_proxy"] = np.where(
            data["option_type"].eq("call"), absolute, -absolute
        )
        data.loc[~valid, "gex_proxy"] = np.nan
    else:
        data["gex_proxy"] = np.nan
    return data


def summarize_chain(chain: pd.DataFrame) -> dict[str, float | int | None]:
    spreads = chain.loc[chain["quote_valid"], "spread_pct"].replace(
        [np.inf, -np.inf], np.nan
    ).dropna()
    exposure = chain["gex_proxy"].replace([np.inf, -np.inf], np.nan).dropna()
    return {
        "contracts": int(len(chain)),
        "valid_quotes": int(chain["quote_valid"].sum()),
        "invalid_quotes": int((~chain["quote_valid"]).sum()),
        "median_spread_pct": float(spreads.median()) if len(spreads) else None,
        "net_gex_proxy": float(exposure.sum()) if len(exposure) else None,
    }
