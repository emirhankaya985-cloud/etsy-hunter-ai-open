"""Verify, normalize, and deduplicate Etsy order webhooks without API calls."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from typing import Mapping
from urllib.parse import urlsplit

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import EtsyOrderEventReceipt

MAX_WEBHOOK_BYTES = 256 * 1024
MAX_CLOCK_SKEW_SECONDS = 300
ETSY_ORDER_EVENTS = {"order.paid", "order.canceled", "order.shipped", "order.delivered"}
ETSY_API_HOSTS = {"api.etsy.com", "openapi.etsy.com"}


class EtsyWebhookError(ValueError):
    """Raised when a webhook is malformed, unauthenticated, or unsafe."""


class EtsyOrderEventConflict(EtsyWebhookError):
    """Raised when one idempotency key is reused for different event content."""


@dataclass(frozen=True)
class NormalizedEtsyOrderEvent:
    channel: str
    shop_id: str
    receipt_id: str
    event_type: str
    webhook_id: str
    webhook_timestamp: int
    payload_sha256: str

    @property
    def fulfillment_eligible(self) -> bool:
        """Paid order event only; this does not submit an order to Printful."""
        return self.event_type == "order.paid"


def _header(headers: Mapping[str, str], name: str) -> str:
    value = next((v for k, v in headers.items() if k.lower() == name), None)
    if not isinstance(value, str) or not value.strip():
        raise EtsyWebhookError(f"Missing Etsy webhook header: {name}")
    return value.strip()


def _positive_decimal_id(value: object, field: str) -> str:
    if isinstance(value, bool):
        raise EtsyWebhookError(f"Invalid {field}")
    normalized = str(value).strip() if isinstance(value, (str, int)) else ""
    if not re.fullmatch(r"[1-9][0-9]{0,31}", normalized):
        raise EtsyWebhookError(f"Invalid {field}")
    return normalized


def _secret_bytes(signing_secret: str) -> bytes:
    if not isinstance(signing_secret, str) or not signing_secret.startswith("whsec_"):
        raise EtsyWebhookError("Invalid Etsy webhook signing secret format")
    encoded = signing_secret.removeprefix("whsec_")
    try:
        secret = base64.b64decode(encoded, validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise EtsyWebhookError("Invalid Etsy webhook signing secret format") from exc
    if not secret:
        raise EtsyWebhookError("Invalid Etsy webhook signing secret format")
    return secret


def _signature_matches(signature_header: str, expected: str) -> bool:
    # Etsy's documented signature token is `v1,<base64>`; multiple space-
    # separated signatures allow key rotation while retaining constant-time checks.
    for token in signature_header.split():
        version, separator, supplied = token.partition(",")
        if separator and version == "v1" and hmac.compare_digest(supplied, expected):
            return True
    return False


def verify_and_normalize_etsy_order_event(
    raw_body: bytes,
    headers: Mapping[str, str],
    signing_secret: str,
    expected_shop_id: str,
    *,
    now: int | None = None,
    max_clock_skew: int = MAX_CLOCK_SKEW_SECONDS,
) -> NormalizedEtsyOrderEvent:
    """Verify Etsy signature and replay window, then normalize the order event.

    The `resource_url` is parsed but never fetched. No customer/receipt response
    body is stored or returned by this boundary.
    """
    if not isinstance(raw_body, bytes) or not raw_body or len(raw_body) > MAX_WEBHOOK_BYTES:
        raise EtsyWebhookError("Etsy webhook body is empty or exceeds the size limit")
    if isinstance(max_clock_skew, bool) or not isinstance(max_clock_skew, int) or max_clock_skew < 0:
        raise EtsyWebhookError("max_clock_skew must be a non-negative integer")

    webhook_id = _header(headers, "webhook-id")
    if len(webhook_id) > 255 or any(ord(char) < 32 for char in webhook_id):
        raise EtsyWebhookError("Invalid Etsy webhook ID")
    timestamp_text = _header(headers, "webhook-timestamp")
    if not re.fullmatch(r"[0-9]{1,12}", timestamp_text):
        raise EtsyWebhookError("Invalid Etsy webhook timestamp")
    timestamp = int(timestamp_text)
    current_time = int(time.time()) if now is None else now
    if isinstance(current_time, bool) or not isinstance(current_time, int):
        raise EtsyWebhookError("now must be an integer Unix timestamp")
    if abs(current_time - timestamp) > max_clock_skew:
        raise EtsyWebhookError("Etsy webhook timestamp is outside the allowed replay window")

    secret = _secret_bytes(signing_secret)
    signed_content = webhook_id.encode("utf-8") + b"." + timestamp_text.encode("ascii") + b"." + raw_body
    expected_signature = base64.b64encode(
        hmac.new(secret, signed_content, hashlib.sha256).digest()
    ).decode("ascii")
    if not _signature_matches(_header(headers, "webhook-signature"), expected_signature):
        raise EtsyWebhookError("Invalid Etsy webhook signature")

    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EtsyWebhookError("Etsy webhook body is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise EtsyWebhookError("Etsy webhook body must be a JSON object")

    event_type = payload.get("event_type")
    if not isinstance(event_type, str) or event_type not in ETSY_ORDER_EVENTS:
        raise EtsyWebhookError("Unsupported Etsy order event type")
    shop_id = _positive_decimal_id(payload.get("shop_id"), "shop_id")
    expected_shop = _positive_decimal_id(expected_shop_id, "expected_shop_id")
    if shop_id != expected_shop:
        raise EtsyWebhookError("Etsy webhook belongs to a different shop")

    resource_url = payload.get("resource_url")
    if not isinstance(resource_url, str):
        raise EtsyWebhookError("Missing Etsy order resource URL")
    try:
        parsed = urlsplit(resource_url)
        parsed_port = parsed.port
    except ValueError as exc:
        raise EtsyWebhookError("Etsy order resource URL is malformed") from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname not in ETSY_API_HOSTS
        or parsed_port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise EtsyWebhookError("Etsy order resource URL is not an allowed Etsy API URL")
    match = re.fullmatch(r"/v3/application/shops/([1-9][0-9]{0,31})/receipts/([1-9][0-9]{0,31})", parsed.path)
    if not match or match.group(1) != shop_id:
        raise EtsyWebhookError("Etsy order resource URL does not match the event shop")

    return NormalizedEtsyOrderEvent(
        channel="etsy",
        shop_id=shop_id,
        receipt_id=match.group(2),
        event_type=event_type,
        webhook_id=webhook_id,
        webhook_timestamp=timestamp,
        payload_sha256=hashlib.sha256(raw_body).hexdigest(),
    )


def record_etsy_order_event(db: Session, event: NormalizedEtsyOrderEvent) -> dict:
    """Persist minimal idempotency metadata; never store raw body or buyer PII."""
    identity = {
        "channel": event.channel,
        "shop_id": event.shop_id,
        "receipt_id": event.receipt_id,
        "event_type": event.event_type,
    }
    existing = db.query(EtsyOrderEventReceipt).filter_by(**identity).first()
    if existing:
        if existing.payload_sha256 == event.payload_sha256:
            return {"status": "duplicate", "receipt_id": existing.id}
        raise EtsyOrderEventConflict("Etsy order event identity was reused with different content")

    existing_delivery = db.query(EtsyOrderEventReceipt).filter_by(
        channel=event.channel, webhook_id=event.webhook_id
    ).first()
    if existing_delivery:
        if existing_delivery.payload_sha256 == event.payload_sha256 and all(
            getattr(existing_delivery, field) == value for field, value in identity.items()
        ):
            return {"status": "duplicate", "receipt_id": existing_delivery.id}
        raise EtsyOrderEventConflict("Etsy webhook ID was reused for different event content")

    receipt = EtsyOrderEventReceipt(
        **identity,
        webhook_id=event.webhook_id,
        payload_sha256=event.payload_sha256,
        webhook_timestamp=event.webhook_timestamp,
    )
    try:
        db.add(receipt)
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.query(EtsyOrderEventReceipt).filter_by(**identity).first()
        if existing and existing.payload_sha256 == event.payload_sha256:
            return {"status": "duplicate", "receipt_id": existing.id}
        raise EtsyOrderEventConflict("Concurrent Etsy webhook delivery conflicted with this event")
    return {"status": "accepted", "receipt_id": receipt.id}
