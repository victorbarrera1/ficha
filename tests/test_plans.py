from __future__ import annotations

import pytest

from ficha import ConfigError, Ficha, RateLimited, RequestTooLarge, load_config

CONFIG = {
    "default_plan": "free",
    "plans": {
        "free": {
            "free_credits_monthly": 20,
            "max_credits_per_request": 10,
            "limits": {"chat": {"per_minute": 2, "per_day": 3}},
        },
        "pro": {"limits": {"chat": {"per_minute": 30}}},
    },
}

DAY = 86400


@pytest.fixture
def planned(db_path, clock):
    with Ficha(db_path, CONFIG, clock=clock) as f:
        yield f


def test_new_users_get_the_default_plan_and_free_credits(planned):
    assert planned.plan_of("ana") == "free"
    assert planned.balance("ana") == 20


def test_free_credits_are_given_once_per_month(planned, clock):
    planned.balance("ana")
    planned.charge("ana", 5)
    clock.advance(60)
    assert planned.balance("ana") == 15  # same month: no top-up


def test_free_credits_top_up_instead_of_piling_up(planned, clock):
    planned.charge("ana", 5)  # 15 left in this month
    clock.advance(31 * DAY)  # next month
    assert planned.balance("ana") == 20


def test_paid_credits_above_the_allowance_are_kept(planned, clock):
    planned.grant("ana", 100)
    clock.advance(31 * DAY)
    assert planned.balance("ana") == 120


def test_allowance_shows_in_history(planned):
    planned.balance("ana")
    entry = planned.history("ana")[0]
    assert entry.kind == "allowance"
    assert entry.delta == 20


def test_per_minute_limit(planned, clock):
    planned.charge("ana", 1, feature="chat")
    planned.charge("ana", 1, feature="chat")
    with pytest.raises(RateLimited) as info:
        planned.charge("ana", 1, feature="chat")
    assert info.value.window == "minute"
    assert 0 < info.value.retry_after <= 60
    clock.advance(61)
    planned.charge("ana", 1, feature="chat")


def test_per_day_limit(planned, clock):
    for _ in range(3):
        planned.hold("ana", 1, feature="chat").settle()
        clock.advance(61)
    with pytest.raises(RateLimited) as info:
        planned.hold("ana", 1, feature="chat")
    assert info.value.window == "day"


def test_rate_limited_request_takes_no_credits(planned):
    planned.charge("ana", 1, feature="chat")
    planned.charge("ana", 1, feature="chat")
    with pytest.raises(RateLimited):
        planned.hold("ana", 5, feature="chat")
    assert planned.balance("ana") == 18


def test_limits_only_apply_to_their_feature(planned):
    for _ in range(5):
        planned.charge("ana", 1, feature="images")
    assert planned.balance("ana") == 15


def test_remaining_requests(planned):
    assert planned.remaining("ana", "chat") == {"minute": 2, "day": 3}
    planned.charge("ana", 1, feature="chat")
    assert planned.remaining("ana", "chat") == {"minute": 1, "day": 2}
    assert planned.remaining("ana", "images") == {}


def test_max_credits_per_request(planned):
    with pytest.raises(RequestTooLarge):
        planned.hold("ana", 11)
    planned.hold("ana", 10).release()


def test_set_plan_changes_limits(planned):
    planned.set_plan("ana", "pro")
    assert planned.plan_of("ana") == "pro"
    planned.grant("ana", 10)
    for _ in range(5):
        planned.charge("ana", 1, feature="chat")


def test_set_plan_rejects_unknown_plans(planned):
    with pytest.raises(ConfigError, match="pro"):
        planned.set_plan("ana", "enterprise")


def test_without_plans_there_are_no_limits(ficha):
    for _ in range(100):
        ficha.grant("ana", 1)
        ficha.charge("ana", 1, feature="chat")


@pytest.mark.parametrize(
    "plans, message",
    [
        ({"free": {"limits": {"chat": {"per_week": 3}}}}, "per_week"),
        ({"free": {"limits": {"chat": {"per_minute": 0}}}}, "per_minute"),
        ({"free": {"free_credits_monthly": -5}}, "free_credits_monthly"),
    ],
)
def test_bad_plan_values(plans, message):
    with pytest.raises(ConfigError, match=message):
        load_config({"plans": plans})
