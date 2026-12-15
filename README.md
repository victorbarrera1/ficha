# ficha

**Charge the users of your AI app by usage: credits, free plans, rate limits and payments
with Mercado Pago, Flow or Stripe. One Python package, one SQLite file, no other services.**

![ficha demo: a user gets free credits, pays for an AI answer, hits a rate limit and buys a pack](docs/demo.gif)

[![CI](https://github.com/victorbarrera1/ficha/actions/workflows/ci.yml/badge.svg)](https://github.com/victorbarrera1/ficha/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![No dependencies](https://img.shields.io/badge/dependencies-none-brightgreen.svg)](pyproject.toml)

## What it does

You built something with an LLM and people want to use it. Every request costs you money,
so you need to charge for it. The usual answers (Stripe Billing meters, Lago, Flexprice,
Orb) assume a company: a Postgres and Redis to run, weeks of setup, or a card processor that
does not work where you live. ficha is the small version for a solo builder:

- **Credits**: every user has a balance. Give credits, charge them, see the history.
- **Pay what it really cost**: turn token counts into credits with your own model prices
  and markup. Reserve credits before a slow LLM call and charge the real amount after.
- **Plans**: free credits that top up once a month, request limits per minute, hour or day,
  and a cap per request. A pack can move the buyer to a better plan.
- **Sell credit packs** with **Mercado Pago** (Argentina, Brazil, Chile, Colombia, Mexico,
  Peru, Uruguay), **Flow** (Chile: Webpay, cards, transfers) or **Stripe**. Prices in
  CLP, MXN, ARS, BRL, USD or any currency your provider takes.
- **Webhooks done right**: signatures checked, the payment confirmed with the provider's API,
  amount and currency compared with the order, and credits given exactly once.
- **Margin report**: revenue against model cost, so you know if you are making money.
- **A test mode** with a fake payment provider and a demo store, so you can try everything
  without an account anywhere.

It is a library first (`from ficha import Ficha`), with a `ficha` command and a small web
server for webhooks. It only uses the Python standard library (plus `tomli` on
Python 3.10, to read TOML).

## Install

```bash
pip install git+https://github.com/victorbarrera1/ficha
ficha demo
```

`ficha demo` runs the whole flow above, offline, with a simulated model.

## Usage

### 1. Describe your prices

```bash
ficha init   # writes a commented ficha.toml
```

```toml
default_currency = "CLP"

[pricing]
credits_per_usd = 1000   # 1 credit = 0.1 US cent of model cost...
markup = 3               # ...times 3

[models.my-model]        # what your provider charges you, USD per million tokens
input = 2.50
output = 10.00

[plans.free]
free_credits_monthly = 500
limits.chat = { per_minute = 5, per_day = 100 }

[packs.starter]
credits = 10000
price = { CLP = 4990, USD = 5 }

[providers.mercadopago]
access_token = "env:MP_ACCESS_TOKEN"
```

### 2. Charge for each request

```python
from ficha import Ficha, NotEnoughCredits, RateLimited

billing = Ficha("app.db", "ficha.toml")

def answer(user_id: str, prompt: str) -> str:
    estimate = billing.estimate("my-model", prompt, max_output_tokens=1000)
    try:
        with billing.hold(user_id, estimate, feature="chat") as hold:
            response = call_your_llm(prompt)          # OpenAI, Anthropic, Gemini, local...
            hold.settle(billing.price(
                "my-model",
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
            ))
    except NotEnoughCredits:
        return "You are out of credits."
    except RateLimited as exc:
        return f"Try again in {exc.retry_after:.0f} seconds."
    return response.text
```

The hold sets the worst case aside so two requests at once cannot overdraw a balance. If
your code raises, the hold is released and nothing is charged. If a worker dies, the hold
expires on its own. For flat prices, `billing.charge(user_id, 20, feature="summary")` is
enough.

### 3. Sell credit packs

```python
checkout = billing.checkout(user_id, "starter", email=user_email)
redirect(checkout.url)   # Mercado Pago, Flow or Stripe payment page
```

Point your provider's webhook at `https://your-app/webhooks/mercadopago` (or `flow`,
`stripe`) and pass what arrives to ficha:

```python
result = billing.handle_webhook("mercadopago", headers=headers, body=raw_body, query=query)
# result.outcome: credited, duplicate, pending, failed, mismatch, unknown_order or ignored
```

Full apps: [FastAPI](examples/fastapi_app.py), [Flask](examples/flask_app.py),
[no framework, offline](examples/quickstart.py). Or run `ficha serve`, which receives the
webhooks for you and, in test mode, shows a small store at `http://localhost:8000`.

### 4. Check your margin

```console
$ ficha report --days 30
Revenue:             149700 CLP
Credits sold:        300,000
Credits spent:       212,460
Model cost:          70.82 USD
Revenue in USD:      157.19 USD
Margin:              86.37 USD
```

## Configuration

| Key | What it is | Default |
| --- | --- | --- |
| `mode` | `test` or `live`. In test mode live Stripe keys are refused, sandboxes are used and the demo pages are on. | `test` |
| `default_currency` | Currency for checkouts when none is given. | `USD` |
| `default_plan` | Plan of new users. | `free` |
| `pricing.credits_per_usd`, `pricing.markup` | Credits for one dollar of model cost, and your multiplier. | `100`, `1` |
| `models.<name>` | `input`, `output` and optional `cached_input`, in USD per million tokens. | |
| `plans.<name>` | `free_credits_monthly`, `max_credits_per_request`, `limits.<feature>` with `per_minute`, `per_hour`, `per_day`. | |
| `packs.<name>` | `credits`, `price` per currency, optional `label` and `plan`. | |
| `providers.<name>` | Provider settings, see below. A value `"env:NAME"` is read from the environment. | |
| `server.public_url` | Your public address, used for webhook and return links. | `http://localhost:8000` |
| `report.usd_rates` | US dollars per unit of each currency, for the margin report. | |

Configuration can also be a `dict`, a JSON file or a `Config` object.

## Payment providers

| Provider | Where | Settings (or environment variables) | Webhook check |
| --- | --- | --- | --- |
| `mercadopago` | AR, BR, CL, CO, MX, PE, UY | `access_token` (`MP_ACCESS_TOKEN`), optional `webhook_secret` (`MP_WEBHOOK_SECRET`), `sandbox_url` | `x-signature`, then the payment is read from the API |
| `flow` | CL | `api_key`, `secret_key` (`FLOW_API_KEY`, `FLOW_SECRET_KEY`), `sandbox` | the token is confirmed with `payment/getStatus` |
| `stripe` | where Stripe takes your business (BR and MX in Latin America) | `secret_key` (`STRIPE_SECRET_KEY`), `webhook_secret` (`STRIPE_WEBHOOK_SECRET`) | `Stripe-Signature`, 5 minute tolerance |
| `fake` | anywhere, test mode only | none | HMAC with a local secret |

Another provider is one class away: subclass `ficha.Provider`, implement `create_checkout`
and `parse_webhook`, and call `register_provider`.

## Command line

```text
ficha demo                     the whole flow, offline
ficha init                     write a starter ficha.toml
ficha balance USER             credits a user can spend
ficha grant USER CREDITS       give credits (support, promos)
ficha charge USER CREDITS      take credits
ficha history USER             a user's movements
ficha plan USER [PLAN]         show or change a plan
ficha price MODEL --input N --output N
ficha packs                    packs for sale
ficha buy USER PACK            open a payment page
ficha report [--days N]        revenue, model cost and margin
ficha serve [--port 8000]      webhook server (+ demo store in test mode)
```

`--db` (or `FICHA_DB`) picks the SQLite file and `--config` (or `FICHA_CONFIG`) the
configuration; `ficha.toml` in the current folder is used when present.

## Before you go live

1. Try a full purchase with your provider's test credentials and a public URL (for example
   a tunnel) so the webhook can reach you.
2. Set `mode = "live"`, your live keys and `server.public_url` with HTTPS.
3. Set the webhook secret of Mercado Pago or Stripe.
4. Back up the SQLite file: it is your ledger.

## How it stays correct

- Every change of balance is a row in an append-only ledger, written in a SQLite
  transaction. Balances are never stored apart from it.
- Grants, charges and purchases can carry an idempotency key, so a retry does not count twice.
- A webhook gives credits only once per order, and only if the paid amount and currency match.
- Holds count against the balance until settled, released or expired.
- Amounts are `Decimal`, never floats.

## Limits

ficha is for one app on one server (SQLite in WAL mode handles many threads and processes on
one machine, not several machines). It sells one-off packs, not recurring subscriptions, and
it does not issue invoices, handle taxes or refunds. Those stay with your payment provider.

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for the
development setup, and [SECURITY.md](SECURITY.md) to report a vulnerability privately.

## License

[MIT](LICENSE)
