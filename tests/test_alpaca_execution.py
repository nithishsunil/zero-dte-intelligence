from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from zdi.alpaca_execution import (
    PAPER_API_URL,
    AlpacaExecutionError,
    AlpacaPaperClient,
    build_order_payload,
    calculate_daily_pnl,
    execute_qualifying_candidates,
    load_alpaca_credentials,
    paper_account_dedicated_to_zdi,
    paper_guardian_ready,
    verify_paper_account,
)
from zdi.paper_risk_guardian import entry_allowed, execute_emergency_response
from zdi.trade_ledger import (
    load_guardian_managed_trades,
    mark_guardian_trades_closed,
    record_order_intent,
)

ET = ZoneInfo("America/New_York")
EXPIRY = "2026-12-31"


class LedgerBody:
    def __init__(self, value):
        self.value = value

    def read(self):
        return self.value


class FakeLedgerS3:
    def __init__(self):
        self.objects = {}

    def get_object(self, *, Bucket, Key):
        from botocore.exceptions import ClientError
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "missing"}}, "GetObject")
        return {"Body": LedgerBody(self.objects[Key]), "ETag": '"fake-etag"'}

    def put_object(self, *, Bucket, Key, Body, **kwargs):
        if kwargs.get("IfNoneMatch") == "*" and Key in self.objects:
            raise RuntimeError("PreconditionFailed")
        self.objects[Key] = Body

    def list_objects_v2(self, *, Bucket, Prefix, **kwargs):
        return {
            "Contents": [{"Key": key} for key in self.objects if key.startswith(Prefix)],
            "IsTruncated": False,
        }


class FakeAlpaca:
    def __init__(self, *, level=3, positions=None, open_orders=None, day_orders=None, existing=None):
        self.account = {
            "status": "ACTIVE",
            "trading_blocked": False,
            "account_blocked": False,
            "trade_suspended_by_user": False,
            "options_trading_level": level,
            "options_buying_power": "100000",
        }
        self.positions = positions or []
        self.open_orders = open_orders or []
        self.day_orders = day_orders or []
        self.existing = existing
        self.submitted = []
        self.contract_calls = []

    def get_account(self):
        return self.account

    def get_positions(self):
        return self.positions

    def get_orders(self, *, status, after=None):
        return self.open_orders if status == "open" else self.day_orders

    def get_contract(self, symbol):
        self.contract_calls.append(symbol)
        return {"symbol": symbol, "status": "active"}

    def get_order_by_client_id(self, client_order_id):
        return self.existing

    def submit_order(self, payload):
        self.submitted.append(payload)
        return {
            "id": "paper-order-123",
            "status": "accepted",
            "client_order_id": payload["client_order_id"],
            "qty": payload["qty"],
            "limit_price": payload["limit_price"],
        }


def vertical_candidate(score=88):
    return {
        "strategy": "BULL PUT CREDIT SPREAD",
        "expiration": EXPIRY,
        "short_symbol": "SPXW261231P07000000",
        "long_symbol": "SPXW261231P06995000",
        "short_strike": 7000,
        "long_strike": 6995,
        "estimated_credit": 1.25,
        "max_loss": 375,
        "contracts": 1,
        "ranking_score": score,
        "quote_age_seconds": 3.0,
        "risk_cap_passed": True,
    }


def test_alpaca_credentials_load_from_environment(monkeypatch):
    monkeypatch.setenv("AL_PAPER_KEY", "paper-key")
    monkeypatch.setenv("AL_PAPER_SECRET", "paper-secret")
    assert load_alpaca_credentials() == ("paper-key", "paper-secret")

def test_paper_client_cancel_and_close_use_paper_delete_endpoints():
    requests = []

    def handler(request):
        requests.append((request.method, request.url.host, request.url.path))
        return httpx.Response(200, json={"id": "paper-action"})

    client = AlpacaPaperClient("paper-key", "paper-secret", transport=httpx.MockTransport(handler))
    try:
        client.cancel_order("order-123")
        client.close_position("SPXW261231P07000000")
    finally:
        client.close()

    assert requests == [
        ("DELETE", "paper-api.alpaca.markets", "/v2/orders/order-123"),
        ("DELETE", "paper-api.alpaca.markets", "/v2/positions/SPXW261231P07000000"),
    ]


def test_paper_client_refuses_non_spxw_emergency_position_close():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={})

    client = AlpacaPaperClient("paper-key", "paper-secret", transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(AlpacaExecutionError, match="exact SPXW"):
            client.close_position("SPY270101P00600000")
    finally:
        client.close()

    assert requests == []


def test_load_alpaca_credentials_reads_ssm_secure_strings_when_env_is_missing(monkeypatch):
    monkeypatch.delenv("AL_PAPER_KEY", raising=False)
    monkeypatch.delenv("AL_PAPER_SECRET", raising=False)

    class FakeSSM:
        def get_parameter(self, *, Name, WithDecryption):
            assert WithDecryption is True
            values = {
                "/zdi/alpaca/paper-key": "paper-key",
                "/zdi/alpaca/paper-secret": "paper-secret",
            }
            return {"Parameter": {"Value": values[Name]}}

    assert load_alpaca_credentials(ssm_client=FakeSSM()) == ("paper-key", "paper-secret")


def test_paper_guardian_readiness_requires_explicit_opt_in(monkeypatch):
    monkeypatch.delenv("ZDI_GUARDIAN_READY", raising=False)
    assert paper_guardian_ready() is False
    monkeypatch.setenv("ZDI_GUARDIAN_READY", "true")
    assert paper_guardian_ready() is True


def test_paper_account_dedication_requires_explicit_opt_in(monkeypatch):
    monkeypatch.delenv("ZDI_PAPER_ACCOUNT_DEDICATED", raising=False)
    assert paper_account_dedicated_to_zdi() is False
    monkeypatch.setenv("ZDI_PAPER_ACCOUNT_DEDICATED", "true")
    assert paper_account_dedicated_to_zdi() is True


def test_daily_pnl_uses_current_equity_minus_previous_close_equity():
    assert calculate_daily_pnl({"equity": "98000.25", "last_equity": "100000.00"}) == -1999.75


def test_daily_pnl_rejects_missing_or_nonfinite_account_equity():
    with pytest.raises(AlpacaExecutionError, match="equity and last_equity"):
        calculate_daily_pnl({"equity": "100000"})
    with pytest.raises(AlpacaExecutionError, match="not finite"):
        calculate_daily_pnl({"equity": "NaN", "last_equity": "100000"})


def test_paper_account_verification_returns_only_safe_summary_fields():
    client = FakeAlpaca(level=3)
    client.account["account_number"] = "DO_NOT_EXPORT"
    summary = verify_paper_account(client)
    assert summary["status"] == "ACTIVE"
    assert summary["options_trading_level"] == 3
    assert summary["options_buying_power"] == 100000
    assert "account_number" not in summary

def test_credit_vertical_is_one_negative_credit_mleg_order():
    payload, max_loss = build_order_payload(
        "bull_put_credit_spread", vertical_candidate(), EXPIRY
    )
    assert payload["order_class"] == "mleg"
    assert payload["limit_price"] == "-1.25"
    assert len(payload["legs"]) == 2
    assert {leg["position_intent"] for leg in payload["legs"]} == {
        "buy_to_open", "sell_to_open"
    }
    assert max_loss == 375


def test_long_call_is_a_single_leg_positive_debit_limit_order():
    candidate = {
        "option_symbol": "SPXW261231C07000000",
        "ask": 2.35,
        "max_loss": 235,
        "contracts": 1,
    }
    payload, max_loss = build_order_payload("long_call", candidate, EXPIRY)
    assert payload["symbol"] == "SPXW261231C07000000"
    assert payload["side"] == "buy"
    assert payload["limit_price"] == "2.35"
    assert "order_class" not in payload
    assert max_loss == 235


def test_rejects_monthly_spx_and_non_same_day_contracts():
    candidate = vertical_candidate()
    candidate["short_symbol"] = "SPX261231P07000000"
    with pytest.raises(AlpacaExecutionError, match="SPXW"):
        build_order_payload("bull_put_credit_spread", candidate, EXPIRY)

    candidate = vertical_candidate()
    candidate["long_symbol"] = "SPXW270101P06995000"
    with pytest.raises(AlpacaExecutionError, match="same-day"):
        build_order_payload("bull_put_credit_spread", candidate, EXPIRY)


def test_iron_butterfly_requires_shared_center_strike_and_four_legs():
    candidate = {
        "estimated_credit": 4.2,
        "max_loss": 80,
        "contracts": 1,
        "legs_detail": [
            {"action": "BUY", "option_type": "put", "symbol": "SPXW261231P07240000", "strike": 7240},
            {"action": "SELL", "option_type": "put", "symbol": "SPXW261231P07245000", "strike": 7245},
            {"action": "SELL", "option_type": "call", "symbol": "SPXW261231C07245000", "strike": 7245},
            {"action": "BUY", "option_type": "call", "symbol": "SPXW261231C07250000", "strike": 7250},
        ],
    }
    payload, _ = build_order_payload("iron_butterfly", candidate, EXPIRY)
    assert payload["limit_price"] == "-4.20"
    assert len(payload["legs"]) == 4

    candidate["legs_detail"][2]["strike"] = 7246
    with pytest.raises(AlpacaExecutionError, match="center strike"):
        build_order_payload("iron_butterfly", candidate, EXPIRY)


def test_auto_execution_submits_only_best_candidate_to_paper():
    client = FakeAlpaca()
    results = {
        "bull_put_credit_spread": {
            "status": "CANDIDATES",
            "candidates": [vertical_candidate(88), vertical_candidate(79)],
        }
    }
    result = execute_qualifying_candidates(
        results,
        client,
        EXPIRY,
        {"credit_spread": 500},
        spot_quote_age_seconds=2,
        now_et=datetime(2026, 12, 31, 10, 0, tzinfo=ET),
        ledger_s3=FakeLedgerS3(),
        ledger_bucket="zdi-state",
        max_orders_per_scan=5,
        max_orders_per_day=5,
        max_contracts=5,
    )
    assert result["status"] == "PAPER_ORDERS_SUBMITTED"
    assert len(client.submitted) == 1
    assert client.submitted[0]["qty"] == "1"
    assert client.submitted[0]["limit_price"] == "-1.25"
    assert PAPER_API_URL == "https://paper-api.alpaca.markets"


def test_contract_override_cannot_raise_one_contract_hard_limit():
    client = FakeAlpaca()
    candidate = vertical_candidate()
    candidate["contracts"] = 2
    results = {"bull_put_credit_spread": {"status": "CANDIDATES", "candidates": [candidate]}}
    with pytest.raises(AlpacaExecutionError, match="exceeds the configured maximum 1"):
        execute_qualifying_candidates(
            results, client, EXPIRY, {"credit_spread": 500},
            spot_quote_age_seconds=1,
            now_et=datetime(2026, 12, 31, 10, 0, tzinfo=ET),
            ledger_s3=FakeLedgerS3(), ledger_bucket="zdi-state",
            max_contracts=5,
        )
    assert client.submitted == []


def test_blocks_order_submission_when_durable_ledger_is_unavailable():
    client = FakeAlpaca()
    results = {"bull_put_credit_spread": {"status": "CANDIDATES", "candidates": [vertical_candidate()]}}
    with pytest.raises(AlpacaExecutionError, match="Durable S3 trade ledger is unavailable"):
        execute_qualifying_candidates(
            results, client, EXPIRY, {"credit_spread": 500},
            spot_quote_age_seconds=1,
            now_et=datetime(2026, 12, 31, 10, 0, tzinfo=ET),
        )
    assert client.submitted == []


def test_blocks_stale_spot_and_outside_entry_window_without_api_calls():
    client = FakeAlpaca()
    results = {"bull_put_credit_spread": {"status": "CANDIDATES", "candidates": [vertical_candidate()]}}
    stale = execute_qualifying_candidates(
        results, client, EXPIRY, {"credit_spread": 500},
        spot_quote_age_seconds=None,
        now_et=datetime(2026, 12, 31, 10, 0, tzinfo=ET),
    )
    outside = execute_qualifying_candidates(
        results, client, EXPIRY, {"credit_spread": 500},
        spot_quote_age_seconds=1,
        now_et=datetime(2026, 12, 31, 15, 0, tzinfo=ET),
    )
    assert stale["status"] == "SPOT_QUOTE_STALE"
    assert outside["status"] == "OUTSIDE_ENTRY_WINDOW"
    assert client.submitted == []


def test_blocks_when_spx_position_or_daily_order_limit_exists():
    results = {"bull_put_credit_spread": {"status": "CANDIDATES", "candidates": [vertical_candidate()]}}
    position_client = FakeAlpaca(positions=[{"symbol": "SPXW261231P07000000"}])
    result = execute_qualifying_candidates(
        results, position_client, EXPIRY, {"credit_spread": 500},
        spot_quote_age_seconds=1,
        now_et=datetime(2026, 12, 31, 10, 0, tzinfo=ET),
        ledger_s3=FakeLedgerS3(), ledger_bucket="zdi-state",
    )
    assert result["status"] == "POSITION_EXISTS"
    assert position_client.submitted == []

    daily_client = FakeAlpaca(day_orders=[{"client_order_id": "zdi-20261231-existing"}])
    result = execute_qualifying_candidates(
        results, daily_client, EXPIRY, {"credit_spread": 500},
        spot_quote_age_seconds=1,
        now_et=datetime(2026, 12, 31, 10, 0, tzinfo=ET),
        ledger_s3=FakeLedgerS3(), ledger_bucket="zdi-state",
    )
    assert result["status"] == "DAILY_LIMIT_REACHED"
    assert daily_client.submitted == []


def test_account_level_three_required_for_spreads():
    client = FakeAlpaca(level=2)
    results = {"bull_put_credit_spread": {"status": "CANDIDATES", "candidates": [vertical_candidate()]}}
    result = execute_qualifying_candidates(
        results, client, EXPIRY, {"credit_spread": 500},
        spot_quote_age_seconds=1,
        now_et=datetime(2026, 12, 31, 10, 0, tzinfo=ET),
        ledger_s3=FakeLedgerS3(), ledger_bucket="zdi-state",
    )
    assert result["status"] == "NO_ORDER_SUBMITTED"
    assert client.submitted == []


def test_minimum_ranking_score_is_required():
    client = FakeAlpaca()
    results = {"bull_put_credit_spread": {"status": "CANDIDATES", "candidates": [vertical_candidate(69.9)]}}
    result = execute_qualifying_candidates(
        results, client, EXPIRY, {"credit_spread": 500},
        spot_quote_age_seconds=1,
        now_et=datetime(2026, 12, 31, 10, 0, tzinfo=ET),
    )
    assert result["status"] == "NO_QUALIFYING_CANDIDATE"
    assert client.submitted == []



def test_unresolved_intent_blocks_new_paper_entry_without_resubmission():
    client = FakeAlpaca()
    results = {"bull_put_credit_spread": {"status": "CANDIDATES", "candidates": [vertical_candidate()]}}
    payload, max_loss = build_order_payload("bull_put_credit_spread", vertical_candidate(), EXPIRY)
    ledger = FakeLedgerS3()
    record_order_intent(
        ledger, "zdi-state", strategy="bull_put_credit_spread",
        payload=payload, max_loss=max_loss,
    )
    with pytest.raises(AlpacaExecutionError, match="Unresolved ZDI order intents"):
        execute_qualifying_candidates(
            results, client, EXPIRY, {"credit_spread": 500},
            spot_quote_age_seconds=1,
            now_et=datetime(2026, 12, 31, 10, 0, tzinfo=ET),
            ledger_s3=ledger, ledger_bucket="zdi-state",
        )
    assert client.submitted == []

def test_long_option_full_premium_is_not_limited_by_spread_risk_cap():
    client = FakeAlpaca()
    candidate = {
        "option_symbol": "SPXW261231C07000000",
        "ask": 12.35,
        "max_loss": 1235,
        "contracts": 1,
        "ranking_score": 88,
        "quote_age_seconds": 3.0,
        "risk_cap_passed": True,
    }
    result = execute_qualifying_candidates(
        {"long_call": {"status": "CANDIDATES", "candidates": [candidate]}},
        client,
        EXPIRY,
        {"long_call": None, "credit_spread": 500},
        spot_quote_age_seconds=2,
        now_et=datetime(2026, 12, 31, 10, 0, tzinfo=ET),
        ledger_s3=FakeLedgerS3(),
        ledger_bucket="zdi-state",
    )
    assert result["status"] == "PAPER_ORDERS_SUBMITTED"
    assert result["orders"][0]["max_loss_estimate"] == 1235
    assert client.submitted[0]["limit_price"] == "12.35"


def test_paper_entry_to_emergency_close_full_lifecycle_is_ledger_reconciled():
    s3 = FakeLedgerS3()
    s3.objects["zdi/risk/entry-lockout.json"] = b'{"locked":false}'

    class FilledAlpaca(FakeAlpaca):
        def submit_order(self, payload):
            self.submitted.append(payload)
            return {
                "id": "paper-filled-order",
                "status": "filled",
                "client_order_id": payload["client_order_id"],
                "qty": payload["qty"],
                "filled_qty": "1",
                "filled_avg_price": "1.25",
                "limit_price": payload["limit_price"],
            }

    entry_client = FilledAlpaca()
    entry = execute_qualifying_candidates(
        {"bull_put_credit_spread": {"status": "CANDIDATES", "candidates": [vertical_candidate()]}},
        entry_client,
        EXPIRY,
        {"credit_spread": 500},
        spot_quote_age_seconds=1,
        now_et=datetime(2026, 12, 31, 10, 0, tzinfo=ET),
        account_snapshot=entry_client.account,
        ledger_s3=s3,
        ledger_bucket="zdi-state",
    )
    assert entry["status"] == "PAPER_ORDERS_SUBMITTED"
    assert len(entry_client.submitted) == 1

    managed = load_guardian_managed_trades(s3, "zdi-state")
    assert len(managed) == 1
    assert managed[0]["status"] == "FILLED"

    class GuardianClient:
        def __init__(self, trade):
            self.positions = [
                {
                    "symbol": leg["symbol"],
                    "side": leg["side"],
                    "qty": str(leg["qty"]),
                    "unrealized_pl": "-310" if leg["side"] == "short" else "0",
                }
                for leg in trade["legs"]
            ]
            self.orders = []
            self.closed = []

        def get_positions(self):
            return list(self.positions)

        def get_orders(self, *, status, after=None):
            return list(self.orders) if status == "open" else []

        def cancel_order(self, order_id):
            self.orders = [order for order in self.orders if order["id"] != order_id]
            return {"id": order_id, "status": "canceled"}

        def close_position(self, symbol):
            self.closed.append(symbol)
            self.positions = [row for row in self.positions if row["symbol"] != symbol]
            return {"id": "close-" + symbol, "status": "accepted"}

    guardian_client = GuardianClient(managed[0])
    emergency = execute_emergency_response(
        guardian_client, s3, "zdi-state", managed, kill_switch=True
    )
    assert emergency["status"] == "EMERGENCY_CLOSED"
    assert guardian_client.closed == [
        next(leg["symbol"] for leg in managed[0]["legs"] if leg["side"] == "short"),
        next(leg["symbol"] for leg in managed[0]["legs"] if leg["side"] == "long"),
    ]
    assert mark_guardian_trades_closed(s3, "zdi-state") == [managed[0]["client_order_id"]]
    assert entry_allowed(s3, "zdi-state") is False

