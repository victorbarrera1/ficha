"""Payment providers ficha can send users to."""

from __future__ import annotations

from ..errors import UnknownProvider
from .base import (
    CheckoutRequest,
    CheckoutSession,
    HttpFn,
    Order,
    PaymentUpdate,
    Provider,
)
from .fake import FakeProvider
from .flow import FlowProvider
from .mercadopago import MercadoPagoProvider
from .stripe import StripeProvider

_REGISTRY: dict[str, type[Provider]] = {
    FakeProvider.name: FakeProvider,
    FlowProvider.name: FlowProvider,
    MercadoPagoProvider.name: MercadoPagoProvider,
    StripeProvider.name: StripeProvider,
}


def register_provider(cls: type[Provider]) -> type[Provider]:
    """Make your own :class:`Provider` subclass available by its ``name``."""
    if not cls.name:
        raise ValueError("a provider class needs a non-empty 'name'")
    _REGISTRY[cls.name] = cls
    return cls


def provider_class(name: str) -> type[Provider]:
    try:
        return _REGISTRY[name]
    except KeyError:
        known = ", ".join(sorted(_REGISTRY))
        raise UnknownProvider(f"no payment provider named {name!r} (available: {known})") from None


def available_providers() -> list[str]:
    return sorted(_REGISTRY)


__all__ = [
    "CheckoutRequest",
    "CheckoutSession",
    "FakeProvider",
    "FlowProvider",
    "HttpFn",
    "MercadoPagoProvider",
    "Order",
    "PaymentUpdate",
    "Provider",
    "StripeProvider",
    "available_providers",
    "provider_class",
    "register_provider",
]
