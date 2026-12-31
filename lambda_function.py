"""Minimal ZDI Lambda deployment smoke test.

This intentionally does not call Public.com or Alpaca. It verifies that the
GitHub OIDC deployment can update the existing Lambda and that the Lambda
execution role can write to the private ZDI S3 state prefix.
"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime

import boto3


def lambda_handler(event, context):
    bucket = os.getenv("ZDI_STATE_BUCKET", "zdinithish")
    timestamp = datetime.now(UTC).isoformat()
    result = {
        "status": "ZDI_LAMBDA_DEPLOYMENT_OK",
        "timestamp": timestamp,
        "function_name": getattr(context, "function_name", "zdi-market-monitor"),
        "execution_mode": "READ_ONLY_SMOKE_TEST",
        "trading_enabled": False,
    }
    key = "zdi/health/lambda-smoke.json"
    boto3.client("s3").put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps(result, indent=2).encode("utf-8"),
        ContentType="application/json",
        ServerSideEncryption="AES256",
    )
    return {"statusCode": 200, "body": result, "s3_key": key}
