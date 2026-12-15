"""The :class:`Ficha` object: the one thing your app talks to."""

from __future__ import annotations

import os
import sqlite3
import time
import uuid
from decimal import Decimal
from typing import Any, Callable, Mapping

from .config import Config, load_config
from .errors import (
    ConfigError,
    HoldClosed,
    NotEnoughCredits,
    RateLimited,
    RequestTooLarge,
)
from .holds import Hold
from .pricing import Price, price_tokens, rough_tokens
from .store import Entry, Store


def _check_user(user: str) -> str:
    if not isinstance(user, str) or not user.strip():
        raise ValueError("user must be a non-empty string, such as your user's id")
    return user


def _split_price(credits: int | Price) -> tuple[int, Decimal | None]:
    if isinstance(credits, Price):
        return credits.credits, credits.cost_usd
    return credits, None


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
        config: str | os.PathLike[str] | Mapping[str, Any] | Config | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = load_config(config)
        self.store = Store(db)
        self.clock = clock

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> Ficha:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # Plans and limits

    def set_plan(self, user: str, plan: str) -> None:
        """Move a user to another plan, such as after they pay for "pro"."""
        _check_user(user)
        if plan not in self.config.plans and plan != self.config.default_plan:
            known = ", ".join(sorted(self.config.plans)) or "none"
            raise ConfigError(f"no plan named {plan!r} (configured: {known})")
        now = self.clock()
        with self.store.tx() as conn:
            self.store.ensure_user(conn, user, self.config.default_plan, now)
            conn.execute("UPDATE users SET plan = ? WHERE id = ?", (plan, user))
            self._apply_allowance(conn, user, plan, now)

    def plan_of(self, user: str) -> str:
        """The name of the user's plan."""
        _check_user(user)
        row = self.store.read().execute(
            "SELECT plan FROM users WHERE id = ?", (user,)
        ).fetchone()
        return self.config.default_plan if row is None else row["plan"]

    def remaining(self, user: str, feature: str) -> dict[str, int]:
        """Requests left in each limit window for ``feature``, e.g. ``{"minute": 4}``."""
        _check_user(user)
        now = self.clock()
        plan = self.config.plan(self.plan_of(user))
        conn = self.store.read()
        left = {}
        for limit in plan.limits.get(feature, ()):
            used, _ = self._used(conn, user, feature, limit.seconds, now)
            left[limit.window] = max(0, limit.max_requests - used)
        return left

    def _prepare(self, conn: sqlite3.Connection, user: str, now: float) -> str:
        plan = self.store.ensure_user(conn, user, self.config.default_plan, now)
        self.store.expire_holds(conn, user, now)
        self._apply_allowance(conn, user, plan, now)
        return plan

    def _apply_allowance(
        self, conn: sqlite3.Connection, user: str, plan_name: str, now: float
    ) -> None:
        """Top the user up to their plan's free credits once per calendar month."""
        monthly = self.config.plan(plan_name).free_credits_monthly
        if not monthly:
            return
        period = time.strftime("%Y-%m", time.gmtime(now))
        if conn.execute(
            "SELECT 1 FROM allowances WHERE user_id = ? AND period = ?", (user, period)
        ).fetchone():
            return
        top_up = max(0, monthly - self.store.ledger_balance(conn, user))
        conn.execute(
            "INSERT INTO allowances (user_id, period, credits) VALUES (?, ?, ?)",
            (user, period, top_up),
        )
        if top_up:
            self.store.add_entry(
                conn,
                user=user,
                delta=top_up,
                kind="allowance",
                now=now,
                note=f"free credits for {period} ({plan_name})",
            )

    @staticmethod
    def _used(
        conn: sqlite3.Connection, user: str, feature: str, seconds: int, now: float
    ) -> tuple[int, float | None]:
        row = conn.execute(
            "SELECT COUNT(*) AS n, MIN(created_at) AS oldest FROM usage "
            "WHERE user_id = ? AND feature = ? AND created_at > ?",
            (user, feature, now - seconds),
        ).fetchone()
        return int(row["n"]), row["oldest"]

    def _enforce(
        self,
        conn: sqlite3.Connection,
        user: str,
        plan_name: str,
        feature: str | None,
        credits: int,
        now: float,
    ) -> None:
        plan = self.config.plan(plan_name)
        if plan.max_credits_per_request is not None and credits > plan.max_credits_per_request:
            raise RequestTooLarge(user, credits, plan.max_credits_per_request)
        if feature is None:
            return
        for limit in plan.limits.get(feature, ()):
            used, oldest = self._used(conn, user, feature, limit.seconds, now)
            if used >= limit.max_requests:
                retry_after = (oldest or now) + limit.seconds - now
                raise RateLimited(user, feature, limit.window, limit.max_requests, retry_after)
        conn.execute(
            "DELETE FROM usage WHERE user_id = ? AND feature = ? AND created_at <= ?",
            (user, feature, now - 86400),
        )
        conn.execute(
            "INSERT INTO usage (user_id, feature, created_at) VALUES (?, ?, ?)",
            (user, feature, now),
        )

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
            self._prepare(conn, user, now)
            self.store.add_entry(
                conn, user=user, delta=credits, kind="grant", now=now, key=key, note=reason
            )
            return self.store.available(conn, user)

    def balance(self, user: str) -> int:
        """Credits the user can spend right now (held credits are not counted)."""
        _check_user(user)
        with self.store.tx() as conn:
            self._prepare(conn, user, self.clock())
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
        credits: int | Price,
        *,
        feature: str | None = None,
        key: str | None = None,
        note: str | None = None,
    ) -> int:
        """Take credits from a user in one step and return the new balance.

        ``credits`` can be a number or a :class:`Price` from :meth:`price`.
        Raises :class:`NotEnoughCredits` and takes nothing when the user cannot
        pay, and :class:`RateLimited` when ``feature`` is over a plan limit.
        With ``key``, a repeated call is ignored.
        """
        _check_user(user)
        credits, cost_usd = _split_price(credits)
        _check_credits(credits)
        now = self.clock()
        with self.store.tx() as conn:
            plan = self._prepare(conn, user, now)
            if key is not None and conn.execute(
                "SELECT 1 FROM entries WHERE idem_key = ?", (key,)
            ).fetchone():
                return self.store.available(conn, user)
            available = self.store.available(conn, user)
            if credits > available:
                raise NotEnoughCredits(user, credits, available)
            self._enforce(conn, user, plan, feature, credits, now)
            self.store.add_entry(
                conn,
                user=user,
                delta=-credits,
                kind="charge",
                now=now,
                feature=feature,
                key=key,
                cost_usd=None if cost_usd is None else str(cost_usd),
                note=note,
            )
            return available - credits

    # Pricing

    def price(
        self,
        model: str,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_input_tokens: int = 0,
    ) -> Price:
        """Credits to charge for a call, from the token counts your provider returns."""
        return price_tokens(
            self.config,
            model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens,
        )

    def estimate(self, model: str, prompt: str | int, max_output_tokens: int) -> Price:
        """Worst-case price of a call, to size a hold before you make it.

        ``prompt`` is the prompt text (tokens are estimated) or a token count.
        """
        input_tokens = rough_tokens(prompt) if isinstance(prompt, str) else prompt
        return self.price(
            model, input_tokens=input_tokens, output_tokens=max_output_tokens
        )

    # Holds

    def hold(
        self,
        user: str,
        credits: int | Price,
        *,
        feature: str | None = None,
        ttl: float = 600,
    ) -> Hold:
        """Set credits aside before a slow call, such as a request to an LLM.

        Raises :class:`NotEnoughCredits` if the user cannot cover ``credits``,
        and :class:`RateLimited` if ``feature`` is over a limit of their plan.
        A hold that is never settled or released stops counting after ``ttl``
        seconds, so a crashed worker does not lock a user's credits forever.
        """
        _check_user(user)
        credits, _ = _split_price(credits)
        _check_credits(credits)
        if ttl <= 0:
            raise ValueError("ttl must be greater than zero")
        now = self.clock()
        hold_id = uuid.uuid4().hex
        with self.store.tx() as conn:
            plan = self._prepare(conn, user, now)
            available = self.store.available(conn, user)
            if credits > available:
                raise NotEnoughCredits(user, credits, available)
            self._enforce(conn, user, plan, feature, credits, now)
            conn.execute(
                "INSERT INTO holds (id, user_id, amount, feature, status, created_at, "
                "expires_at) VALUES (?, ?, ?, ?, 'open', ?, ?)",
                (hold_id, user, credits, feature, now, now + ttl),
            )
        return Hold(self, hold_id, user, credits, feature)

    def _settle_hold(
        self, hold: Hold, wanted: int, cost_usd: Decimal | None
    ) -> tuple[int, int]:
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
                    cost_usd=None if cost_usd is None else str(cost_usd),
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
