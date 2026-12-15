"""ficha: charge your users for AI usage with credits, plans and limits."""

from .config import Config, load_config
from .core import Ficha
from .errors import (
    ConfigError,
    FichaError,
    HoldClosed,
    NotEnoughCredits,
    RateLimited,
    RequestTooLarge,
    UnknownModel,
)
from .holds import Hold
from .pricing import Price, rough_tokens
from .store import Entry

__version__ = "0.1.0.dev0"

__all__ = [
    "Config",
    "ConfigError",
    "Entry",
    "Ficha",
    "FichaError",
    "Hold",
    "HoldClosed",
    "NotEnoughCredits",
    "Price",
    "RateLimited",
    "RequestTooLarge",
    "UnknownModel",
    "__version__",
    "load_config",
    "rough_tokens",
]
