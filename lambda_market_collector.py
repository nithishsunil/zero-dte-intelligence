"""Incremental, read-only SPX spot collector for AWS Lambda."""
from __future__ import annotations
import json, os, urllib.error, urllib.request
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

PUBLIC_BASE_URL = "https://api.public.com"
ET = ZoneInfo("America/New_York")
MAX_QUOTE_AGE_SECONDS = 120
WINDOW_MINUTES = 20
MIN_SAMPLES = 21

class CollectorError(RuntimeError):
    """Fail-closed market-data collection error."""

def _now():
    return datetime.now(UTC)

def _request_json(path, payload, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(PUBLIC_BASE_URL + path, data=json.dumps(payload).encode(),
                                     headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode())
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise CollectorError(f"Public.com request failed: {type(exc).__name__}") from exc

def _public_credentials(ssm):
    secret_path = os.getenv("ZDI_PUBLIC_SECRET_PARAMETER", "/zdi/public/secret-key")
    account_path = os.getenv("ZDI_PUBLIC_ACCOUNT_PARAMETER", "/zdi/public/account-number")
    try:
        secret = ssm.get_parameter(Name=secret_path, WithDecryption=True)["Parameter"]["Value"]
        account = ssm.get_parameter(Name=account_path, WithDecryption=True)["Parameter"]["Value"]
    except Exception as exc:
        raise CollectorError("Public.com credentials unavailable from SSM Parameter Store.") from exc
    if not secret or not account:
        raise CollectorError("Public.com credentials are empty.")
    return secret, account

def _number(value):
    try:
        number = float(value)
        return number if number == number else None
    except (TypeError, ValueError):
        return None

def _parse_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo else None
    except ValueError:
        return None

def _get_spot_quote(secret, account):
    auth = _request_json("/userapiauthservice/personal/access-tokens",
                         {"validityInMinutes": 60, "secret": secret})
    token = auth.get("accessToken")
    if not token:
        raise CollectorError("Public.com authentication returned no access token.")
    result = _request_json(f"/userapigateway/marketdata/{account}/quotes",
                           {"instruments": [{"symbol": "SPX", "type": "INDEX"}]}, token)
    quote = next((item for item in result.get("quotes", [])
                  if (item.get("instrument") or {}).get("symbol", "").upper() == "SPX"), None)
    if not quote or quote.get("outcome") not in (None, "SUCCESS"):
        raise CollectorError("Public.com returned no successful SPX index quote.")
    bid, ask, last = (_number(quote.get(key)) for key in ("bid", "ask", "last"))
    if bid is not None and ask is not None and bid > 0 and ask >= bid:
        price, source = (bid + ask) / 2, "bid/ask midpoint"
    elif last is not None and last > 0:
        price, source = last, "last"
    else:
        raise CollectorError("Public.com SPX quote has no usable price.")
    bid_time, ask_time = _parse_time(quote.get("bidTimestamp")), _parse_time(quote.get("askTimestamp"))
    timestamp = min(bid_time, ask_time) if bid_time and ask_time else _parse_time(quote.get("lastTimestamp"))
    if timestamp is None:
        raise CollectorError("Public.com SPX quote timestamp is missing.")
    age = (_now() - timestamp).total_seconds()
    if age < 0 or age > MAX_QUOTE_AGE_SECONDS:
        raise CollectorError(f"SPX quote is stale or future-dated ({age:.1f}s).")
    return {"symbol": "SPX", "price": round(float(price), 4), "price_source": source,
            "timestamp": timestamp.isoformat(), "quote_age_seconds": round(age, 2),
            "source": "Public.com"}

def _market_status(now):
    local = now.astimezone(ET)
    start = local.replace(hour=9, minute=30, second=0, microsecond=0)
    end = local.replace(hour=16, minute=0, second=0, microsecond=0)
    return "COLLECTING" if local.weekday() < 5 and start <= local < end else "OUTSIDE_MARKET_HOURS"

def _load_state(s3, bucket, key):
    try:
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read().decode()
        data = json.loads(body)
        return data.get("samples", []) if isinstance(data.get("samples"), list) else []
    except Exception as exc:
        code = getattr(exc, "response", {}).get("Error", {}).get("Code")
        if code in {"NoSuchKey", "404", "NotFound"} or isinstance(exc, KeyError):
            return []
        raise CollectorError("Unable to read existing SPX sample state from S3.") from exc

def lambda_handler(event, context):
    now = _now()
    if _market_status(now) != "COLLECTING":
        return {"statusCode": 200, "body": {"status": "OUTSIDE_MARKET_HOURS",
                "timestamp": now.isoformat(), "trading_enabled": False}}
    bucket = os.getenv("ZDI_STATE_BUCKET", "zdinithish")
    import boto3  # Available in the managed AWS Lambda Python runtime.\n    ssm, s3 = boto3.client("ssm"), boto3.client("s3")
    secret, account = _public_credentials(ssm)
    quote = _get_spot_quote(secret, account)
    date_key = now.astimezone(ET).date().isoformat()
    state_key = f"zdi/market-data/spot-samples/{date_key}.json"
    samples = _load_state(s3, bucket, state_key)
    sample_time = _parse_time(quote["timestamp"])
    minute = sample_time.replace(second=0, microsecond=0).isoformat()
    if not any(row.get("minute") == minute for row in samples):
        samples.append({"minute": minute, "timestamp": quote["timestamp"], "price": quote["price"],
                        "quote_age_seconds": quote["quote_age_seconds"]})
    cutoff = now - timedelta(minutes=WINDOW_MINUTES + 2)
    samples = [row for row in samples if (stamp := _parse_time(row.get("timestamp"))) and stamp >= cutoff]
    samples.sort(key=lambda row: row["timestamp"])
    samples = samples[-MIN_SAMPLES:]
    span = 0.0
    if len(samples) >= 2:
        span = (_parse_time(samples[-1]["timestamp"]) - _parse_time(samples[0]["timestamp"])).total_seconds() / 60
    ready = len(samples) >= MIN_SAMPLES and span >= WINDOW_MINUTES
    status = "SAMPLE_WINDOW_READY" if ready else "WAIT_FOR_SAMPLE_WINDOW"
    state = {"symbol": "SPX", "updated_at": now.isoformat(), "window_minutes_required": WINDOW_MINUTES,
             "minimum_samples_required": MIN_SAMPLES, "sample_count": len(samples),
             "sample_span_minutes": round(span, 2), "status": status,
             "trading_enabled": False, "samples": samples}
    s3.put_object(Bucket=bucket, Key=state_key, Body=json.dumps(state, separators=(",", ":")).encode(),
                  ContentType="application/json", ServerSideEncryption="AES256")
    return {"statusCode": 200, "body": {"status": status, "timestamp": now.isoformat(),
            "latest_spx": quote, "sample_count": len(samples), "sample_span_minutes": round(span, 2),
            "required_samples": MIN_SAMPLES, "required_span_minutes": WINDOW_MINUTES,
            "s3_key": state_key, "trading_enabled": False}}
