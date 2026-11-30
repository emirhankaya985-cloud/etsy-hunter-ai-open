"""One-shot worker entry point for an on-demand or scheduled runner."""

import json
import os
import sys

from database import SessionLocal, init_db
from services.us_trend_hunter import discover_us_trends


def main() -> int:
    if not os.getenv("DATABASE_URL"):
        print(json.dumps({"status": "blocked", "message": "DATABASE_URL GitHub secret is required."}))
        return 2
    if os.getenv("GOOGLE_TRENDS_ENABLED", "false").lower() != "true":
        print(json.dumps({"status": "blocked", "message": "Google Trends source is disabled."}))
        return 2
    init_db()
    db = SessionLocal()
    try:
        result = discover_us_trends(db)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("status") == "success" else 2
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
