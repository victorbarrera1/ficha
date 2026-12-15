from __future__ import annotations

import hashlib
import hmac
import json
from decimal import Decimal

import pytest
from fakehttp import FakeHttp

from ficha import ConfigError, Ficha, InvalidSignature, ProviderError
from ficha.providers.mercadopago import signature_manifest

API = "https://api.mercadopago.com"
SECRET = "your_secret_key_here"
CONFIG = {
    "default_currency": "CLP",
    "server": {"public_url": "https://myapp.example"},
    "packs": {"starter": {"credits": 500, "price": {"CLP": 4990, "ARS": 5999.5}}},
    "providers": {
        "mercadopago": {"access_token": "TEST-token", "webhook_secret": SECRET}
    },
}


@pytest.fixture
def http():
    return FakeHttp()


@pytest.fixture
def shop(db_path, clock, http):
    with Ficha(db_path, CONFIG, clock=clock, http=http) as f:
        yield f


def open_checkout(shop, http, **kwargs):
    http.reply(
        "POST",
        f"{API}/checkout/preferences",
        201,
        {
            "id": "pref-1",
            "init_point": "https://www.mercadopago.cl/checkout/v1/redirect?pref_id=pref-1",
            "sandbox_init_point": "https://sandbox.mercadopago.cl/checkout/v1/redirect?pref_id=pref-1",
        },
    )
    return shop.checkout("ana", "starter", **kwargs)


def signed(data_id: str, request_id: str = "req-1", ts: str = "1742505638683"):
    manifest = f"id:{data_id};request-id:{request_id};ts:{ts};"
    digest = hmac.new(SECRET.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    return {"x-signature": f"ts={ts},v1={digest}", "x-request-id": request_id}


def payment(http, payment_id, **fields):
    data = {"id": int(payment_id), "status": "approved", "currency_id": "CLP"}
    data.update(fields)
    http.reply("GET", f"{API}/v1/payments/{payment_id}", 200, data)


def notify(shop, payment_id, headers=None):
    body = json.dumps({"type": "payment", "action": "payment.updated", "data": {"id": payment_id}})
    return shop.handle_webhook(
        "mercadopago",
        headers=signed(payment_id) if headers is None else headers,
        body=body.encode(),
        query={"type": "payment", "data.id": payment_id},
    )


def test_checkout_creates_a_preference(shop, http):
    checkout = open_checkout(shop, http, email="ana@example.com")
    assert checkout.url.startswith("https://www.mercadopago.cl/")
    call = http.last
    assert call["headers"]["Authorization"] == "Bearer TEST-token"
    assert call["headers"]["X-Idempotency-Key"] == checkout.order_id
    sent = json.loads(call["body"])
    assert sent["external_reference"] == checkout.order_id
    assert sent["notification_url"] == "https://myapp.example/webhooks/mercadopago"
    assert sent["items"][0]["unit_price"] == 4990
    assert sent["items"][0]["currency_id"] == "CLP"
    assert sent["payer"] == {"email": "ana@example.com"}
    assert sent["auto_return"] == "approved"
    assert shop.order(checkout.order_id).provider_ref == "pref-1"


def test_decimal_prices_are_sent_as_numbers(shop, http):
    open_checkout(shop, http, currency="ARS")
    assert json.loads(http.last["body"])["items"][0]["unit_price"] == 5999.5


def test_sandbox_url_option(db_path, http):
    config = {**CONFIG, "providers": {"mercadopago": {"access_token": "t", "sandbox_url": True}}}
    with Ficha(db_path, config, http=http) as f:
        assert open_checkout(f, http).url.startswith("https://sandbox.")


def test_approved_payment_gives_credits(shop, http):
    checkout = open_checkout(shop, http)
    payment(http, "123", external_reference=checkout.order_id, transaction_amount=4990.0)
    result = notify(shop, "123")
    assert result.outcome == "credited"
    assert shop.balance("ana") == 500
    assert shop.order(checkout.order_id).provider_ref == "123"


def test_webhook_body_is_not_trusted(shop, http):
    checkout = open_checkout(shop, http)
    payment(http, "123", status="rejected", external_reference=checkout.order_id,
            transaction_amount=4990)
    assert notify(shop, "123").outcome == "failed"
    assert shop.balance("ana") == 0


@pytest.mark.parametrize("status", ["pending", "in_process", "authorized"])
def test_pending_statuses(shop, http, status):
    checkout = open_checkout(shop, http)
    payment(http, "9", status=status, external_reference=checkout.order_id,
            transaction_amount=4990)
    assert notify(shop, "9").outcome == "pending"


def test_wrong_amount_gives_nothing(shop, http):
    checkout = open_checkout(shop, http)
    payment(http, "5", external_reference=checkout.order_id, transaction_amount=10)
    assert notify(shop, "5").outcome == "mismatch"
    assert shop.balance("ana") == 0


def test_bad_signature_is_rejected_before_asking_the_api(shop, http):
    open_checkout(shop, http)
    calls = len(http.calls)
    bad = signed("123")
    bad["x-signature"] = bad["x-signature"][:-4] + "0000"
    with pytest.raises(InvalidSignature):
        notify(shop, "123", headers=bad)
    with pytest.raises(InvalidSignature):
        notify(shop, "123", headers={})
    assert len(http.calls) == calls


def test_without_secret_the_api_check_still_protects(db_path, http):
    config = {**CONFIG, "providers": {"mercadopago": {"access_token": "t"}}}
    with Ficha(db_path, config, http=http) as f:
        checkout = open_checkout(f, http)
        payment(http, "7", external_reference=checkout.order_id, transaction_amount=4990)
        assert notify(f, "7", headers={}).outcome == "credited"


def test_other_topics_are_ignored(shop):
    result = shop.handle_webhook(
        "mercadopago", headers={}, body=b"{}", query={"topic": "merchant_order", "id": "1"}
    )
    assert result.outcome == "ignored"


def test_strange_ids_are_ignored(shop):
    result = shop.handle_webhook(
        "mercadopago", headers={}, body=b"", query={"type": "payment", "data.id": "../users"}
    )
    assert result.outcome == "ignored"


def test_api_errors_are_reported(shop, http):
    http.reply("POST", f"{API}/checkout/preferences", 401, {"message": "invalid token"})
    with pytest.raises(ProviderError, match="invalid token"):
        shop.checkout("ana", "starter")
    assert shop.orders("ana")[0].status == "error"


def test_access_token_can_come_from_the_environment(db_path, http, monkeypatch):
    monkeypatch.setenv("MP_ACCESS_TOKEN", "TEST-from-env")
    config = {**CONFIG, "providers": {"mercadopago": {}}}
    with Ficha(db_path, config, http=http) as f:
        open_checkout(f, http)
    assert http.last["headers"]["Authorization"] == "Bearer TEST-from-env"


def test_missing_access_token(db_path, http, monkeypatch):
    monkeypatch.delenv("MP_ACCESS_TOKEN", raising=False)
    config = {**CONFIG, "providers": {"mercadopago": {}}}
    with Ficha(db_path, config, http=http) as f:
        with pytest.raises(ConfigError, match="MP_ACCESS_TOKEN"):
            f.checkout("ana", "starter")


def test_manifest_matches_the_official_sdk_format():
    assert (
        signature_manifest("ord01jq4s4ky8hwq6na5pxb65b3d3", "2066ca19", "1742505638683")
        == "id:ord01jq4s4ky8hwq6na5pxb65b3d3;request-id:2066ca19;ts:1742505638683;"
    )
    assert signature_manifest(None, None, "1") == "ts:1;"


def test_amounts_are_decimals(shop, http):
    checkout = open_checkout(shop, http)
    payment(http, "8", external_reference=checkout.order_id, transaction_amount=4990.0)
    update = shop.provider("mercadopago").fetch_payment("8")
    assert update.amount == Decimal("4990")
