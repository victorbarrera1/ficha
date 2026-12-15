"""Mercado Pago Checkout Pro: Argentina, Brazil, Chile, Colombia, Mexico, Peru, Uruguay.

Docs: https://www.mercadopago.com/developers/en/docs/checkout-pro
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from decimal import Decimal

from ..errors import InvalidSignature, ProviderError
from .base import (
    CheckoutRequest,
    CheckoutSession,
    PaymentUpdate,
    Provider,
    Status,
    lower_keys,
)

API = "https://api.mercadopago.com"
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

STATUSES: dict[str, Status] = {
    "approved": "paid",
    "authorized": "pending",
    "pending": "pending",
    "in_process": "pending",
    "in_mediation": "pending",
    "rejected": "failed",
    "cancelled": "failed",
    "refunded": "failed",
    "charged_back": "failed",
}


def _number(amount: Decimal) -> int | float:
    return int(amount) if amount == amount.to_integral_value() else float(amount)


def signature_manifest(data_id: str | None, request_id: str | None, ts: str) -> str:
    """The text Mercado Pago signs: ``id:<data.id>;request-id:<x-request-id>;ts:<ts>;``.

    Parts that did not come with the notification are left out, and the id is
    used exactly as received, as in the official SDKs.
    """
    parts = []
    if data_id:
        parts.append(f"id:{data_id}")
    if request_id:
        parts.append(f"request-id:{request_id}")
    parts.append(f"ts:{ts}")
    return ";".join(parts) + ";"


class MercadoPagoProvider(Provider):
    """Opens a Checkout Pro preference and confirms payments through the API.

    Settings (``[providers.mercadopago]``):

    - ``access_token``: your Access Token. Use the test one while you build.
      Falls back to the ``MP_ACCESS_TOKEN`` environment variable.
    - ``webhook_secret``: the secret key of your webhook, to check the
      ``x-signature`` header. Falls back to ``MP_WEBHOOK_SECRET``.
    - ``sandbox_url``: send users to ``sandbox_init_point`` (default false).

    The webhook body is never trusted: ficha asks the API for the payment
    with your access token before giving any credit.
    """

    name = "mercadopago"

    @property
    def api(self) -> str:
        return str(self.settings.get("api_url", API)).rstrip("/")

    def _headers(self) -> dict[str, str]:
        token = self.setting("access_token", "MP_ACCESS_TOKEN")
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def create_checkout(self, request: CheckoutRequest) -> CheckoutSession:
        order = request.order
        preference = {
            "items": [
                {
                    "id": order.pack,
                    "title": request.title,
                    "quantity": 1,
                    "unit_price": _number(order.amount),
                    "currency_id": order.currency,
                }
            ],
            "external_reference": order.id,
            "notification_url": request.notify_url,
            "back_urls": {
                "success": request.success_url,
                "pending": request.success_url,
                "failure": request.cancel_url,
            },
            "metadata": {"ficha_order": order.id},
        }
        if request.success_url.startswith("https://"):
            preference["auto_return"] = "approved"
        if request.email:
            preference["payer"] = {"email": request.email}
        headers = {**self._headers(), "X-Idempotency-Key": order.id}
        status, body = self.http(
            "POST",
            f"{self.api}/checkout/preferences",
            headers,
            json.dumps(preference).encode(),
        )
        data = self._json(status, body, "create a preference")
        key = "sandbox_init_point" if self.flag("sandbox_url", False) else "init_point"
        url = data.get(key) or data.get("init_point")
        if not url:
            raise ProviderError("Mercado Pago did not return a checkout URL")
        return CheckoutSession(url=str(url), ref=str(data.get("id", "")) or None)

    def parse_webhook(
        self, headers: Mapping[str, str], body: bytes, query: Mapping[str, str]
    ) -> PaymentUpdate | None:
        payload = self._body(body)
        kind = query.get("type") or query.get("topic") or payload.get("type")
        if kind != "payment":
            return None
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        payment_id = str(query.get("data.id") or query.get("id") or data.get("id") or "")
        if not _SAFE_ID.fullmatch(payment_id):
            return None
        self._check_signature(lower_keys(headers), query.get("data.id") or payment_id)
        return self.fetch_payment(payment_id)

    def fetch_payment(self, payment_id: str) -> PaymentUpdate:
        """Ask the API for a payment and turn it into a :class:`PaymentUpdate`."""
        status, body = self.http(
            "GET", f"{self.api}/v1/payments/{payment_id}", self._headers(), None
        )
        data = self._json(status, body, f"read payment {payment_id}")
        amount = data.get("transaction_amount")
        return PaymentUpdate(
            order_id=data.get("external_reference") or None,
            status=STATUSES.get(str(data.get("status")), "pending"),
            amount=None if amount is None else Decimal(str(amount)),
            currency=data.get("currency_id"),
            ref=str(data.get("id", payment_id)),
        )

    def _check_signature(self, headers: Mapping[str, str], data_id: str) -> None:
        secret = self.setting("webhook_secret", "MP_WEBHOOK_SECRET", required=False)
        if not secret:
            return
        fields = {}
        for part in headers.get("x-signature", "").split(","):
            key, _, value = part.partition("=")
            fields[key.strip().lower()] = value.strip()
        ts, given = fields.get("ts"), fields.get("v1")
        if not ts or not given:
            raise InvalidSignature("Mercado Pago webhook has no valid x-signature header")
        manifest = signature_manifest(data_id, headers.get("x-request-id"), ts)
        expected = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, given):
            raise InvalidSignature("Mercado Pago webhook signature does not match")

    @staticmethod
    def _body(body: bytes) -> dict:
        if not body:
            return {}
        try:
            data = json.loads(body)
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _json(status: int, body: bytes, action: str) -> dict:
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            data = {}
        if not 200 <= status < 300 or not isinstance(data, dict):
            detail = data.get("message") if isinstance(data, dict) else None
            raise ProviderError(
                f"Mercado Pago could not {action} (HTTP {status}): {detail or body[:200]!r}"
            )
        return data
