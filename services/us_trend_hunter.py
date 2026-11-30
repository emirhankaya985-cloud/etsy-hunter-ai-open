"""US Google Trends collection boundary; disabled unless explicitly configured."""

from sqlalchemy.orm import Session

from config import config
from database import AutomationLog
from services.google_trends import collect_and_score


SOURCE_REQUIRED_MESSAGE = (
    "Tarama yapılmadı: Google Trends RSS kaynağı etkinleştirilmemiş. "
    "Veri veya ürün adayı oluşturulmadı."
)


def discover_us_trends(db: Session, max_candidates_per_run: int = 3) -> dict:
    """Collect an official Google Trends RSS snapshot and score its trend signals.

    Google search interest is not Etsy demand. This scan stores snapshots and
    never invents Etsy metrics or creates, approves, or publishes products.
    """
    del max_candidates_per_run
    if not config.GOOGLE_TRENDS_ENABLED:
        log = AutomationLog(
            run_type="google_trends_scan",
            status="waiting_for_source",
            items_scanned=0,
            items_created=0,
            message=SOURCE_REQUIRED_MESSAGE,
        )
        db.add(log)
        db.commit()
        return {
            "status": "waiting_for_source",
            "scanned_count": 0,
            "created_count": 0,
            "message": SOURCE_REQUIRED_MESSAGE,
        }
    return collect_and_score(db, config.GOOGLE_TRENDS_REGION)
