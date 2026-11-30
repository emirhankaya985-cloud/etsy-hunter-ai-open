"""Safe, offline import for Etsy's official Currently for Sale Listings CSV."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy.orm import Session

from database import EtsyListingImport, EtsyListingSnapshot

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_FIELD_SIZE = 1_000_000
REQUIRED_COLUMNS = {
    "TITLE", "DESCRIPTION", "PRICE", "CURRENCY_CODE", "QUANTITY", "TAGS", "MATERIALS", "SKU",
}
IMAGE_COLUMN = re.compile(r"^IMAGE\d+$")
VARIATION_COLUMN = re.compile(r"^VARIATION (\d+) (TYPE|NAME|VALUES)$")


def _text(row: dict[str, str | None], column: str) -> str:
    return (row.get(column) or "").strip()


def _parse_row(row: dict[str, str | None], row_number: int, columns: list[str], import_id: str) -> EtsyListingSnapshot:
    if None in row:
        raise ValueError(f"CSV row {row_number} has more values than the header")

    title = _text(row, "TITLE")
    if not title:
        raise ValueError(f"CSV row {row_number} has no TITLE")
    if len(title) > 500:
        raise ValueError(f"CSV row {row_number} TITLE is longer than 500 characters")

    try:
        price = Decimal(_text(row, "PRICE"))
    except InvalidOperation as exc:
        raise ValueError(f"CSV row {row_number} has an invalid PRICE") from exc
    if not price.is_finite() or price <= 0 or price != price.quantize(Decimal("0.01")):
        raise ValueError(f"CSV row {row_number} PRICE must be positive and have at most two decimals")

    currency_code = _text(row, "CURRENCY_CODE").upper()
    if not re.fullmatch(r"[A-Z]{3}", currency_code):
        raise ValueError(f"CSV row {row_number} has an invalid CURRENCY_CODE")
    try:
        quantity = int(_text(row, "QUANTITY"))
    except ValueError as exc:
        raise ValueError(f"CSV row {row_number} has an invalid QUANTITY") from exc
    if quantity < 0:
        raise ValueError(f"CSV row {row_number} QUANTITY cannot be negative")

    images = [_text(row, column) for column in columns if IMAGE_COLUMN.fullmatch(column)]
    images = [url for url in images if url]
    variation_groups: dict[int, dict[str, str]] = {}
    for column in columns:
        match = VARIATION_COLUMN.fullmatch(column)
        if match:
            index, part = int(match.group(1)), match.group(2).lower()
            value = _text(row, column)
            if value:
                variation_groups.setdefault(index, {})[part] = value
    variations = [variation_groups[index] for index in sorted(variation_groups)]

    return EtsyListingSnapshot(
        import_id=import_id,
        source_row_number=row_number,
        title=title,
        description=_text(row, "DESCRIPTION"),
        price=price,
        currency_code=currency_code,
        quantity=quantity,
        tags_raw=_text(row, "TAGS"),
        materials_raw=_text(row, "MATERIALS"),
        image_urls_json=json.dumps(images, ensure_ascii=False),
        variations_json=json.dumps(variations, ensure_ascii=False),
        sku=_text(row, "SKU"),
    )


def import_etsy_listings_csv(db: Session, csv_path: str | Path) -> dict:
    """Import an official listings export as an immutable local snapshot.

    No network calls are made. Re-importing the same exact file is idempotent.
    An empty export is recorded as an empty snapshot without creating listing rows.
    """
    path = Path(csv_path)
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise ValueError("Could not read the Etsy listings CSV file") from exc
    if len(content) > MAX_FILE_BYTES:
        raise ValueError("Etsy listings CSV exceeds the 10 MiB import limit")
    digest = hashlib.sha256(content).hexdigest()
    existing = db.query(EtsyListingImport).filter_by(source_sha256=digest).first()
    if existing:
        return {"status": "already_imported", "import_id": existing.id,
                "listing_count": existing.listing_count, "source_sha256": digest}

    try:
        text = content.decode("utf-8-sig")
        csv.field_size_limit(MAX_FIELD_SIZE)
        reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
        raw_headers = reader.fieldnames or []
        headers = [header.strip().upper() for header in raw_headers]
        if not headers or any(not header for header in headers) or len(headers) != len(set(headers)):
            raise ValueError("CSV header is empty or contains duplicate columns")
        missing = REQUIRED_COLUMNS.difference(headers)
        if missing:
            raise ValueError("CSV is missing required Etsy listing columns: " + ", ".join(sorted(missing)))
        reader.fieldnames = headers
        import_id = str(uuid.uuid4())
        snapshots = []
        for row in reader:
            row_number = reader.reader.line_num
            if not any((value or "").strip() for value in row.values() if value is not None):
                continue
            snapshots.append(_parse_row(row, row_number, headers, import_id))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValueError("File is not a valid UTF-8 Etsy listings CSV") from exc

    receipt = EtsyListingImport(
        id=import_id,
        source_filename=path.name[:255],
        source_sha256=digest,
        status="imported" if snapshots else "empty",
        listing_count=len(snapshots),
    )
    try:
        db.add(receipt)
        db.add_all(snapshots)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"status": receipt.status, "import_id": import_id,
            "listing_count": len(snapshots), "source_sha256": digest}
