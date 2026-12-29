import httpx
import pytest
from zdi.public_data import PublicAPIError, PublicMarketDataClient

def client_for(handler):
    session = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api.public.com")
    return PublicMarketDataClient("secret", "account", http_client=session)

def test_chain_maps_calls_puts_and_greeks():
    def handler(request):
        if request.url.path.endswith("access-tokens"):
            return httpx.Response(200, json={"accessToken": "test-token"})
        assert request.headers["Authorization"] == "Bearer test-token"
        return httpx.Response(200, json={
            "calls": [{"instrument": {"symbol": "SPXW270101C06000000"}, "bid": "10.1", "ask": "10.3",
                "volume": 12, "openInterest": 50, "optionDetails": {"strikePrice": "6000",
                "greeks": {"delta": "0.5", "gamma": "0.02", "impliedVolatility": "0.2"}}}],
            "puts": [{"instrument": {"symbol": "SPXW270101P06000000"}, "bid": "9.1", "ask": "9.3",
                "volume": 8, "openInterest": 40, "optionDetails": {"strikePrice": "6000",
                "greeks": {"delta": "-0.5", "gamma": "0.02", "impliedVolatility": "0.21"}}}],
        })
    chain = client_for(handler).get_option_chain("2027-01-01")
    assert len(chain) == 2
    assert set(chain.option_type) == {"call", "put"}
    assert chain.source.eq("Public.com").all()

def test_expirations_are_sorted_and_use_index_instrument():
    def handler(request):
        if request.url.path.endswith("access-tokens"):
            return httpx.Response(200, json={"accessToken": "test-token"})
        assert request.url.path.endswith("option-expirations")
        return httpx.Response(200, json={"expirations": ["2027-01-01", "2026-12-30"]})
    assert client_for(handler).get_expirations() == ["2026-12-30", "2027-01-01"]

def test_missing_credentials_fails_closed(monkeypatch):
    monkeypatch.delenv("PUBLIC_SECRET_KEY", raising=False)
    monkeypatch.delenv("PUBLIC_ACCOUNT_ID", raising=False)
    with pytest.raises(PublicAPIError, match="PUBLIC_SECRET_KEY"):
        PublicMarketDataClient()
