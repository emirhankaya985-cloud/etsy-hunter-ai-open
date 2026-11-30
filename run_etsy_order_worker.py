"""Advance verified Etsy webhook receipts into the local lookup queue only."""

from database import SessionLocal, init_db
from services.etsy_order_worker import enqueue_pending_etsy_receipts


def main() -> None:
    init_db()
    db = SessionLocal()
    try:
        queued = enqueue_pending_etsy_receipts(db, limit=25)
        print(
            f"Queued {len(queued)} verified Etsy event(s) for local receipt lookup. "
            "Receipt validation is not enabled; no Etsy or Printful API request was made."
        )
    finally:
        db.close()


if __name__ == "__main__":
    main()
