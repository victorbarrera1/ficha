# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.1] - 2026-12-15

### Fixed

- The Flask example answers 402 when a user is out of credits instead of failing with a 500.
- The FastAPI and Flask examples install ficha from GitHub, since it is not on PyPI, and say
  to run `ficha init` first.
- The README says that Python 3.10 also installs `tomli` to read TOML.

## [0.1.0] - 2026-12-15

### Added

- Credit ledger in SQLite with grants, charges, history and idempotency keys.
- Holds: reserve credits before an LLM call, charge the real cost after, release on errors,
  expire on their own.
- Token pricing per model with credits per dollar and markup, and cost estimates.
- Plans with monthly free credits, request limits per minute, hour or day and a cap per request.
- Credit packs sold through Mercado Pago, Flow, Stripe and a fake test provider, with webhooks
  that check signatures, amounts and currencies and credit each order once.
- WSGI server for webhooks, with a demo store and fake payment page in test mode.
- Margin report: revenue, credits, model cost and margin in USD.
- `ficha` command: `demo`, `init`, `balance`, `grant`, `charge`, `history`, `plan`, `price`,
  `packs`, `buy`, `report` and `serve`.
- Examples for FastAPI, Flask and plain Python.

[Unreleased]: https://github.com/victorbarrera1/ficha/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/victorbarrera1/ficha/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/victorbarrera1/ficha/releases/tag/v0.1.0
