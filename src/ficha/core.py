"""The :class:`Ficha` object: the one thing your app talks to."""

from __future__ import annotations

import os
import sqlite3
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .config import Config, load_config
from .errors import (
    ConfigError,
    HoldClosed,
    NotEnoughCredits,
    RateLimited,
    RequestTooLarge,
    UnknownPack,
)
from .holds import Hold
from .pricing import Price, price_tokens, rough_tokens
from .providers import CheckoutRequest, HttpFn, Order, Provider, provider_class
from .report import Report, build_report
from .store import Entry, Store


@dataclass(frozen=True)
class Checkout:
    """A payment page opened for a user. Send them to ``url``."""

    order_id: str
    url: str
    provider: str
    pack: str
    credits: int
    amount: Decimal
    currency: str


@dataclass(frozen=True)
class WebhookResult:
    """What ficha did with a webhook.

    ``outcome`` is one of ``credited``, ``duplicate``, ``pending``, ``failed``,
    ``mismatch``, ``unknown_order`` or ``ignored``.
    """

    outcome: str
    order_id: str | None = None
    user: str | None = None
    credits: int = 0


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
        http: HttpFn | None = None,
    ) -> None:
        self.config = load_config(config)
        self.store = Store(db)
        self.clock = clock
        self._http = http
        self._providers: dict[str, Provider] = {}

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

    # Payments

    def provider(self, name: str | None = None) -> Provider:
        """The payment provider called ``name`` (or the default one), ready to use."""
        name = name or self.config.default_provider or "fake"
        if name not in self._providers:
            cls = provider_class(name)
            if cls.test_only and self.config.live:
                raise ConfigError(
                    f"provider {name!r} is for testing only and mode is 'live'"
                )
            self._providers[name] = cls(
                self.config.providers.get(name, {}),
                http=self._http,
                clock=self.clock,
                live=self.config.live,
            )
        return self._providers[name]

    def checkout(
        self,
        user: str,
        pack: str,
        *,
        provider: str | None = None,
        currency: str | None = None,
        email: str | None = None,
        success_url: str | None = None,
        cancel_url: str | None = None,
    ) -> Checkout:
        """Open a payment page for a credit pack and return where to send the user.

        Credits are only given later, when the provider's webhook confirms the
        payment through :meth:`handle_webhook`.
        """
        _check_user(user)
        try:
            chosen = self.config.packs[pack]
        except KeyError:
            known = ", ".join(sorted(self.config.packs)) or "none"
            raise UnknownPack(f"no pack named {pack!r} (configured: {known})") from None
        gateway = self.provider(provider)
        currency = (currency or self.config.default_currency).upper()
        amount = chosen.price_in(currency)
        now = self.clock()
        order = Order(
            id=uuid.uuid4().hex,
            user=user,
            pack=chosen.name,
            credits=chosen.credits,
            amount=amount,
            currency=currency,
            provider=gateway.name,
            status="created",
            provider_ref=None,
            created_at=now,
            paid_at=None,
        )
        with self.store.tx() as conn:
            self.store.ensure_user(conn, user, self.config.default_plan, now)
            conn.execute(
                "INSERT INTO orders (id, user_id, pack, credits, amount, currency, provider, "
                "status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (order.id, user, order.pack, order.credits, str(amount), currency,
                 order.provider, order.status, now),
            )
        base = self.config.public_url
        request = CheckoutRequest(
            order=order,
            title=chosen.label or f"{chosen.credits} credits",
            success_url=success_url or f"{base}/return?order={order.id}",
            cancel_url=cancel_url or f"{base}/return?order={order.id}&cancelled=1",
            notify_url=f"{base}/webhooks/{gateway.name}",
            public_url=base,
            email=email,
        )
        try:
            session = gateway.create_checkout(request)
        except Exception:
            self._set_order_status(order.id, "error")
            raise
        with self.store.tx() as conn:
            conn.execute(
                "UPDATE orders SET status = 'pending', provider_ref = ? WHERE id = ?",
                (session.ref, order.id),
            )
        return Checkout(
            order_id=order.id,
            url=session.url,
            provider=gateway.name,
            pack=order.pack,
            credits=order.credits,
            amount=amount,
            currency=currency,
        )

    def handle_webhook(
        self,
        provider: str,
        *,
        headers: Mapping[str, str],
        body: bytes,
        query: Mapping[str, str] | None = None,
    ) -> WebhookResult:
        """Check a payment webhook and give the credits, exactly once.

        Providers retry webhooks, so the same payment can arrive many times;
        only the first one gives credits. A payment whose amount or currency
        does not match the order gives nothing. Raises
        :class:`~ficha.errors.InvalidSignature` for a forged webhook.
        """
        gateway = self.provider(provider)
        update = gateway.parse_webhook(headers, body, query or {})
        if update is None or update.order_id is None:
            return WebhookResult("ignored")
        order = self.order(update.order_id)
        if order is None or order.provider != gateway.name:
            return WebhookResult("unknown_order", update.order_id)
        if update.status == "pending":
            return WebhookResult("pending", order.id, order.user)
        if update.status == "failed":
            self._set_order_status(order.id, "failed", only_if_unpaid=True)
            return WebhookResult("failed", order.id, order.user)
        if (update.amount is not None and update.amount != order.amount) or (
            update.currency is not None and update.currency.upper() != order.currency
        ):
            self._set_order_status(order.id, "mismatch", only_if_unpaid=True)
            return WebhookResult("mismatch", order.id, order.user)
        now = self.clock()
        pack = self.config.packs.get(order.pack)
        with self.store.tx() as conn:
            row = conn.execute("SELECT status FROM orders WHERE id = ?", (order.id,)).fetchone()
            if row["status"] == "paid":
                return WebhookResult("duplicate", order.id, order.user)
            conn.execute(
                "UPDATE orders SET status = 'paid', paid_at = ?, "
                "provider_ref = COALESCE(?, provider_ref) WHERE id = ?",
                (now, update.ref, order.id),
            )
            self.store.add_entry(
                conn,
                user=order.user,
                delta=order.credits,
                kind="purchase",
                now=now,
                ref=order.id,
                key=f"order:{order.id}",
                note=f"{order.pack} ({order.amount} {order.currency} via {order.provider})",
            )
            if pack is not None and pack.plan is not None:
                conn.execute("UPDATE users SET plan = ? WHERE id = ?", (pack.plan, order.user))
        return WebhookResult("credited", order.id, order.user, order.credits)

    # Reports

    def report(self, since: float | None = None, until: float | None = None) -> Report:
        """Revenue, credits and model cost between two Unix times (default: all time)."""
        return build_report(self, since, until)

    def order(self, order_id: str) -> Order | None:
        """Look up one order by its id."""
        row = self.store.read().execute(
            "SELECT * FROM orders WHERE id = ?", (order_id,)
        ).fetchone()
        return None if row is None else self._to_order(row)

    def orders(self, user: str) -> list[Order]:
        """A user's orders, newest first."""
        rows = self.store.read().execute(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC", (user,)
        ).fetchall()
        return [self._to_order(row) for row in rows]

    def _set_order_status(
        self, order_id: str, status: str, *, only_if_unpaid: bool = False
    ) -> None:
        with self.store.tx() as conn:
            if only_if_unpaid:
                conn.execute(
                    "UPDATE orders SET status = ? WHERE id = ? AND status != 'paid'",
                    (status, order_id),
                )
            else:
                conn.execute("UPDATE orders SET status = ? WHERE id = ?", (status, order_id))

    @staticmethod
    def _to_order(row: sqlite3.Row) -> Order:
        return Order(
            id=row["id"],
            user=row["user_id"],
            pack=row["pack"],
            credits=row["credits"],
            amount=Decimal(row["amount"]),
            currency=row["currency"],
            provider=row["provider"],
            status=row["status"],
            provider_ref=row["provider_ref"],
            created_at=row["created_at"],
            paid_at=row["paid_at"],
        )
