# ZeroDTE Intelligence (ZDI)

Standalone SPX/SPXW 0DTE analytics. This repository has **no ScanGrok dependency**.

## Public.com live market data

The dashboard includes a read-only SPX index-options connector:
- Discover available SPX expirations.
- Retrieve calls and puts, OSI symbols, bid/ask, volume, open interest, and chain Greeks.
- Retain provider bid/ask timestamps and display quote age when timestamps are available.
- Fetch only on user request; short-lived cache prevents unnecessary repeat requests.
- No order placement, portfolio access, or broker execution code is included.

Set these server-side environment secrets (never commit them):
- `PUBLIC_SECRET_KEY`: Public API secret key.
- `PUBLIC_ACCOUNT_ID`: account ID returned by Public Get Accounts.

The connector exchanges the secret for a short-lived access token server-side. Public documents its option-expiration and option-chain endpoints as supporting INDEX instruments. Confirm your account has the marketdata scope and SPX index-options entitlement.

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
- The discussed $5,000 capital budget and $2,000 daily-loss limit are provisional research inputs, not active execution controls.
