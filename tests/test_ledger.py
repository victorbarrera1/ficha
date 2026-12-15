from __future__ import annotations

import pytest

from ficha import Ficha, NotEnoughCredits


def test_new_user_has_zero_balance(ficha):
    assert ficha.balance("ana") == 0


def test_grant_adds_credits_and_returns_balance(ficha):
    assert ficha.grant("ana", 50) == 50
    assert ficha.grant("ana", 25) == 75
    assert ficha.balance("ana") == 75


def test_grant_with_key_is_idempotent(ficha):
    ficha.grant("ana", 50, key="signup-bonus:ana")
    ficha.grant("ana", 50, key="signup-bonus:ana")
    assert ficha.balance("ana") == 50


def test_charge_takes_credits(ficha):
    ficha.grant("ana", 10)
    assert ficha.charge("ana", 4, feature="chat") == 6
    assert ficha.balance("ana") == 6


def test_charge_without_enough_credits_takes_nothing(ficha):
    ficha.grant("ana", 3)
    with pytest.raises(NotEnoughCredits) as info:
        ficha.charge("ana", 5)
    assert info.value.needed == 5
    assert info.value.available == 3
    assert ficha.balance("ana") == 3


def test_charge_with_key_is_not_repeated(ficha):
    ficha.grant("ana", 10)
    ficha.charge("ana", 4, key="request-1")
    ficha.charge("ana", 4, key="request-1")
    assert ficha.balance("ana") == 6


def test_users_do_not_share_balances(ficha):
    ficha.grant("ana", 10)
    ficha.grant("bruno", 2)
    assert ficha.balance("ana") == 10
    assert ficha.balance("bruno") == 2


def test_history_lists_newest_first(ficha):
    ficha.grant("ana", 10, reason="welcome")
    ficha.charge("ana", 3, feature="chat")
    first, second = ficha.history("ana")
    assert (first.kind, first.delta, first.feature) == ("charge", -3, "chat")
    assert (second.kind, second.delta, second.note) == ("grant", 10, "welcome")


@pytest.mark.parametrize("bad", [0, -1])
def test_credits_must_be_positive(ficha, bad):
    with pytest.raises(ValueError):
        ficha.grant("ana", bad)


@pytest.mark.parametrize("bad", [1.5, "3", True])
def test_credits_must_be_whole_numbers(ficha, bad):
    with pytest.raises(TypeError):
        ficha.grant("ana", bad)


def test_user_must_not_be_empty(ficha):
    with pytest.raises(ValueError):
        ficha.grant("  ", 5)


def test_balance_survives_reopening_the_file(db_path, clock):
    with Ficha(db_path, clock=clock) as f:
        f.grant("ana", 12)
    with Ficha(db_path, clock=clock) as f:
        assert f.balance("ana") == 12


def test_in_memory_database_works():
    with Ficha(":memory:") as f:
        f.grant("ana", 1)
        assert f.balance("ana") == 1
