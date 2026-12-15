"""Stripe Checkout: cards and wallets where Stripe works (in Latin America,
businesses in Brazil and Mexico).

Docs: https://docs.stripe.com/payments/checkout
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from decimal import Decimal
from urllib.parse import urlencode

from ..errors import ConfigError, InvalidSignature, ProviderError
from .base import CheckoutRequest, CheckoutSession, PaymentUpdate, Provider, lower_keys

API = "https://api.stripe.com"
TOLERANCE = 300

#: Currencies that Stripe counts in whole units, not cents.
ZERO_DECIMAL = frozenset(
    "BIF CLP DJF GNF JPY KMF KRW MGA PYG RWF UGX VND VUV XAF XOF XPF".split()
)


def to_minor(amount: Decimal, currency: str) -> int:
    """``4.99 USD`` -> ``499``; ``4990 CLP`` -> ``4990``."""
    factor = 1 if currency.upper() in ZERO_DECIMAL else 100
    value = amount * factor
    if value != value.to_integral_value():
        raise ConfigError(f"{amount} {currency} has more decimals than Stripe accepts")
    return int(value)


def from_minor(value: int, currency: str) -> Decimal:
    factor = 1 if currency.upper() in ZERO_DECIMAL else 100
    return Decimal(value) / factor


def signature_header(payload: bytes, secret: str, timestamp: int) -> str:
    """Build a ``Stripe-Signature`` header, as Stripe does. Handy in tests."""
    signed = f"{timestamp}.".encode() + payload
    digest = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


class StripeProvider(Provider):
    """Opens a Stripe Checkout Session and reads signed webhook events.

    Settings (``[providers.stripe]``):

    - ``secret_key``: ``sk_test_...`` while you build. Falls back to
      ``STRIPE_SECRET_KEY``. A live key is refused unless ``mode = "live"``.
    - ``webhook_secret``: the ``whsec_...`` of your endpoint. Falls back to
      ``STRIPE_WEBHOOK_SECRET``. Required: unsigned events are refused.
    """

    name = "stripe"

    @property
    def api(self) -> str:
        return str(self.settings.get("api_url", API)).rstrip("/")

    def _key(self) -> str:
        key = self.setting("secret_key", "STRIPE_SECRET_KEY") or ""
        if not self.live and key.startswith(("sk_live_", "rk_live_")):
            raise ConfigError("this is a live Stripe key, but ficha is in test mode")
        return key

    def create_checkout(self, request: CheckoutRequest) -> CheckoutSession:
        order = request.order
        params = {
            "mode": "payment",
            "client_reference_id": order.id,
            "metadata[ficha_order]": order.id,
            "success_url": request.success_url,
            "cancel_url": request.cancel_url,
            "line_items[0][quantity]": "1",
            "line_items[0][price_data][currency]": order.currency.lower(),
            "line_items[0][price_data][unit_amount]": str(to_minor(order.amount, order.currency)),
            "line_items[0][price_data][product_data][name]": request.title,
        }
        if request.email:
            params["customer_email"] = request.email
        headers = {
            "Authorization": f"Bearer {self._key()}",
            "Content-Type": "application/x-www-form-urlencoded",
            "Idempotency-Key": f"ficha-{order.id}",
        }
        status, body = self.http(
            "POST", f"{self.api}/v1/checkout/sessions", headers, urlencode(params).encode()
        )
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            data = {}
        if not 200 <= status < 300 or not data.get("url"):
            error = data.get("error") if isinstance(data, dict) else None
            detail = error.get("message") if isinstance(error, dict) else body[:200]
            raise ProviderError(f"Stripe could not open a checkout (HTTP {status}): {detail}")
        return CheckoutSession(url=data["url"], ref=data.get("id"))

    def parse_webhook(
        self, headers: Mapping[str, str], body: bytes, query: Mapping[str, str]
    ) -> PaymentUpdate | None:
        self.verify(lower_keys(headers).get("stripe-signature", ""), body)
        try:
            event = json.loads(body)
        except ValueError:
            return None
        kind = event.get("type", "")
        session = (event.get("data") or {}).get("object") or {}
        if session.get("object") != "checkout.session":
            return None
        if kind == "checkout.session.completed":
            status = "paid" if session.get("payment_status") == "paid" else "pending"
        elif kind == "checkout.session.async_payment_succeeded":
            status = "paid"
        elif kind in ("checkout.session.async_payment_failed", "checkout.session.expired"):
            status = "failed"
        else:
            return None
        currency = str(session.get("currency") or "").upper() or None
        total = session.get("amount_total")
        return PaymentUpdate(
            order_id=session.get("client_reference_id")
            or (session.get("metadata") or {}).get("ficha_order"),
            status=status,
            amount=None if total is None or currency is None else from_minor(total, currency),
            currency=currency,
            ref=session.get("id"),
        )

    def verify(self, header: str, body: bytes) -> None:
        """Check a ``Stripe-Signature`` header the way Stripe's own libraries do."""
        secret = self.setting("webhook_secret", "STRIPE_WEBHOOK_SECRET")
        timestamp, signatures = None, []
        for part in header.split(","):
            key, _, value = part.strip().partition("=")
            if key == "t":
                timestamp = value
            elif key == "v1":
                signatures.append(value)
        if not timestamp or not timestamp.isdigit() or not signatures:
            raise InvalidSignature("Stripe webhook has no valid Stripe-Signature header")
        expected = signature_header(body, secret or "", int(timestamp)).split("v1=")[1]
        if not any(hmac.compare_digest(expected, given) for given in signatures):
            raise InvalidSignature("Stripe webhook signature does not match")
        if abs(self.clock() - int(timestamp)) > TOLERANCE:
            raise InvalidSignature("Stripe webhook is too old")
