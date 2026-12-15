# Contributing to ficha

Thanks for helping. ficha handles other people's money, so the bar is simple: every change
comes with tests, and nothing gives credits without a check.

## Set up

```bash
git clone https://github.com/victorbarrera1/ficha
cd ficha
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest
ruff check .
```

No payment account is needed: the tests use a fake HTTP client and the `fake` provider.

## Branches

We use git flow:

- `main` holds released versions only, each with a tag `vX.Y.Z`.
- `develop` is where work comes together.
- Work happens in `feature/<short-name>` branches made from `develop`, merged back with
  `git merge --no-ff` through a pull request.
- Releases go through `release/X.Y.Z`, urgent fixes through `hotfix/X.Y.Z`.

## Commits

Small commits, one topic each, in the form `type(scope): description`, with `feat`, `fix`,
`docs`, `test`, `refactor`, `style`, `chore` or `ci`. If the description needs "and" for two
different things, make two commits. Code and its tests can go in separate commits.

## Adding a payment provider

1. Subclass `ficha.Provider` in `src/ficha/providers/<name>.py`.
2. `create_checkout` opens the payment and returns its URL.
3. `parse_webhook` checks the signature, asks the provider's API for the payment when the
   webhook body cannot be trusted, and returns a `PaymentUpdate`.
4. Register it in `src/ficha/providers/__init__.py`.
5. Test it with `tests/fakehttp.py`: checkout, paid, pending, failed, wrong amount and
   forged webhooks. Link the official documentation you followed in the pull request.

## Pull requests

Describe what changes for a user of ficha, and how you tested it. CI must pass on Linux,
macOS and Windows.
