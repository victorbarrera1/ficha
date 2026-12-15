from __future__ import annotations

import json

import pytest

from ficha.cli import main


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FICHA_CONFIG", raising=False)
    monkeypatch.delenv("FICHA_DB", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    config = tmp_path / "ficha.json"
    config.write_text(
        json.dumps(
            {
                "default_currency": "USD",
                "models": {"m": {"input": 1, "output": 2}},
                "plans": {"free": {}, "pro": {}},
                "packs": {"starter": {"credits": 100, "price": {"USD": 5}}},
            }
        ),
        encoding="utf-8",
    )

    def call(*args):
        code = main(["--db", str(tmp_path / "t.db"), "--config", str(config), *args])
        out = capsys.readouterr()
        return code, out.out, out.err

    return call


def test_demo_runs_offline(capsys, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    assert main(["demo", "--fast"]) == 0
    out = capsys.readouterr().out
    assert "credited +10000 credits" in out
    assert "duplicate" in out
    assert "429" in out
    assert "Margin:" in out


def test_init_writes_a_config_that_loads(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["init"]) == 0
    assert (tmp_path / "ficha.toml").exists()
    assert main(["init"]) == 1
    assert main(["--config", "ficha.toml", "--db", "x.db", "packs"]) == 0
    out = capsys.readouterr().out
    assert "starter" in out and "pro" in out


def test_credit_commands(run):
    assert run("grant", "ana", "50")[1].strip() == "Gave 50 credits to ana. Balance: 50"
    assert run("charge", "ana", "20", "--feature", "chat")[0] == 0
    assert run("balance", "ana")[1].strip() == "30"
    history = run("history", "ana")[1]
    assert "chat" in history and "+50" in history
    code, _, err = run("charge", "ana", "999")
    assert code == 1 and "needs 999 credits" in err


def test_plan_and_price(run):
    assert run("plan", "ana")[1].strip() == "free"
    assert run("plan", "ana", "pro")[1].strip() == "pro"
    out = run("price", "m", "--input", "1000000", "--output", "1000000")[1]
    assert out.startswith("300 credits")


def test_buy_and_report(run):
    code, out, _ = run("buy", "ana", "starter")
    assert code == 0 and "/fake-pay/" in out
    assert "Paid orders:         0" in run("report", "--days", "1")[1]


def test_unknown_pack_is_a_clean_error(run):
    code, _, err = run("buy", "ana", "nope")
    assert code == 1 and err.startswith("ficha: ")
