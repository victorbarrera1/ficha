"""What every payment provider must do, plus small shared helpers."""

from __future__ import annotations

import os
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from ..errors import ConfigError, ProviderError

HttpFn = Callable[[str, str, Mapping[str, str], "bytes | None"], "tuple[int, bytes]"]
Status = Literal["paid", "pending", "failed"]


@dataclass(frozen=True)
class Order:
    """A user's attempt to buy a credit pack."""

    id: str
    user: str
    pack: str
    credits: int
    amount: Decimal
    currency: str
    provider: str
    status: str
    provider_ref: str | None
    created_at: float
    paid_at: float | None


@dataclass(frozen=True)
class CheckoutRequest:
    """Everything a provider needs to open a payment page."""

    order: Order
    title: str
    success_url: str
    cancel_url: str
    notify_url: str
    public_url: str
    email: str | None = None


@dataclass(frozen=True)
class CheckoutSession:
    """Where to send the user to pay."""

    url: str
    ref: str | None = None


@dataclass(frozen=True)
class PaymentUpdate:
    """What a provider says about a payment, after checking it."""

    order_id: str | None
    status: Status
    amount: Decimal | None = None
    currency: str | None = None
    ref: str | None = None


def urllib_http(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None
) -> tuple[int, bytes]:
    """Default HTTP client: the standard library, with a 30 second timeout."""
    request = urllib.request.Request(url, data=body, method=method, headers=dict(headers))
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        raise ProviderError(f"could not reach {url}: {exc.reason}") from exc


def lower_keys(headers: Mapping[str, str]) -> dict[str, str]:
    return {key.lower(): value for key, value in headers.items()}


class Provider(ABC):
    """Base class for payment providers.

    A provider opens a payment page (:meth:`create_checkout`) and turns a
    webhook into a checked :class:`PaymentUpdate` (:meth:`parse_webhook`).
    It never gives credits itself: :class:`ficha.Ficha` does that, once.
    """

    name: str = ""
    #: Providers that move no real money, such as ``fake``, set this to True.
    test_only: bool = False

    def __init__(
        self,
        settings: Mapping[str, Any] | None = None,
        *,
        http: HttpFn | None = None,
        clock: Callable[[], float] = time.time,
        live: bool = False,
    ) -> None:
        self.settings = dict(settings or {})
        #: True when ficha runs in ``mode = "live"`` and real money moves.
        self.live = live
        self.http = http or urllib_http
        self.clock = clock

    def setting(self, key: str, env: str | None = None, *, required: bool = True) -> str | None:
        """Read a setting, from the config or from an environment variable.

        A value written as ``"env:NAME"`` is read from the variable ``NAME``,
        so secrets can stay out of the config file.
        """
        value = self.settings.get(key)
        if isinstance(value, str) and value.startswith("env:"):
            value = os.environ.get(value[4:])
        if value in (None, "") and env:
            value = os.environ.get(env)
        if value in (None, "") and required:
            hint = f" or set the {env} environment variable" if env else ""
            raise ConfigError(
                f"provider {self.name!r} needs '{key}' in [providers.{self.name}]{hint}"
            )
        return None if value is None else str(value)

    def flag(self, key: str, default: bool) -> bool:
        value = self.settings.get(key, default)
        if isinstance(value, str):
            return value.lower() in ("1", "true", "yes")
        return bool(value)

    @abstractmethod
    def create_checkout(self, request: CheckoutRequest) -> CheckoutSession:
        """Open a payment page for ``request.order`` and return its URL."""

    @abstractmethod
    def parse_webhook(
        self, headers: Mapping[str, str], body: bytes, query: Mapping[str, str]
    ) -> PaymentUpdate | None:
        """Check a webhook and return the payment it is about, or None to ignore it.

        Raise :class:`~ficha.errors.InvalidSignature` for a forged webhook.
        """
