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


class HoldClosed(FichaError):
    """The hold was already settled or released."""


class UnknownModel(FichaError):
    """No price is configured for that model."""
