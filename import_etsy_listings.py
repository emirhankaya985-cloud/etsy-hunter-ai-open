"""Import an Etsy "Currently for Sale Listings" CSV into the local database."""

import argparse
import json
import sys

from database import SessionLocal, init_db
from services.etsy_listing_import import import_etsy_listings_csv


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_path", help="Path to Etsy's official listings CSV export")
    args = parser.parse_args()

    init_db()
    db = SessionLocal()
    try:
        result = import_etsy_listings_csv(db, args.csv_path)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except ValueError as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
