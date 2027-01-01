# AWS incremental SPX collector setup

The collector uses the existing Lambda execution role and the existing private S3 bucket. It does not use Alpaca and cannot submit orders.

## Before deploying

In AWS Console, region **us-west-2**:

1. Open **Systems Manager → Parameter Store → Create parameter**.
2. Create `/zdi/public/secret-key` as **SecureString**. Paste the Public.com API secret directly into the AWS value field; never put it in GitHub or chat.
3. Create `/zdi/public/account-number` as **SecureString**. Paste the Public.com account number.
4. For both parameters, use the AWS managed `alias/aws/ssm` key (do not create a customer-managed KMS key).

## Lambda execution-role permission

Open **IAM → Roles → zdi-market-monitor-role-6x3jbz84 → Add permissions → Create inline policy → JSON** and add this policy. Save it as `ZDIReadPublicParameters`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ReadZDIPublicMarketDataParameters",
      "Effect": "Allow",
      "Action": ["ssm:GetParameter"],
      "Resource": [
        "arn:aws:ssm:us-west-2:355238284200:parameter/zdi/public/secret-key",
        "arn:aws:ssm:us-west-2:355238284200:parameter/zdi/public/account-number"
      ]
    }
  ]
}
```

The role already has the S3 read/write permission for `arn:aws:s3:::zdinithish/zdi/*`. No extra S3 permission is needed.

## Deploy

After this branch is merged to `main`, open **GitHub → Actions → Deploy ZDI incremental SPX collector (AWS OIDC) → Run workflow** and run it against `main`.

The workflow updates code only. It retains the current Lambda handler setting `lambda_function.lambda_handler`, runtime, timeout, memory, role, and environment configuration. The new shim forwards to the incremental collector.

## Expected first test

Invoke `zdi-market-monitor` manually during US market hours on a trading weekday. The first successful invocation should return:

- `WAIT_FOR_SAMPLE_WINDOW`
- `sample_count: 1` (or the current count if samples already exist)
- `trading_enabled: false`
- an S3 key under `zdi/market-data/spot-samples/`

Each later invocation adds at most one sample per minute. The collector reports `SAMPLE_WINDOW_READY` only after at least 21 distinct minute samples span at least 20 minutes. No EventBridge schedule is created by this change.

Outside regular US market hours, it returns `OUTSIDE_MARKET_HOURS` without calling Public.com.

## Safety

This collector is read-only. It only calls Public.com authentication and SPX index-quote endpoints, reads two SSM parameters, and writes its sample state to private S3. It contains no Alpaca client, option-chain request, or order-submission code. Trading remains disabled.
