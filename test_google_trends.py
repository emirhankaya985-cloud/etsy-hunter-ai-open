import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import AutomationLog, Base, GoogleTrendObservation, GoogleTrendScan, ProductCandidate
from services.google_trends import (
    GoogleTrendsError,
    TrendItem,
    collect_and_score,
    fetch_trends,
    feed_url,
    get_scored_trends,
    parse_approx_traffic,
    parse_trending_rss,
)


class GoogleTrendsTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_parse_google_rss_namespace_and_approximate_traffic_bands(self):
        xml = b'''<?xml version="1.0"?>
        <rss xmlns:ht="https://trends.google.com/trending/rss" version="2.0"><channel>
          <item><title>Custom Dog Shirt</title><ht:approx_traffic>1.5K+</ht:approx_traffic>
            <pubDate>Mon, 30 Nov 2026 02:40:00 -0800</pubDate></item>
          <item><title>Local News</title><ht:approx_traffic>200+</ht:approx_traffic></item>
        </channel></rss>'''
        items = parse_trending_rss(xml)
        self.assertEqual([item.query for item in items], ["custom dog shirt", "local news"])
        self.assertEqual(items[0].traffic_floor, 1500)
        self.assertEqual(items[0].traffic_label, "1.5K+")
        self.assertEqual(items[0].published_at, datetime(2026, 11, 30, 10, 40))

    def test_traffic_bands_and_regions_reject_invalid_inputs(self):
        self.assertEqual(parse_approx_traffic("2M+"), 2_000_000)
        for value in ("many", "-4", "", "1.3Q"):
            with self.subTest(value=value), self.assertRaises(GoogleTrendsError):
                parse_approx_traffic(value)
        self.assertEqual(feed_url("us"), "https://trends.google.com/trending/rss?geo=US")
        with self.assertRaises(GoogleTrendsError):
            feed_url("USA")

    def test_invalid_or_oversized_feed_fails_closed(self):
        for content in (b"", b"not xml", b"x" * 1_000_001):
            with self.subTest(size=len(content)), self.assertRaises(GoogleTrendsError):
                parse_trending_rss(content)

    def test_feed_fetch_uses_fixed_https_source_and_no_redirects(self):
        body = b'''<rss xmlns:ht="https://trends.google.com/trending/rss"><channel>
        <item><title>custom dog shirt</title><ht:approx_traffic>1000+</ht:approx_traffic></item>
        </channel></rss>'''
        response = Mock(status_code=200, headers={"Content-Type": "text/xml; charset=utf-8"}, content=body)
        http = Mock()
        http.get.return_value = response
        url, items = fetch_trends("US", http=http)
        self.assertEqual(url, "https://trends.google.com/trending/rss?geo=US")
        self.assertEqual(len(items), 1)
        http.get.assert_called_once()
        self.assertFalse(http.get.call_args.kwargs["allow_redirects"])

    def test_score_uses_traffic_momentum_persistence_and_fit_separately(self):
        now = datetime(2026, 11, 30, 12)
        for index, (traffic, include_generic) in enumerate(((800, True), (1000, False), (1500, False), (2000, True))):
            scan = GoogleTrendScan(
                region="US", source_url="https://trends.google.com/trending/rss?geo=US",
                status="success", item_count=2 if include_generic else 1,
                fetched_at=now - timedelta(hours=(3 - index) * 3),
            )
            self.session.add(scan)
            self.session.flush()
            self.session.add(GoogleTrendObservation(
                scan_id=scan.id, query="custom dog shirt", traffic_label=f"{traffic}+",
                traffic_floor=traffic,
            ))
            if include_generic:
                self.session.add(GoogleTrendObservation(
                    scan_id=scan.id, query="local weather", traffic_label="1000+",
                    traffic_floor=1000,
                ))
        self.session.commit()

        signals = get_scored_trends(self.session, "US")
        apparel = next(item for item in signals if item["query"] == "custom dog shirt")
        weather = next(item for item in signals if item["query"] == "local weather")
        self.assertEqual(apparel["product_category"], "apparel")
        self.assertEqual(apparel["sample_count"], 4)
        self.assertEqual(apparel["confidence"], "medium")
        self.assertEqual(apparel["persistence_score"], 20)
        self.assertGreater(apparel["growth_pct"], 0)
        self.assertEqual(weather["persistence_score"], 10)
        self.assertEqual(weather["product_category"], "not_assessed")
        self.assertGreater(apparel["trend_score"], weather["trend_score"])

    def test_collection_deduplicates_queries_and_never_creates_products(self):
        item = TrendItem("custom dog shirt", "1000+", 1000, None)
        with patch("services.google_trends.fetch_trends", return_value=(
            "https://trends.google.com/trending/rss?geo=US", [item, item]
        )):
            result = collect_and_score(self.session, "US")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["scanned_count"], 1)
        self.assertEqual(self.session.query(GoogleTrendScan).one().item_count, 1)
        self.assertEqual(self.session.query(GoogleTrendObservation).count(), 1)
        self.assertEqual(self.session.query(ProductCandidate).count(), 0)
        self.assertEqual(self.session.query(AutomationLog).one().items_created, 0)

    def test_fetch_failure_logs_only_safe_error_code(self):
        with patch("services.google_trends.fetch_trends", side_effect=GoogleTrendsError("source_unavailable")):
            result = collect_and_score(self.session, "US")
        self.assertEqual(result["status"], "failed")
        scan = self.session.query(GoogleTrendScan).one()
        self.assertEqual(scan.error_code, "source_unavailable")
        self.assertEqual(scan.status, "failed")
        self.assertEqual(self.session.query(ProductCandidate).count(), 0)


if __name__ == "__main__":
    unittest.main()
