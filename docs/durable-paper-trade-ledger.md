# Durable Paper trade ledger

The S3 ledger stores one object per deterministic ZDI `client_order_id` under
`zdi/trades/`. An order intent contains the strategy, estimated maximum loss,
quantity, and exact SPXW legs before Alpaca submission. The broker response is
then attached to the same record. The execution path now requires the S3 client and
bucket, persists intent before the Alpaca POST, and records the returned broker
state before reporting submission success.

## Safety properties

- S3 intent persistence is mandatory before order submission; write failure blocks entry.
- New S3 intent objects use `IfNoneMatch="*"`; duplicate IDs are rejected.
- Broker lifecycle and verified-close updates use S3 ETag `IfMatch` compare-and-swap. A concurrent write causes a fail-closed error rather than overwriting newer state.
- The scan runner and guardian share a non-expiring S3 execution mutex at `zdi/locks/paper-execution.json`; a second process cannot enter the critical section while the first owns it.
- The mutex is released only after verifying its owner token and ETag. If a process crashes or release cannot be verified, the lock remains and requires manual operator review/removal after broker state is checked.
- A process interruption after broker acceptance leaves a durable intent that can
  be reconciled by `client_order_id`.
- Ledger reads fail closed on malformed objects, missing IDs, incomplete
  pagination, or S3 access errors.
- The execution path is wired to require the ledger before the Alpaca POST.
  Missing ledger access, duplicate intent, or an existing broker order blocks a
  new submission. If the broker accepts an order but the response cannot be
  persisted, the run fails and requires reconciliation by client order ID.
- The ledger now exposes a guardian projection based only on broker-reported filled
  combo quantities; per-leg fill quantities must reconcile exactly. Unfilled intents
  are not treated as positions, and partial-fill maximum loss is scaled by filled
  quantity.
- `lambda_paper_guardian.py` is a separate Paper-only Lambda entrypoint. It first
  reconciles unresolved broker orders by deterministic client ID, persists lockout
  on unresolved or invalid ledger state, then evaluates the emergency guardian.
- Optional `ZDI_DAILY_LOSS_LIMIT` uses Alpaca's account-wide daily P&L (`equity - last_equity`); it is disabled unless a positive limit is explicitly configured. The limit is account-wide, while emergency liquidation remains restricted to ZDI-managed SPXW positions.
- The guardian Lambda reads `AL_PAPER_KEY`/`AL_PAPER_SECRET` from environment when present, otherwise from SSM SecureString parameters `/zdi/alpaca/paper-key` and `/zdi/alpaca/paper-secret`; its future role needs `ssm:GetParameter` on only those two parameter ARNs.
- Both Paper entries and the guardian require `ZDI_PAPER_ACCOUNT_DEDICATED=true`. Set it only after confirming the Alpaca Paper account has no manual SPXW positions or orders; same-symbol/side/quantity overlap cannot be distinguished from ZDI ownership by the positions API.
- This handler is code only: it is not deployed or scheduled. Its future least-privilege
  role needs S3 ListBucket restricted to prefix `zdi/trades/*`; GetObject/PutObject
  only for `zdi/trades/*`, `zdi/risk/entry-lockout.json`, and
  `zdi/locks/paper-execution.json`; and DeleteObject only for the execution-lock
  key. It also needs ssm:GetParameter only on the two Alpaca parameter ARNs and
  CloudWatch Logs permissions. The scan runner needs separate state-prefix and
  lock-key permissions; the existing deployment role must not be broadened blindly.
  The lockout object must already exist and be explicitly unlocked before normal
  guardian checks. The daily P&L source is implemented but no daily-loss trigger is
  active until a positive `ZDI_DAILY_LOSS_LIMIT` is explicitly configured.
- The scan runner requires an existing `zdi/risk/entry-lockout.json` object with
  `{"locked":false}`; missing or malformed state blocks entries. Seed this object
  manually only after reviewing the Paper account and confirming no ZDI positions
  or orders exist. Emergency lockout writes `{"locked":true,...}` and must only be
  cleared after explicit operator review.
- Do not enable `ZDI_AUTO_EXECUTION_ENABLED` until alerting, least-privilege IAM,
  stale-lock recovery, explicit daily-loss limit configuration, and Paper integration
  tests (including partial multi-leg fills and cancel/fill races) are complete.

## Verified close lifecycle

After the guardian has independently confirmed that no SPXW positions remain, the Lambda marks filled/partially filled ledger records `CLOSED`. Closed records are excluded from subsequent guardian ownership projections, and stale broker responses cannot reopen them. If the broker-flat verification succeeds but the S3 lifecycle update fails, the Lambda persists/retains an entry lockout and reports a ledger-persistence failure.

## Important limitation

This is an intent ledger, not proof of a fill. Alpaca's broker order and position
state must be reconciled against the stored intent. Partial fills, canceled
orders, rejected orders, and broker/API timeouts need explicit reconciliation
before emergency liquidation can be considered safe. A symbol with ambiguous
manual ownership must never be closed automatically.

ETag compare-and-swap protects updates to an individual ledger object from lost
writes. The shared non-expiring S3 execution mutex serializes the scan and guardian
critical sections, preventing concurrent order-intent creation and broker actions.
The mutex and its failure/recovery paths have unit coverage; broker-level Paper
integration race tests remain required before unattended use.


## Guardian and lifecycle boundaries

The guardian refuses to liquidate an untracked SPXW symbol or a broker position
whose aggregate side/quantity differs from the durable ledger. It cancels only
orders with a ZDI client ID, submits short-leg buybacks first, verifies those shorts are flat, and only then closes long protective legs.
Any untracked SPXW open order also blocks emergency liquidation, because it could fill after ZDI closes its own positions. Non-SPXW orders and positions are left untouched.
Broker-confirmed pending or partially filled ZDI orders are placed under entry
lockout, then cancelled by the guardian; any confirmed partial position is
emergency-closed and verified flat. An intent missing from the broker lookup is
classified as ambiguous and is never assumed safe or automatically resubmitted.
After cancellation, every visible position must match the ledger's broker side
and quantity. If some legs are missing but at least one managed leg remains, the
guardian closes the visible residual legs; if no positions are visible despite a
filled ledger, it keeps the lockout active rather than marking the trade closed.
This is not atomic: a broker may partially fill or reject a close request.
The close-position API accepts the contract symbol and optional quantity/percentage, but this client supplies no limit price; Alpaca controls the generated liquidation order. Paper fills can therefore differ from the last quote, and the same behavior would require explicit review before any live use.

Verified close/flat state is now persisted with conditional ETag updates. The
shared scan/guardian mutex is implemented. Alerting, least-privilege IAM,
documented stale-lock recovery, and Paper integration race tests remain required.
Until those gates pass, the guardian must not be scheduled for unattended use.
