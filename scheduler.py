import logging
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from config import config
from database import SessionLocal, init_db
from services.us_trend_hunter import discover_us_trends

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("etsy_scheduler")

scheduler = BackgroundScheduler(daemon=True)

def scheduled_trend_hunter_job():
    """Executed automatically every 3 hours."""
    logger.info("Executing scheduled US Trend Hunter job...")
    db = SessionLocal()
    try:
        res = discover_us_trends(db, max_candidates_per_run=3)
        logger.info(f"Scan finished: {res}")
    except Exception as e:
        logger.error(f"Error in scheduled trend hunter job: {e}")
    finally:
        db.close()

def start_scheduler():
    init_db()

    if not config.ENABLE_TREND_SCAN:
        logger.info("Trend scanning is disabled until a verified data source is configured.")
        return
    
    # Run once immediately on startup so the database has fresh candidates right away
    logger.info("Running initial startup scan...")
    scheduled_trend_hunter_job()

    # Schedule recurring job
    trigger = IntervalTrigger(hours=config.SCAN_INTERVAL_HOURS)
    scheduler.add_job(
        scheduled_trend_hunter_job,
        trigger=trigger,
        id="us_trend_hunter_job",
        name="US Etsy Trend Hunter",
        replace_existing=True,
        max_instances=1
    )
    scheduler.start()
    logger.info(f"Background Scheduler started. Interval: every {config.SCAN_INTERVAL_HOURS} hours.")

def stop_scheduler():
    if scheduler.running:
        scheduler.shutdown()
        logger.info("Background Scheduler stopped.")
