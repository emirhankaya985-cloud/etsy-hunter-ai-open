"""One-shot worker entry point for an on-demand or scheduled runner."""

import json
import sys

from database import SessionLocal, init_db
from services.us_trend_hunter import discover_us_trends


def main() -> int:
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
