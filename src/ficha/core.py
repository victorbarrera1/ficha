"""The :class:`Ficha` object: the one thing your app talks to."""

from __future__ import annotations

import os
import time
import uuid
from typing import Callable

from .errors import HoldClosed, NotEnoughCredits
from .holds import Hold
from .store import Entry, Store

DEFAULT_PLAN = "free"


def _check_user(user: str) -> str:
    if not isinstance(user, str) or not user.strip():
        raise ValueError("user must be a non-empty string, such as your user's id")
    return user


def _check_credits(credits: int, *, allow_zero: bool = False) -> int:
    if isinstance(credits, bool) or not isinstance(credits, int):
        raise TypeError(f"credits must be a whole number, got {credits!r}")
    if credits < 0 or (credits == 0 and not allow_zero):
        raise ValueError(f"credits must be greater than zero, got {credits}")
    return credits


class Ficha:
    """Credits, limits and payments for your users, stored in one SQLite file.

    >>> f = Ficha(":memory:")
    >>> f.grant("ana", 10)
    10
    >>> f.charge("ana", 3)
    7
    """

    def __init__(
        self,
        db: str | os.PathLike[str] = "ficha.db",
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = Store(db)
        self.clock = clock

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> Ficha:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # Credits

    def grant(
        self,
        user: str,
        credits: int,
        *,
        reason: str = "grant",
        key: str | None = None,
    ) -> int:
        """Give credits to a user and return the new available balance.

        Pass ``key`` to make the grant idempotent: a second call with the same
        key does nothing, so a retried request never gives credits twice.
        """
        _check_user(user)
        _check_credits(credits)
        now = self.clock()
        with self.store.tx() as conn:
            self.store.ensure_user(conn, user, DEFAULT_PLAN, now)
            self.store.add_entry(
                conn, user=user, delta=credits, kind="grant", now=now, key=key, note=reason
            )
            return self.store.available(conn, user)

    def balance(self, user: str) -> int:
        """Credits the user can spend right now (held credits are not counted)."""
        _check_user(user)
        with self.store.tx() as conn:
            self.store.expire_holds(conn, user, self.clock())
            return self.store.available(conn, user)

    def history(self, user: str, limit: int = 50) -> list[Entry]:
        """The user's latest credit movements, newest first."""
        _check_user(user)
        rows = self.store.read().execute(
            "SELECT * FROM entries WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user, limit),
        ).fetchall()
        return [self.store.to_entry(row) for row in rows]

    def charge(
        self,
        user: str,
        credits: int,
        *,
        feature: str | None = None,
        key: str | None = None,
        note: str | None = None,
    ) -> int:
        """Take credits from a user in one step and return the new balance.

        Raises :class:`NotEnoughCredits` and takes nothing when the user cannot
        pay. With ``key``, a repeated call is ignored.
        """
        _check_user(user)
        _check_credits(credits)
        now = self.clock()
        with self.store.tx() as conn:
            self.store.ensure_user(conn, user, DEFAULT_PLAN, now)
            self.store.expire_holds(conn, user, now)
            if key is not None and conn.execute(
                "SELECT 1 FROM entries WHERE idem_key = ?", (key,)
            ).fetchone():
                return self.store.available(conn, user)
            available = self.store.available(conn, user)
            if credits > available:
                raise NotEnoughCredits(user, credits, available)
            self.store.add_entry(
                conn,
                user=user,
                delta=-credits,
                kind="charge",
                now=now,
                feature=feature,
                key=key,
                note=note,
            )
            return available - credits

    # Holds

    def hold(
        self,
        user: str,
        credits: int,
        *,
        feature: str | None = None,
        ttl: float = 600,
    ) -> Hold:
        """Set credits aside before a slow call, such as a request to an LLM.

        Raises :class:`NotEnoughCredits` if the user cannot cover ``credits``.
        A hold that is never settled or released stops counting after ``ttl``
        seconds, so a crashed worker does not lock a user's credits forever.
        """
        _check_user(user)
        _check_credits(credits)
        if ttl <= 0:
            raise ValueError("ttl must be greater than zero")
        now = self.clock()
        hold_id = uuid.uuid4().hex
        with self.store.tx() as conn:
            self.store.ensure_user(conn, user, DEFAULT_PLAN, now)
            self.store.expire_holds(conn, user, now)
            available = self.store.available(conn, user)
            if credits > available:
                raise NotEnoughCredits(user, credits, available)
            conn.execute(
                "INSERT INTO holds (id, user_id, amount, feature, status, created_at, "
                "expires_at) VALUES (?, ?, ?, ?, 'open', ?, ?)",
                (hold_id, user, credits, feature, now, now + ttl),
            )
        return Hold(self, hold_id, user, credits, feature)

    def _settle_hold(self, hold: Hold, wanted: int) -> tuple[int, int]:
        now = self.clock()
        with self.store.tx() as conn:
            self.store.expire_holds(conn, hold.user, now)
            row = conn.execute(
                "SELECT status FROM holds WHERE id = ?", (hold.id,)
            ).fetchone()
            if row is None or row["status"] not in ("open", "expired"):
                raise HoldClosed(f"hold {hold.id} is already closed")
            # Close the hold first so its credits count as free again.
            conn.execute("UPDATE holds SET status = 'settling' WHERE id = ?", (hold.id,))
            payable = max(0, self.store.available(conn, hold.user))
            charged = min(wanted, payable)
            overage = wanted - charged
            if charged:
                self.store.add_entry(
                    conn,
                    user=hold.user,
                    delta=-charged,
                    kind="charge",
                    now=now,
                    feature=hold.feature,
                    ref=hold.id,
                    key=f"hold:{hold.id}",
                )
            conn.execute(
                "UPDATE holds SET status = 'settled', charged = ?, overage = ? WHERE id = ?",
                (charged, overage, hold.id),
            )
        return charged, overage

    def _release_hold(self, hold: Hold) -> None:
        with self.store.tx() as conn:
            updated = conn.execute(
                "UPDATE holds SET status = 'released', charged = 0 "
                "WHERE id = ? AND status IN ('open', 'expired')",
                (hold.id,),
            ).rowcount
            if not updated:
                raise HoldClosed(f"hold {hold.id} is already closed")
