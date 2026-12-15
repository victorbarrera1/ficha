"""A fake provider for development and tests. It never moves money."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from decimal import Decimal

from ..errors import InvalidSignature
from .base import CheckoutRequest, CheckoutSession, PaymentUpdate, Provider, lower_keys

SIGNATURE_HEADER = "x-ficha-signature"
DEFAULT_SECRET = "ficha-fake-secret"


class FakeProvider(Provider):
    """Pays instantly on a local page served by ``ficha serve``.

    It is refused when the config says ``mode = "live"``.
    """

    name = "fake"
    test_only = True

    @property
    def secret(self) -> str:
        return self.setting("secret", "FICHA_FAKE_SECRET", required=False) or DEFAULT_SECRET

    def create_checkout(self, request: CheckoutRequest) -> CheckoutSession:
        return CheckoutSession(
            url=f"{request.public_url}/fake-pay/{request.order.id}",
            ref=f"fake_{request.order.id}",
        )

    def sign(self, body: bytes) -> str:
        return hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()

    def notification(
        self, order_id: str, *, status: str, amount: Decimal | str, currency: str
    ) -> tuple[dict[str, str], bytes]:
        """Build a signed webhook, as the fake payment page sends it."""
        body = json.dumps(
            {
                "order_id": order_id,
                "status": status,
                "amount": str(amount),
                "currency": currency,
                "ref": f"fake_{order_id}",
            }
        ).encode()
        return {SIGNATURE_HEADER: self.sign(body)}, body

    def parse_webhook(
        self, headers: Mapping[str, str], body: bytes, query: Mapping[str, str]
    ) -> PaymentUpdate | None:
        given = lower_keys(headers).get(SIGNATURE_HEADER, "")
        if not hmac.compare_digest(given, self.sign(body)):
            raise InvalidSignature("fake webhook signature does not match")
        data = json.loads(body)
        status = data.get("status")
        if status not in ("paid", "pending", "failed"):
            return None
        return PaymentUpdate(
            order_id=data.get("order_id"),
            status=status,
            amount=Decimal(str(data["amount"])),
            currency=str(data["currency"]).upper(),
            ref=data.get("ref"),
        )
