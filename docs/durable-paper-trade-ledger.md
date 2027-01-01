# Durable Paper trade ledger

The S3 ledger stores one object per deterministic ZDI `client_order_id` under
`zdi/trades/`. An order intent contains the strategy, estimated maximum loss,
quantity, and exact SPXW legs before Alpaca submission. The broker response is
then attached to the same record. The execution path now requires the S3 client and
bucket, persists intent before the Alpaca POST, and records the returned broker
state before reporting submission success.

## Safety properties

- S3 intent persistence is mandatory before order submission; write failure blocks entry.
- The S3 object is created with `IfNoneMatch="*"`; duplicate IDs are rejected.
- A process interruption after broker acceptance leaves a durable intent that can
  be reconciled by `client_order_id`.
- Ledger reads fail closed on malformed objects, missing IDs, incomplete
  pagination, or S3 access errors.
- The execution path is wired to require the ledger before the Alpaca POST.
  Missing ledger access, duplicate intent, or an existing broker order blocks a
  new submission. If the broker accepts an order but the response cannot be
  persisted, the run fails and requires reconciliation by client order ID.
- The ledger is not yet integrated with the emergency guardian. Do not enable
  `ZDI_AUTO_EXECUTION_ENABLED` until broker timeout/partial-fill reconciliation,
  guardian ownership checks, lockout coordination, and end-to-end tests are complete.

## Important limitation

This is an intent ledger, not proof of a fill. Alpaca's broker order and position
state must be reconciled against the stored intent. Partial fills, canceled
orders, rejected orders, and broker/API timeouts need explicit reconciliation
before emergency liquidation can be considered safe. A symbol with ambiguous
manual ownership must never be closed automatically.
