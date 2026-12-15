"""A small WSGI app: receives payment webhooks and, in test mode, a demo store.

Mount :func:`make_app` in any WSGI server, or run ``ficha serve``. Routes:

- ``POST /webhooks/<provider>``: payment notifications (always on).
- ``GET /return?order=<id>``: where users land after paying (always on).
- ``GET /health``: ``ok``.
- Test mode only: ``GET /`` (a store page), ``POST /buy``,
  ``GET|POST /fake-pay/<order>`` (the fake provider's payment page) and
  ``GET /balance?user=<id>``.

To use the webhook route from FastAPI, Flask or Django instead, call
:meth:`ficha.Ficha.handle_webhook` from your own view.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from html import escape
from typing import Any
from urllib.parse import parse_qs, quote
from wsgiref.simple_server import WSGIRequestHandler, make_server

from .core import Ficha
from .errors import (
    ConfigError,
    FichaError,
    InvalidSignature,
    ProviderError,
    UnknownProvider,
)

MAX_BODY = 1_000_000
StartResponse = Callable[[str, list[tuple[str, str]]], Any]

_STYLE = """
body{font-family:system-ui,sans-serif;max-width:34rem;margin:3rem auto;padding:0 1rem;
color:#1f2328;line-height:1.5}
h1{font-size:1.6rem}.banner{background:#fff4ce;border:1px solid #e3c46b;padding:.5rem .8rem;
border-radius:6px}.card{border:1px solid #d0d7de;border-radius:8px;padding:1rem;margin:1rem 0}
button{font:inherit;padding:.45rem 1rem;border-radius:6px;border:1px solid #1f883d;
background:#1f883d;color:#fff;cursor:pointer}button.alt{background:#fff;color:#1f2328;
border-color:#d0d7de}input,select{font:inherit;padding:.35rem;margin:.2rem 0 .6rem;width:100%;
box-sizing:border-box}code{background:#f6f8fa;padding:.1rem .3rem;border-radius:4px}
"""


def _page(title: str, body: str) -> bytes:
    return (
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{escape(title)}</title><style>{_STYLE}</style><body>{body}</body></html>"
    ).encode()


class _Request:
    def __init__(self, environ: dict[str, Any]) -> None:
        self.environ = environ
        self.method = environ.get("REQUEST_METHOD", "GET").upper()
        self.path = environ.get("PATH_INFO", "/") or "/"
        self.query = {k: v[0] for k, v in parse_qs(environ.get("QUERY_STRING", "")).items()}
        self._body: bytes | None = None

    @property
    def body(self) -> bytes:
        if self._body is None:
            try:
                length = int(self.environ.get("CONTENT_LENGTH") or 0)
            except ValueError:
                length = 0
            if length > MAX_BODY:
                raise _HttpError("413 Payload Too Large", "body too large")
            stream = self.environ.get("wsgi.input")
            self._body = stream.read(length) if stream and length > 0 else b""
        return self._body

    @property
    def form(self) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs(self.body.decode("utf-8", "replace")).items()}

    @property
    def headers(self) -> dict[str, str]:
        found = {}
        for key, value in self.environ.items():
            if key.startswith("HTTP_"):
                found[key[5:].replace("_", "-").lower()] = value
        if self.environ.get("CONTENT_TYPE"):
            found["content-type"] = self.environ["CONTENT_TYPE"]
        return found


class _HttpError(Exception):
    def __init__(self, status: str, message: str) -> None:
        super().__init__(message)
        self.status = status


def make_app(ficha: Ficha) -> Callable[[dict[str, Any], StartResponse], Iterable[bytes]]:
    """Build the WSGI application for ``ficha``."""
    test_mode = not ficha.config.live

    def respond(start: StartResponse, status: str, body: bytes, kind: str, extra=()):
        headers = [("Content-Type", kind), ("Content-Length", str(len(body)))]
        start(status, headers + list(extra))
        return [body]

    def as_json(start: StartResponse, status: str, data: dict) -> list[bytes]:
        return respond(start, status, json.dumps(data).encode(), "application/json")

    def html(start: StartResponse, status: str, title: str, body: str) -> list[bytes]:
        return respond(start, status, _page(title, body), "text/html; charset=utf-8")

    def redirect(start: StartResponse, url: str) -> list[bytes]:
        return respond(start, "303 See Other", b"", "text/plain", [("Location", url)])

    def store(request: _Request, start: StartResponse) -> list[bytes]:
        config = ficha.config
        packs = "".join(
            f"<option value='{escape(p.name)}'>{escape(p.label or p.name)}: {p.credits} credits"
            f" for {p.price_in(config.default_currency)} {escape(config.default_currency)}"
            "</option>"
            for p in config.packs.values()
            if config.default_currency in p.prices
        )
        providers = sorted(set(config.providers) | {"fake"})
        options = "".join(f"<option>{escape(name)}</option>" for name in providers)
        user = escape(request.query.get("user", "demo-user"))
        body = (
            "<h1>ficha demo store</h1><p class='banner'>Test mode: no real money moves.</p>"
            "<form method='post' action='/buy' class='card'>"
            f"<label>User id<input name='user' value='{user}'></label>"
            f"<label>Pack<select name='pack'>{packs}</select></label>"
            f"<label>Pay with<select name='provider'>{options}</select></label>"
            "<label>Email (Flow asks for it)<input name='email' type='email'></label>"
            "<button>Buy credits</button></form>"
            f"<p><a href='/balance?user={quote(request.query.get('user', 'demo-user'))}'>"
            "See balance</a></p>"
        )
        return html(start, "200 OK", "ficha demo store", body)

    def buy(request: _Request, start: StartResponse) -> list[bytes]:
        form = request.form
        checkout = ficha.checkout(
            form.get("user", ""),
            form.get("pack", ""),
            provider=form.get("provider") or None,
            email=form.get("email") or None,
        )
        return redirect(start, checkout.url)

    def fake_pay(request: _Request, start: StartResponse, order_id: str) -> list[bytes]:
        order = ficha.order(order_id)
        if order is None or order.provider != "fake":
            raise _HttpError("404 Not Found", "no such fake order")
        if request.method == "POST":
            action = request.form.get("action", "pay")
            status = {"pay": "paid", "fail": "failed"}.get(action)
            if status is not None:
                headers, body = ficha.provider("fake").notification(  # type: ignore[attr-defined]
                    order.id, status=status, amount=order.amount, currency=order.currency
                )
                ficha.handle_webhook("fake", headers=headers, body=body)
            suffix = "" if action == "pay" else "&cancelled=1"
            return redirect(start, f"/return?order={quote(order.id)}{suffix}")
        body = (
            "<h1>Fake payment page</h1>"
            "<p class='banner'>This page stands in for Mercado Pago, Flow or Stripe.</p>"
            f"<div class='card'><p><b>{order.credits} credits</b> for "
            f"<b>{order.amount} {escape(order.currency)}</b><br>User: {escape(order.user)}</p>"
            f"<form method='post'><button name='action' value='pay'>Pay</button> "
            "<button class='alt' name='action' value='fail'>Decline</button></form></div>"
        )
        return html(start, "200 OK", "Fake payment", body)

    def returned(request: _Request, start: StartResponse) -> list[bytes]:
        order = ficha.order(request.query.get("order", ""))
        if order is None:
            raise _HttpError("404 Not Found", "no such order")
        messages = {
            "paid": f"Payment received: {order.credits} credits added.",
            "pending": "We are waiting for the payment to be confirmed.",
            "failed": "The payment did not go through. No money was taken by ficha.",
        }
        text = messages.get(order.status, f"Order status: {order.status}.")
        if order.status == "pending" and request.query.get("cancelled"):
            text = "Payment cancelled."
        extra = ""
        if test_mode:
            extra = (
                f"<p>Balance: <b>{ficha.balance(order.user)}</b> credits. "
                f"<a href='/?user={quote(order.user)}'>Back to the store</a></p>"
            )
        return html(start, "200 OK", "Payment", f"<h1>Thanks</h1><p>{escape(text)}</p>{extra}")

    def webhook(request: _Request, start: StartResponse, provider: str) -> list[bytes]:
        try:
            result = ficha.handle_webhook(
                provider, headers=request.headers, body=request.body, query=request.query
            )
        except InvalidSignature as exc:
            return as_json(start, "400 Bad Request", {"error": str(exc)})
        except UnknownProvider as exc:
            return as_json(start, "404 Not Found", {"error": str(exc)})
        except ProviderError as exc:
            # A 5xx makes the provider retry later.
            return as_json(start, "502 Bad Gateway", {"error": str(exc)})
        return as_json(start, "200 OK", {"outcome": result.outcome, "order": result.order_id})

    def app(environ: dict[str, Any], start: StartResponse) -> Iterable[bytes]:
        request = _Request(environ)
        path, method = request.path, request.method
        try:
            if path.startswith("/webhooks/") and method == "POST":
                return webhook(request, start, path[len("/webhooks/"):].strip("/"))
            if path == "/health":
                return respond(start, "200 OK", b"ok", "text/plain")
            if path == "/return":
                return returned(request, start)
            if test_mode:
                if path == "/" and method == "GET":
                    return store(request, start)
                if path == "/buy" and method == "POST":
                    return buy(request, start)
                if path.startswith("/fake-pay/") and method in ("GET", "POST"):
                    return fake_pay(request, start, path[len("/fake-pay/"):].strip("/"))
                if path == "/balance":
                    user = request.query.get("user", "")
                    return as_json(start, "200 OK", {"user": user, "balance": ficha.balance(user)})
            raise _HttpError("404 Not Found", "not found")
        except _HttpError as exc:
            return as_json(start, exc.status, {"error": str(exc)})
        except (ConfigError, FichaError, ValueError) as exc:
            return as_json(start, "400 Bad Request", {"error": str(exc)})

    return app


class _QuietHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        print(f"{self.address_string()} {format % args}", flush=True)


def serve(ficha: Ficha, host: str = "127.0.0.1", port: int = 8000) -> None:
    """Run :func:`make_app` with the standard library server (for small apps and demos)."""
    with make_server(host, port, make_app(ficha), handler_class=_QuietHandler) as httpd:
        print(f"ficha listening on http://{host}:{port} (mode: {ficha.config.mode})", flush=True)
        httpd.serve_forever()
