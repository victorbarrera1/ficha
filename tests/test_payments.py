from __future__ import annotations

import json
from decimal import Decimal

import pytest

from ficha import (
    ConfigError,
    Ficha,
    InvalidSignature,
    Provider,
    UnknownPack,
    UnknownProvider,
    load_config,
)
from ficha.providers import CheckoutSession, PaymentUpdate, register_provider

CONFIG = {
    "default_currency": "CLP",
    "server": {"public_url": "https://example.test/"},
    "plans": {"free": {}, "pro": {"limits": {"chat": {"per_minute": 100}}}},
    "packs": {
        "starter": {"credits": 500, "price": {"CLP": 4990, "USD": 5}},
        "pro": {"credits": 3000, "price": {"CLP": 19990}, "plan": "pro", "label": "Pro"},
    },
}


@pytest.fixture
def shop(db_path, clock):
    with Ficha(db_path, CONFIG, clock=clock) as f:
        yield f


def pay(shop, checkout, *, status="paid", amount=None, currency=None):
    fake = shop.provider("fake")
    headers, body = fake.notification(
        checkout.order_id,
        status=status,
        amount=checkout.amount if amount is None else amount,
        currency=currency or checkout.currency,
    )
    return shop.handle_webhook("fake", headers=headers, body=body)


def test_checkout_creates_a_pending_order(shop):
    checkout = shop.checkout("ana", "starter")
    assert checkout.url == f"https://example.test/fake-pay/{checkout.order_id}"
    assert (checkout.amount, checkout.currency, checkout.credits) == (
        Decimal("4990"),
        "CLP",
        500,
    )
    order = shop.order(checkout.order_id)
    assert order.status == "pending"
    assert order.user == "ana"
    assert shop.balance("ana") == 0


def test_paid_webhook_gives_credits(shop):
    checkout = shop.checkout("ana", "starter")
    result = pay(shop, checkout)
    assert (result.outcome, result.user, result.credits) == ("credited", "ana", 500)
    assert shop.balance("ana") == 500
    assert shop.order(checkout.order_id).status == "paid"
    entry = shop.history("ana")[0]
    assert (entry.kind, entry.ref) == ("purchase", checkout.order_id)


def test_repeated_webhook_gives_credits_once(shop):
    checkout = shop.checkout("ana", "starter")
    pay(shop, checkout)
    again = pay(shop, checkout)
    assert again.outcome == "duplicate"
    assert shop.balance("ana") == 500


def test_other_currency(shop):
    checkout = shop.checkout("ana", "starter", currency="usd")
    assert (checkout.amount, checkout.currency) == (Decimal("5"), "USD")
    assert pay(shop, checkout).outcome == "credited"


def test_missing_currency_is_a_config_error(shop):
    with pytest.raises(ConfigError, match="USD"):
        shop.checkout("ana", "pro", currency="USD")


def test_amount_mismatch_gives_nothing(shop):
    checkout = shop.checkout("ana", "starter")
    result = pay(shop, checkout, amount="1")
    assert result.outcome == "mismatch"
    assert shop.balance("ana") == 0
    assert shop.order(checkout.order_id).status == "mismatch"


def test_currency_mismatch_gives_nothing(shop):
    checkout = shop.checkout("ana", "starter")
    assert pay(shop, checkout, currency="USD").outcome == "mismatch"
    assert shop.balance("ana") == 0


def test_failed_and_pending_payments(shop):
    checkout = shop.checkout("ana", "starter")
    assert pay(shop, checkout, status="pending").outcome == "pending"
    assert pay(shop, checkout, status="failed").outcome == "failed"
    assert shop.order(checkout.order_id).status == "failed"
    assert shop.balance("ana") == 0


def test_late_failure_does_not_undo_a_paid_order(shop):
    checkout = shop.checkout("ana", "starter")
    pay(shop, checkout)
    pay(shop, checkout, status="failed")
    assert shop.order(checkout.order_id).status == "paid"


def test_forged_webhook_is_rejected(shop):
    checkout = shop.checkout("ana", "starter")
    body = json.dumps(
        {"order_id": checkout.order_id, "status": "paid", "amount": "4990", "currency": "CLP"}
    ).encode()
    with pytest.raises(InvalidSignature):
        shop.handle_webhook("fake", headers={"X-Ficha-Signature": "nope"}, body=body)
    assert shop.balance("ana") == 0


def test_unknown_order_is_reported(shop):
    fake = shop.provider("fake")
    headers, body = fake.notification("nope", status="paid", amount="1", currency="CLP")
    assert shop.handle_webhook("fake", headers=headers, body=body).outcome == "unknown_order"


def test_pack_can_upgrade_the_plan(shop):
    checkout = shop.checkout("ana", "pro")
    pay(shop, checkout)
    assert shop.plan_of("ana") == "pro"


def test_unknown_pack_and_provider(shop):
    with pytest.raises(UnknownPack, match="starter"):
        shop.checkout("ana", "mega")
    with pytest.raises(UnknownProvider):
        shop.checkout("ana", "starter", provider="paypal")


def test_fake_provider_is_refused_in_live_mode(db_path):
    with Ficha(db_path, {**CONFIG, "mode": "live"}) as f:
        with pytest.raises(ConfigError, match="testing only"):
            f.checkout("ana", "starter")


def test_orders_lists_newest_first(shop, clock):
    first = shop.checkout("ana", "starter")
    clock.advance(1)
    second = shop.checkout("ana", "pro")
    assert [o.id for o in shop.orders("ana")] == [second.order_id, first.order_id]


def test_provider_error_marks_the_order(db_path):
    @register_provider
    class Broken(Provider):
        name = "broken-test"

        def create_checkout(self, request):
            raise RuntimeError("down")

        def parse_webhook(self, headers, body, query):
            return None

    with Ficha(db_path, CONFIG) as f:
        with pytest.raises(RuntimeError):
            f.checkout("ana", "starter", provider="broken-test")
        assert f.orders("ana")[0].status == "error"


def test_custom_provider_can_be_registered(db_path):
    @register_provider
    class Cash(Provider):
        name = "cash-test"

        def create_checkout(self, request):
            return CheckoutSession(url="https://pay.example/cash", ref="c1")

        def parse_webhook(self, headers, body, query):
            data = json.loads(body)
            return PaymentUpdate(order_id=data["order"], status="paid")

    with Ficha(db_path, CONFIG) as f:
        checkout = f.checkout("ana", "starter", provider="cash-test")
        body = json.dumps({"order": checkout.order_id}).encode()
        assert f.handle_webhook("cash-test", headers={}, body=body).outcome == "credited"
        assert f.balance("ana") == 500


@pytest.mark.parametrize(
    "packs, message",
    [
        ({"x": {"credits": 0, "price": {"USD": 1}}}, "credits"),
        ({"x": {"credits": 10}}, "price"),
        ({"x": {"credits": 10, "price": {"USD": 0}}}, "greater than zero"),
        ({"x": {"credits": 10, "price": {"USD": 1}, "plan": "gold"}}, "gold"),
    ],
)
def test_bad_pack_values(packs, message):
    with pytest.raises(ConfigError, match=message):
        load_config({"packs": packs})


def test_single_provider_becomes_the_default():
    config = load_config({"providers": {"flow": {"api_key": "k"}}})
    assert config.default_provider == "flow"
