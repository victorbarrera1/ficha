from __future__ import annotations

import json
import sys
from decimal import Decimal

import pytest

from ficha import ConfigError, Ficha, Price, UnknownModel, load_config, rough_tokens

CONFIG = {
    "pricing": {"credits_per_usd": 1000, "markup": 3},
    "models": {
        "small": {"input": 0.15, "output": 0.60, "cached_input": 0.075},
        "free-local": {"input": 0, "output": 0},
    },
}


@pytest.fixture
def priced(db_path, clock):
    with Ficha(db_path, CONFIG, clock=clock) as f:
        yield f


def test_price_uses_cost_markup_and_credit_value(priced):
    price = priced.price("small", input_tokens=1_000_000, output_tokens=1_000_000)
    assert price.cost_usd == Decimal("0.75")
    assert price.credits == 2250  # 0.75 USD * 3 markup * 1000 credits per USD


def test_price_rounds_up_to_one_credit(priced):
    price = priced.price("small", input_tokens=10)
    assert price.credits == 1
    assert price.cost_usd > 0


def test_cached_input_has_its_own_rate(priced):
    price = priced.price("small", cached_input_tokens=1_000_000)
    assert price.cost_usd == Decimal("0.075")


def test_free_model_costs_nothing(priced):
    assert priced.price("free-local", input_tokens=500, output_tokens=500) == Price(0, Decimal(0))


def test_unknown_model_names_the_configured_ones(priced):
    with pytest.raises(UnknownModel, match="small"):
        priced.price("gpt-unknown", input_tokens=1)


def test_negative_tokens_are_rejected(priced):
    with pytest.raises(ValueError):
        priced.price("small", input_tokens=-1)


def test_estimate_accepts_text_or_token_count(priced):
    from_text = priced.estimate("small", "x" * 4000, max_output_tokens=500)
    from_count = priced.estimate("small", 1000, max_output_tokens=500)
    assert from_text == from_count


def test_rough_tokens():
    assert rough_tokens("") == 0
    assert rough_tokens("hi") == 1
    assert rough_tokens("a" * 400) == 100


def test_settle_with_price_records_your_cost(priced):
    priced.grant("ana", 100)
    with priced.hold("ana", priced.estimate("small", 2000, 1000)) as hold:
        hold.settle(priced.price("small", input_tokens=2000, output_tokens=200))
    row = priced.store.read().execute(
        "SELECT cost_usd FROM entries WHERE kind = 'charge'"
    ).fetchone()
    assert Decimal(row["cost_usd"]) == Decimal("0.00042")


def test_charge_accepts_a_price(priced):
    priced.grant("ana", 100)
    assert priced.charge("ana", priced.price("small", output_tokens=10_000)) == 82


def test_config_from_json_file(tmp_path):
    path = tmp_path / "ficha.json"
    path.write_text(json.dumps(CONFIG), encoding="utf-8")
    assert load_config(path).models["small"].output == Decimal("0.6")


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib needs Python 3.11")
def test_config_from_toml_file(tmp_path):
    path = tmp_path / "ficha.toml"
    path.write_text(
        '[pricing]\ncredits_per_usd = 1000\n\n[models.small]\ninput = 0.15\noutput = 0.6\n',
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.credits_per_usd == 1000
    assert config.models["small"].input == Decimal("0.15")


@pytest.mark.parametrize(
    "raw, message",
    [
        ({"mode": "prod"}, "mode"),
        ({"pricing": {"markup": -1}}, "markup"),
        ({"pricing": {"credits_per_usd": "lots"}}, "credits_per_usd"),
        ({"models": {"x": {"input": True}}}, "models.x.input"),
        ({"models": "small"}, "models"),
    ],
)
def test_bad_config_values_are_named(raw, message):
    with pytest.raises(ConfigError, match=message):
        load_config(raw)


def test_missing_config_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.toml")
