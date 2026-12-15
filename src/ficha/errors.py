"""Exceptions raised by ficha."""

from __future__ import annotations


class FichaError(Exception):
    """Base class for every error raised by ficha."""


class ConfigError(FichaError):
    """The configuration is missing something or has a wrong value."""


class NotEnoughCredits(FichaError):
    """The user does not have enough credits for this request."""

    def __init__(self, user: str, needed: int, available: int) -> None:
        self.user = user
        self.needed = needed
        self.available = available
        super().__init__(
            f"user {user!r} needs {needed} credits but has {available} available"
        )


class RateLimited(FichaError):
    """The user went over a request limit of their plan."""

    def __init__(
        self, user: str, feature: str, window: str, limit: int, retry_after: float
    ) -> None:
        self.user = user
        self.feature = feature
        self.window = window
        self.limit = limit
        self.retry_after = retry_after
        super().__init__(
            f"user {user!r} reached {limit} requests per {window} for {feature!r}; "
            f"try again in {retry_after:.0f}s"
        )


class RequestTooLarge(FichaError):
    """One request asks for more credits than the user's plan allows."""

    def __init__(self, user: str, credits: int, maximum: int) -> None:
        self.user = user
        self.credits = credits
        self.maximum = maximum
        super().__init__(
            f"user {user!r} asked for {credits} credits in one request; "
            f"their plan allows {maximum}"
        )


class HoldClosed(FichaError):
    """The hold was already settled or released."""


class UnknownModel(FichaError):
    """No price is configured for that model."""


class UnknownPack(FichaError):
    """No credit pack with that name is configured."""


class UnknownProvider(FichaError):
    """No payment provider with that name is available."""


class InvalidSignature(FichaError):
    """A webhook did not carry a valid signature."""


class ProviderError(FichaError):
    """A payment provider answered with an error."""
