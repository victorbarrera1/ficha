"""Flow (flow.cl): cards, Webpay, Khipu, Mach and bank transfers in Chile.

Docs: https://developers.flow.cl/api
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from decimal import Decimal
from urllib.parse import parse_qs, urlencode

from ..errors import ProviderError
from .base import CheckoutRequest, CheckoutSession, PaymentUpdate, Provider, Status

API = "https://www.flow.cl/api"
SANDBOX_API = "https://sandbox.flow.cl/api"

#: payment/getStatus codes.
STATUSES: dict[int, Status] = {1: "pending", 2: "paid", 3: "failed", 4: "failed"}


def sign(params: Mapping[str, object], secret: str) -> str:
    """Flow's signature: HMAC-SHA256 of every ``key + value``, keys sorted."""
    text = "".join(f"{key}{params[key]}" for key in sorted(params))
    return hmac.new(secret.encode(), text.encode(), hashlib.sha256).hexdigest()


def _number(amount: Decimal) -> str:
    return str(int(amount)) if amount == amount.to_integral_value() else str(amount)


class FlowProvider(Provider):
    """Opens a Flow payment and confirms it with ``payment/getStatus``.

    Settings (``[providers.flow]``):

    - ``api_key`` / ``secret_key``: from your Flow account. Fall back to
      ``FLOW_API_KEY`` and ``FLOW_SECRET_KEY``.
    - ``sandbox``: use ``sandbox.flow.cl`` (default: true unless ``mode = "live"``).

    Flow asks for the payer's email, so pass ``email=`` to
    :meth:`ficha.Ficha.checkout`. Flow's confirmation only carries a token;
    ficha asks the API what that token paid before giving credits.
    """

    name = "flow"

    @property
    def api(self) -> str:
        if "api_url" in self.settings:
            return str(self.settings["api_url"]).rstrip("/")
        return SANDBOX_API if self.flag("sandbox", not self.live) else API

    def _signed(self, params: Mapping[str, object]) -> dict[str, str]:
        api_key = self.setting("api_key", "FLOW_API_KEY")
        secret = self.setting("secret_key", "FLOW_SECRET_KEY")
        full = {"apiKey": api_key, **{k: str(v) for k, v in params.items()}}
        full["s"] = sign(full, secret)  # type: ignore[arg-type]
        return full  # type: ignore[return-value]

    def create_checkout(self, request: CheckoutRequest) -> CheckoutSession:
        order = request.order
        if not request.email:
            raise ProviderError("Flow needs the payer's email: pass email= to checkout()")
        params = self._signed(
            {
                "commerceOrder": order.id,
                "subject": request.title,
                "currency": order.currency,
                "amount": _number(order.amount),
                "email": request.email,
                "urlConfirmation": request.notify_url,
                "urlReturn": request.success_url,
            }
        )
        status, body = self.http(
            "POST",
            f"{self.api}/payment/create",
            {"Content-Type": "application/x-www-form-urlencoded"},
            urlencode(params).encode(),
        )
        data = self._json(status, body, "create a payment")
        url, token = data.get("url"), data.get("token")
        if not url or not token:
            raise ProviderError("Flow did not return a payment URL")
        return CheckoutSession(url=f"{url}?token={token}", ref=str(data.get("flowOrder") or token))

    def parse_webhook(
        self, headers: Mapping[str, str], body: bytes, query: Mapping[str, str]
    ) -> PaymentUpdate | None:
        form = parse_qs(body.decode("utf-8", "replace")) if body else {}
        token = (form.get("token") or [query.get("token", "")])[0]
        if not token or len(token) > 128:
            return None
        return self.fetch_status(token)

    def fetch_status(self, token: str) -> PaymentUpdate:
        """Ask Flow what the payment behind ``token`` is, as a :class:`PaymentUpdate`."""
        params = self._signed({"token": token})
        status, body = self.http(
            "GET", f"{self.api}/payment/getStatus?{urlencode(params)}", {}, None
        )
        data = self._json(status, body, "read the payment status")
        try:
            code = int(data.get("status", 1))
        except (TypeError, ValueError):
            code = 1
        amount = data.get("amount")
        return PaymentUpdate(
            order_id=str(data.get("commerceOrder") or "") or None,
            status=STATUSES.get(code, "pending"),
            amount=None if amount in (None, "") else Decimal(str(amount)),
            currency=data.get("currency"),
            ref=str(data.get("flowOrder") or token),
        )

    @staticmethod
    def _json(status: int, body: bytes, action: str) -> dict:
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            data = {}
        if not 200 <= status < 300 or not isinstance(data, dict):
            detail = data.get("message") if isinstance(data, dict) else None
            raise ProviderError(
                f"Flow could not {action} (HTTP {status}): {detail or body[:200]!r}"
            )
        return data
