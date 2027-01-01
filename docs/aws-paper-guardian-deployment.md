# ZDI Paper guardian AWS deployment

**Preparation only.** This document and the deployment workflow do not create AWS
resources, deploy the Lambda, seed the lockout object, or create a schedule.

## 1. Store Alpaca Paper credentials in SSM

In AWS Systems Manager Parameter Store, region `us-west-2`, create two
**Standard SecureString** parameters using the existing Alpaca Paper credentials:

- `/zdi/alpaca/paper-key`
- `/zdi/alpaca/paper-secret`

Do not put these values in source code or commit them. The Lambda reads environment
credentials if explicitly provided; otherwise it reads these two SSM parameters
with decryption.

## 2. Create the guardian execution role

Create an IAM role trusted by `lambda.amazonaws.com`, for the function
`zdi-paper-guardian`. Attach the standard Lambda basic execution policy for
CloudWatch Logs, plus this narrowly scoped inline policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ListOnlyZDITradeLedger",
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::zdinithish",
      "Condition": {
        "StringLike": {
          "s3:prefix": ["zdi/trades/*"]
        }
      }
    },
    {
      "Sid": "ReadWriteOnlyZDIState",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject"],
      "Resource": [
        "arn:aws:s3:::zdinithish/zdi/trades/*",
        "arn:aws:s3:::zdinithish/zdi/risk/entry-lockout.json",
        "arn:aws:s3:::zdinithish/zdi/locks/paper-execution.json"
      ]
    },
    {
      "Sid": "ReleaseOnlyPaperExecutionMutex",
      "Effect": "Allow",
      "Action": "s3:DeleteObject",
      "Resource": "arn:aws:s3:::zdinithish/zdi/locks/paper-execution.json"
    },
    {
      "Sid": "ReadOnlyAlpacaPaperParameters",
      "Effect": "Allow",
      "Action": "ssm:GetParameter",
      "Resource": [
        "arn:aws:ssm:us-west-2:355238284200:parameter/zdi/alpaca/paper-key",
        "arn:aws:ssm:us-west-2:355238284200:parameter/zdi/alpaca/paper-secret"
      ]
    }
  ]
}
```

If SecureString uses a customer-managed KMS key, add only the required
`kms:Decrypt` permission on that exact key. Do not grant broad SSM, S3, or KMS
access.

The GitHub Actions scan runner needs its own least-privilege S3 permissions for
the trade ledger, lockout object, and shared execution mutex. Do not broaden the
existing Lambda deployment role to provide runtime state access.

## 3. Create the Lambda once

Create `zdi-paper-guardian` in `us-west-2` with:

- Runtime: Python 3.12
- Architecture: arm64
- Handler: `lambda_paper_guardian.lambda_handler`
- Memory: 512 MB
- Timeout: 60 seconds
- Execution role: the guardian role from step 2

Set environment variables:

- `ZDI_STATE_BUCKET=zdinithish`
- `ZDI_PAPER_ACCOUNT_DEDICATED=true` only after confirming this Paper account is dedicated to ZDI and has no manual SPXW positions or orders
- `ZDI_EMERGENCY_LOSS_FRACTION=0.80`
- Leave `ZDI_DAILY_LOSS_LIMIT` unset until the daily-loss threshold is explicitly chosen

The account-dedication flag is also required by the GitHub Actions scan runner.
The guardian closes only ZDI-ledger-owned SPXW positions. A shared account with
manual SPXW exposure is not safe because the broker position endpoint does not
identify which order created an aggregate position.

## 4. Permit code-only deployment

The existing GitHub OIDC role is
`arn:aws:iam::355238284200:role/ZDI-Lambda-Deployment`. Add this statement to
its policy; retain the existing trust relationship and all other restrictions:

```json
{
  "Effect": "Allow",
  "Action": ["lambda:GetFunction", "lambda:UpdateFunctionCode"],
  "Resource": "arn:aws:lambda:us-west-2:355238284200:function:zdi-paper-guardian"
}
```

Before enabling deployment, create the repository Actions variable
`ZDI_PAPER_GUARDIAN_DEPLOYMENT_ENABLED=true`. The workflow job is skipped unless
that variable is explicitly true, so merging code alone cannot deploy the Lambda.

The `.github/workflows/deploy-paper-guardian.yml` workflow uses GitHub OIDC,
packages the handler and required Python modules, and updates code only when the
function already exists. It never creates the function, changes its configuration,
or changes IAM permissions. If the function is absent, deployment is skipped with
a warning.

## 5. Keep automation disabled until final gates pass

Do **not** create an EventBridge schedule yet. Before unattended Paper entries:

- Complete broker-level tests for partial fills and cancel/fill races.
- Configure and verify the daily-loss limit, if enabled.
- Configure alert delivery and verify alarms.
- Review stale-mutex recovery and least-privilege IAM.
- Seed `zdi/risk/entry-lockout.json` as explicitly unlocked only after checking
  the Paper account has no ZDI positions or open orders.
- Run a staged Paper dry-run and review the results.

Automatic Paper entries remain paused by default. No live-trading route is present.
