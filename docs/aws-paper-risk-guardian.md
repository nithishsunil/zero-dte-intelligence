# ZDI AWS automated Alpaca Paper risk guardian

## Scope and deployment status

This branch adds the first independently testable emergency-risk component. It is **not deployed** and is not yet connected to the AWS Lambda collector, EventBridge, or the scheduled strategy engine. The existing Lambda remains read-only. Alpaca access remains pinned in code to `https://paper-api.alpaca.markets`; there is no live endpoint configuration.

## Emergency policy

- Automated paper entries remain subject to the existing one-contract, one-order-per-day, one-open-SPX-position, score, quote-age, entry-window, account-level, and per-strategy defined-risk gates.
- A position emergency is triggered when the ledger-attributed SPXW position's combined unrealized P&L reaches 80% of its recorded maximum-loss estimate.
- A daily-loss trigger is available only when a trusted daily P&L value and a positive configured daily loss limit are both supplied. The AWS integration must not guess this limit.
- A kill-switch trigger immediately requests cancellation of ZDI pending orders and liquidation of ZDI-managed SPXW positions.
- The S3 lockout object is written before broker cancellation/liquidation. Entry checks must call `entry_allowed`; an S3 read failure must block entries.
- Lockout requires explicit operator review to clear. It must never clear automatically at midnight or after a successful close.

## Ownership and liquidation safety

The guardian only touches symbols recorded in a durable ZDI trade ledger with a `zdi-` client order ID, exact SPXW OSI symbols, strategy, and positive maximum-loss estimate. It must never liquidate unrelated account positions.

Alpaca's close-position endpoint is single-symbol. Therefore the guardian cancels ZDI pending orders, verifies they are no longer open, refreshes positions, and submits single-leg close requests with short positions first and protective long positions second. It then re-reads positions. Any cancellation, close, or verification uncertainty leaves the persistent entry lockout in place.

A sequence of single-leg liquidation requests is not atomic. It can leave temporary or residual exposure, and broker/API failure can prevent a close. The guardian reports pending/failed states rather than claiming a position is closed without broker verification.

## AWS integration still required

Before any automated AWS paper order can run, implement and test:

1. A durable S3 trade ledger written after each accepted/filled ZDI order, including broker order ID, client order ID, strategy, exact symbols, quantity, max-loss estimate, and fill details.
2. A separate scheduled guardian Lambda that reads the ledger, reconciles Alpaca orders/positions, evaluates position P&L and the configured daily loss limit, and writes audit events.
3. A persistent entry-lockout check in the order-submission path. If S3 state is missing unexpectedly, malformed, or unavailable, block entries.
4. A daily P&L source reconciled from broker activity/account data. Do not use a guessed equity delta.
5. Alert delivery for trigger, cancellation, close request, residual exposure, and lockout.
6. IAM least-privilege permissions and deployment workflow for the guardian Lambda. Do not reuse the read-only collector's permissions without review.
7. Paper-only integration tests and a dry-run phase before any scheduler is enabled.

## Alpaca Paper API operations

- Cancel a specific order: `DELETE /v2/orders/{order_id}`
- Close a specific option position: `DELETE /v2/positions/{symbol}`
- Reconcile open orders and positions after every action.

No automated exits are guaranteed to execute at a desired price. Emergency liquidation can realize slippage and losses can exceed the planned risk estimate in fast or illiquid markets.
