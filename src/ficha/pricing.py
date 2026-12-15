"""Turn tokens into credits using the prices in your configuration."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal

from .config import Config
from .errors import UnknownModel

MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class Price:
    """What one call costs: credits for your user, dollars for you."""

    credits: int
    cost_usd: Decimal


def rough_tokens(text: str) -> int:
    """A quick token estimate for budgeting: about 4 characters per token.

    It is good enough to size a hold. Charge the real numbers your provider
    returns after the call.
    """
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 4))


def _whole(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a whole number >= 0, got {value!r}")
    return value


def price_tokens(
    config: Config,
    model: str,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cached_input_tokens: int = 0,
) -> Price:
    """Price one call: your dollar cost, times markup, times credits per dollar.

    Credits are rounded up, so any call that used tokens costs at least one.
    """
    try:
        rates = config.models[model]
    except KeyError:
        known = ", ".join(sorted(config.models)) or "none"
        raise UnknownModel(
            f"no price for model {model!r} (configured: {known}); add it under [models]"
        ) from None
    _whole(input_tokens, "input_tokens")
    _whole(output_tokens, "output_tokens")
    _whole(cached_input_tokens, "cached_input_tokens")
    cached_rate = rates.input if rates.cached_input is None else rates.cached_input
    cost = (
        rates.input * input_tokens
        + cached_rate * cached_input_tokens
        + rates.output * output_tokens
    ) / MILLION
    credits = (cost * config.markup * config.credits_per_usd).to_integral_value(
        rounding=ROUND_CEILING
    )
    return Price(credits=int(credits), cost_usd=cost)
