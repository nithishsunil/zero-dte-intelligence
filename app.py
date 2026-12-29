"""Streamlit dashboard for the first ZDI milestone."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from zdi.analytics import prepare_chain, summarize_chain, summarize_trades, trade_type_breakdown
from zdi.ingestion import normalize_chain, normalize_trade_log

st.set_page_config(page_title="ZeroDTE Intelligence", page_icon="📈", layout="wide")
st.title("ZeroDTE Intelligence")
st.caption("Standalone SPX/SPXW research dashboard · MVP 0.1 · Analytics only")

with st.sidebar:
    st.header("Upload data")
    trade_file = st.file_uploader("Historical trade log (CSV)", type=["csv"])
    chain_file = st.file_uploader("Options chain snapshot (CSV)", type=["csv"])
    spot = st.number_input("SPX spot for GEX proxy", min_value=0.0, value=0.0, step=1.0)
    st.caption("No live market feed is connected. Upload timestamped snapshots.")

if trade_file is not None:
    try:
        trades = normalize_trade_log(pd.read_csv(trade_file))
        stats = summarize_trades(trades)
        st.subheader("Trade log")
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Trades", f"{stats['trade_count']:,}")
        k2.metric("Net P&L", f"${stats['net_pnl']:,.2f}")
        k3.metric("Win rate", f"{stats['win_rate']:.1%}" if stats["win_rate"] is not None else "N/A")
        pf = stats["profit_factor"]
        k4.metric("Profit factor", "∞" if pf == float("inf") else (f"{pf:.2f}" if pf is not None else "N/A"))
        breakdown = trade_type_breakdown(trades)
        if not breakdown.empty:
            st.markdown("**Results by trade type**")
            st.dataframe(breakdown, use_container_width=True, hide_index=True)
        if "openDate" in trades and trades["openDate"].notna().any():
            daily = trades.dropna(subset=["openDate"]).copy()
            daily["day"] = daily["openDate"].dt.date
            daily = daily.groupby("day", as_index=False)["pnl"].sum()
            st.markdown("**Daily realized P&L**")
            st.line_chart(daily.set_index("day")["pnl"])
        st.markdown("**Trade records**")
        st.dataframe(trades, use_container_width=True, hide_index=True)
    except Exception as exc:
        st.error(f"Trade-log processing failed: {exc}")
else:
    st.info("Upload your SPX trade log to see the first performance results.")

if chain_file is not None:
    try:
        chain = normalize_chain(pd.read_csv(chain_file))
        prepared = prepare_chain(chain, spot if spot > 0 else None)
        stats = summarize_chain(prepared)
        st.divider()
        st.subheader("Options-chain snapshot")
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Contracts", f"{stats['contracts']:,}")
        c2.metric("Valid quotes", f"{stats['valid_quotes']:,}")
        c3.metric("Invalid quotes", f"{stats['invalid_quotes']:,}")
        c4.metric(
            "Median relative spread",
            f"{stats['median_spread_pct']:.1%}" if stats["median_spread_pct"] is not None else "N/A",
        )
        if stats["net_gex_proxy"] is not None:
            st.metric("OI-based net GEX proxy", f"${stats['net_gex_proxy']:,.0f}")
        st.warning(
            "GEX is an OI-based heuristic using a call-positive / put-negative convention. "
            "It is not observed dealer positioning; open interest does not reveal dealer inventory."
        )
        if spot <= 0:
            st.info("Enter an SPX spot value to calculate the illustrative GEX proxy.")
        else:
            profile = prepared.groupby(["strike", "option_type"])["gex_proxy"].sum().unstack(fill_value=0)
            st.markdown("**GEX proxy by strike**")
            st.bar_chart(profile)
        st.markdown("**Normalized chain**")
        st.dataframe(prepared, use_container_width=True, hide_index=True)
    except Exception as exc:
        st.error(f"Options-chain processing failed: {exc}")

st.divider()
st.caption("Research only. No broker connection, trade recommendation, or order routing is active.")
