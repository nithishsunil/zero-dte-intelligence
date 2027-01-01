"""Streamlit dashboard for ZDI with read-only Public.com SPX options data."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from zdi.analytics import (
    analyze_intraday_market,
    assess_market_readiness,
    build_sampled_candles,
    estimate_atm_straddle_move,
    is_market_snapshot_fresh,
    prepare_chain,
    summarize_chain,
    summarize_gamma_levels,
    summarize_trades,
    trade_entry_time_breakdown,
    trade_type_breakdown,
)
from zdi.ingestion import normalize_chain, normalize_trade_log
from zdi.paper import close_paper_trade, create_paper_trade, summarize_paper_trades
from zdi.public_data import (
    PublicAPIError,
    PublicMarketDataClient,
    choose_expiration,
    load_public_credentials,
)
from zdi.risk_settings import load_strategy_risk_limits
from zdi.strategy import (
    evaluate_long_options,
    evaluate_neutral_structures,
    evaluate_vertical_spreads,
)

st.set_page_config(page_title="ZeroDTE Intelligence", page_icon="📈", layout="wide")
st.title("ZeroDTE Intelligence")
st.caption("Standalone SPX/SPXW research dashboard · MVP 0.3 · Read-only market data")
RISK_LIMITS = load_strategy_risk_limits()
MAX_RISK_PER_SPREAD = RISK_LIMITS["credit_spread"]
st.caption("Candidate risk limits (research filters): " + " · ".join(
    f"{name.replace('_', ' ').title()} " + ("full premium paid (maximum loss)" if amount is None else f"${amount:,.0f}")
    for name, amount in RISK_LIMITS.items()
))

with st.sidebar:
    st.header("Market data")
    use_public = st.checkbox("Connect to Public.com SPX chain", value=False)
    if not use_public:
        st.session_state["latest_candidates"] = []
        st.session_state["latest_candidate_context"] = {}
    st.caption("Local: auth.properties · GitHub Actions: repository secrets.")
    st.divider()
    st.header("Upload data")
    trade_file = st.file_uploader("Historical trade log (CSV)", type=["csv"])
    chain_file = st.file_uploader("Options chain snapshot (CSV)", type=["csv"])
    bars_file = st.file_uploader("SPX intraday OHLCV (CSV)", type=["csv"])
    spot = st.number_input("SPX spot override (optional)", min_value=0.0, value=0.0, step=1.0)
    st.caption("When connected, Public.com supplies the default SPX spot quote.")

def render_chain_panel(raw_chain: pd.DataFrame, source_label: str, current_spot: float) -> None:
    st.session_state["latest_candidates"] = []
    st.session_state["latest_candidate_context"] = {}
    prepared = prepare_chain(raw_chain, current_spot if current_spot > 0 else None)
    readiness = assess_market_readiness(prepared, current_spot if current_spot > 0 else None)
    st.session_state["prepared_chain"] = prepared
    st.subheader(source_label)
    st.caption("Freshness limit: 120 seconds · ATM range: within 1.5% of entered SPX spot · Liquidity screen: spread ≤10%, volume ≥1 and open interest ≥1.")
    st.metric("Market data readiness", readiness["status"])
    st.info(readiness["reason"])
    a, b, c, d = st.columns(4)
    a.metric("Contracts", f"{len(prepared):,}")
    b.metric("Fresh quotes", f"{readiness['fresh_contracts']:,}")
    c.metric("ATM-range contracts", f"{readiness['atm_contracts']:,}")
    d.metric("Fresh & liquid ATM", f"{readiness['liquid_atm_contracts']:,}")
    if current_spot <= 0:
        st.warning("Enter the current SPX spot in the sidebar to identify ATM strikes and calculate the GEX proxy.")
    atm = prepared.loc[prepared["is_atm_range"]].copy()
    if not atm.empty:
        st.markdown("**ATM-range contracts (within 1.5% of spot)**")
        st.dataframe(
            atm.sort_values(["strike", "option_type"])[[
                "symbol", "strike", "option_type", "bid", "ask", "spread_pct",
                "volume", "open_interest", "delta", "gamma", "iv",
                "quote_age_seconds", "quote_fresh", "liquid_enough",
            ]],
            use_container_width=True, hide_index=True,
        )
    else:
        st.caption("No ATM-range contracts to display until a spot price is entered.")
    stats = summarize_chain(prepared)
    x1, x2, x3 = st.columns(3)
    x1.metric("Valid quote structures", f"{stats['valid_quotes']:,}")
    x2.metric("Invalid quote structures", f"{stats['invalid_quotes']:,}")
    x3.metric("Median quoted spread", f"{stats['median_spread_pct']:.1%}" if stats["median_spread_pct"] is not None else "N/A")
    if current_spot > 0:
        move = estimate_atm_straddle_move(raw_chain, current_spot)
        st.markdown("**ATM expected-move proxy**")
        if move["available"]:
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Nearest ATM strike", f"{move['strike']:,.0f}")
            m2.metric("ATM straddle mid", f"{move['straddle_premium']:.2f}")
            m3.metric("Lower proxy level", f"{move['lower_level']:,.2f}")
            m4.metric("Upper proxy level", f"{move['upper_level']:,.2f}")
            st.caption(move["method"] + ". Premium-based estimate, not a guaranteed range or calibrated forecast.")
        else:
            st.caption(move["reason"])
    if current_spot > 0 and prepared["gex_proxy"].notna().any():
        st.markdown("**OI-based GEX proxy by strike**")
        st.bar_chart(atm.groupby(["strike", "option_type"])["gex_proxy"].sum().unstack(fill_value=0))
        gamma = summarize_gamma_levels(prepared, current_spot)
        st.markdown("**Gamma levels (fresh/liquid OI proxy)**")
        if gamma["available"]:
            g1, g2, g3 = st.columns(3)
            g1.metric("Approx. gamma flip", f"{gamma['gamma_flip']:,.0f}" if gamma["gamma_flip"] is not None else "No zero-crossing")
            g2.metric("Call wall", f"{gamma['call_wall']:,.0f}" if gamma["call_wall"] is not None else "N/A")
            g3.metric("Put wall", f"{gamma['put_wall']:,.0f}" if gamma["put_wall"] is not None else "N/A")
            st.caption(gamma["method"] + f" Included contracts: {gamma['contract_count']}. Not a dealer-position model.")
            st.bar_chart(gamma["by_strike"].set_index("strike")["gex_proxy"])
        else:
            st.caption(gamma["reason"])
    with st.expander("Full normalized chain"):
        st.dataframe(prepared, use_container_width=True, hide_index=True)
    market_snapshot = st.session_state.get("market_snapshot")
    if current_spot > 0 and market_snapshot is not None:
        if not is_market_snapshot_fresh(market_snapshot, max_age_seconds=120):
            st.warning("WAIT — sampled SPX regime is stale or has no valid timestamp. Waiting for fresh market bars.")
            return
        st.markdown("**Adaptive setup evaluation**")
        regime = str(market_snapshot.get("regime", "")).upper()
        spot_quote = st.session_state.get("public_spot_quote") or {}
        spot_quote_time = pd.to_datetime(
            spot_quote.get("timestamp"), errors="coerce", utc=True
        )
        spot_quote_age = (
            (pd.Timestamp.now(tz="UTC") - spot_quote_time).total_seconds()
            if not pd.isna(spot_quote_time) else None
        )
        spot_quote_age = (
            float(spot_quote_age)
            if spot_quote_age is not None and 0 <= spot_quote_age <= 120
            else None
        )
        if regime in {"NEUTRAL", "NEUTRAL / MIXED"}:
            setup = evaluate_neutral_structures(
                prepared,
                market_snapshot,
                current_spot,
                expected_expiration=pd.Timestamp.now(tz="America/New_York").date().isoformat(),
                max_risk_per_condor=RISK_LIMITS["iron_condor"],
                max_risk_per_butterfly=RISK_LIMITS["iron_butterfly"],
            )
            st.markdown("**Neutral setup evaluation**")
        else:
            setup = evaluate_vertical_spreads(
                prepared,
                market_snapshot,
                current_spot,
                expected_expiration=pd.Timestamp.now(tz="America/New_York").date().isoformat(),
                max_risk_per_spread=RISK_LIMITS["credit_spread"],
                spot_quote_age_seconds=spot_quote_age,
            )
        if setup["status"] == "CANDIDATES":
            st.session_state["latest_candidates"] = setup["candidates"]
            st.session_state["latest_candidate_context"] = {**market_snapshot, "spot": current_spot}
            st.success(f"{setup['candidate_count']} defined-risk candidate(s) passed the current filters.")
            best = setup["candidates"][0]
            st.subheader("Best-ranked candidate · research review only")
            if "short_strike" in best:
                st.markdown(
                    f"**{best['strategy']}** · Rank 1 · Composite score "
                    f"**{best.get('ranking_score', 0):.1f}/100**"
                )
                k1, k2, k3, k4, k5 = st.columns(5)
                k1.metric("SPX spot", f"{best.get('spx_spot', current_spot):,.2f}")
                k2.metric("Short strike", f"{best['short_strike']:,.0f}")
                k3.metric("Credit / spread", f"${best['estimated_credit']:.2f} / "
                          f"{best['width_points']:g} pts")
                k4.metric("Max profit / loss", f"${best['max_profit']:.0f} / "
                          f"${best['max_loss']:.0f}")
                k5.metric("Profit / risk", f"{best.get('profit_to_risk_ratio', 0):.2f}")
                st.caption(
                    f"Short strike distance: {best.get('short_distance_points', 0):.2f} pts "
                    f"({best.get('short_distance_pct', 0):.2%}) · "
                    f"oldest leg quote: {best.get('quote_age_seconds'):.1f}s"
                    if best.get("quote_age_seconds") is not None
                    else "Oldest leg quote age is unavailable."
                )
                st.info(best.get("ranking_reason", "Composite ranking details unavailable."))
                st.markdown(
                    f"**Evaluated:** {best.get('evaluated_at_et', 'time unavailable')} · "
                    f"**Entry window:** {best.get('entry_window_status', 'UNKNOWN')} · "
                    "**Window:** 09:45–14:30 ET · **Latest entry:** 14:30 ET · "
                    "**Time exit reference:** 16:00 ET"
                )
                if not best.get("entry_eligible_now", False):
                    st.warning("Entry window is closed. Keep this as research only; do not use it as a current entry.")
                st.warning(best.get("entry_trigger", best.get("entry_condition", "")))
                st.caption(best.get("invalidation", ""))
            else:
                st.markdown(f"**{best['strategy']}** · Rank 1 · Neutral regime")
                k1, k2, k3 = st.columns(3)
                k1.metric("SPX spot", f"{current_spot:,.2f}")
                k2.metric("Estimated credit", f"${best['estimated_credit']:.2f}")
                k3.metric("Max profit / loss", f"${best['max_profit']:.0f} / "
                          f"${best['max_loss']:.0f}")
                st.warning(best.get("entry_condition", "Refresh and verify all four legs before any manual paper entry."))
                st.caption(best.get("invalidation", ""))
            st.download_button(
                "Download ranked candidates CSV",
                data=pd.DataFrame(setup["candidates"]).to_csv(index=False).encode("utf-8"),
                file_name="zdi_ranked_candidates.csv",
                mime="text/csv",
            )
            if len(setup["candidates"]) > 1:
                with st.expander("Other qualifying candidates"):
                    st.dataframe(
                        pd.DataFrame(setup["candidates"][1:]),
                        use_container_width=True,
                        hide_index=True,
                    )
            st.info(setup["reason"])
        else:
            st.session_state["latest_candidates"] = []
            st.warning(f"WAIT — {setup['reason']}")
        if regime in {"BULLISH", "BEARISH"}:
            long_setup = evaluate_long_options(
                prepared, market_snapshot, current_spot,
                expected_expiration=pd.Timestamp.now(tz="America/New_York").date().isoformat(),
                max_risk_per_call=RISK_LIMITS["long_call"],
                max_risk_per_put=RISK_LIMITS["long_put"],
                spot_quote_age_seconds=spot_quote_age,
            )
            st.markdown("**Long-option debit candidates · separate from credit spreads**")
            if long_setup["status"] == "CANDIDATES":
                long_best = long_setup["candidates"][0]
                st.success(f"{long_setup['candidate_count']} {long_best['strategy'].lower()} candidate(s) passed the premium-risk filter.")
                st.markdown(f"**{long_best['strategy']}** · Rank {long_best['rank']} · Composite score **{long_best['ranking_score']:.1f}/100**")
                c1, c2, c3, c4, c5 = st.columns(5)
                c1.metric("Option", long_best["option_symbol"])
                c2.metric("Strike / delta", f"{long_best['strike']:,.0f} / {long_best['delta']:+.3f}")
                c3.metric("Ask debit", "$" + format(long_best["estimated_debit"], ".2f"))
                c4.metric("Total premium risk", "$" + format(long_best["premium_risk"], ",.0f"))
                c5.metric("Break-even", f"{long_best['breakeven']:,.2f}")
                st.caption(
                    f"SPX {long_best['spx_spot']:,.2f} · expiry {long_best['expiration']} · quote age {long_best['quote_age_seconds']:.1f}s"
                    if long_best["quote_age_seconds"] is not None
                    else f"SPX {long_best['spx_spot']:,.2f} · expiry {long_best['expiration']} · quote age unavailable"
                )
                st.info(long_best["ranking_reason"])
                st.warning(long_best["entry_condition"])
                st.caption("Maximum loss is premium paid. Long-option candidates are not enabled in the credit-based paper journal.")
                st.download_button(
                    "Download long-option candidates CSV",
                    data=pd.DataFrame(long_setup["candidates"]).to_csv(index=False).encode("utf-8"),
                    file_name="zdi_long_option_candidates.csv",
                    mime="text/csv",
                )
                if len(long_setup["candidates"]) > 1:
                    with st.expander("Other long-option candidates"):
                        st.dataframe(pd.DataFrame(long_setup["candidates"][1:]), use_container_width=True, hide_index=True)
            else:
                st.warning(f"Long-option evaluation WAIT — {long_setup['reason']}")

    st.caption("READY FOR ANALYSIS means only that basic data checks passed. It is not a trade signal or execution approval.")

if use_public:
    public_secret, public_account = load_public_credentials()
    if not public_secret or not public_account:
        st.session_state["latest_candidates"] = []
        st.session_state["latest_candidate_context"] = {}
        st.error("Public credentials are not configured. Add a [PUBLIC] section to local auth.properties or configure PUBLIC_SECRET_KEY and PUBLIC_ACCOUNT_NUMBER as server secrets.")
    else:
        @st.fragment(run_every="15s")
        def live_spx_tape():
            """Poll Public's SPX quote and retain locally sampled one-minute bars."""
            try:
                api = PublicMarketDataClient()
                try:
                    quote = api.get_spot_quote("SPX")
                finally:
                    api.close()
                now = pd.Timestamp.now(tz="UTC")
                provider_time = pd.to_datetime(quote.get("timestamp"), utc=True, errors="coerce")
                age = (now - provider_time).total_seconds() if not pd.isna(provider_time) else None
                st.subheader("Live SPX sampled candles")
                c1, c2, c3 = st.columns(3)
                c1.metric("SPX", f"{quote['price']:,.2f}")
                c2.metric("Quote age", f"{age:.0f}s" if age is not None and age >= 0 else "Unknown")
                c3.metric("Polling", "Every 15 seconds")
                if age is None or age < 0 or age > 120:
                    st.session_state.pop("market_snapshot", None)
                    st.warning("Public SPX quote is stale or has no usable timestamp. Sampled bars are paused.")
                    return
                samples = st.session_state.get("spx_quote_samples", [])
                samples.append({"timestamp": now.isoformat(), "price": float(quote["price"])})
                cutoff = now - pd.Timedelta(hours=8)
                samples = [
                    row for row in samples
                    if pd.to_datetime(row["timestamp"], utc=True, errors="coerce") >= cutoff
                ][-2500:]
                st.session_state["spx_quote_samples"] = samples
                candles = build_sampled_candles(pd.DataFrame(samples), interval="1min")
                st.caption(
                    f"Locally sampled from Public quote polls · {len(samples)} samples · "
                    f"{len(candles)} one-minute bars · no provider OHLC or volume."
                )
                if not candles.empty:
                    st.line_chart(candles.set_index("timestamp")[["close"]])
                    if len(candles) >= 20:
                        market = analyze_intraday_market(candles)
                        st.session_state["market_snapshot"] = market
                        st.metric("Sampled market bias", market["regime"])
                        m1, m2, m3 = st.columns(3)
                        m1.metric("RSI (14)", f"{market['rsi14']:.1f}" if market["rsi14"] is not None else "N/A")
                        m2.metric("EMA 9 / 20", f"{market['ema9']:,.1f} / {market['ema20']:,.1f}")
                        m3.metric("ATR (14)", f"{market['atr14']:.2f}" if market["atr14"] is not None else "N/A")
                    else:
                        st.session_state.pop("market_snapshot", None)
                        st.info(f"Need 20 one-minute bars for the first regime read; currently {len(candles)}.")
            except (PublicAPIError, ValueError, TypeError, KeyError) as exc:
                st.session_state.pop("market_snapshot", None)
                st.warning(f"Live SPX polling unavailable; strategy evaluation is paused: {exc}")

        live_spx_tape()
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
                try:
                    market_date = pd.Timestamp.now(tz="America/New_York").date()
                    expiry = choose_expiration(expirations, market_date)
                    st.info(f"0DTE mode · SPX expiration: {expiry} (New York market date)")
                except ValueError as exc:
                    expiry = None
                    st.warning(str(exc))

                @st.fragment(run_every="60s")
                def live_chain_snapshot(selected_expiry):
                    """Refresh the selected SPX chain and spot automatically every minute."""
                    try:
                        api = PublicMarketDataClient()
                        try:
                            quote = api.get_spot_quote("SPX")
                            chain = api.get_option_chain(selected_expiry, "SPX")
                        finally:
                            api.close()
                        st.session_state["public_spot_quote"] = quote
                        st.session_state["public_chain"] = chain
                        st.session_state["public_expiry"] = selected_expiry
                        raw_spot = float(quote["price"])
                        quote_time = pd.to_datetime(quote["timestamp"], utc=True, errors="coerce")
                        quote_age = (
                            (pd.Timestamp.now(tz="UTC") - quote_time).total_seconds()
                            if not pd.isna(quote_time) else None
                        )
                        auto_spot = (
                            raw_spot
                            if quote_age is not None and 0 <= quote_age <= 120
                            else 0.0
                        )
                        effective_spot = spot if spot > 0 else auto_spot
                        st.subheader("SPX underlying quote")
                        q1, q2, q3 = st.columns(3)
                        q1.metric("SPX spot", f"{raw_spot:,.2f}")
                        q2.metric("Quote source", quote["price_source"])
                        q3.metric(
                            "Spot quote age",
                            f"{quote_age:.0f}s" if quote_age is not None and quote_age >= 0 else "Unknown",
                        )
                        if auto_spot <= 0:
                            st.warning(
                                "SPX spot quote is stale or has no verifiable timestamp. "
                                "It will not be used for automatic ATM analysis."
                            )
                        st.caption("Options chain refreshes every 60 seconds.")
                        render_chain_panel(
                            normalize_chain(chain),
                            "Public.com SPX option chain · " + selected_expiry,
                            effective_spot,
                        )
                    except (PublicAPIError, ValueError, TypeError, KeyError) as exc:
                        st.session_state["latest_candidates"] = []
                        st.warning(f"Automatic SPX chain refresh unavailable: {exc}")

                if expiry is not None:
                    live_chain_snapshot(expiry)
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
        r1, r2, r3 = st.columns(3)
        total_risk = stats["total_reported_risk"]
        risk_return = stats["return_on_reported_risk"]
        drawdown = stats["max_realized_drawdown"]
        r1.metric("Total reported risk", f"${total_risk:,.2f}" if total_risk is not None else "N/A")
        r2.metric("P&L / reported risk", f"{risk_return:.1%}" if risk_return is not None else "N/A")
        r3.metric("Max realized drawdown", f"${drawdown:,.2f}" if drawdown is not None else "N/A")
        st.caption("Reported-risk return = net realized P&L ÷ sum of positive per-trade risk values. Drawdown is calculated in close-time order. Neither is a portfolio-level risk or capital return measure.")
        breakdown = trade_type_breakdown(trades)
        if not breakdown.empty:
            st.markdown("**Performance by strategy type**")
            st.caption("Includes win rate, profit factor, total reported risk and P&L per reported risk. Small samples and exported risk fields may not represent actual portfolio exposure.")
            st.dataframe(breakdown, use_container_width=True, hide_index=True)
        if "openDate" in trades and trades["openDate"].notna().any():
            daily = trades.dropna(subset=["openDate"]).copy()
            daily["day"] = daily["openDate"].dt.tz_convert("America/New_York").dt.date
            st.markdown("**Daily realized P&L**")
            st.line_chart(daily.groupby("day")["pnl"].sum())
            by_hour = trade_entry_time_breakdown(trades)
            if not by_hour.empty:
                st.markdown("**Performance by entry hour (New York time)**")
                st.caption("Descriptive history only; small samples by hour should not be treated as an entry-time rule.")
                st.dataframe(by_hour, use_container_width=True, hide_index=True)
        st.markdown("**Trade records**")
        st.dataframe(trades, use_container_width=True, hide_index=True)
    except (ValueError, TypeError, KeyError, pd.errors.ParserError) as exc:
        st.error(f"Trade-log processing failed: {exc}")
else:
    st.info("Upload your SPX trade log to see the first performance results.")

if chain_file is not None:
    try:
        uploaded_chain = normalize_chain(pd.read_csv(chain_file))
        render_chain_panel(uploaded_chain, "Uploaded options-chain snapshot", spot)
    except (ValueError, TypeError, KeyError, pd.errors.ParserError) as exc:
        st.error(f"Options-chain processing failed: {exc}")

if bars_file is not None:
    try:
        bars = pd.read_csv(bars_file)
        market = analyze_intraday_market(bars)
        st.header("SPX Market Intelligence")
        st.caption("Descriptive analysis of uploaded intraday OHLCV bars. Confirm the source, timeframe and timestamp freshness before relying on it.")
        st.metric("Market classification", market["regime"])
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Last close", f"{market['last_close']:,.2f}")
        k2.metric("RSI (14)", f"{market['rsi14']:.1f}" if market["rsi14"] is not None else "N/A")
        k3.metric("ATR (14)", f"{market['atr14']:.2f}" if market["atr14"] is not None else "N/A")
        k4.metric("ATR %", f"{market['atr_pct']:.3f}%" if market["atr_pct"] is not None else "N/A")
        c1, c2, c3 = st.columns(3)
        c1.metric("EMA 9", f"{market['ema9']:,.2f}")
        c2.metric("EMA 20", f"{market['ema20']:,.2f}")
        c3.metric("EMA 50", f"{market['ema50']:,.2f}")
        l1, l2 = st.columns(2)
        l1.metric(f"Recent support ({market['levels_lookback_bars']} bars)", f"{market['support']:,.2f}")
        l2.metric(f"Recent resistance ({market['levels_lookback_bars']} bars)", f"{market['resistance']:,.2f}")
        st.caption(f"Momentum: {market['momentum']} · Last bar: {market['last_timestamp']} · {market['bar_count']} valid bars")
        st.line_chart(bars.assign(timestamp=pd.to_datetime(bars["timestamp"], utc=True)).set_index("timestamp")["close"])
        st.info("Classification is a rule-based market description, not a directional trade recommendation.")
    except (ValueError, TypeError, KeyError, pd.errors.ParserError) as exc:
        st.error(f"Market-intelligence analysis failed: {exc}")

st.divider()
st.caption("Research only. Public integration is read-only; no broker order endpoint is implemented.")


@st.fragment(run_every="15s")
def render_paper_journal() -> None:
    """Record manual paper-account fills; this UI has no broker connection."""
    st.header("Paper-account test journal")
    st.warning(
        "MANUAL SIMULATION ONLY — place and verify any paper order yourself in your "
        "broker simulator, then enter the actual fills here. ZDI does not submit, "
        "modify, or cancel orders. Never enter live-account fills."
    )
    if "paper_trades" not in st.session_state:
        st.session_state["paper_trades"] = []

    with st.expander("Load an existing paper journal CSV"):
        journal_file = st.file_uploader(
            "Existing ZDI paper journal", type=["csv"], key="paper_journal_upload"
        )
        if st.button("Load journal", disabled=journal_file is None):
            loaded_frame = pd.read_csv(journal_file)
            loaded_frame = loaded_frame.astype(object).where(pd.notna(loaded_frame), None)
            st.session_state["paper_trades"] = loaded_frame.to_dict("records")
            st.success(f"Loaded {len(loaded_frame)} paper-trade record(s).")

    candidates = st.session_state.get("latest_candidates", [])
    if candidates:
        st.subheader("Record a manually confirmed paper entry")
        st.caption(
            "Select a current candidate, enter the net credit actually filled in the "
            "paper account, and confirm quantity. Do not use the estimated candidate credit as a fill."
        )
        candidate_index = st.selectbox(
            "Candidate",
            options=list(range(len(candidates))),
            format_func=lambda i: (
                f"{candidates[i].get('strategy')} · "
                f"{candidates[i].get('expiration')} · "
                "estimated max loss " + format(candidates[i].get("max_loss", 0), ",.0f")
            ),
            key="paper_candidate_index",
        )
        selected = candidates[candidate_index]
        leg_rows = []
        for role, symbol_key, strike_key in (
            ("Short", "short_symbol", "short_strike"),
            ("Long", "long_symbol", "long_strike"),
            ("Short put", "short_put_symbol", "short_put_strike"),
            ("Long put", "long_put_symbol", "long_put_strike"),
            ("Short call", "short_call_symbol", "short_call_strike"),
            ("Long call", "long_call_symbol", "long_call_strike"),
        ):
            if selected.get(symbol_key):
                leg_rows.append({
                    "leg": role,
                    "symbol": selected.get(symbol_key),
                    "strike": selected.get(strike_key),
                    "quantity": 1,
                })
        st.dataframe(pd.DataFrame(leg_rows), use_container_width=True, hide_index=True)
        st.caption(
            "Estimated max loss for the candidate sizing: "
            + format(selected.get("max_loss", 0), ",.2f")
            + " dollars. Verify every option symbol, side, quantity and expiry in the paper broker before submitting."
        )
        e1, e2, e3 = st.columns(3)
        entry_credit = e1.number_input("Actual entry credit (points)", min_value=0.0, value=0.0, step=0.05, format="%.2f", key=f"paper_entry_credit_{candidate_index}")
        per_contract_risk = float(selected.get("max_loss", 0)) / max(int(selected.get("contracts", 1) or 1), 1)
        max_paper_contracts = max(1, min(100, int(MAX_RISK_PER_SPREAD // per_contract_risk))) if per_contract_risk > 0 else 1
        entry_contracts = e2.number_input("Contracts filled", min_value=1, max_value=max_paper_contracts, value=1, step=1, key=f"paper_contracts_{candidate_index}")
        e2.caption(f"Quantity capped by ${MAX_RISK_PER_SPREAD:,.0f} estimated risk per position.")
        entry_fees = e3.number_input("Entry fees ($)", min_value=0.0, value=0.0, step=0.10, key=f"paper_entry_fees_{candidate_index}")
        paper_account_confirmed = st.checkbox("I confirm the broker account is PAPER/SIMULATION, not live.", key=f"paper_account_confirmed_{candidate_index}")
        entry_confirmed = st.checkbox("I verified every leg, same-day expiry, quantity and actual fill in the paper simulator.", key=f"paper_entry_confirmed_{candidate_index}")
        if st.button("Record paper entry", type="primary", disabled=entry_credit <= 0 or not entry_confirmed or not paper_account_confirmed):
            try:
                trade = create_paper_trade(
                    selected,
                    entry_credit=entry_credit,
                    contracts=int(entry_contracts),
                    fees=entry_fees,
                    max_risk=MAX_RISK_PER_SPREAD,
                    market_context=st.session_state.get("latest_candidate_context", {}),
                )
                st.session_state["paper_trades"].append(trade)
                st.success(f"Recorded paper trade {trade['trade_id']}.")
            except (ValueError, KeyError, TypeError) as exc:
                st.error(f"Paper entry not recorded: {exc}")
    else:
        st.info("No current qualified candidate to journal. The paper-entry form appears only after fresh data passes all strategy filters.")

    trades = st.session_state["paper_trades"]
    if trades:
        open_trades = [trade for trade in trades if str(trade.get("status", "")).upper() == "OPEN"]
        if open_trades:
            st.subheader("Record a manually confirmed paper exit")
            st.caption(
                "First close the position in the broker simulator and verify all legs are filled. "
                "Then enter the actual net debit to close and total fees."
            )
            trade_ids = [trade["trade_id"] for trade in open_trades]
            selected_id = st.selectbox(
                "Open paper trade", options=trade_ids,
                format_func=lambda trade_id: next(
                    str(t.get("strategy")) + " · " + str(t.get("entry_time_et", t.get("entry_time"))) + " ET · " + trade_id
                    for t in open_trades if t["trade_id"] == trade_id
                ),
            )
            selected_trade = next(trade for trade in open_trades if trade["trade_id"] == selected_id)
            x1, x2 = st.columns(2)
            exit_debit = x1.number_input("Actual exit debit (points)", min_value=0.0, value=0.0, step=0.05, format="%.2f")
            total_fees = x2.number_input(
                "Total entry + exit fees ($)", min_value=0.0,
                value=float(selected_trade.get("fees") or 0.0), step=0.10,
                key=f"paper_total_fees_{selected_id}",
            )
            exit_confirmed = st.checkbox("I verified every leg is fully closed in my paper simulator.", key=f"paper_exit_confirmed_{selected_id}")
            if st.button("Record paper exit", disabled=not exit_confirmed):
                try:
                    idx = next(i for i, trade in enumerate(trades) if trade["trade_id"] == selected_id)
                    st.session_state["paper_trades"][idx] = close_paper_trade(
                        trades[idx], exit_debit=exit_debit, fees=total_fees
                    )
                    st.success(f"Closed paper journal record {selected_id}.")
                    st.rerun()
                except (ValueError, KeyError, TypeError, StopIteration) as exc:
                    st.error(f"Paper exit not recorded: {exc}")
        frame = pd.DataFrame(st.session_state["paper_trades"])
        st.subheader("Paper journal records")
        st.dataframe(frame, use_container_width=True, hide_index=True)
        closed = frame.loc[frame["status"].eq("CLOSED")] if "status" in frame else pd.DataFrame()
        if not closed.empty:
            realized = pd.to_numeric(closed["realized_pnl"], errors="coerce")
            m1, m2, m3 = st.columns(3)
            m1.metric("Closed paper trades", f"{len(closed):,}")
            m2.metric("Paper realized P&L", format(realized.sum(), ",.2f"))
            m3.metric("Paper win rate", f"{(realized > 0).mean():.1%}")
            by_regime = summarize_paper_trades(st.session_state["paper_trades"])
            if not by_regime.empty:
                st.markdown("**Paper results by entry regime and strategy**")
                st.caption("Closed paper fills only. Treat small samples as exploratory; do not optimize from a handful of trades.")
                st.dataframe(by_regime, use_container_width=True, hide_index=True)
        st.download_button(
            "Download paper journal CSV",
            data=frame.to_csv(index=False).encode("utf-8"),
            file_name="zdi_paper_trade_journal.csv",
            mime="text/csv",
        )
    st.caption(
        "Journal P&L uses actual manually entered net credit/debit and fees. Open trades have no live mark-to-market. "
        "The CSV is your persistence/backup; download it before closing the browser."
    )


render_paper_journal()
