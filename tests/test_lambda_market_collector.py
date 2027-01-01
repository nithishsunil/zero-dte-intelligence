"""Tests for the incremental SPX Lambda collector."""
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
import pytest
import lambda_market_collector as collector
from lambda_market_collector import CollectorError, _get_spot_quote, _market_status, _parse_time, _public_credentials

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
    ssm.get_parameter.side_effect = [{"Parameter": {"Value": "secret"}}, {"Parameter": {"Value": "account"}}]
    assert _public_credentials(ssm) == ("secret", "account")
    assert all(call.kwargs["WithDecryption"] for call in ssm.get_parameter.call_args_list)

def test_credentials_fail_closed():
    with pytest.raises(CollectorError, match="SSM"):
        _public_credentials(MagicMock())

def test_quote_midpoint_and_timestamp(monkeypatch):
    now = datetime.now(UTC)
    responses = iter([{"accessToken": "temporary-token"}, {"quotes": [{
        "instrument": {"symbol": "SPX"}, "outcome": "SUCCESS", "bid": "6999", "ask": "7001",
        "bidTimestamp": (now - timedelta(seconds=5)).isoformat(),
        "askTimestamp": (now - timedelta(seconds=4)).isoformat()}]}])
    monkeypatch.setattr(collector, "_request_json", lambda *args, **kwargs: next(responses))
    quote = _get_spot_quote("secret", "account")
    assert quote["price"] == 7000
    assert quote["price_source"] == "bid/ask midpoint"

def test_quote_rejects_stale_timestamp(monkeypatch):
    now = datetime.now(UTC)
    responses = iter([{"accessToken": "temporary-token"}, {"quotes": [{
        "instrument": {"symbol": "SPX"}, "outcome": "SUCCESS", "last": "7000",
        "lastTimestamp": (now - timedelta(minutes=5)).isoformat()}]}])
    monkeypatch.setattr(collector, "_request_json", lambda *args, **kwargs: next(responses))
    with pytest.raises(CollectorError, match="stale"):
        _get_spot_quote("secret", "account")
