"""Holds: reserve credits before a slow call, then charge what it really cost."""

from __future__ import annotations

from types import TracebackType
from typing import TYPE_CHECKING

from .errors import HoldClosed
from .pricing import Price

if TYPE_CHECKING:
    from .core import Ficha


class Hold:
    """Credits set aside for one call that is still running.

    Use it as a context manager. If the block raises, the credits go back to
    the user. If it ends without :meth:`settle`, the full estimate is charged.

    >>> from ficha import Ficha
    >>> f = Ficha(":memory:")
    >>> _ = f.grant("ana", 10)
    >>> with f.hold("ana", 5) as h:
    ...     _ = h.settle(2)
    >>> f.balance("ana")
    8
    """

    def __init__(self, ficha: Ficha, hold_id: str, user: str, amount: int, feature: str | None):
        self._ficha = ficha
        self.id = hold_id
        self.user = user
        self.amount = amount
        self.feature = feature
        self.charged: int | None = None
        self.overage = 0
        self.closed = False

    def settle(self, credits: int | Price | None = None) -> int:
        """Charge what the call really cost and free the rest of the hold.

        ``credits`` is a number or a :class:`~ficha.pricing.Price` from
        :meth:`Ficha.price`, which also records your dollar cost for reports.
        It defaults to the full held amount. If it is larger than the
        hold, the extra is taken from the user's free balance when possible; any
        part the user cannot pay is recorded as ``overage`` instead of making
        the balance negative. Returns the credits actually charged.
        """
        if self.closed:
            raise HoldClosed(f"hold {self.id} is already closed")
        cost_usd = None
        if isinstance(credits, Price):
            wanted, cost_usd = credits.credits, credits.cost_usd
        else:
            wanted = self.amount if credits is None else credits
        if isinstance(wanted, bool) or not isinstance(wanted, int) or wanted < 0:
            raise ValueError(f"credits must be a whole number >= 0, got {wanted!r}")
        self.charged, self.overage = self._ficha._settle_hold(self, wanted, cost_usd)
        self.closed = True
        return self.charged

    def release(self) -> None:
        """Give every held credit back, for example when the call failed."""
        if self.closed:
            raise HoldClosed(f"hold {self.id} is already closed")
        self._ficha._release_hold(self)
        self.charged = 0
        self.closed = True

    def __enter__(self) -> Hold:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self.closed:
            return
        if exc_type is not None:
            self.release()
        else:
            self.settle()

    def __repr__(self) -> str:
        state = "closed" if self.closed else "open"
        return f"<Hold {self.id} user={self.user!r} amount={self.amount} {state}>"
