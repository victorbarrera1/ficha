from __future__ import annotations

import json
from decimal import Decimal
from urllib.parse import parse_qs

import pytest
from fakehttp import FakeHttp

from ficha import ConfigError, Ficha, InvalidSignature, ProviderError
from ficha.providers.stripe import API, from_minor, signature_header, to_minor

SECRET = "whsec_test"
CONFIG = {
    "default_currency": "MXN",
    "server": {"public_url": "https://myapp.example"},
    "packs": {"starter": {"credits": 500, "price": {"MXN": 49.90, "CLP": 4990}}},
    "providers": {"stripe": {"secret_key": "sk_test_123", "webhook_secret": SECRET}},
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
        f"{API}/v1/checkout/sessions",
        200,
        {"id": "cs_test_1", "url": "https://checkout.stripe.com/c/pay/cs_test_1"},
    )
    return shop.checkout("ana", "starter", **kwargs)


def event(order_id, kind="checkout.session.completed", **session):
    data = {
        "object": "checkout.session",
        "id": "cs_test_1",
        "client_reference_id": order_id,
        "payment_status": "paid",
        "amount_total": 4990,
        "currency": "mxn",
    }
    data.update(session)
    return json.dumps({"id": "evt_1", "type": kind, "data": {"object": data}}).encode()


def deliver(shop, clock, body, secret=SECRET, age=0):
    header = signature_header(body, secret, int(clock()) - age)
    return shop.handle_webhook("stripe", headers={"Stripe-Signature": header}, body=body)


def test_minor_units():
    assert to_minor(Decimal("49.90"), "MXN") == 4990
    assert to_minor(Decimal("4990"), "clp") == 4990
    assert from_minor(4990, "MXN") == Decimal("49.9")
    assert from_minor(4990, "CLP") == Decimal("4990")
    with pytest.raises(ConfigError):
        to_minor(Decimal("1.001"), "USD")


def test_checkout_opens_a_session(shop, http):
    checkout = open_checkout(shop, http, email="ana@example.com")
    assert checkout.url == "https://checkout.stripe.com/c/pay/cs_test_1"
    call = http.last
    sent = {k: v[0] for k, v in parse_qs(call["body"].decode()).items()}
    assert sent["client_reference_id"] == checkout.order_id
    assert sent["line_items[0][price_data][unit_amount]"] == "4990"
    assert sent["line_items[0][price_data][currency]"] == "mxn"
    assert sent["customer_email"] == "ana@example.com"
    assert call["headers"]["Authorization"] == "Bearer sk_test_123"
    assert call["headers"]["Idempotency-Key"] == f"ficha-{checkout.order_id}"


def test_zero_decimal_currency(shop, http):
    open_checkout(shop, http, currency="CLP")
    sent = parse_qs(http.last["body"].decode())
    assert sent["line_items[0][price_data][unit_amount]"] == ["4990"]


def test_paid_session_gives_credits_once(shop, http, clock):
    checkout = open_checkout(shop, http)
    assert deliver(shop, clock, event(checkout.order_id)).outcome == "credited"
    assert deliver(shop, clock, event(checkout.order_id)).outcome == "duplicate"
    assert shop.balance("ana") == 500


def test_delayed_payment(shop, http, clock):
    checkout = open_checkout(shop, http)
    body = event(checkout.order_id, payment_status="unpaid")
    assert deliver(shop, clock, body).outcome == "pending"
    later = event(checkout.order_id, kind="checkout.session.async_payment_succeeded")
    assert deliver(shop, clock, later).outcome == "credited"


def test_failed_and_expired(shop, http, clock):
    checkout = open_checkout(shop, http)
    body = event(checkout.order_id, kind="checkout.session.expired", payment_status="unpaid")
    assert deliver(shop, clock, body).outcome == "failed"
    assert shop.balance("ana") == 0


def test_wrong_amount_gives_nothing(shop, http, clock):
    checkout = open_checkout(shop, http)
    assert deliver(shop, clock, event(checkout.order_id, amount_total=100)).outcome == "mismatch"


def test_forged_old_or_unsigned_events_are_refused(shop, http, clock):
    checkout = open_checkout(shop, http)
    body = event(checkout.order_id)
    with pytest.raises(InvalidSignature):
        deliver(shop, clock, body, secret="whsec_other")
    with pytest.raises(InvalidSignature):
        deliver(shop, clock, body, age=301)
    with pytest.raises(InvalidSignature):
        shop.handle_webhook("stripe", headers={}, body=body)
    assert shop.balance("ana") == 0


def test_other_events_are_ignored(shop, clock):
    body = json.dumps({"type": "charge.succeeded", "data": {"object": {"object": "charge"}}})
    assert deliver(shop, clock, body.encode()).outcome == "ignored"


def test_live_key_is_refused_in_test_mode(db_path, http):
    config = {**CONFIG, "providers": {"stripe": {"secret_key": "sk_live_x"}}}
    with Ficha(db_path, config, http=http) as f:
        with pytest.raises(ConfigError, match="live"):
            f.checkout("ana", "starter")


def test_api_errors_are_reported(shop, http):
    http.reply("POST", f"{API}/v1/checkout/sessions", 400, {"error": {"message": "No such"}})
    with pytest.raises(ProviderError, match="No such"):
        shop.checkout("ana", "starter")
