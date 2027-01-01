"""Tests for the incremental SPX Lambda collector."""
import json
import sys
from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import MagicMock

import pytest

import lambda_market_collector as collector
from lambda_market_collector import (
    CollectorError,
    _get_spot_quote,
    _market_status,
    _parse_time,
    _public_credentials,
)


def test_market_hours_use_new_york_weekdays():
    assert _market_status(datetime(2027, 1, 4, 15, 0, tzinfo=UTC)) == "COLLECTING"
    assert _market_status(datetime(2027, 1, 4, 13, 0, tzinfo=UTC)) == "OUTSIDE_MARKET_HOURS"
    assert _market_status(datetime(2027, 1, 2, 16, 0, tzinfo=UTC)) == "OUTSIDE_MARKET_HOURS"


def test_parse_time_requires_timezone():
    assert _parse_time("2027-01-04T15:00:00Z") == datetime(2027, 1, 4, 15, 0, tzinfo=UTC)
    assert _parse_time("2027-01-04T15:00:00") is None
    assert _parse_time("bad") is None


def test_credentials_read_from_ssm(monkeypatch):
    monkeypatch.setenv("ZDI_PUBLIC_SECRET_PARAMETER", "/test/secret")
    monkeypatch.setenv("ZDI_PUBLIC_ACCOUNT_PARAMETER", "/test/account")
    ssm = MagicMock()
    ssm.get_parameter.side_effect = [
        {"Parameter": {"Value": "secret"}}, {"Parameter": {"Value": "account"}}
    ]
    assert _public_credentials(ssm) == ("secret", "account")
    assert all(call.kwargs["WithDecryption"] for call in ssm.get_parameter.call_args_list)


def test_credentials_fail_closed():
    ssm = MagicMock()
    ssm.get_parameter.side_effect = RuntimeError("ParameterNotFound")
    with pytest.raises(CollectorError, match="SSM"):
        _public_credentials(ssm)


def test_quote_midpoint_and_timestamp(monkeypatch):
    now = datetime.now(UTC)
    responses = iter([
        {"accessToken": "temporary-token"},
        {"quotes": [{
            "instrument": {"symbol": "SPX"}, "outcome": "SUCCESS",
            "bid": "6999", "ask": "7001",
            "bidTimestamp": (now - timedelta(seconds=5)).isoformat(),
            "askTimestamp": (now - timedelta(seconds=4)).isoformat(),
        }]},
    ])
    monkeypatch.setattr(collector, "_request_json", lambda *args, **kwargs: next(responses))
    quote = _get_spot_quote("secret", "account")
    assert quote["price"] == 7000
    assert quote["price_source"] == "bid/ask midpoint"


def test_quote_rejects_stale_timestamp(monkeypatch):
    now = datetime.now(UTC)
    responses = iter([
        {"accessToken": "temporary-token"},
        {"quotes": [{
            "instrument": {"symbol": "SPX"}, "outcome": "SUCCESS",
            "last": "7000", "lastTimestamp": (now - timedelta(minutes=5)).isoformat(),
        }]},
    ])
    monkeypatch.setattr(collector, "_request_json", lambda *args, **kwargs: next(responses))
    with pytest.raises(CollectorError, match="stale"):
        _get_spot_quote("secret", "account")


class MissingS3Object(Exception):
    response: ClassVar[dict] = {"Error": {"Code": "NoSuchKey"}}


def _mock_aws(monkeypatch, s3):
    ssm = MagicMock()
    ssm.get_parameter.side_effect = [
        {"Parameter": {"Value": "secret"}}, {"Parameter": {"Value": "account"}}
    ]
    clients = {"ssm": ssm, "s3": s3}
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: clients[name]))
    return ssm


def test_lambda_first_sample_persists_and_waits(monkeypatch):
    now = datetime(2027, 1, 4, 15, 0, tzinfo=UTC)
    monkeypatch.setattr(collector, "_now", lambda: now)
    monkeypatch.setattr(collector, "_get_spot_quote", lambda *_: {
        "timestamp": now.isoformat(), "price": 7000.0, "quote_age_seconds": 2.0,
        "symbol": "SPX", "source": "Public.com",
    })
    s3 = MagicMock()
    s3.get_object.side_effect = MissingS3Object()
    _mock_aws(monkeypatch, s3)

    result = collector.lambda_handler({}, None)
    assert result["body"]["status"] == "WAIT_FOR_SAMPLE_WINDOW"
    assert result["body"]["sample_count"] == 1
    assert result["body"]["trading_enabled"] is False
    saved = json.loads(s3.put_object.call_args.kwargs["Body"])
    assert saved["samples"][0]["price"] == 7000.0
    assert s3.put_object.call_args.kwargs["ServerSideEncryption"] == "AES256"


def test_lambda_ready_only_after_21_samples_and_20_minutes(monkeypatch):
    now = datetime(2027, 1, 4, 15, 0, tzinfo=UTC)
    monkeypatch.setattr(collector, "_now", lambda: now)
    monkeypatch.setattr(collector, "_get_spot_quote", lambda *_: {
        "timestamp": now.isoformat(), "price": 7000.0, "quote_age_seconds": 2.0,
        "symbol": "SPX", "source": "Public.com",
    })
    existing = []
    for minute in range(20):
        stamp = now - timedelta(minutes=20 - minute)
        existing.append({
            "minute": stamp.replace(second=0, microsecond=0).isoformat(),
            "timestamp": stamp.isoformat(), "price": 6990.0 + minute,
            "quote_age_seconds": 1.0,
        })
    s3 = MagicMock()
    s3.get_object.return_value = {"Body": BytesIO(json.dumps({"samples": existing}).encode())}
    _mock_aws(monkeypatch, s3)

    result = collector.lambda_handler({}, None)
    assert result["body"]["status"] == "SAMPLE_WINDOW_READY"
    assert result["body"]["sample_count"] == 21
    assert result["body"]["sample_span_minutes"] == 20.0


def test_outside_market_hours_does_not_call_aws(monkeypatch):
    now = datetime(2027, 1, 2, 15, 0, tzinfo=UTC)
    monkeypatch.setattr(collector, "_now", lambda: now)
    result = collector.lambda_handler({}, None)
    assert result["body"]["status"] == "OUTSIDE_MARKET_HOURS"
