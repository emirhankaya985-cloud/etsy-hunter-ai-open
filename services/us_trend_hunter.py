"""Fail-closed trend scan until a verifiable source is configured.

The previous implementation used hard-coded search counts and random variation,
then represented those values as live Etsy research. Do not create market data or
product candidates from estimates that have no evidence attached to them.
"""

from sqlalchemy.orm import Session

from database import AutomationLog


SOURCE_REQUIRED_MESSAGE = (
    "Tarama yapılmadı: doğrulanabilir Etsy Marketplace Insights verisi veya "
    "yetkili bir veri kaynağı yapılandırılmamış. Sahte arama/rekabet sayısı "
    "ve ürün adayı oluşturulmadı."
)


def discover_us_trends(db: Session, max_candidates_per_run: int = 3) -> dict:
    """Record a blocked scan honestly; never synthesize trend metrics."""
    del max_candidates_per_run  # No candidates without verified evidence.

    log = AutomationLog(
        run_type="us_trend_scan",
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
