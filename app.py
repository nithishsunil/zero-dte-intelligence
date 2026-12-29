"""Streamlit dashboard for ZDI with read-only Public.com SPX options data."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from zdi.analytics import prepare_chain, summarize_chain, summarize_trades, trade_type_breakdown
from zdi.ingestion import normalize_chain, normalize_trade_log
from zdi.public_data import PublicAPIError, PublicMarketDataClient, load_public_credentials

st.set_page_config(page_title="ZeroDTE Intelligence", page_icon="📈", layout="wide")
st.title("ZeroDTE Intelligence")
st.caption("Standalone SPX/SPXW research dashboard · MVP 0.2 · Read-only market data")

with st.sidebar:
    st.header("Market data")
    use_public = st.checkbox("Connect to Public.com SPX chain", value=False)
    st.caption("Local: auth.properties · GitHub Actions: repository secrets.")
    st.divider()
    st.header("Upload data")
    trade_file = st.file_uploader("Historical trade log (CSV)", type=["csv"])
    chain_file = st.file_uploader("Options chain snapshot (CSV)", type=["csv"])
    spot = st.number_input("SPX spot for GEX proxy", min_value=0.0, value=0.0, step=1.0)

if use_public:
    public_secret, public_account = load_public_credentials()
    if not public_secret or not public_account:
        st.error("Public credentials are not configured. Add a [PUBLIC] section to local auth.properties or configure PUBLIC_SECRET_KEY and PUBLIC_ACCOUNT_NUMBER as server secrets.")
    else:
        try:
            @st.cache_data(ttl=20, show_spinner=False)
            def public_expirations():
                api = PublicMarketDataClient()
                try:
                    return api.get_expirations("SPX")
                finally:
                    api.close()

            expirations = public_expirations()
            if not expirations:
                st.warning("Public returned no SPX expirations for this account.")
            else:
                expiry = st.selectbox("SPX expiration", expirations)
                @st.cache_data(ttl=10, show_spinner=False)
                def public_chain(expiration):
                    api = PublicMarketDataClient()
                    try:
                        return api.get_option_chain(expiration, "SPX")
                    finally:
                        api.close()
                if st.button("Fetch SPX option chain", type="primary"):
                    st.session_state["public_chain"] = public_chain(expiry)
                    st.session_state["public_expiry"] = expiry
            if "public_chain" in st.session_state:
                live = normalize_chain(st.session_state["public_chain"])
                st.subheader("Public.com SPX option chain · " + st.session_state["public_expiry"])
                st.caption("Source: Public.com. Verify quote timestamps and spreads before using this snapshot.")
                st.dataframe(prepare_chain(live, spot if spot > 0 else None), use_container_width=True, hide_index=True)
                if "bid_timestamp" in live.columns:
                    stamps = pd.to_datetime(pd.concat([live["bid_timestamp"], live["ask_timestamp"]]), errors="coerce", utc=True).dropna()
                    if stamps.empty:
                        st.warning("Quote freshness is unknown because Public returned no usable bid/ask timestamps.")
                    else:
                        age = (pd.Timestamp.now(tz="UTC") - stamps.max()).total_seconds()
                        st.metric("Newest bid/ask timestamp age", f"{max(age, 0):.0f}s")
        except PublicAPIError as exc:
            st.error(str(exc))
        except (ValueError, TypeError, KeyError) as exc:
            st.error(f"Public data processing failed: {exc}")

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
            st.markdown("**Daily realized P&L**")
            st.line_chart(daily.groupby("day")["pnl"].sum())
        st.markdown("**Trade records**")
        st.dataframe(trades, use_container_width=True, hide_index=True)
    except (ValueError, TypeError, KeyError, pd.errors.ParserError) as exc:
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
        c4.metric("Median relative spread", f"{stats['median_spread_pct']:.1%}" if stats["median_spread_pct"] is not None else "N/A")
        if stats["net_gex_proxy"] is not None:
            st.metric("OI-based net GEX proxy", f"${stats['net_gex_proxy']:,.0f}")
        st.warning("GEX is an OI-based heuristic with call-positive / put-negative signs; it is not observed dealer positioning.")
        if spot > 0:
            st.bar_chart(prepared.groupby(["strike", "option_type"])["gex_proxy"].sum().unstack(fill_value=0))
        st.dataframe(prepared, use_container_width=True, hide_index=True)
    except (ValueError, TypeError, KeyError, pd.errors.ParserError) as exc:
        st.error(f"Options-chain processing failed: {exc}")

st.divider()
st.caption("Research only. Public integration is read-only; no broker order endpoint is implemented.")
