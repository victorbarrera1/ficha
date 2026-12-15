from __future__ import annotations

import hashlib
import hmac
from urllib.parse import parse_qs, urlencode

import pytest
from fakehttp import FakeHttp

from ficha import Ficha, ProviderError
from ficha.providers.flow import API, SANDBOX_API, sign

SECRET = "flow-secret"
CONFIG = {
    "default_currency": "CLP",
    "server": {"public_url": "https://myapp.example"},
    "packs": {"starter": {"credits": 500, "price": {"CLP": 4990}}},
    "providers": {"flow": {"api_key": "KEY", "secret_key": SECRET}},
}


@pytest.fixture
def http():
    return FakeHttp()


@pytest.fixture
def shop(db_path, clock, http):
    with Ficha(db_path, CONFIG, clock=clock, http=http) as f:
        yield f


def open_checkout(shop, http, email="ana@example.com"):
    http.reply(
        "POST",
        f"{SANDBOX_API}/payment/create",
        200,
        {"url": "https://sandbox.flow.cl/app/web/pay.php", "token": "TOK123", "flowOrder": 77},
    )
    return shop.checkout("ana", "starter", email=email)


def status(http, order_id, code=2, amount=4990, currency="CLP"):
    http.reply(
        "GET",
        f"{SANDBOX_API}/payment/getStatus",
        200,
        {"flowOrder": 77, "commerceOrder": order_id, "status": code,
         "amount": amount, "currency": currency},
    )


def confirm(shop, token="TOK123"):
    return shop.handle_webhook(
        "flow",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=urlencode({"token": token}).encode(),
    )


def test_signature_follows_flow_rules():
    params = {"b": "2", "apiKey": "KEY", "a": "1"}
    expected = hmac.new(SECRET.encode(), b"a1apiKeyKEYb2", hashlib.sha256).hexdigest()
    assert sign(params, SECRET) == expected


def test_checkout_sends_a_signed_payment(shop, http):
    checkout = open_checkout(shop, http)
    assert checkout.url == "https://sandbox.flow.cl/app/web/pay.php?token=TOK123"
    sent = {k: v[0] for k, v in parse_qs(http.last["body"].decode()).items()}
    assert sent["commerceOrder"] == checkout.order_id
    assert sent["amount"] == "4990"
    assert sent["email"] == "ana@example.com"
    assert sent["urlConfirmation"] == "https://myapp.example/webhooks/flow"
    given = sent.pop("s")
    assert given == sign(sent, SECRET)
    assert shop.order(checkout.order_id).provider_ref == "77"


def test_email_is_required(shop, http):
    with pytest.raises(ProviderError, match="email"):
        shop.checkout("ana", "starter")


def test_paid_status_gives_credits_once(shop, http):
    checkout = open_checkout(shop, http)
    status(http, checkout.order_id)
    assert confirm(shop).outcome == "credited"
    assert confirm(shop).outcome == "duplicate"
    assert shop.balance("ana") == 500
    query = {k: v[0] for k, v in http.last["query"].items()}
    assert query["token"] == "TOK123"
    assert query.pop("s") == sign(query, SECRET)


@pytest.mark.parametrize(("code", "outcome"), [(1, "pending"), (3, "failed"), (4, "failed")])
def test_other_statuses(shop, http, code, outcome):
    checkout = open_checkout(shop, http)
    status(http, checkout.order_id, code=code)
    assert confirm(shop).outcome == outcome
    assert shop.balance("ana") == 0


def test_wrong_amount_gives_nothing(shop, http):
    checkout = open_checkout(shop, http)
    status(http, checkout.order_id, amount=10)
    assert confirm(shop).outcome == "mismatch"


def test_missing_token_is_ignored(shop):
    assert shop.handle_webhook("flow", headers={}, body=b"").outcome == "ignored"


def test_api_errors_are_reported(shop, http):
    http.reply("POST", f"{SANDBOX_API}/payment/create", 401, {"code": 108, "message": "bad key"})
    with pytest.raises(ProviderError, match="bad key"):
        shop.checkout("ana", "starter", email="ana@example.com")


def test_live_mode_uses_the_real_api(db_path, http):
    with Ficha(db_path, {**CONFIG, "mode": "live"}, http=http) as f:
        assert f.provider("flow").api == API
