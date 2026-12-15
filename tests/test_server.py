from __future__ import annotations

import io
import json
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

import pytest

from ficha import Ficha
from ficha.server import make_app

CONFIG = {
    "default_currency": "USD",
    "packs": {"starter": {"credits": 500, "price": {"USD": 5}}},
}


def call(app, method, path, body=b"", query="", headers=None):
    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "QUERY_STRING": query,
        "CONTENT_LENGTH": str(len(body)),
        "wsgi.input": io.BytesIO(body),
    }
    for key, value in (headers or {}).items():
        environ["HTTP_" + key.upper().replace("-", "_")] = value
    setup_testing_defaults(environ)
    seen = {}

    def start(status, headers):
        seen["status"], seen["headers"] = status, dict(headers)

    data = b"".join(app(environ, start))
    return int(seen["status"].split()[0]), seen["headers"], data


@pytest.fixture
def shop(db_path, clock):
    with Ficha(db_path, CONFIG, clock=clock) as f:
        yield f


@pytest.fixture
def app(shop):
    return make_app(shop)


def buy(app):
    form = urlencode({"user": "ana", "pack": "starter", "provider": "fake"}).encode()
    status, headers, _ = call(app, "POST", "/buy", form)
    assert status == 303
    return headers["Location"].rsplit("/", 1)[1]


def test_store_page(app):
    status, headers, body = call(app, "GET", "/")
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    assert b"500 credits for 5 USD" in body
    assert b"Test mode" in body


def test_full_fake_purchase(app, shop):
    order_id = buy(app)
    status, _, page = call(app, "GET", f"/fake-pay/{order_id}")
    assert status == 200 and b"5 USD" in page
    status, headers, _ = call(app, "POST", f"/fake-pay/{order_id}", b"action=pay")
    assert status == 303
    assert shop.balance("ana") == 500
    status, _, page = call(app, "GET", "/return", query=f"order={order_id}")
    assert b"500 credits added" in page
    _, _, data = call(app, "GET", "/balance", query="user=ana")
    assert json.loads(data) == {"user": "ana", "balance": 500}


def test_declined_fake_purchase(app, shop):
    order_id = buy(app)
    call(app, "POST", f"/fake-pay/{order_id}", b"action=fail")
    assert shop.balance("ana") == 0
    assert shop.order(order_id).status == "failed"


def test_webhook_route(app, shop):
    order = shop.checkout("ana", "starter", provider="fake")
    headers, body = shop.provider("fake").notification(
        order.order_id, status="paid", amount="5", currency="USD"
    )
    status, _, data = call(app, "POST", "/webhooks/fake", body, headers=headers)
    assert status == 200
    assert json.loads(data)["outcome"] == "credited"
    status, _, _ = call(app, "POST", "/webhooks/fake", body, headers={"X-Ficha-Signature": "x"})
    assert status == 400
    status, _, _ = call(app, "POST", "/webhooks/nope", body)
    assert status == 404


def test_live_mode_hides_the_test_pages(db_path):
    with Ficha(db_path, {**CONFIG, "mode": "live"}) as live:
        app = make_app(live)
        for method, path in [("GET", "/"), ("POST", "/buy"), ("GET", "/balance")]:
            assert call(app, method, path)[0] == 404
        assert call(app, "GET", "/health")[2] == b"ok"


def test_bad_input_is_a_400(app):
    status, _, data = call(app, "POST", "/buy", b"user=ana&pack=nope")
    assert status == 400
    assert "nope" in json.loads(data)["error"]


def test_html_is_escaped(app):
    _, _, body = call(app, "GET", "/", query="user=%3Cscript%3E")
    assert b"<script>" not in body
