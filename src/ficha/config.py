"""Configuration: model prices, plans and request limits.

A configuration can come from a TOML file (Python 3.11+, or 3.10 with
``tomli`` installed), a JSON file or a plain ``dict``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping

from .errors import ConfigError

WINDOWS = {"per_minute": 60, "per_hour": 3600, "per_day": 86400}


@dataclass(frozen=True)
class Limit:
    """How many requests a feature allows in one time window."""

    window: str
    seconds: int
    max_requests: int


@dataclass(frozen=True)
class Plan:
    """What a group of users gets: free credits each month and request limits."""

    name: str
    free_credits_monthly: int = 0
    limits: Mapping[str, tuple[Limit, ...]] = field(default_factory=dict)
    max_credits_per_request: int | None = None


@dataclass(frozen=True)
class ModelPrice:
    """What a model costs you, in US dollars per million tokens."""

    name: str
    input: Decimal
    output: Decimal
    cached_input: Decimal | None = None


@dataclass(frozen=True)
class Config:
    """Everything ficha needs to know about your pricing."""

    mode: str = "test"
    default_currency: str = "USD"
    default_plan: str = "free"
    credits_per_usd: Decimal = Decimal(100)
    markup: Decimal = Decimal(1)
    models: Mapping[str, ModelPrice] = field(default_factory=dict)
    plans: Mapping[str, Plan] = field(default_factory=dict)

    @property
    def live(self) -> bool:
        return self.mode == "live"

    def plan(self, name: str) -> Plan:
        """The plan with that name, or an empty plan with no extras or limits."""
        return self.plans.get(name) or Plan(name=name)


def _decimal(value: Any, where: str) -> Decimal:
    if isinstance(value, bool):
        raise ConfigError(f"{where} must be a number, got {value!r}")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ConfigError(f"{where} must be a number, got {value!r}") from None
    if not result.is_finite() or result < 0:
        raise ConfigError(f"{where} must be a positive number, got {value!r}")
    return result


def _int(value: Any, where: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ConfigError(f"{where} must be a whole number >= {minimum}, got {value!r}")
    return value


def _table(value: Any, where: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where} must be a table")
    return value


def _parse_plan(name: str, raw: Mapping[str, Any]) -> Plan:
    where = f"plans.{name}"
    limits: dict[str, tuple[Limit, ...]] = {}
    for feature, rules in _table(raw.get("limits"), f"{where}.limits").items():
        rules = _table(rules, f"{where}.limits.{feature}")
        parsed = []
        for window, max_requests in rules.items():
            if window not in WINDOWS:
                raise ConfigError(
                    f"{where}.limits.{feature}.{window}: use per_minute, per_hour or per_day"
                )
            parsed.append(
                Limit(
                    window=window[len("per_"):],
                    seconds=WINDOWS[window],
                    max_requests=_int(
                        max_requests, f"{where}.limits.{feature}.{window}", minimum=1
                    ),
                )
            )
        limits[feature] = tuple(parsed)
    max_per_request = raw.get("max_credits_per_request")
    return Plan(
        name=name,
        free_credits_monthly=_int(
            raw.get("free_credits_monthly", 0), f"{where}.free_credits_monthly"
        ),
        limits=limits,
        max_credits_per_request=None
        if max_per_request is None
        else _int(max_per_request, f"{where}.max_credits_per_request", minimum=1),
    )


def _parse_model(name: str, raw: Mapping[str, Any]) -> ModelPrice:
    where = f"models.{name}"
    cached = raw.get("cached_input")
    return ModelPrice(
        name=name,
        input=_decimal(raw.get("input", 0), f"{where}.input"),
        output=_decimal(raw.get("output", 0), f"{where}.output"),
        cached_input=None if cached is None else _decimal(cached, f"{where}.cached_input"),
    )


def parse_config(raw: Mapping[str, Any]) -> Config:
    """Build a :class:`Config` from a plain mapping, checking every value."""
    raw = _table(raw, "config")
    mode = raw.get("mode", "test")
    if mode not in ("test", "live"):
        raise ConfigError("mode must be 'test' or 'live'")
    pricing = _table(raw.get("pricing"), "pricing")
    return Config(
        mode=mode,
        default_currency=str(raw.get("default_currency", "USD")).upper(),
        default_plan=str(raw.get("default_plan", "free")),
        credits_per_usd=_decimal(
            pricing.get("credits_per_usd", 100), "pricing.credits_per_usd"
        ),
        markup=_decimal(pricing.get("markup", 1), "pricing.markup"),
        models={
            name: _parse_model(name, _table(value, f"models.{name}"))
            for name, value in _table(raw.get("models"), "models").items()
        },
        plans={
            name: _parse_plan(name, _table(value, f"plans.{name}"))
            for name, value in _table(raw.get("plans"), "plans").items()
        },
    )


def _read_toml(path: Path) -> Mapping[str, Any]:
    try:
        import tomllib  # type: ignore[import-not-found]
    except ModuleNotFoundError:  # Python 3.10
        try:
            import tomli as tomllib  # type: ignore[import-not-found,no-redef]
        except ModuleNotFoundError:
            raise ConfigError(
                "reading TOML on Python 3.10 needs 'pip install tomli'; "
                "or use a JSON config file"
            ) from None
    with path.open("rb") as fh:
        return tomllib.load(fh)


def load_config(
    source: str | os.PathLike[str] | Mapping[str, Any] | Config | None,
) -> Config:
    """Load a configuration from a path, a mapping or an existing :class:`Config`."""
    if source is None:
        return Config()
    if isinstance(source, Config):
        return source
    if isinstance(source, Mapping):
        return parse_config(source)
    path = Path(source)
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    if path.suffix == ".json":
        with path.open(encoding="utf-8") as fh:
            return parse_config(json.load(fh))
    return parse_config(_read_toml(path))
