"""Pure local validation and payload preparation for partner-to-Printful orders.

This module does not persist orders or make network requests. Callers must add
durable idempotency and explicit fulfillment approval before any API writer is
introduced.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Mapping, Sequence


@dataclass(frozen=True)
class PrintfulVariantMapping:
    """Approved mapping from one partner listing variant to a Printful variant."""

    channel: str
    listing_id: str
    partner_variant_id: str
    printful_variant_id: int
    variant_source: str  # "catalog" or "sync"
    printful_file_id: int


_RECIPIENT_FIELDS = {
    "name", "company", "address1", "address2", "city", "state_code",
    "country_code", "zip", "phone", "email",
}
_REQUIRED_RECIPIENT_FIELDS = {"name", "address1", "city", "country_code", "zip"}
_COUNTRIES_REQUIRING_STATE = {"US", "CA", "AU"}


def _identifier(value: Any, field: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError(f"{field} must be a non-empty string or integer")
    normalized = str(value).strip()
    if not normalized:
        raise ValueError(f"{field} must be a non-empty string or integer")
    return normalized


def _positive_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field} must be a positive integer")
    return value


def _mapping_key(channel: Any, listing_id: Any, variant_id: Any) -> tuple[str, str, str]:
    return (
        _identifier(channel, "channel").lower(),
        _identifier(listing_id, "listing_id"),
        _identifier(variant_id, "partner_variant_id"),
    )


def _recipient_payload(recipient: Mapping[str, Any]) -> dict[str, str]:
    if not isinstance(recipient, Mapping):
        raise ValueError("recipient must be an object")
    unknown = set(recipient).difference(_RECIPIENT_FIELDS)
    if unknown:
        raise ValueError("recipient contains unsupported fields")

    payload: dict[str, str] = {}
    for key, value in recipient.items():
        if value is None:
            continue
        if not isinstance(value, str):
            raise ValueError(f"recipient {key} must be text")
        if value.strip():
            payload[key] = value.strip()
    missing = _REQUIRED_RECIPIENT_FIELDS.difference(payload)
    if missing:
        raise ValueError("recipient is missing required fields: " + ", ".join(sorted(missing)))

    country_code = payload["country_code"].upper()
    if not re.fullmatch(r"[A-Z]{2}", country_code):
        raise ValueError("recipient country_code must be a two-letter country code")
    payload["country_code"] = country_code
    if country_code in _COUNTRIES_REQUIRING_STATE and not payload.get("state_code"):
        raise ValueError(f"recipient state_code is required for {country_code}")
    return payload


def build_printful_draft_order_payload(
    *,
    channel: str,
    external_order_id: str,
    recipient: Mapping[str, Any],
    order_items: Sequence[Mapping[str, Any]],
    variant_mappings: Sequence[PrintfulVariantMapping],
) -> dict[str, Any]:
    """Build a validated draft payload locally; never submits or confirms it.

    Each order item must contain `listing_id`, `partner_variant_id`,
    `external_line_id`, and `quantity`. The mapping selects either a Printful
    catalog `variant_id` or an existing store `sync_variant_id`.
    """
    channel_id = _identifier(channel, "channel").lower()
    order_id = _identifier(external_order_id, "external_order_id")
    if not isinstance(order_items, Sequence) or isinstance(order_items, (str, bytes)) or not order_items:
        raise ValueError("order_items must be a non-empty sequence")
    if not isinstance(variant_mappings, Sequence) or isinstance(variant_mappings, (str, bytes)):
        raise ValueError("variant_mappings must be a sequence")

    mappings: dict[tuple[str, str, str], PrintfulVariantMapping] = {}
    for mapping in variant_mappings:
        if not isinstance(mapping, PrintfulVariantMapping):
            raise ValueError("variant_mappings must contain PrintfulVariantMapping values")
        key = _mapping_key(mapping.channel, mapping.listing_id, mapping.partner_variant_id)
        if key in mappings:
            raise ValueError("duplicate partner-to-Printful variant mapping")
        if not isinstance(mapping.variant_source, str) or mapping.variant_source not in {"catalog", "sync"}:
            raise ValueError("variant_source must be 'catalog' or 'sync'")
        _positive_int(mapping.printful_variant_id, "printful_variant_id")
        _positive_int(mapping.printful_file_id, "printful_file_id")
        mappings[key] = mapping

    items_payload: list[dict[str, Any]] = []
    seen_line_ids: set[str] = set()
    for item in order_items:
        if not isinstance(item, Mapping):
            raise ValueError("each order item must be an object")
        listing_id = _identifier(item.get("listing_id"), "listing_id")
        partner_variant_id = _identifier(item.get("partner_variant_id"), "partner_variant_id")
        line_id = _identifier(item.get("external_line_id"), "external_line_id")
        if line_id in seen_line_ids:
            raise ValueError("external_line_id values must be unique within an order")
        seen_line_ids.add(line_id)
        quantity = _positive_int(item.get("quantity"), "quantity")

        mapping = mappings.get((channel_id, listing_id, partner_variant_id))
        if mapping is None:
            raise ValueError("order item has no approved Printful variant mapping")

        variant_field = "variant_id" if mapping.variant_source == "catalog" else "sync_variant_id"
        items_payload.append({
            "external_id": line_id,
            variant_field: mapping.printful_variant_id,
            "quantity": quantity,
            "files": [{"id": mapping.printful_file_id}],
        })

    external_order_id = f"{channel_id}_{order_id}"
    if len(external_order_id) > 32 or not re.fullmatch(r"[A-Za-z0-9_-]+", external_order_id):
        raise ValueError("external_order_id must produce a Printful-safe ID of at most 32 characters")

    return {
        "external_id": external_order_id,
        "recipient": _recipient_payload(recipient),
        "items": items_payload,
    }
