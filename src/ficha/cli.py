"""The ``ficha`` command: try ficha, manage credits and run the webhook server."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .core import Ficha
from .errors import FichaError, NotEnoughCredits, RateLimited

STARTER_CONFIG = """\
# ficha configuration. Docs: https://github.com/victorbarrera1/ficha
mode = "test"                 # "live" only when real money should move
default_currency = "USD"      # CLP, MXN, ARS, BRL, COP, PEN, UYU...
default_plan = "free"

[pricing]
credits_per_usd = 100         # 1 credit = 1 US cent of model cost...
markup = 3                    # ...times 3, so you keep a margin

# What your model provider charges you, in USD per million tokens.
# Copy the numbers from your provider's pricing page.
[models.my-model]
input = 0.15
output = 0.60

[plans.free]
free_credits_monthly = 50     # topped up to 50 once a month
max_credits_per_request = 200
limits.chat = { per_minute = 5, per_day = 100 }

[plans.pro]
free_credits_monthly = 2000
limits.chat = { per_minute = 60 }

[packs.starter]
label = "Starter"
credits = 1000
price = { USD = 5, CLP = 4990, MXN = 99 }

[packs.pro]
label = "Pro (also moves you to the pro plan)"
credits = 5000
price = { USD = 20, CLP = 19990, MXN = 399 }
plan = "pro"

[server]
public_url = "http://localhost:8000"   # your public HTTPS address in production

# Payment providers. Keys can also come from environment variables.
[providers.fake]                       # no real money, for trying things out

# [providers.mercadopago]              # MP_ACCESS_TOKEN, MP_WEBHOOK_SECRET
# access_token = "env:MP_ACCESS_TOKEN"

# [providers.flow]                     # FLOW_API_KEY, FLOW_SECRET_KEY
# api_key = "env:FLOW_API_KEY"
# secret_key = "env:FLOW_SECRET_KEY"

# [providers.stripe]                   # STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET
# secret_key = "env:STRIPE_SECRET_KEY"

[report]
usd_rates = { CLP = 0.00105, MXN = 0.055 }  # USD per unit, for the margin report
"""


def _utf8_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except (ValueError, OSError):
                pass


def _color(code: str, text: str) -> str:
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return text
    return f"\033[{code}m{text}\033[0m"


def _bold(text: str) -> str:
    return _color("1", text)


def _green(text: str) -> str:
    return _color("32", text)


def _red(text: str) -> str:
    return _color("31", text)


def _dim(text: str) -> str:
    return _color("2", text)


def _default_config() -> str | None:
    if os.environ.get("FICHA_CONFIG"):
        return os.environ["FICHA_CONFIG"]
    return "ficha.toml" if Path("ficha.toml").exists() else None


def _open(args: argparse.Namespace) -> Ficha:
    return Ficha(args.db, args.config)


def cmd_init(args: argparse.Namespace) -> int:
    path = Path(args.path)
    if path.exists() and not args.force:
        print(f"{path} already exists (use --force to replace it)", file=sys.stderr)
        return 1
    path.write_text(STARTER_CONFIG, encoding="utf-8")
    print(f"Wrote {path}. Edit the model prices and packs, then run: ficha serve")
    return 0


def cmd_balance(args: argparse.Namespace) -> int:
    with _open(args) as ficha:
        print(ficha.balance(args.user))
    return 0


def cmd_grant(args: argparse.Namespace) -> int:
    with _open(args) as ficha:
        balance = ficha.grant(args.user, args.credits, reason=args.reason)
    print(f"Gave {args.credits} credits to {args.user}. Balance: {balance}")
    return 0


def cmd_charge(args: argparse.Namespace) -> int:
    with _open(args) as ficha:
        balance = ficha.charge(args.user, args.credits, feature=args.feature)
    print(f"Charged {args.credits} credits to {args.user}. Balance: {balance}")
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    with _open(args) as ficha:
        entries = ficha.history(args.user, limit=args.limit)
    for entry in entries:
        when = datetime.fromtimestamp(entry.created_at, timezone.utc).strftime("%Y-%m-%d %H:%M")
        what = entry.feature or entry.note or ""
        print(f"{when}  {entry.delta:>+8}  {entry.kind:<9} {what}")
    if not entries:
        print("No history yet.")
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    with _open(args) as ficha:
        if args.plan:
            ficha.set_plan(args.user, args.plan)
        print(ficha.plan_of(args.user))
    return 0


def cmd_price(args: argparse.Namespace) -> int:
    with _open(args) as ficha:
        price = ficha.price(
            args.model,
            input_tokens=args.input,
            output_tokens=args.output,
            cached_input_tokens=args.cached,
        )
    print(f"{price.credits} credits (model cost {price.cost_usd.normalize():f} USD)")
    return 0


def cmd_packs(args: argparse.Namespace) -> int:
    with _open(args) as ficha:
        packs = ficha.config.packs
    for pack in packs.values():
        prices = ", ".join(f"{amount} {code}" for code, amount in pack.prices.items())
        extra = f" + plan {pack.plan}" if pack.plan else ""
        print(f"{pack.name:<12} {pack.credits:>7} credits{extra}  ({prices})")
    if not packs:
        print("No packs. Add [packs.<name>] to your configuration.")
    return 0


def cmd_buy(args: argparse.Namespace) -> int:
    with _open(args) as ficha:
        checkout = ficha.checkout(
            args.user,
            args.pack,
            provider=args.provider,
            currency=args.currency,
            email=args.email,
        )
    print(f"Order {checkout.order_id}: {checkout.amount} {checkout.currency} via "
          f"{checkout.provider}")
    print(checkout.url)
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    since = None if args.days is None else time.time() - args.days * 86400
    with _open(args) as ficha:
        print(ficha.report(since=since).as_text())
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import serve

    with _open(args) as ficha:
        try:
            serve(ficha, args.host, args.port)
        except KeyboardInterrupt:
            print()
    return 0


DEMO_CONFIG = {
    "default_currency": "CLP",
    "pricing": {"credits_per_usd": 1000, "markup": 3},
    "models": {"demo-model": {"input": 2.50, "output": 10.00}},
    "plans": {"free": {"free_credits_monthly": 500, "limits": {"chat": {"per_minute": 3}}}},
    "packs": {"starter": {"credits": 10000, "price": {"CLP": 4990}}},
    "providers": {"fake": {}},
    "report": {"usd_rates": {"CLP": 0.00105}},
}


def _simulated_model(prompt: str) -> tuple[str, int, int]:
    """A stand-in for an LLM: no network, no key, predictable token counts."""
    answer = "Ficha is a small Python library that bills your AI app by usage."
    return answer, 1200 + len(prompt) * 40, 2600


def cmd_demo(args: argparse.Namespace) -> int:
    pause = 0 if args.fast else 0.6

    def step(title: str) -> None:
        time.sleep(pause)
        print()
        print(_bold(f"▸ {title}"))

    with tempfile.TemporaryDirectory() as folder, Ficha(
        Path(folder) / "demo.db", DEMO_CONFIG
    ) as ficha:
        print(_bold("ficha demo") + _dim("  (test mode, simulated model, no real money)"))

        step("A new user signs up on the free plan")
        print(f"  ana has {_green(str(ficha.balance('ana')))} free credits")

        step("ana asks the AI something")
        prompt = "What is ficha?"
        estimate = ficha.estimate("demo-model", prompt * 100, max_output_tokens=4000)
        with ficha.hold("ana", estimate, feature="chat") as hold:
            print(f"  held {estimate.credits} credits before calling the model")
            _, input_tokens, output_tokens = _simulated_model(prompt)
            price = ficha.price(
                "demo-model", input_tokens=input_tokens, output_tokens=output_tokens
            )
            hold.settle(price)
        print(
            f"  model used {input_tokens:,} + {output_tokens:,} tokens: "
            f"charged {_bold(str(price.credits))} credits, cost you "
            f"{price.cost_usd.normalize():f} USD"
        )
        print(f"  balance: {ficha.balance('ana')}")

        step("ana sends requests too fast (free plan: 3 per minute)")
        for _ in range(3):
            try:
                ficha.charge("ana", 5, feature="chat")
                print(f"  {_green('ok')}  5 credits")
            except RateLimited as exc:
                print(f"  {_red('429')} wait {exc.retry_after:.0f}s: {exc.limit} per {exc.window}")
            except NotEnoughCredits as exc:
                print(f"  {_red('402')} {exc}")

        step("ana buys the starter pack (fake provider, works like Mercado Pago)")
        checkout = ficha.checkout("ana", "starter")
        print(f"  checkout: {checkout.amount} {checkout.currency} -> {checkout.url}")
        fake = ficha.provider("fake")
        headers, body = fake.notification(  # type: ignore[attr-defined]
            checkout.order_id, status="paid", amount=checkout.amount, currency="CLP"
        )
        first = ficha.handle_webhook("fake", headers=headers, body=body)
        again = ficha.handle_webhook("fake", headers=headers, body=body)
        print(f"  webhook: {_green(first.outcome)} +{first.credits} credits")
        print(f"  same webhook again: {_dim(again.outcome)} (no double credit)")
        print(f"  balance: {_green(str(ficha.balance('ana')))}")

        step("Are you making money?")
        for line in ficha.report().as_text().splitlines():
            if line.startswith(("Revenue", "Credits sold", "Credits spent", "Model", "Margin")):
                print(f"  {line}")
        time.sleep(pause)
    print()
    print("Next: " + _bold("ficha init") + " to write your own ficha.toml")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ficha",
        description="Charge the users of your AI app by usage: credits, plans and payments.",
    )
    parser.add_argument("--version", action="version", version=f"ficha {__version__}")
    parser.add_argument(
        "--db", default=os.environ.get("FICHA_DB", "ficha.db"), help="SQLite file (FICHA_DB)"
    )
    parser.add_argument(
        "--config", default=_default_config(), help="ficha.toml or .json (FICHA_CONFIG)"
    )
    sub = parser.add_subparsers(dest="command", metavar="command")
    sub.required = True

    p = sub.add_parser("demo", help="see ficha work end to end, offline")
    p.add_argument("--fast", action="store_true", help="no pauses")
    p.set_defaults(run=cmd_demo)

    p = sub.add_parser("init", help="write a starter ficha.toml")
    p.add_argument("path", nargs="?", default="ficha.toml")
    p.add_argument("--force", action="store_true")
    p.set_defaults(run=cmd_init)

    p = sub.add_parser("balance", help="show a user's credits")
    p.add_argument("user")
    p.set_defaults(run=cmd_balance)

    p = sub.add_parser("grant", help="give credits to a user")
    p.add_argument("user")
    p.add_argument("credits", type=int)
    p.add_argument("--reason", default="grant")
    p.set_defaults(run=cmd_grant)

    p = sub.add_parser("charge", help="take credits from a user")
    p.add_argument("user")
    p.add_argument("credits", type=int)
    p.add_argument("--feature")
    p.set_defaults(run=cmd_charge)

    p = sub.add_parser("history", help="list a user's credit movements")
    p.add_argument("user")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(run=cmd_history)

    p = sub.add_parser("plan", help="show or change a user's plan")
    p.add_argument("user")
    p.add_argument("plan", nargs="?")
    p.set_defaults(run=cmd_plan)

    p = sub.add_parser("price", help="credits for a number of tokens")
    p.add_argument("model")
    p.add_argument("--input", type=int, default=0)
    p.add_argument("--output", type=int, default=0)
    p.add_argument("--cached", type=int, default=0)
    p.set_defaults(run=cmd_price)

    p = sub.add_parser("packs", help="list the credit packs for sale")
    p.set_defaults(run=cmd_packs)

    p = sub.add_parser("buy", help="open a payment page for a pack")
    p.add_argument("user")
    p.add_argument("pack")
    p.add_argument("--provider")
    p.add_argument("--currency")
    p.add_argument("--email")
    p.set_defaults(run=cmd_buy)

    p = sub.add_parser("report", help="revenue, model cost and margin")
    p.add_argument("--days", type=float, help="only the last N days")
    p.set_defaults(run=cmd_report)

    p = sub.add_parser("serve", help="run the webhook server (and the test store)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.set_defaults(run=cmd_serve)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _utf8_output()
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except FichaError as exc:
        print(f"ficha: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
