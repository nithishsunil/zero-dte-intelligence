# ZDI AWS automated Alpaca Paper risk guardian

## Scope and deployment status

This branch adds an independently testable emergency-risk component. It is **not deployed** and is not yet connected to the AWS Lambda collector, EventBridge, or the scheduled strategy engine. The existing Lambda remains read-only. Alpaca access remains pinned to `https://paper-api.alpaca.markets`; there is no live endpoint configuration.

## Emergency policy

- Automated Paper entries remain subject to the existing one-contract, one-order-per-day, one-open-SPX-position, score, quote-age, entry-window, account-level, and per-strategy defined-risk gates.
- A position emergency is triggered when the combined unrealized P&L of quantity-reconciled ZDI legs reaches 80% of their recorded maximum-loss estimate.
- A daily-loss trigger is available only when trusted daily P&L and a positive configured daily-loss limit are supplied. The AWS integration must not guess this limit.
- A kill switch requests cancellation of ZDI pending orders and liquidation of ZDI-managed SPXW positions.
- The S3 lockout object is written before broker cancellation/liquidation. Entry checks must call `entry_allowed`; missing, malformed, or inaccessible state blocks entries.
- Lockout requires explicit operator review to clear. It must never clear automatically at midnight or after a successful close.

## Position ownership and liquidation

Alpaca reports account positions aggregated by option symbol. Its single-symbol close endpoint cannot distinguish manual contracts from ZDI contracts held in the same symbol. Therefore the ledger must contain exact SPXW legs, each leg's long/short side and filled quantity, plus the ZDI client order ID, strategy, and positive maximum-loss estimate.

Before any close request, the guardian requires the broker's aggregate quantity and side for every live managed symbol to match the ledger exactly. Any mismatch, duplicate symbol across ledger trades, missing quantity, or unavailable P&L fails closed. This prevents the guardian from closing a symbol when its aggregate position may include manually held contracts. It does not make the broker close atomic; fast fills and concurrent manual activity can still change positions between reconciliation and liquidation.

The guardian cancels ZDI pending orders, verifies they are no longer open, refreshes positions, and submits single-leg close requests with short legs first and protective long legs second. It then re-reads positions. Any cancellation, close, or verification uncertainty leaves the persistent entry lockout in place. A close request is not proof of a fill; only the subsequent broker position reconciliation can establish that the managed symbol is flat.

## Required lockout initialization

Before any entry path or guardian is enabled, create the private S3 object `s3://zdinithish/zdi/risk/entry-lockout.json` with this initial content:

```json
{"locked":false}
```

Do this only after confirming the bucket and key. The code intentionally treats a missing object as unsafe; it does not assume that a first-time or deleted lockout means trading is unlocked. Never delete the object to clear a lockout. Clearing requires an explicit reviewed update to `locked:false` after operator reconciliation.

## AWS integration still required

Before any automated AWS Paper order can run, implement and test:

1. A durable S3 trade ledger written after each accepted/filled ZDI order, including broker order ID, client order ID, strategy, exact legs, per-leg filled quantity and side, max-loss estimate, and fill details. Update it after every partial fill, cancellation, close, and reconciliation.
2. A separate scheduled guardian Lambda that reads the ledger, reconciles Alpaca orders/positions, evaluates position P&L and the configured daily loss limit, and writes audit events.
3. A persistent entry-lockout check in the order-submission path. If S3 state is missing, malformed, locked, or unavailable, block entries.
4. A daily P&L source reconciled from broker activity/account data. Do not use a guessed equity delta.
5. Alert delivery for trigger, cancellation, close request, residual exposure, and lockout.
6. IAM least-privilege permissions and deployment workflow for the guardian Lambda. Do not reuse the read-only collector's permissions without review.
7. Paper-only integration tests and a dry-run phase before any scheduler is enabled.

## Alpaca Paper API operations

- Cancel a specific order: `DELETE /v2/orders/{order_id}`
- Close a specific option position: `DELETE /v2/positions/{symbol}`
- Reconcile open orders and positions after every action.

No automated exit is guaranteed to execute at a desired price. Emergency liquidation can realize slippage, and losses can exceed the planned risk estimate in fast or illiquid markets.
