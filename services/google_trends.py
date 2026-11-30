"""Read and score Google's public Trending Now RSS snapshots.

Google Trends provides sampled, relative/approximate interest, not Etsy search
volume. Scores here describe trend signals only and never create product drafts.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests
from sqlalchemy.orm import Session

from config import config
from database import AutomationLog, GoogleTrendObservation, GoogleTrendScan


MAX_FEED_BYTES = 1_000_000
MAX_ITEMS = 250
SCAN_HISTORY_LIMIT = 8
TREND_SOURCE = "google_trends_trending_now_rss"
PRODUCT_TERMS = {
    "apparel": ("shirt", "t-shirt", "tshirt", "tee", "hoodie", "sweatshirt"),
    "drinkware": ("mug", "tumbler", "water bottle"),
    "wall decor": ("poster", "wall art", "canvas print", "wall decor"),
    "gift": ("gift", "personalized", "custom made", "custom gift"),
    "seasonal": (
        "christmas", "halloween", "valentine", "mother's day", "father's day",
        "thanksgiving", "easter", "new year",
    ),
    "wedding": ("wedding", "bride", "groom", "bridal"),
    "pets": ("dog", "puppy", "cat", "kitten", "pet"),
}
TRAFFIC_RE = re.compile(r"^\s*([\d,.]+)\s*([KMB]?)\s*\+?\s*$", re.IGNORECASE)


class GoogleTrendsError(Exception):
    """A safe, non-sensitive source error suitable for scan logs."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class TrendItem:
    query: str
    traffic_label: str
    traffic_floor: int
    published_at: datetime | None


def feed_url(region: str) -> str:
    normalized = region.strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", normalized):
        raise GoogleTrendsError("invalid_region")
    return f"https://trends.google.com/trending/rss?geo={normalized}"


def parse_approx_traffic(value: str) -> int:
    """Parse Google's approximate RSS traffic band as its lower bound."""
    match = TRAFFIC_RE.fullmatch(value or "")
    if not match:
        raise GoogleTrendsError("invalid_traffic_band")
    number = float(match.group(1).replace(",", ""))
    multiplier = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}
    return int(number * multiplier[match.group(2).upper()])


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _to_naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def parse_trending_rss(xml_bytes: bytes) -> list[TrendItem]:
    if not xml_bytes or len(xml_bytes) > MAX_FEED_BYTES:
        raise GoogleTrendsError("invalid_feed_size")
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise GoogleTrendsError("invalid_feed_xml") from exc

    items: list[TrendItem] = []
    for node in root.iter():
        if _local_name(node.tag) != "item":
            continue
        fields = {_local_name(child.tag): (child.text or "").strip() for child in node}
        query = " ".join(fields.get("title", "").split())[:255]
        traffic = fields.get("approx_traffic", "")
        if not query or not traffic:
            continue
        try:
            traffic_floor = parse_approx_traffic(traffic)
        except GoogleTrendsError:
            continue
        published_at = None
        if fields.get("pubDate"):
            try:
                published_at = _to_naive_utc(parsedate_to_datetime(fields["pubDate"]))
            except (TypeError, ValueError, OverflowError):
                pass
        items.append(TrendItem(
            query=query.casefold(),
            traffic_label=traffic[:40],
            traffic_floor=traffic_floor,
            published_at=published_at,
        ))
        if len(items) >= MAX_ITEMS:
            break
    if not items:
        raise GoogleTrendsError("empty_feed")
    return items


def fetch_trends(region: str, *, http=requests) -> tuple[str, list[TrendItem]]:
    url = feed_url(region)
    try:
        response = http.get(
            url,
            headers={"User-Agent": "EtsyHunterAI/1.0 (Google Trends RSS reader)"},
            timeout=(4, 12),
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise GoogleTrendsError("source_unavailable") from exc
    if response.status_code != 200:
        raise GoogleTrendsError("source_http_error")
    content_type = response.headers.get("Content-Type", "").lower()
    if "xml" not in content_type and "rss" not in content_type:
        raise GoogleTrendsError("invalid_content_type")
    body = response.content
    if len(body) > MAX_FEED_BYTES:
        raise GoogleTrendsError("invalid_feed_size")
    return url, parse_trending_rss(body)


def _product_category(query: str) -> str | None:
    for category, terms in PRODUCT_TERMS.items():
        if any(term in query for term in terms):
            return category
    return None


def _score_query(query: str, observations: list[GoogleTrendObservation], scan_count: int, region: str) -> dict:
    current = next((row for row in observations if row.is_current), None)
    if current is None:
        return {}
    previous = [row.traffic_floor for row in observations if not row.is_current]

    # The RSS traffic label is approximate. A log scale prevents very large
    # bands from dominating all other signal dimensions.
    popularity = min(35.0, 35.0 * math.log10(current.traffic_floor + 1) / 6.0)
    prior_scan_count = max(scan_count - 1, 0)
    baseline = (sum(previous) / prior_scan_count) if prior_scan_count else None
    if baseline is None:
        momentum = 15.0  # Neutral until a comparison sample exists.
        growth_pct = None
    else:
        growth = (current.traffic_floor - baseline) / max(baseline, 250)
        momentum = 15.0 + 15.0 * max(-1.0, min(1.0, growth))
        growth_pct = round(growth * 100, 1)

    # Only score persistence after enough actual snapshots exist. Missing from
    # a successful RSS snapshot counts as absent, not as missing data.
    hits = sum(1 for row in observations if row.scan_index < 4)
    persistence = 20.0 * min(hits, 4) / 4.0
    category = _product_category(query)
    product_fit = 15.0 if category else 0.0
    total = round(min(100.0, popularity + momentum + persistence + product_fit))
    confidence = "low" if scan_count < 4 else ("medium" if scan_count < 8 else "high")
    return {
        "query": query,
        "region": region.upper(),
        "traffic_label": current.traffic_label,
        "traffic_floor": current.traffic_floor,
        "trend_score": total,
        "popularity_score": round(popularity, 1),
        "momentum_score": round(momentum, 1),
        "growth_pct": growth_pct,
        "persistence_score": round(persistence, 1),
        "product_fit_score": product_fit,
        "product_category": category or "not_assessed",
        "confidence": confidence,
        "sample_count": scan_count,
        "published_at": current.published_at.isoformat() if current.published_at else None,
        "observed_at": current.observed_at.isoformat(),
        "source": TREND_SOURCE,
    }


def get_scored_trends(db: Session, region: str, limit: int = 100) -> list[dict]:
    scans = (
        db.query(GoogleTrendScan)
        .filter(GoogleTrendScan.region == region.upper(), GoogleTrendScan.status == "success")
        .order_by(GoogleTrendScan.fetched_at.desc())
        .limit(SCAN_HISTORY_LIMIT)
        .all()
    )
    if not scans:
        return []
    current_scan = scans[0]
    rows = (
        db.query(GoogleTrendObservation)
        .filter(GoogleTrendObservation.scan_id.in_([scan.id for scan in scans]))
        .order_by(GoogleTrendObservation.id.desc())
        .all()
    )
    scan_order = {scan.id: index for index, scan in enumerate(scans)}
    by_query: dict[str, list] = {}
    for row in rows:
        if row.scan_id == current_scan.id:
            row.is_current = True
        else:
            row.is_current = False
        row.scan_index = scan_order[row.scan_id]
        row.observed_at = scans[scan_order[row.scan_id]].fetched_at
        by_query.setdefault(row.query, []).append(row)
    results = []
    for row in rows:
        if row.scan_id != current_scan.id:
            continue
        signal = _score_query(row.query, by_query[row.query], len(scans), region)
        if signal:
            results.append(signal)
    return sorted(results, key=lambda result: (result["trend_score"], result["traffic_floor"]), reverse=True)[:limit]


def collect_and_score(db: Session, region: str | None = None) -> dict:
    region = (region or config.GOOGLE_TRENDS_REGION).upper()
    url = feed_url(region)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        url, items = fetch_trends(region)
    except GoogleTrendsError as exc:
        scan = GoogleTrendScan(
            region=region, source_url=url, status="failed", item_count=0,
            error_code=exc.code, fetched_at=now,
        )
        db.add(scan)
        db.add(AutomationLog(
            run_type="google_trends_scan", status="failed", items_scanned=0,
            items_created=0, message=f"Google Trends RSS taraması başarısız: {exc.code}.",
        ))
        db.commit()
        return {"status": "failed", "scanned_count": 0, "created_count": 0, "error": exc.code}

    deduplicated = {item.query: item for item in items}
    scan = GoogleTrendScan(
        region=region, source_url=url, status="success", item_count=len(deduplicated), fetched_at=now,
    )
    db.add(scan)
    db.flush()
    for item in deduplicated.values():
        db.add(GoogleTrendObservation(
            scan_id=scan.id, query=item.query, traffic_label=item.traffic_label,
            traffic_floor=item.traffic_floor, published_at=item.published_at,
        ))
    db.add(AutomationLog(
        run_type="google_trends_scan", status="success", items_scanned=len(deduplicated),
        items_created=0,
        message="Google Trends RSS snapshot stored; scores show search-trend strength, not Etsy demand or sales.",
    ))
    db.commit()
    signals = get_scored_trends(db, region)
    return {
        "status": "success", "scanned_count": len(deduplicated), "created_count": 0,
        "signal_count": len(signals), "source": TREND_SOURCE,
    }
