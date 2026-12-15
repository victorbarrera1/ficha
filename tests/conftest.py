from __future__ import annotations

import pytest

from ficha import Ficha


class Clock:
    """A clock the tests can move by hand."""

    def __init__(self, start: float = 1_765_800_000.0) -> None:  # 2025-12-15 UTC
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "ficha.db"


@pytest.fixture
def ficha(db_path, clock):
    f = Ficha(db_path, clock=clock)
    yield f
    f.close()
