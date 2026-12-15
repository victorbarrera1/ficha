from __future__ import annotations

from decimal import Decimal

import pytest

from ficha import Ficha, Price

CONFIG = {
    "default_currency": "CLP",
    "default_plan": "free",
    "plans": {"free": {"free_credits_monthly": 50}},
    "packs": {"starter": {"credits": 1000, "price": {"CLP": 4990, "USD": 5}}},
    "report": {"usd_rates": {"CLP": "0.001"}},
}


@pytest.fixture
def shop(db_path, clock):
    with Ficha(db_path, CONFIG, clock=clock) as f:
        yield f


def pay(shop, user, currency="CLP"):
    checkout = shop.checkout(user, "starter", provider="fake", currency=currency)
    headers, body = shop.provider("fake").notification(
        checkout.order_id, status="paid", amount=checkout.amount, currency=currency
    )
    shop.handle_webhook("fake", headers=headers, body=body)


def test_empty_report(shop):
    report = shop.report()
    assert report.users == 0
    assert report.revenue == {}
    assert report.margin_usd == Decimal(0)
    assert "Users:" in report.as_text()


def test_margin(shop, clock):
    pay(shop, "ana")
    pay(shop, "bo", currency="USD")
    shop.grant("bo", 20, reason="welcome")
    shop.charge("ana", Price(300, Decimal("2.50")), feature="chat")
    shop.charge("ana", Price(100, Decimal("0.50")), feature="summary")
    with shop.hold("bo", 1000, feature="chat") as hold:
        hold.settle(Price(1500, Decimal("1.25")))

    report = shop.report()
    assert report.users == 2
    assert report.paid_orders == 2
    assert report.revenue == {"CLP": Decimal("4990"), "USD": Decimal("5")}
    assert report.credits_sold == 2000
    assert report.credits_granted == 20
    # Both users already had more than the 50 free credits, so no top-up.
    assert report.credits_free == 0
    assert report.credits_spent == 400 + 1020
    assert report.credits_unpaid == 480
    assert report.cost_usd == Decimal("4.25")
    assert report.revenue_usd == Decimal("9.990")
    assert report.margin_usd == Decimal("5.740")
    assert [f.feature for f in report.features] == ["chat", "summary"]
    assert report.features[0].requests == 2
    assert report.credits_outstanding == shop.balance("ana") + shop.balance("bo")
    text = report.as_text()
    assert "Margin:              5.74 USD" in text
    assert "chat" in text


def test_missing_rate_is_named(db_path, clock):
    config = {**CONFIG, "report": {}}
    with Ficha(db_path, config, clock=clock) as shop:
        pay(shop, "ana")
        report = shop.report()
    assert report.revenue_usd is None
    assert report.missing_rates == ["CLP"]
    assert "usd_rates for CLP" in report.as_text()


def test_free_credits_are_counted(shop):
    assert shop.balance("new") == 50
    shop.charge("new", 30, feature="chat")
    report = shop.report()
    assert report.credits_free == 50
    assert report.credits_spent == 30
    assert report.margin_usd == Decimal(0)


def test_period(shop, clock):
    pay(shop, "ana")
    middle = clock()
    clock.advance(3600)
    shop.charge("ana", 10, feature="chat")
    assert shop.report(until=middle).credits_spent == 0
    assert shop.report(since=middle).paid_orders == 1
    assert shop.report(since=middle + 1).paid_orders == 0
    assert shop.report(since=middle + 1).credits_spent == 10
