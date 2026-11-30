"""Feature-gated, idempotency-aware Printful draft-order writer.

The writer can create drafts only; it has no order-confirmation operation.
It is disabled by default and is deliberately not wired into the receipt worker.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Mapping, Protocol
from urllib.parse import quote

import requests

from config import config

PRINTFUL_ORDERS_URL = "https://api.printful.com/orders"
MAX_RESPONSE_BYTES = 1024 * 1024
REQUEST_TIMEOUT = (3.0, 10.0)


class PrintfulOrderWriteError(RuntimeError):
    """Safe, response-body-free error from draft-order creation/reconciliation."""


class PrintfulOrderWriterDisabled(PrintfulOrderWriteError):
    """Raised when draft creation is not explicitly enabled."""


class PrintfulOrderOutcomeUnknown(PrintfulOrderWriteError):
    """A POST may have succeeded but could not be reconciled safely."""


class PrintfulOrderAlreadySubmitted(PrintfulOrderWriteError):
    """The external ID resolves to an order that is no longer a draft."""


@dataclass(frozen=True)
class PrintfulDraftOrderResult:
    order_id: str
    external_id: str
    status: str


class PrintfulOrderWriter(Protocol):
    def create_draft_order(self, payload: Mapping[str, Any]) -> PrintfulDraftOrderResult:
        """Create or reconcile one unconfirmed draft by stable external ID."""
        ...


class DisabledPrintfulOrderWriter:
    """Fail-closed default. Calling this implementation never touches a network."""

    def create_draft_order(self, payload: Mapping[str, Any]) -> PrintfulDraftOrderResult:
        raise PrintfulOrderWriterDisabled("Printful order creation is disabled; no request was sent")


def _decode_bounded_json(response: requests.Response) -> dict[str, Any]:
    content_length = response.headers.get("Content-Length")
    if content_length:
        try:
            if int(content_length) > MAX_RESPONSE_BYTES:
                raise PrintfulOrderWriteError("Printful order response exceeds the size limit")
        except ValueError:
            pass
    body = bytearray()
    try:
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if chunk:
                body.extend(chunk)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise PrintfulOrderWriteError("Printful order response exceeds the size limit")
        decoded = json.loads(body.decode("utf-8"))
    except PrintfulOrderWriteError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise PrintfulOrderWriteError("Printful returned an invalid order response") from None
    except requests.RequestException:
        raise PrintfulOrderOutcomeUnknown("Printful response could not be read; reconcile by external ID") from None
    if not isinstance(decoded, dict):
        raise PrintfulOrderWriteError("Printful returned an unexpected order response")
    return decoded


class PrintfulHttpOrderWriter:
    """Create/reconcile Printful V1 draft orders; never confirms fulfillment."""

    def __init__(
        self,
        *,
        enabled: bool | None = None,
        token: str | None = None,
        store_id: str | None = None,
        timeout: tuple[float, float] = REQUEST_TIMEOUT,
    ):
        self.enabled = config.PRINTFUL_ORDER_CREATE_ENABLED if enabled is None else enabled
        self.token = config.PRINTFUL_API_TOKEN if token is None else token
        self.store_id = config.PRINTFUL_STORE_ID if store_id is None else store_id
        if (
            not isinstance(timeout, tuple)
            or len(timeout) != 2
            or any(isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 15 for value in timeout)
        ):
            raise ValueError("Printful order timeouts must be positive and at most 15 seconds each")
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        if not self.enabled:
            raise PrintfulOrderWriterDisabled("Printful order creation is disabled; no request was sent")
        if not isinstance(self.token, str) or not self.token or not isinstance(self.store_id, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", self.store_id):
            raise PrintfulOrderWriterDisabled("A Printful token and positive store ID are required; no request was sent")
        if any(ord(char) < 33 or ord(char) > 126 for char in self.token):
            raise PrintfulOrderWriterDisabled("Printful credentials contain invalid header characters")
        return {
            "Authorization": f"Bearer {self.token}",
            "X-PF-Store-Id": self.store_id,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _external_id(payload: Mapping[str, Any]) -> str:
        external_id = payload.get("external_id")
        if not isinstance(external_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", external_id):
            raise ValueError("payload external_id must be 1-32 Printful-safe characters")
        return external_id

    @staticmethod
    def _result(payload: Mapping[str, Any], external_id: str) -> PrintfulDraftOrderResult:
        result = payload.get("result")
        if not isinstance(result, dict):
            raise PrintfulOrderWriteError("Printful order response is missing result data")
        returned_external_id = result.get("external_id")
        order_id = result.get("id")
        status = result.get("status")
        if str(returned_external_id) != external_id:
            raise PrintfulOrderWriteError("Printful returned a different external order ID")
        if isinstance(order_id, bool) or not isinstance(order_id, (int, str)) or not str(order_id).isdigit():
            raise PrintfulOrderWriteError("Printful returned an invalid order ID")
        if status != "draft":
            raise PrintfulOrderAlreadySubmitted("Printful order exists outside draft state; no further action was taken")
        return PrintfulDraftOrderResult(order_id=str(order_id), external_id=external_id, status="draft")

    def _lookup(self, external_id: str, headers: dict[str, str]) -> PrintfulDraftOrderResult | None:
        url = f"{PRINTFUL_ORDERS_URL}/@{quote(external_id, safe='')}"
        try:
            response = requests.get(
                url, headers=headers, timeout=self.timeout, allow_redirects=False, stream=True
            )
        except requests.RequestException:
            raise PrintfulOrderOutcomeUnknown("Printful order lookup failed; no retry was attempted") from None
        try:
            if response.status_code == 404:
                return None
            if response.status_code != 200:
                raise PrintfulOrderWriteError(f"Printful order lookup failed (HTTP {response.status_code})")
            return self._result(_decode_bounded_json(response), external_id)
        finally:
            response.close()

    def create_draft_order(self, payload: Mapping[str, Any]) -> PrintfulDraftOrderResult:
        """Create one unconfirmed draft; repeated calls reconcile by stable external ID.

        Both payment/fulfillment confirmation and updating an existing order are
        explicitly disabled. This method is not called by the automatic worker.
        """
        headers = self._headers()
        if not isinstance(payload, Mapping):
            raise ValueError("Printful order payload must be an object")
        external_id = self._external_id(payload)
        if set(payload).difference({"external_id", "recipient", "items"}):
            raise ValueError("Printful draft payload contains unsupported top-level fields")
        recipient = payload.get("recipient")
        items = payload.get("items")
        if not isinstance(recipient, Mapping) or not recipient or not isinstance(items, list) or not items:
            raise ValueError("Printful draft payload requires a recipient and at least one item")
        required_recipient = {"name", "address1", "city", "country_code", "zip"}
        if not required_recipient.issubset(recipient):
            raise ValueError("Printful draft recipient is missing required fields")
        for item in items:
            if not isinstance(item, Mapping):
                raise ValueError("Printful draft items must be objects")
            variant_fields = {key for key in ("variant_id", "sync_variant_id") if key in item}
            if len(variant_fields) != 1:
                raise ValueError("each Printful draft item must specify exactly one variant ID")
            variant_id = item[next(iter(variant_fields))]
            quantity = item.get("quantity")
            files = item.get("files")
            if isinstance(variant_id, bool) or not isinstance(variant_id, int) or variant_id <= 0:
                raise ValueError("Printful draft variant IDs must be positive integers")
            if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
                raise ValueError("Printful draft item quantity must be a positive integer")
            if not isinstance(files, list) or not files:
                raise ValueError("Printful draft item requires at least one print file")
        existing = self._lookup(external_id, headers)
        if existing is not None:
            return existing

        try:
            response = requests.post(
                PRINTFUL_ORDERS_URL,
                headers=headers,
                params={"confirm": False, "update_existing": False},
                json=dict(payload),
                timeout=self.timeout,
                allow_redirects=False,
                stream=True,
            )
        except requests.RequestException:
            try:
                reconciled = self._lookup(external_id, headers)
            except PrintfulOrderWriteError:
                raise PrintfulOrderOutcomeUnknown(
                    "Printful create outcome is unknown; reconcile manually by external ID"
                ) from None
            if reconciled is not None:
                return reconciled
            raise PrintfulOrderOutcomeUnknown(
                "Printful create outcome is unknown; automatic retry is unsafe"
            ) from None

        try:
            if response.status_code not in {200, 201}:
                status = response.status_code
                response.close()
                try:
                    reconciled = self._lookup(external_id, headers)
                except PrintfulOrderWriteError:
                    if status >= 500:
                        raise PrintfulOrderOutcomeUnknown(
                            "Printful create outcome is unknown; reconcile manually by external ID"
                        ) from None
                    raise
                if reconciled is not None:
                    return reconciled
                raise PrintfulOrderWriteError(f"Printful rejected draft order (HTTP {status})")
            return self._result(_decode_bounded_json(response), external_id)
        finally:
            response.close()


def configured_printful_order_writer() -> PrintfulOrderWriter:
    if not config.PRINTFUL_ORDER_CREATE_ENABLED:
        return DisabledPrintfulOrderWriter()
    return PrintfulHttpOrderWriter()
