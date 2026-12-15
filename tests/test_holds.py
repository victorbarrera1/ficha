from __future__ import annotations

import threading

import pytest

from ficha import Ficha, HoldClosed, NotEnoughCredits


def test_hold_reserves_credits_until_settled(ficha):
    ficha.grant("ana", 10)
    hold = ficha.hold("ana", 6, feature="chat")
    assert ficha.balance("ana") == 4
    assert hold.settle(2) == 2
    assert ficha.balance("ana") == 8


def test_hold_needs_enough_credits(ficha):
    ficha.grant("ana", 5)
    with pytest.raises(NotEnoughCredits):
        ficha.hold("ana", 6)
    assert ficha.balance("ana") == 5


def test_open_holds_block_other_spending(ficha):
    ficha.grant("ana", 10)
    ficha.hold("ana", 8)
    with pytest.raises(NotEnoughCredits):
        ficha.hold("ana", 3)
    with pytest.raises(NotEnoughCredits):
        ficha.charge("ana", 3)


def test_settle_without_amount_charges_the_estimate(ficha):
    ficha.grant("ana", 10)
    ficha.hold("ana", 4).settle()
    assert ficha.balance("ana") == 6


def test_release_gives_everything_back(ficha):
    ficha.grant("ana", 10)
    hold = ficha.hold("ana", 4)
    hold.release()
    assert ficha.balance("ana") == 10
    assert hold.charged == 0


def test_context_manager_refunds_when_the_call_fails(ficha):
    ficha.grant("ana", 10)
    with pytest.raises(RuntimeError):
        with ficha.hold("ana", 4):
            raise RuntimeError("the model timed out")
    assert ficha.balance("ana") == 10


def test_context_manager_charges_estimate_if_not_settled(ficha):
    ficha.grant("ana", 10)
    with ficha.hold("ana", 4):
        pass
    assert ficha.balance("ana") == 6


def test_context_manager_keeps_explicit_settle(ficha):
    ficha.grant("ana", 10)
    with ficha.hold("ana", 4) as hold:
        hold.settle(1)
    assert ficha.balance("ana") == 9


def test_settling_twice_is_an_error(ficha):
    ficha.grant("ana", 10)
    hold = ficha.hold("ana", 4)
    hold.settle(1)
    with pytest.raises(HoldClosed):
        hold.settle(1)
    with pytest.raises(HoldClosed):
        hold.release()


def test_cost_above_hold_is_taken_from_free_balance(ficha):
    ficha.grant("ana", 10)
    hold = ficha.hold("ana", 3)
    assert hold.settle(5) == 5
    assert hold.overage == 0
    assert ficha.balance("ana") == 5


def test_cost_above_what_user_has_is_recorded_as_overage(ficha):
    ficha.grant("ana", 4)
    hold = ficha.hold("ana", 3)
    assert hold.settle(7) == 4
    assert hold.overage == 3
    assert ficha.balance("ana") == 0


def test_forgotten_hold_expires(ficha, clock):
    ficha.grant("ana", 10)
    ficha.hold("ana", 7, ttl=60)
    assert ficha.balance("ana") == 3
    clock.advance(61)
    assert ficha.balance("ana") == 10


def test_expired_hold_can_still_be_settled(ficha, clock):
    ficha.grant("ana", 10)
    hold = ficha.hold("ana", 7, ttl=60)
    clock.advance(61)
    assert hold.settle(2) == 2
    assert ficha.balance("ana") == 8


def test_charge_from_hold_appears_in_history(ficha):
    ficha.grant("ana", 10)
    hold = ficha.hold("ana", 4, feature="summary")
    hold.settle(3)
    latest = ficha.history("ana")[0]
    assert (latest.kind, latest.delta, latest.feature, latest.ref) == (
        "charge",
        -3,
        "summary",
        hold.id,
    )


def test_parallel_holds_never_overspend(db_path):
    with Ficha(db_path) as f:
        f.grant("ana", 50)

    granted = []
    errors = []

    def worker() -> None:
        with Ficha(db_path) as f:
            for _ in range(10):
                try:
                    f.hold("ana", 1).settle()
                    granted.append(1)
                except NotEnoughCredits:
                    pass
                except Exception as exc:  # pragma: no cover - surfaced below
                    errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert len(granted) == 50
    with Ficha(db_path) as f:
        assert f.balance("ana") == 0
