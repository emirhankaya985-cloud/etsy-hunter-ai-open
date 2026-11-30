"""Local, side-effect-free queue handoff for verified Etsy order events.

This worker advances PII-free webhook receipts to a durable receipt-lookup
queue. It deliberately has no Etsy or Printful client; a later integration must
fetch and revalidate the Etsy receipt before preparing any fulfillment.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from database import EtsyOrderEventReceipt
from services.etsy_receipt_adapter import (
    DisabledEtsyReceiptReader,
    EtsyReceiptFetchError,
    EtsyReceiptRateLimited,
    EtsyReceiptReader,
    EtsyReceiptReaderNotConfigured,
    EtsyReceiptTimeout,
    EtsyReceiptUnavailable,
    configured_etsy_receipt_reader,
)

MAX_BATCH_SIZE = 100


@dataclass(frozen=True)
class EtsyReceiptLookupTask:
    receipt_row_id: int
    shop_id: str
    receipt_id: str
    event_type: str
    webhook_id: str
    attempt: int = 0


def _validate_limit(limit: int) -> None:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_BATCH_SIZE:
        raise ValueError(f"limit must be between 1 and {MAX_BATCH_SIZE}")


def _validate_attempt_options(now: datetime | None, max_attempts: int) -> None:
    if now is not None and (not isinstance(now, datetime) or now.tzinfo is not None):
        raise ValueError("now must be a naive UTC datetime")
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or not 1 <= max_attempts <= 20:
        raise ValueError("max_attempts must be between 1 and 20")


def enqueue_pending_etsy_receipts(db: Session, *, limit: int = 25) -> list[EtsyReceiptLookupTask]:
    """Advance a bounded batch of verified receipts into a durable lookup queue.

    Conditional updates ensure concurrent workers cannot claim one row twice.
    Only identifiers and event metadata are returned; this step makes no network
    calls and does not assert that the order is currently paid.
    """
    _validate_limit(limit)
    pending_ids = [row.id for row in (
        db.query(EtsyOrderEventReceipt.id)
        .filter(EtsyOrderEventReceipt.status == "pending")
        .order_by(EtsyOrderEventReceipt.id)
        .limit(limit)
        .all()
    )]
    queued_ids: list[int] = []
    for row_id in pending_ids:
        updated = (
            db.query(EtsyOrderEventReceipt)
            .filter(
                EtsyOrderEventReceipt.id == row_id,
                EtsyOrderEventReceipt.status == "pending",
            )
            .update({EtsyOrderEventReceipt.status: "awaiting_receipt"}, synchronize_session=False)
        )
        if updated == 1:
            queued_ids.append(row_id)
    db.commit()
    if not queued_ids:
        return []
    rows = (
        db.query(EtsyOrderEventReceipt)
        .filter(EtsyOrderEventReceipt.id.in_(queued_ids))
        .order_by(EtsyOrderEventReceipt.id)
        .all()
    )
    return [
        EtsyReceiptLookupTask(
            receipt_row_id=row.id,
            shop_id=row.shop_id,
            receipt_id=row.receipt_id,
            event_type=row.event_type,
            webhook_id=row.webhook_id,
        )
        for row in rows
    ]


def list_etsy_receipt_lookup_queue(db: Session, *, limit: int = 25) -> list[EtsyReceiptLookupTask]:
    """Read durable lookup tasks without claiming or making external requests."""
    _validate_limit(limit)
    rows = (
        db.query(EtsyOrderEventReceipt)
        .filter(EtsyOrderEventReceipt.status == "awaiting_receipt")
        .order_by(EtsyOrderEventReceipt.id)
        .limit(limit)
        .all()
    )
    return [
        EtsyReceiptLookupTask(
            receipt_row_id=row.id,
            shop_id=row.shop_id,
            receipt_id=row.receipt_id,
            event_type=row.event_type,
            webhook_id=row.webhook_id,
            attempt=row.receipt_attempts,
        )
        for row in rows
    ]


def claim_due_etsy_receipt_tasks(
    db: Session,
    *,
    limit: int = 25,
    now: datetime | None = None,
    lease_seconds: int = 300,
) -> list[EtsyReceiptLookupTask]:
    """Lease due tasks with a conditional update so concurrent workers do not claim twice."""
    _validate_limit(limit)
    _validate_attempt_options(now, 5)
    if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or not 1 <= lease_seconds <= 3600:
        raise ValueError("lease_seconds must be between 1 and 3600")
    current = now or datetime.utcnow()
    due = and_(
        EtsyOrderEventReceipt.status == "awaiting_receipt",
        or_(EtsyOrderEventReceipt.receipt_next_attempt_at.is_(None),
            EtsyOrderEventReceipt.receipt_next_attempt_at <= current),
    )
    expired = and_(
        EtsyOrderEventReceipt.status == "receipt_processing",
        EtsyOrderEventReceipt.receipt_lease_until <= current,
    )
    candidate_ids = [row.id for row in (
        db.query(EtsyOrderEventReceipt.id)
        .filter(or_(due, expired))
        .order_by(EtsyOrderEventReceipt.id)
        .limit(limit)
        .all()
    )]
    claimed: list[int] = []
    for row_id in candidate_ids:
        result = (
            db.query(EtsyOrderEventReceipt)
            .filter(EtsyOrderEventReceipt.id == row_id, or_(due, expired))
            .update({
                EtsyOrderEventReceipt.status: "receipt_processing",
                EtsyOrderEventReceipt.receipt_attempts: EtsyOrderEventReceipt.receipt_attempts + 1,
                EtsyOrderEventReceipt.receipt_next_attempt_at: None,
                EtsyOrderEventReceipt.receipt_lease_until: current + timedelta(seconds=lease_seconds),
                EtsyOrderEventReceipt.receipt_last_error: None,
            }, synchronize_session=False)
        )
        if result == 1:
            claimed.append(row_id)
    db.commit()
    rows = (
        db.query(EtsyOrderEventReceipt)
        .filter(EtsyOrderEventReceipt.id.in_(claimed))
        .order_by(EtsyOrderEventReceipt.id)
        .all()
    ) if claimed else []
    return [
        EtsyReceiptLookupTask(
            receipt_row_id=row.id,
            shop_id=row.shop_id,
            receipt_id=row.receipt_id,
            event_type=row.event_type,
            webhook_id=row.webhook_id,
            attempt=row.receipt_attempts,
        )
        for row in rows
    ]


def finish_etsy_receipt_attempt(
    db: Session,
    *,
    task: EtsyReceiptLookupTask,
    error_code: str,
    retryable: bool,
    now: datetime | None = None,
    max_attempts: int = 5,
) -> str:
    """Schedule bounded exponential retry or mark a failed task; persist no exception text."""
    _validate_attempt_options(now, max_attempts)
    safe_codes = {"timeout", "rate_limited", "unavailable", "not_paid", "receipt_rejected", "worker_error"}
    if error_code not in safe_codes:
        error_code = "receipt_rejected"
    row = db.get(EtsyOrderEventReceipt, task.receipt_row_id)
    if row is None or row.status != "receipt_processing" or row.receipt_attempts != task.attempt:
        return "stale"
    current = now or datetime.utcnow()
    row.receipt_lease_until = None
    row.receipt_last_error = error_code
    if retryable and row.receipt_attempts < max_attempts:
        delay = min(30 * (2 ** max(0, row.receipt_attempts - 1)), 3600)
        row.status = "awaiting_receipt"
        row.receipt_next_attempt_at = current + timedelta(seconds=delay)
        outcome = "retry_scheduled"
    else:
        row.status = "receipt_failed"
        row.receipt_next_attempt_at = None
        outcome = "failed"
    db.commit()
    return outcome


def run_etsy_receipt_worker(
    db: Session,
    *,
    variant_mappings,
    receipt_reader: EtsyReceiptReader | None = None,
    limit: int = 25,
    now: datetime | None = None,
    max_attempts: int = 5,
) -> dict:
    """Fetch receipts and prepare local dry-runs; never submit Printful orders.

    The disabled default does not claim queue entries. Retry state contains only
    fixed error codes and timestamps; customer/address data remains in memory.
    """
    from services.etsy_printful_dry_run import (
        EtsyReceiptMismatch,
        EtsyReceiptNotPaid,
        prepare_etsy_printful_dry_run,
    )

    reader = receipt_reader if receipt_reader is not None else configured_etsy_receipt_reader()
    _validate_limit(limit)
    _validate_attempt_options(now, max_attempts)
    if isinstance(reader, DisabledEtsyReceiptReader):
        return {"status": "disabled", "processed": 0, "results": []}
    tasks = claim_due_etsy_receipt_tasks(db, limit=limit, now=now)
    results = []
    for task in tasks:
        try:
            prepared = prepare_etsy_printful_dry_run(
                db, task=task, variant_mappings=variant_mappings, receipt_reader=reader
            )
            # Avoid returning or logging the in-memory payload containing addresses.
            results.append({"receipt_row_id": task.receipt_row_id, "status": prepared["status"]})
        except EtsyReceiptTimeout:
            outcome = finish_etsy_receipt_attempt(
                db, task=task, error_code="timeout", retryable=True, now=now, max_attempts=max_attempts
            )
            results.append({"receipt_row_id": task.receipt_row_id, "status": outcome})
        except EtsyReceiptRateLimited:
            outcome = finish_etsy_receipt_attempt(
                db, task=task, error_code="rate_limited", retryable=True, now=now, max_attempts=max_attempts
            )
            results.append({"receipt_row_id": task.receipt_row_id, "status": outcome})
        except EtsyReceiptUnavailable:
            outcome = finish_etsy_receipt_attempt(
                db, task=task, error_code="unavailable", retryable=True, now=now, max_attempts=max_attempts
            )
            results.append({"receipt_row_id": task.receipt_row_id, "status": outcome})
        except EtsyReceiptNotPaid:
            outcome = finish_etsy_receipt_attempt(
                db, task=task, error_code="not_paid", retryable=True, now=now, max_attempts=max_attempts
            )
            results.append({"receipt_row_id": task.receipt_row_id, "status": outcome})
        except (EtsyReceiptFetchError, EtsyReceiptMismatch, EtsyReceiptReaderNotConfigured, ValueError):
            outcome = finish_etsy_receipt_attempt(
                db, task=task, error_code="receipt_rejected", retryable=False, now=now, max_attempts=max_attempts
            )
            results.append({"receipt_row_id": task.receipt_row_id, "status": outcome})
        except Exception:
            outcome = finish_etsy_receipt_attempt(
                db, task=task, error_code="worker_error", retryable=True, now=now, max_attempts=max_attempts
            )
            results.append({"receipt_row_id": task.receipt_row_id, "status": outcome})
    return {"status": "processed", "processed": len(results), "results": results}
