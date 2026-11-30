"""Read-only Etsy receipt adapter, disabled by default and mockable in tests.

Only the fixed Etsy v3 receipt path is used. The adapter never follows
redirects, bounds response size/time, and returns a minimized in-memory view.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Mapping, Protocol, Sequence

import requests

from config import config

ETSY_API_BASE_URL = "https://api.etsy.com/v3/application"
REQUEST_TIMEOUT = (2.0, 5.0)
MAX_RECEIPT_RESPONSE_BYTES = 1024 * 1024


@dataclass(frozen=True)
class EtsyReceiptSnapshot:
    """Minimal normalized receipt view used in memory by the dry-run mapper."""

    shop_id: str
    receipt_id: str
    is_paid: bool
    external_order_id: str
    recipient: Mapping[str, Any]
    order_items: Sequence[Mapping[str, Any]]


class EtsyReceiptReader(Protocol):
    """Injected read-only contract; implementations must verify shop scope."""

    def fetch_receipt(self, *, shop_id: str, receipt_id: str) -> EtsyReceiptSnapshot:
        """Fetch one receipt and normalize only fields needed for a dry run."""
        ...


class EtsyReceiptReaderNotConfigured(RuntimeError):
    """Raised when the adapter is disabled or lacks credentials."""


class EtsyReceiptFetchError(RuntimeError):
    """Base class for safe, response-body-free receipt fetch failures."""


class EtsyReceiptAuthenticationError(EtsyReceiptFetchError):
    """Etsy rejected the supplied API key or OAuth token (401)."""


class EtsyReceiptPermissionError(EtsyReceiptFetchError):
    """The OAuth token lacks receipt-read permission (403)."""


class EtsyReceiptNotFound(EtsyReceiptFetchError):
    """The shop-scoped receipt does not exist or is not visible (404)."""


class EtsyReceiptRateLimited(EtsyReceiptFetchError):
    """Etsy asked the client to reduce its request rate (429)."""


class EtsyReceiptRedirectRejected(EtsyReceiptFetchError):
    """Redirects are rejected to avoid forwarding credentials to another host."""


class EtsyReceiptTimeout(EtsyReceiptFetchError):
    """The short Etsy HTTP timeout elapsed."""


class EtsyReceiptUnavailable(EtsyReceiptFetchError):
    """The Etsy API could not be reached or returned a server error."""


class EtsyReceiptRequestRejected(EtsyReceiptFetchError):
    """Etsy rejected the request with a client error not covered separately."""


class EtsyReceiptInvalidResponse(EtsyReceiptFetchError):
    """Etsy returned malformed or unexpectedly large response data."""


class EtsyReceiptDataUnavailable(EtsyReceiptFetchError):
    """Etsy did not return the minimal address or transaction fields needed."""


class DisabledEtsyReceiptReader:
    """Fail-closed reader used unless the Etsy fetch feature flag is enabled."""

    def fetch_receipt(self, *, shop_id: str, receipt_id: str) -> EtsyReceiptSnapshot:
        raise EtsyReceiptReaderNotConfigured(
            "Etsy receipt lookup is not configured; no request was sent"
        )


def _positive_id(value: object, field: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError(f"{field} must be a positive Etsy ID")
    normalized = str(value).strip()
    if not re.fullmatch(r"[1-9][0-9]{0,18}", normalized) or int(normalized) > 9223372036854775807:
        raise ValueError(f"{field} must be a positive Etsy ID")
    return normalized


def _required_text(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise EtsyReceiptDataUnavailable("Etsy receipt lacks required fulfillment fields")
    return value.strip()


def _read_bounded_json(response: requests.Response) -> Mapping[str, Any]:
    content_length = response.headers.get("Content-Length")
    if content_length:
        try:
            reported_size = int(content_length)
        except ValueError:
            # A malformed length header is ignored; the streamed byte limit remains enforced.
            reported_size = 0
        if reported_size > MAX_RECEIPT_RESPONSE_BYTES:
            raise EtsyReceiptInvalidResponse("Etsy receipt response exceeds the size limit")

    body = bytearray()
    try:
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            body.extend(chunk)
            if len(body) > MAX_RECEIPT_RESPONSE_BYTES:
                raise EtsyReceiptInvalidResponse("Etsy receipt response exceeds the size limit")
        payload = json.loads(body.decode("utf-8"))
    except EtsyReceiptInvalidResponse:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EtsyReceiptInvalidResponse("Etsy returned invalid receipt JSON") from None
    except requests.RequestException as exc:
        if isinstance(exc, requests.Timeout):
            raise EtsyReceiptTimeout("Etsy receipt request timed out") from None
        raise EtsyReceiptUnavailable("Etsy receipt request could not be completed") from None
    if not isinstance(payload, dict):
        raise EtsyReceiptInvalidResponse("Etsy returned an unexpected receipt response")
    return payload


class EtsyReceiptHttpClient:
    """Shop-scoped GET adapter for Etsy's `getShopReceipt` endpoint."""

    def __init__(
        self,
        *,
        enabled: bool | None = None,
        api_key: str | None = None,
        user_id: str | None = None,
        access_token: str | None = None,
        timeout: tuple[float, float] = REQUEST_TIMEOUT,
    ):
        self.enabled = config.ETSY_RECEIPT_FETCH_ENABLED if enabled is None else enabled
        self.api_key = config.ETSY_API_KEY if api_key is None else api_key
        self.user_id = config.ETSY_USER_ID if user_id is None else user_id
        self.access_token = config.ETSY_ACCESS_TOKEN if access_token is None else access_token
        if (
            not isinstance(timeout, tuple)
            or len(timeout) != 2
            or any(isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 5 for value in timeout)
        ):
            raise ValueError("Etsy receipt timeouts must be positive and at most 5 seconds each")
        self.timeout = timeout

    def fetch_receipt(self, *, shop_id: str, receipt_id: str) -> EtsyReceiptSnapshot:
        if not self.enabled:
            raise EtsyReceiptReaderNotConfigured("Etsy receipt fetching is disabled; no request was sent")
        if (
            not isinstance(self.api_key, str)
            or not self.api_key
            or not isinstance(self.user_id, str)
            or not re.fullmatch(r"[1-9][0-9]{0,18}", self.user_id)
            or int(self.user_id) > 9223372036854775807
            or not isinstance(self.access_token, str)
            or not self.access_token
        ):
            raise EtsyReceiptReaderNotConfigured("Etsy API key, numeric user ID, and OAuth token are required; no request was sent")
        if any(ord(char) < 33 or ord(char) > 126 for char in self.api_key + self.access_token + self.user_id):
            raise EtsyReceiptReaderNotConfigured("Etsy credentials contain invalid header characters")

        safe_shop_id = _positive_id(shop_id, "shop_id")
        safe_receipt_id = _positive_id(receipt_id, "receipt_id")
        url = f"{ETSY_API_BASE_URL}/shops/{safe_shop_id}/receipts/{safe_receipt_id}"
        try:
            response = requests.get(
                url,
                headers={
                    "Accept": "application/json",
                    "x-api-key": self.api_key,
                    "Authorization": f"Bearer {self.user_id}.{self.access_token}",
                },
                timeout=self.timeout,
                allow_redirects=False,
                stream=True,
            )
        except requests.Timeout as exc:
            raise EtsyReceiptTimeout("Etsy receipt request timed out") from None
        except requests.RequestException as exc:
            raise EtsyReceiptUnavailable("Etsy receipt request could not be completed") from None

        try:
            status = response.status_code
            if status in {301, 302, 303, 307, 308}:
                raise EtsyReceiptRedirectRejected("Etsy receipt redirect was rejected")
            if status == 401:
                raise EtsyReceiptAuthenticationError("Etsy rejected the receipt API credentials")
            if status == 403:
                raise EtsyReceiptPermissionError("Etsy receipt access requires transactions_r permission")
            if status == 404:
                raise EtsyReceiptNotFound("Etsy receipt was not found for this shop")
            if status == 429:
                raise EtsyReceiptRateLimited("Etsy rate limited the receipt request")
            if status != 200:
                if 400 <= status < 500:
                    raise EtsyReceiptRequestRejected(f"Etsy receipt API rejected the request (HTTP {status})")
                if status >= 500:
                    raise EtsyReceiptUnavailable(f"Etsy receipt API returned HTTP {status}")
                raise EtsyReceiptInvalidResponse(f"Etsy receipt API returned unexpected HTTP {status}")

            payload = _read_bounded_json(response)
        finally:
            response.close()

        response_receipt_id = _positive_id(payload.get("receipt_id"), "response receipt_id")
        if response_receipt_id != safe_receipt_id:
            raise EtsyReceiptDataUnavailable("Etsy returned a receipt with a different ID")
        # Require both current paid status fields. Do not infer payment from the webhook event.
        if payload.get("status") != "paid" or payload.get("is_paid") is not True:
            is_paid = False
        else:
            is_paid = True

        recipient = {
            "name": _required_text(payload, "name"),
            "address1": _required_text(payload, "first_line"),
            "city": _required_text(payload, "city"),
            "country_code": _required_text(payload, "country_iso"),
            "zip": _required_text(payload, "zip"),
        }
        if isinstance(payload.get("second_line"), str) and payload["second_line"].strip():
            recipient["address2"] = payload["second_line"].strip()
        if isinstance(payload.get("state"), str) and payload["state"].strip():
            recipient["state_code"] = payload["state"].strip()

        transactions = payload.get("transactions")
        if not isinstance(transactions, list) or not transactions:
            raise EtsyReceiptDataUnavailable("Etsy receipt lacks required transaction fields")
        order_items: list[dict[str, Any]] = []
        for transaction in transactions:
            if not isinstance(transaction, dict):
                raise EtsyReceiptDataUnavailable("Etsy receipt contains invalid transaction data")
            listing_id = _positive_id(transaction.get("listing_id"), "listing_id")
            partner_variant_id = _positive_id(transaction.get("product_id"), "product_id")
            line_id = _positive_id(transaction.get("transaction_id"), "transaction_id")
            quantity = transaction.get("quantity")
            if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
                raise EtsyReceiptDataUnavailable("Etsy receipt contains invalid transaction quantity")
            order_items.append({
                "listing_id": listing_id,
                "partner_variant_id": partner_variant_id,
                "external_line_id": line_id,
                "quantity": quantity,
            })

        return EtsyReceiptSnapshot(
            shop_id=safe_shop_id,
            receipt_id=response_receipt_id,
            is_paid=is_paid,
            external_order_id=response_receipt_id,
            recipient=recipient,
            order_items=order_items,
        )


def configured_etsy_receipt_reader() -> EtsyReceiptReader:
    """Select the real client only when its feature flag is explicitly enabled."""
    if not config.ETSY_RECEIPT_FETCH_ENABLED:
        return DisabledEtsyReceiptReader()
    return EtsyReceiptHttpClient()
