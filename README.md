# ZeroDTE Intelligence (ZDI)

Standalone SPX/SPXW 0DTE analytics. This repository has **no ScanGrok dependency**.

## Public.com live market data

The dashboard includes a read-only SPX index-options connector:
- Discover available SPX expirations.
- Retrieve a separate SPX INDEX quote through Public's read-only quotes endpoint; use the bid/ask midpoint when valid, otherwise the last price.
- Retrieve calls and puts, OSI symbols, bid/ask, volume, open interest, and chain Greeks.
- Use the retrieved SPX spot to identify ATM strikes automatically; a manual spot override remains available.
- Retain provider bid/ask timestamps and display quote age when timestamps are available.
- Fetch only on user request; short-lived cache prevents unnecessary repeat requests.
- No order placement, portfolio access, or broker execution code is included.

Set these server-side environment secrets (never commit them):
- `PUBLIC_SECRET_KEY`: Public API secret key.
- `PUBLIC_ACCOUNT_NUMBER`: account number used by the Public market-data endpoints.

The connector exchanges the secret for a short-lived access token server-side. Public documents its option-expiration and option-chain endpoints as supporting INDEX instruments. Confirm your account has the marketdata scope and SPX index-options entitlement.

For local development, create an **untracked** `auth.properties` file in the repository root:

```properties
[PUBLIC]
PUBLIC_SECRET_KEY = "your-public-secret"
PUBLIC_ACCOUNT_NUMBER = "your-public-account-number"

[RISK]
MAX_RISK_PER_SPREAD = 500
```

The loader reads this file automatically. Environment variables take precedence and support GitHub Actions. Both `PUBLIC_ACCOUNT_NUMBER` and the older `PUBLIC_ACCOUNT_ID` environment/property alias are accepted. The file is ignored by Git; never commit it or share its contents. The optional `[TRADINGVIEW]` section is not read by ZDI.

## Run locally

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
streamlit run app.py
```

## TradingView

TradingView's terms restrict automated extraction, undocumented endpoints, and non-display use of its market data. ZDI will not automate access using TV_SESSIONID / TV_SESSIONID_SIGN or use TradingView data for strategy logic unless an explicitly authorized interface and license are confirmed. Use TradingView manually for chart review.

## Guardrails

- No order placement or automatic execution.
- No naked short calls or puts in future strategy modules.
- Missing or stale timestamps remain visible; unknown freshness is never labelled live.
- The candidate selector applies a configurable **$500 maximum estimated loss per spread** by default. Set `[RISK] MAX_RISK_PER_SPREAD = 500` in the untracked `auth.properties` file, or override it with `ZDI_MAX_RISK_PER_SPREAD`. This is a research-candidate filter based on displayed bid/ask estimates, not an account-level risk control or execution safeguard. The discussed $5,000 capital budget and $2,000 daily-loss limit remain provisional research inputs, not active execution controls.


## Live SPX tape and gamma levels

When the Public.com panel is enabled, the dashboard polls the read-only SPX index quote every 15 seconds and aggregates the observed prices into local one-minute OHLC bars. These are **sampled quote bars**, not historical candles supplied by Public and not a complete exchange tick feed. They contain no volume. The first regime classification appears after 20 one-minute bars; quote polling pauses when the provider timestamp is stale or unavailable.

The options-chain panel also reports an OI-based gamma exposure proxy, approximate cumulative-GEX zero crossing ("gamma flip"), call wall and put wall when enough fresh, liquid contracts are available. This is a transparent convention, not a dealer-position estimate: open interest alone does not identify whether customers or dealers are long or short. Levels are diagnostic context, not trade signals.


## Directional defined-risk setup evaluation

The dashboard can rank bullish put-credit or bearish call-credit vertical candidates when a sampled SPX regime and a fresh/liquid options chain are both available. Short-leg credit is priced at bid and long-leg debit at ask; widths are selected from listed strikes. Candidate output includes max profit, max loss, break-even and entry/invalidation notes. Neutral/mixed regimes remain **WAIT** in this first directional evaluator; no neutral structure is auto-selected. The evaluator uses displayed quotes, does not model fills/fees/slippage, is not a trade signal, and never submits orders or creates uncovered short options.



## Directional candidate ranking and entry evidence

Directional vertical candidates are ranked with a transparent 0–100 heuristic rather than delta-distance alone. The composite weights are: short-delta fit 22%, short-strike distance from SPX 16%, credit/width efficiency 12%, max-profit/max-loss efficiency 20%, option quote freshness 12%, SPX spot quote freshness 8%, and displayed leg spread quality 10%. Each candidate exports its score, component scores, and a plain-language ranking explanation. This score is a relative research heuristic, not a probability of profit or a validated predictive model.

Directional CSV output includes SPX spot, short-strike distance in points and percent, oldest leg quote age, oldest available leg timestamp, spot quote age, profit-to-risk ratio, and risk-to-reward ratio. The legacy `risk_reward` field remains as an alias for compatibility; new consumers should use `profit_to_risk_ratio` and `risk_to_reward`. Profit-to-risk is max profit divided by max loss; risk-to-reward is max loss divided by max profit.

The dashboard highlights the top-ranked directional candidate and keeps the remaining qualifying candidates under an alternatives expander. It also offers a CSV download of the ranked list. The suggested manual review window is 09:45–14:30 America/New_York, with 14:30 ET as the latest entry time and 16:00 ET as the existing time-exit reference. Each candidate records its ET evaluation timestamp and whether the window is currently open; candidates generated outside the window remain research-only and must not be treated as current entries. This window is an explicit conservative workflow guardrail, not a time-of-day edge established by backtesting. The entry trigger requires refreshed quotes, confirmation that SPX remains on the safe side of the short strike, and confirmation that the sampled EMA/regime structure remains aligned. No entry is automated.

Missing quote-age evidence receives no freshness score; stale/missing quotes remain subject to the existing fail-closed quote and market-readiness gates. A manual spot override can still be used for analysis, but it does not create a verified Public spot timestamp.


## Adaptive neutral strategy evaluation

When the sampled SPX regime is neutral/mixed, the dashboard evaluates defined-risk iron condor and iron butterfly candidates. It requires fresh, valid and liquid quotes on all four legs, uses short-leg bid and wing ask, chooses wings from listed strikes, and calculates credit, break-evens, maximum profit and maximum loss. Neutral structures are blocked in bullish/bearish regimes; directional regimes continue to use vertical credit spreads. All outputs remain research-only and read-only.

## Trade-log performance analytics

Upload a CSV trade log to view descriptive realized outcomes:
- Net P&L, win rate, gross profit/loss and profit factor.
- Strategy-type and New York entry-hour breakdowns, including sample size and profit factor.
- Total positive reported risk and net P&L divided by that reported risk.
- Maximum realized drawdown, calculated from cumulative P&L in close-time order (falling back to entry time when close time is unavailable).

The reported-risk ratio is **not** return on account equity, margin, or portfolio capital. It depends on the meaning and completeness of the export's `risk` field. Drawdown is based on the supplied trade records and does not account for intraday mark-to-market exposure, overlapping positions, fees not included in P&L, or unreported trades. Entry-hour groups with small samples are descriptive only and must not be used as standalone timing rules. None of these statistics forecasts future performance or creates trade signals.


## Candidate management reference

Each defined-risk candidate now includes a research-only management reference: a take-profit prompt at 50% of the estimated entry credit (the estimated close debit is 50% of the initial credit) and a time-exit reference of 16:00 America/New_York. These values are displayed for review only. They are not broker orders, guaranteed fills, or automated exits; refresh quotes and account for spreads, fees, slippage and expiration mechanics before making any independent decision. No numeric stop-loss is implied by this reference; the candidate maximum loss and invalidation notes remain separately visible.


## Manual paper-account testing

The dashboard includes a paper journal for defined-risk candidates. It does NOT connect to a broker or submit orders. To test with a broker's paper/simulation account:

1. Enable Public.com market data and wait for a fresh SPX quote, current same-day expiry, fresh/liquid option legs and a current sampled market regime. The initial regime read needs 20 locally sampled one-minute bars, so allow about 20 minutes of valid quote sampling after startup.
2. Review the candidate's complete option-leg symbols, expiry, displayed bid/ask, estimated credit, maximum loss, break-even, take-profit reference and time exit.
3. Independently enter the complete multi-leg position in the broker's PAPER/SIMULATION account only. Confirm the broker shows the intended legs, quantities, same-day expiry and defined maximum loss.
4. Enter the actual net credit fill, filled contract count and entry fees in ZDI's Paper-account test journal. Never substitute the estimated credit for the actual fill.
5. Manage and close the position manually in the paper account. After all legs are confirmed closed, enter the actual net debit to close and total fees in the journal.
6. Download the journal CSV after each session; upload it on the next session to continue the record.

The journal records the entry-time SPX spot, sampled regime, RSI, EMA and ATR context alongside each paper trade, then summarizes closed paper outcomes by regime and strategy. It calculates realized P&L as (actual entry credit minus actual exit debit) multiplied by contracts and 100, minus total fees. Open positions have no live mark-to-market, and the journal does not persist unless its CSV is downloaded. It does not model partial fills, legging risk, assignment/exercise, broker buying-power rules or live order routing. Paper fills may differ materially from real fills. Do not use live-account credentials or enable live execution; no execution integration exists in this MVP.


## GitHub-hosted full SPX 0DTE scan

Run the complete read-only scan without starting the local Streamlit dashboard:

1. Open **Actions → ZDI full SPX 0DTE scan → Run workflow**.
2. Keep the defaults: 21 minutes of sampling, 15-second polling, and a $500 maximum estimated loss per spread.
3. The hosted runner authenticates with the repository Actions secrets `PUBLIC_SECRET_KEY` and `PUBLIC_ACCOUNT_NUMBER`.
4. It samples Public SPX index quotes into local one-minute OHLC bars, requires at least 20 bars, retrieves today's SPXW chain, applies quote freshness/liquidity gates, evaluates the sampled regime's directional or neutral strategy family, and ranks up to five candidates.
5. Download the `zdi-full-spx-scan` artifact. It contains `scan_summary.json`, `ranked_candidates.csv`, `chain_diagnostics.csv`, and `sampled_spx_bars.csv`.

The workflow has a 30-minute timeout and is intended to be started during regular market hours. A new GitHub runner starts with no prior local tape history, so it must collect its own 20 one-minute bars (about 20–21 minutes). If Public quotes are stale, the same-day expiry is unavailable, or the tape is insufficient, the scan fails closed or returns WAIT. All outputs are research-only. No broker integration, orders, paper fills, or automatic exits are involved. GitHub-hosted execution does not make delayed/stale data live or establish a predictive edge.
