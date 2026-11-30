"""No-network Etsy receipt to Printful payload mapping and idempotent dry run."""

from __future__ import annotations

import hashlib
import json

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import EtsyFulfillmentDryRun, EtsyOrderEventReceipt
from services.etsy_order_events import EtsyOrderEventConflict
from services.etsy_order_worker import EtsyReceiptLookupTask
from services.etsy_receipt_adapter import (
    EtsyReceiptReader,
    EtsyReceiptSnapshot,
    configured_etsy_receipt_reader,
)
from services.partner_order_flow import (
    PrintfulVariantMapping,
    build_printful_draft_order_payload,
)


class EtsyReceiptMismatch(ValueError):
    """Raised when fetched receipt identity or paid state does not match the event."""


class EtsyReceiptNotPaid(EtsyReceiptMismatch):
    """Current Etsy state is not paid yet and may become eligible on a later retry."""


def _payload_sha256(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _mark_dry_run_ready(db: Session, *, event_row: EtsyOrderEventReceipt, task: EtsyReceiptLookupTask) -> None:
    values = {
        EtsyOrderEventReceipt.status: "dry_run_ready",
        EtsyOrderEventReceipt.receipt_lease_until: None,
        EtsyOrderEventReceipt.receipt_next_attempt_at: None,
        EtsyOrderEventReceipt.receipt_last_error: None,
    }
    if event_row.status == "receipt_processing" and task.attempt:
        updated = (
            db.query(EtsyOrderEventReceipt)
            .filter(
                EtsyOrderEventReceipt.id == event_row.id,
                EtsyOrderEventReceipt.status == "receipt_processing",
                EtsyOrderEventReceipt.receipt_attempts == task.attempt,
            )
            .update(values, synchronize_session=False)
        )
        if updated != 1:
            db.rollback()
            raise EtsyReceiptMismatch("Receipt worker lease expired before dry-run commit")
    else:
        event_row.status = "dry_run_ready"
        event_row.receipt_lease_until = None
        event_row.receipt_next_attempt_at = None
        event_row.receipt_last_error = None


def prepare_etsy_printful_dry_run(
    db: Session,
    *,
    task: EtsyReceiptLookupTask,
    variant_mappings: list[PrintfulVariantMapping],
    receipt_reader: EtsyReceiptReader | None = None,
) -> dict:
    """Fetch via injected read-only interface, map in memory, and persist hash only.

    The resulting payload includes recipient details and must be handled as
    sensitive in memory. Only its hash and the source event row ID are persisted.
    This function never sends or confirms a Printful order.
    """
    if task.event_type != "order.paid":
        raise EtsyReceiptMismatch("Only paid order events can enter fulfillment dry-run")
    event_row = db.get(EtsyOrderEventReceipt, task.receipt_row_id)
    if (
        event_row is None
        or event_row.shop_id != task.shop_id
        or event_row.receipt_id != task.receipt_id
        or event_row.event_type != task.event_type
        or event_row.webhook_id != task.webhook_id
        or event_row.status not in {"awaiting_receipt", "receipt_processing", "dry_run_ready"}
        or (task.attempt and event_row.receipt_attempts != task.attempt)
    ):
        raise EtsyReceiptMismatch("Queued Etsy event is missing or is no longer eligible")

    active_reader = receipt_reader if receipt_reader is not None else configured_etsy_receipt_reader()
    receipt = active_reader.fetch_receipt(
        shop_id=task.shop_id,
        receipt_id=task.receipt_id,
    )
    if not isinstance(receipt, EtsyReceiptSnapshot):
        raise EtsyReceiptMismatch("Receipt adapter returned an unsupported snapshot")
    if receipt.shop_id != task.shop_id or receipt.receipt_id != task.receipt_id:
        raise EtsyReceiptMismatch("Fetched Etsy receipt does not match the queued shop and receipt")
    if not isinstance(receipt.is_paid, bool) or not receipt.is_paid:
        raise EtsyReceiptNotPaid("Etsy receipt is not currently paid")

    payload = build_printful_draft_order_payload(
        channel="etsy",
        external_order_id=receipt.external_order_id,
        recipient=receipt.recipient,
        order_items=receipt.order_items,
        variant_mappings=variant_mappings,
    )
    payload_hash = _payload_sha256(payload)
    existing = db.query(EtsyFulfillmentDryRun).filter_by(event_receipt_id=event_row.id).first()
    if existing:
        if existing.payload_sha256 != payload_hash:
            raise EtsyOrderEventConflict(
                "A dry-run was already prepared for this Etsy event with different content"
            )
        if event_row.status == "receipt_processing":
            _mark_dry_run_ready(db, event_row=event_row, task=task)
            db.commit()
        return {"status": "duplicate", "payload": payload, "payload_sha256": payload_hash}

    dry_run = EtsyFulfillmentDryRun(
        event_receipt_id=event_row.id,
        payload_sha256=payload_hash,
    )
    _mark_dry_run_ready(db, event_row=event_row, task=task)
    try:
        db.add(dry_run)
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.query(EtsyFulfillmentDryRun).filter_by(event_receipt_id=event_row.id).first()
        if existing and existing.payload_sha256 == payload_hash:
            return {"status": "duplicate", "payload": payload, "payload_sha256": payload_hash}
        raise EtsyOrderEventConflict("Concurrent Etsy dry-run preparation conflicted")
    return {"status": "prepared", "payload": payload, "payload_sha256": payload_hash}
