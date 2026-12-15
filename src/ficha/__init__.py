"""ficha: charge your users for AI usage with credits, plans and limits."""

from .config import Config, load_config
from .core import Checkout, Ficha, WebhookResult
from .errors import (
    ConfigError,
    FichaError,
    HoldClosed,
    InvalidSignature,
    NotEnoughCredits,
    ProviderError,
    RateLimited,
    RequestTooLarge,
    UnknownModel,
    UnknownPack,
    UnknownProvider,
)
from .holds import Hold
from .pricing import Price, rough_tokens
from .providers import Order, Provider, register_provider
from .report import Report
from .store import Entry

__version__ = "0.1.0.dev0"

__all__ = [
    "Checkout",
    "Config",
    "ConfigError",
    "Entry",
    "Ficha",
    "FichaError",
    "Hold",
    "HoldClosed",
    "InvalidSignature",
    "NotEnoughCredits",
    "Order",
    "Price",
    "Provider",
    "ProviderError",
    "RateLimited",
    "Report",
    "RequestTooLarge",
    "UnknownModel",
    "UnknownPack",
    "UnknownProvider",
    "WebhookResult",
    "__version__",
    "load_config",
    "register_provider",
    "rough_tokens",
]
