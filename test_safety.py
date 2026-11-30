import os
import base64
import hashlib
import hmac
import json
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import database
from database import (
    AutomationLog, Base, EtsyFulfillmentDryRun, EtsyListingImport, EtsyListingSnapshot,
    EtsyOrderEventReceipt, ProductCandidate, TrendMetric,
)
from services.us_trend_hunter import discover_us_trends


class SafeStartTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.engine = create_engine(f"sqlite:///{self.tempdir.name}/test.db")
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()
        self.tempdir.cleanup()

    def test_scan_without_source_creates_no_trend_or_candidate_and_reports_block(self):
        with patch("services.us_trend_hunter.config.GOOGLE_TRENDS_ENABLED", False):
            result = discover_us_trends(self.session)
        self.assertEqual(result["status"], "waiting_for_source")
        self.assertEqual(result["scanned_count"], 0)
        self.assertEqual(result["created_count"], 0)
        self.assertEqual(self.session.query(TrendMetric).count(), 0)
        self.assertEqual(self.session.query(ProductCandidate).count(), 0)
        self.assertEqual(self.session.query(AutomationLog).one().status, "waiting_for_source")

    def test_unverified_candidate_approval_is_rejected(self):
        from web import app as dashboard
        original = dashboard.SessionLocal
        dashboard.SessionLocal = sessionmaker(bind=self.engine)
        try:
            candidate = ProductCandidate(title="placeholder", niche="test", evidence_status="unverified")
            self.session.add(candidate)
            self.session.commit()
            client = dashboard.app.test_client()
            response = client.post(f"/api/candidates/{candidate.id}/approve")
            self.assertEqual(response.status_code, 409)
            self.session.refresh(candidate)
            self.assertEqual(candidate.status, "pending_approval")
        finally:
            dashboard.SessionLocal = original

    def test_ai_chat_and_web_search_default_disabled(self):
        from services.ai_chat_service import ai_chat_status
        with patch("services.ai_chat_service.config.AI_CHAT_ENABLED", False), \
             patch("services.ai_chat_service.config.AI_WEB_SEARCH_ENABLED", False), \
             patch("services.ai_chat_service.config.OPENAI_API_KEY", ""), \
             patch("services.ai_chat_service.config.GEMINI_API_KEY", ""):
            status = ai_chat_status()
        self.assertFalse(status["enabled"])
        self.assertFalse(status["web_search_enabled"])

    def test_public_deployment_requires_auth_secret_and_secure_cookie(self):
        import importlib
        from web import app as dashboard
        with patch("config.config.PUBLIC_DEPLOYMENT", True), \
             patch("config.config.SECRET_KEY", ""), \
             patch("config.config.DASHBOARD_PASSWORD", ""), \
             patch("config.config.COOKIE_SECURE", False):
            with self.assertRaises(RuntimeError):
                importlib.reload(dashboard)
        importlib.reload(dashboard)

    def test_empty_etsy_export_is_recorded_without_creating_fake_listings(self):
        from services.etsy_listing_import import import_etsy_listings_csv
        path = os.path.join(self.tempdir.name, "empty-export.csv")
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            handle.write("TITLE,DESCRIPTION,PRICE,CURRENCY_CODE,QUANTITY,TAGS,MATERIALS,SKU,IMAGE1\n")
        result = import_etsy_listings_csv(self.session, path)
        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["listing_count"], 0)
        self.assertEqual(self.session.query(EtsyListingImport).count(), 1)
        self.assertEqual(self.session.query(EtsyListingSnapshot).count(), 0)
        self.assertEqual(self.session.query(ProductCandidate).count(), 0)
        self.assertEqual(self.session.query(TrendMetric).count(), 0)

    def test_etsy_export_import_preserves_listing_fields_and_is_idempotent(self):
        import csv
        from services.etsy_listing_import import import_etsy_listings_csv
        path = os.path.join(self.tempdir.name, "listings.csv")
        headers = ["TITLE", "DESCRIPTION", "PRICE", "CURRENCY_CODE", "QUANTITY", "TAGS",
                   "MATERIALS", "SKU", "IMAGE1", "VARIATION 1 TYPE", "VARIATION 1 NAME",
                   "VARIATION 1 VALUES"]
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=headers)
            writer.writeheader()
            writer.writerow({"TITLE": "Retro raccoon shirt", "DESCRIPTION": "Test listing",
                             "PRICE": "25.99", "CURRENCY_CODE": "USD", "QUANTITY": "4",
                             "TAGS": "raccoon shirt,retro tee", "MATERIALS": "cotton",
                             "SKU": "SKU-1", "IMAGE1": "https://example.com/image.jpg",
                             "VARIATION 1 TYPE": "Size", "VARIATION 1 NAME": "Size",
                             "VARIATION 1 VALUES": "S, M, L"})
        imported = import_etsy_listings_csv(self.session, path)
        repeated = import_etsy_listings_csv(self.session, path)
        self.assertEqual(imported["status"], "imported")
        self.assertEqual(imported["listing_count"], 1)
        self.assertEqual(repeated["status"], "already_imported")
        self.assertEqual(self.session.query(EtsyListingImport).count(), 1)
        listing = self.session.query(EtsyListingSnapshot).one()
        self.assertEqual(listing.title, "Retro raccoon shirt")
        self.assertEqual(str(listing.price), "25.99")
        self.assertEqual(json.loads(listing.image_urls_json), ["https://example.com/image.jpg"])
        self.assertEqual(json.loads(listing.variations_json)[0]["values"], "S, M, L")

    def test_invalid_etsy_export_is_rejected_without_partial_import(self):
        from services.etsy_listing_import import import_etsy_listings_csv
        path = os.path.join(self.tempdir.name, "invalid.csv")
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write("TITLE,DESCRIPTION,PRICE,CURRENCY_CODE,QUANTITY,TAGS,MATERIALS,SKU\n")
            handle.write("Bad listing,Description,not-a-price,USD,1,tag,cotton,SKU-2\n")
        with self.assertRaisesRegex(ValueError, "invalid PRICE"):
            import_etsy_listings_csv(self.session, path)
        self.assertEqual(self.session.query(EtsyListingImport).count(), 0)
        self.assertEqual(self.session.query(EtsyListingSnapshot).count(), 0)

    def test_printful_reads_fail_closed_without_credentials(self):
        from services.printful_service import PrintfulClient, PrintfulNotConfigured
        with patch("services.printful_service.requests.get") as get:
            with self.assertRaises(PrintfulNotConfigured):
                PrintfulClient().list_catalog_products()
            with self.assertRaises(PrintfulNotConfigured):
                PrintfulClient(token="test-token").list_store_products()
        get.assert_not_called()

    def test_printful_catalog_and_store_product_reads_are_get_only(self):
        from unittest.mock import Mock
        from services.printful_service import PrintfulClient
        response = Mock()
        response.json.return_value = {"code": 200, "result": [{"id": 12}]}
        with patch("services.printful_service.requests.get", return_value=response) as get:
            client = PrintfulClient(token="test-token", store_id="store-9")
            catalog = client.list_catalog_products(limit=5, offset=10)
            synced = client.list_store_products(status="synced")

        self.assertEqual(catalog["result"][0]["id"], 12)
        self.assertEqual(synced["result"][0]["id"], 12)
        self.assertEqual(get.call_count, 2)
        first, second = get.call_args_list
        self.assertEqual(first.args[0], "https://api.printful.com/products")
        self.assertEqual(first.kwargs["params"], {"limit": 5, "offset": 10})
        self.assertEqual(second.args[0], "https://api.printful.com/store/products")
        self.assertEqual(second.kwargs["headers"]["Authorization"], "Bearer test-token")
        self.assertEqual(second.kwargs["headers"]["X-PF-Store-Id"], "store-9")

    def test_printful_catalog_rejects_invalid_ids_and_pagination(self):
        from services.printful_service import PrintfulClient
        client = PrintfulClient(token="test-token", store_id="store-9")
        with self.assertRaises(ValueError):
            client.get_catalog_product(0)
        with self.assertRaises(ValueError):
            client.get_catalog_product(True)
        with self.assertRaises(ValueError):
            client.list_catalog_products(limit=101)
        with self.assertRaises(ValueError):
            client.list_catalog_products(limit=True)
        with self.assertRaises(ValueError):
            client.list_catalog_products(offset=False)
        with self.assertRaises(ValueError):
            client.list_store_products(status="delete")
        with self.assertRaises(ValueError):
            client.list_store_products(status=[])

    def test_printful_catalog_product_details_use_read_only_variant_lookup(self):
        from unittest.mock import Mock
        from services.printful_service import PrintfulClient
        response = Mock()
        response.json.return_value = {
            "code": 200,
            "result": {"product": {"id": 12}, "variants": [{"id": 1234}]},
        }
        with patch("services.printful_service.requests.get", return_value=response) as get:
            result = PrintfulClient(token="test-token").get_catalog_product(12)
        self.assertEqual(result["result"]["variants"][0]["id"], 1234)
        self.assertEqual(get.call_args.args[0], "https://api.printful.com/products/12")
        self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer test-token")
        self.assertNotIn("X-PF-Store-Id", get.call_args.kwargs["headers"])
        self.assertEqual(get.call_args.kwargs["timeout"], 15)

    def test_printful_http_errors_propagate_without_fallback_data(self):
        from unittest.mock import Mock
        from requests import HTTPError
        from services.printful_service import PrintfulClient
        response = Mock()
        response.raise_for_status.side_effect = HTTPError("upstream unavailable")
        with patch("services.printful_service.requests.get", return_value=response):
            with self.assertRaisesRegex(HTTPError, "upstream unavailable"):
                PrintfulClient(token="test-token").list_catalog_products()
        response.json.assert_not_called()

    def test_partner_order_builder_maps_catalog_and_synced_variants_without_network(self):
        from services.partner_order_flow import (
            PrintfulVariantMapping,
            build_printful_draft_order_payload,
        )
        mappings = [
            PrintfulVariantMapping("etsy", "listing-1", "size-m", 1234, "catalog", 9001),
            PrintfulVariantMapping("etsy", "listing-2", "blue-large", 5678, "sync", 9002),
        ]
        payload = build_printful_draft_order_payload(
            channel="Etsy",
            external_order_id="order-42",
            recipient={"name": "Test Buyer", "address1": "1 Sample St", "city": "Austin",
                       "state_code": "TX", "country_code": "us", "zip": "78701",
                       "email": "buyer@example.invalid"},
            order_items=[
                {"listing_id": "listing-1", "partner_variant_id": "size-m",
                 "external_line_id": "line-1", "quantity": 1},
                {"listing_id": "listing-2", "partner_variant_id": "blue-large",
                 "external_line_id": "line-2", "quantity": 2},
            ],
            variant_mappings=mappings,
        )

        self.assertEqual(payload["external_id"], "etsy_order-42")
        self.assertEqual(payload["recipient"]["country_code"], "US")
        self.assertEqual(payload["recipient"]["email"], "buyer@example.invalid")
        self.assertEqual(payload["items"][0]["variant_id"], 1234)
        self.assertNotIn("sync_variant_id", payload["items"][0])
        self.assertEqual(payload["items"][1]["sync_variant_id"], 5678)
        self.assertNotIn("variant_id", payload["items"][1])
        self.assertEqual(payload["items"][1]["quantity"], 2)
        self.assertNotIn("confirm", payload)

    def test_partner_order_builder_rejects_unmapped_duplicate_and_invalid_items(self):
        from services.partner_order_flow import (
            PrintfulVariantMapping,
            build_printful_draft_order_payload,
        )
        mapping = PrintfulVariantMapping("etsy", "listing-1", "size-m", 1234, "catalog", 9001)
        shared = {
            "channel": "etsy", "external_order_id": "order-42",
            "recipient": {"name": "Test", "address1": "1 Main St", "city": "Austin",
                          "state_code": "TX", "country_code": "US", "zip": "78701"},
            "variant_mappings": [mapping],
        }
        with self.assertRaisesRegex(ValueError, "no approved"):
            build_printful_draft_order_payload(
                **shared,
                order_items=[{"listing_id": "other", "partner_variant_id": "size-m",
                              "external_line_id": "line-1", "quantity": 1}],
            )
        with self.assertRaisesRegex(ValueError, "duplicate"):
            build_printful_draft_order_payload(
                **{**shared, "variant_mappings": [mapping, mapping]},
                order_items=[{"listing_id": "listing-1", "partner_variant_id": "size-m",
                              "external_line_id": "line-1", "quantity": 1}],
            )
        with self.assertRaisesRegex(ValueError, "quantity"):
            build_printful_draft_order_payload(
                **shared,
                order_items=[{"listing_id": "listing-1", "partner_variant_id": "size-m",
                              "external_line_id": "line-1", "quantity": True}],
            )
        with self.assertRaisesRegex(ValueError, "unique"):
            build_printful_draft_order_payload(
                **shared,
                order_items=[
                    {"listing_id": "listing-1", "partner_variant_id": "size-m",
                     "external_line_id": "line-1", "quantity": 1},
                    {"listing_id": "listing-1", "partner_variant_id": "size-m",
                     "external_line_id": "line-1", "quantity": 1},
                ],
            )

    def test_partner_order_builder_requires_state_for_supported_countries(self):
        from services.partner_order_flow import (
            PrintfulVariantMapping,
            build_printful_draft_order_payload,
        )
        for country_code in ("US", "CA", "AU"):
            with self.subTest(country_code=country_code):
                with self.assertRaisesRegex(ValueError, "state_code"):
                    build_printful_draft_order_payload(
                        channel="etsy", external_order_id="order-42",
                        recipient={"name": "Test", "address1": "1 Main St", "city": "Austin",
                                   "country_code": country_code, "zip": "78701"},
                        order_items=[{"listing_id": "listing-1", "partner_variant_id": "size-m",
                                      "external_line_id": "line-1", "quantity": 1}],
                        variant_mappings=[PrintfulVariantMapping(
                            "etsy", "listing-1", "size-m", 1234, "catalog", 9001
                        )],
                    )
        with self.assertRaisesRegex(ValueError, "unsupported fields"):
            build_printful_draft_order_payload(
                channel="etsy", external_order_id="order-42",
                recipient={"name": "Test", "address1": "1 Main St", "city": "Austin",
                           "state_code": "TX", "country_code": "US", "zip": "78701",
                           "internal_note": "not a Printful recipient field"},
                order_items=[{"listing_id": "listing-1", "partner_variant_id": "size-m",
                              "external_line_id": "line-1", "quantity": 1}],
                variant_mappings=[PrintfulVariantMapping(
                    "etsy", "listing-1", "size-m", 1234, "catalog", 9001
                )],
            )

    def test_partner_order_variant_mapping_is_channel_scoped(self):
        from services.partner_order_flow import (
            PrintfulVariantMapping,
            build_printful_draft_order_payload,
        )
        with self.assertRaisesRegex(ValueError, "no approved"):
            build_printful_draft_order_payload(
                channel="shopify", external_order_id="order-42",
                recipient={"name": "Test", "address1": "1 Main St", "city": "Austin",
                           "state_code": "TX", "country_code": "US", "zip": "78701"},
                order_items=[{"listing_id": "listing-1", "partner_variant_id": "size-m",
                              "external_line_id": "line-1", "quantity": 1}],
                variant_mappings=[PrintfulVariantMapping(
                    "etsy", "listing-1", "size-m", 1234, "catalog", 9001
                )],
            )

    def test_partner_order_builder_rejects_invalid_printful_mapping(self):
        from services.partner_order_flow import (
            PrintfulVariantMapping,
            build_printful_draft_order_payload,
        )
        base = {
            "channel": "etsy", "external_order_id": "order-42",
            "recipient": {"name": "Test", "address1": "1 Main St", "city": "Austin",
                          "state_code": "TX", "country_code": "US", "zip": "78701"},
            "order_items": [{"listing_id": "listing-1", "partner_variant_id": "size-m",
                             "external_line_id": "line-1", "quantity": 1}],
        }
        with self.assertRaisesRegex(ValueError, "variant_source"):
            build_printful_draft_order_payload(
                **base,
                variant_mappings=[PrintfulVariantMapping(
                    "etsy", "listing-1", "size-m", 1234, "publish", 9001
                )],
            )
        with self.assertRaisesRegex(ValueError, "printful_file_id"):
            build_printful_draft_order_payload(
                **base,
                variant_mappings=[PrintfulVariantMapping(
                    "etsy", "listing-1", "size-m", 1234, "catalog", True
                )],
            )

    def _signed_etsy_order_webhook(self, payload, *, webhook_id="delivery-1", timestamp="1700000000"):
        secret_bytes = b"synthetic-etsy-webhook-key"
        signing_secret = "whsec_" + base64.b64encode(secret_bytes).decode("ascii")
        raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        signed_content = webhook_id.encode() + b"." + timestamp.encode() + b"." + raw_body
        signature = base64.b64encode(
            hmac.new(secret_bytes, signed_content, hashlib.sha256).digest()
        ).decode("ascii")
        headers = {
            "Webhook-Id": webhook_id,
            "Webhook-Timestamp": timestamp,
            "Webhook-Signature": f"v1,{signature}",
        }
        return raw_body, headers, signing_secret

    def test_etsy_order_webhook_signature_normalization_and_status_boundary(self):
        from services.etsy_order_events import verify_and_normalize_etsy_order_event
        payload = {
            "event_type": "order.paid",
            "resource_url": "https://api.etsy.com/v3/application/shops/12345/receipts/98765",
            "shop_id": "12345",
        }
        raw_body, headers, secret = self._signed_etsy_order_webhook(payload)
        event = verify_and_normalize_etsy_order_event(
            raw_body, headers, secret, "12345", now=1700000000
        )
        self.assertEqual((event.channel, event.shop_id, event.receipt_id), ("etsy", "12345", "98765"))
        self.assertEqual(event.event_type, "order.paid")
        self.assertTrue(event.fulfillment_eligible)
        self.assertEqual(event.payload_sha256, hashlib.sha256(raw_body).hexdigest())

        canceled_payload = {**payload, "event_type": "order.canceled"}
        canceled_raw, canceled_headers, _ = self._signed_etsy_order_webhook(canceled_payload)
        canceled = verify_and_normalize_etsy_order_event(
            canceled_raw, canceled_headers, secret, "12345", now=1700000000
        )
        self.assertFalse(canceled.fulfillment_eligible)

    def test_etsy_webhook_rejects_bad_signature_stale_timestamp_wrong_shop_and_ssrf_url(self):
        from services.etsy_order_events import EtsyWebhookError, verify_and_normalize_etsy_order_event
        payload = {
            "event_type": "order.paid",
            "resource_url": "https://api.etsy.com/v3/application/shops/12345/receipts/98765",
            "shop_id": "12345",
        }
        raw_body, headers, secret = self._signed_etsy_order_webhook(payload)
        tampered = dict(headers, **{"Webhook-Signature": "v1,invalid"})
        with self.assertRaisesRegex(EtsyWebhookError, "signature"):
            verify_and_normalize_etsy_order_event(raw_body, tampered, secret, "12345", now=1700000000)
        with self.assertRaisesRegex(EtsyWebhookError, "replay window"):
            verify_and_normalize_etsy_order_event(raw_body, headers, secret, "12345", now=1700001000)
        with self.assertRaisesRegex(EtsyWebhookError, "different shop"):
            verify_and_normalize_etsy_order_event(raw_body, headers, secret, "54321", now=1700000000)

        unsafe_payload = {**payload, "resource_url": "https://127.0.0.1/v3/application/shops/12345/receipts/98765"}
        unsafe_raw, unsafe_headers, _ = self._signed_etsy_order_webhook(unsafe_payload)
        with self.assertRaisesRegex(EtsyWebhookError, "allowed Etsy API URL"):
            verify_and_normalize_etsy_order_event(
                unsafe_raw, unsafe_headers, secret, "12345", now=1700000000
            )

    def test_etsy_order_event_receipt_deduplicates_and_stores_no_webhook_body(self):
        from dataclasses import replace
        from services.etsy_order_events import (
            EtsyOrderEventConflict,
            record_etsy_order_event,
            verify_and_normalize_etsy_order_event,
        )
        payload = {
            "event_type": "order.paid",
            "resource_url": "https://api.etsy.com/v3/application/shops/12345/receipts/98765",
            "shop_id": "12345",
            "buyer": {"name": "PRIVATE TEST BUYER"},
        }
        raw_body, headers, secret = self._signed_etsy_order_webhook(payload)
        event = verify_and_normalize_etsy_order_event(
            raw_body, headers, secret, "12345", now=1700000000
        )
        first = record_etsy_order_event(self.session, event)
        retry = record_etsy_order_event(self.session, replace(event, webhook_id="delivery-retry"))
        self.assertEqual(first["status"], "accepted")
        self.assertEqual(retry["status"], "duplicate")
        self.assertEqual(self.session.query(EtsyOrderEventReceipt).count(), 1)
        stored = self.session.query(EtsyOrderEventReceipt).one()
        self.assertFalse(hasattr(stored, "raw_body"))
        self.assertFalse(hasattr(stored, "buyer"))
        self.assertEqual(stored.status, "pending")

        with self.assertRaises(EtsyOrderEventConflict):
            record_etsy_order_event(
                self.session, replace(event, payload_sha256="0" * 64)
            )

    def test_etsy_order_webhook_rejects_non_order_event_and_untrusted_urls(self):
        from services.etsy_order_events import EtsyWebhookError, verify_and_normalize_etsy_order_event
        base = {
            "event_type": "listing.updated",
            "resource_url": "https://api.etsy.com/v3/application/shops/12345/listings/98765",
            "shop_id": "12345",
        }
        raw_body, headers, secret = self._signed_etsy_order_webhook(base)
        with self.assertRaisesRegex(EtsyWebhookError, "Unsupported"):
            verify_and_normalize_etsy_order_event(raw_body, headers, secret, "12345", now=1700000000)

    def test_etsy_webhook_signature_covers_exact_raw_body_before_resource_url_parse(self):
        from services.etsy_order_events import EtsyWebhookError, verify_and_normalize_etsy_order_event
        payload = {
            "event_type": "order.paid",
            "resource_url": "https://api.etsy.com/v3/application/shops/12345/receipts/98765",
            "shop_id": "12345",
        }
        signed_body, headers, secret = self._signed_etsy_order_webhook(payload)
        reformatted_body = json.dumps(payload, indent=2).encode("utf-8")
        self.assertNotEqual(signed_body, reformatted_body)
        with self.assertRaisesRegex(EtsyWebhookError, "signature"):
            verify_and_normalize_etsy_order_event(
                reformatted_body, headers, secret, "12345", now=1700000000
            )

        changed_resource = {**payload, "resource_url": "http://127.0.0.1/internal"}
        changed_body, _, _ = self._signed_etsy_order_webhook(changed_resource)
        with self.assertRaisesRegex(EtsyWebhookError, "signature"):
            verify_and_normalize_etsy_order_event(
                changed_body, headers, secret, "12345", now=1700000000
            )

    def test_etsy_webhook_delivery_id_is_an_idempotency_key(self):
        from services.etsy_order_events import (
            EtsyOrderEventConflict,
            record_etsy_order_event,
            verify_and_normalize_etsy_order_event,
        )
        payload = {
            "event_type": "order.paid",
            "resource_url": "https://api.etsy.com/v3/application/shops/12345/receipts/98765",
            "shop_id": "12345",
        }
        raw_body, headers, secret = self._signed_etsy_order_webhook(payload, webhook_id="delivery-key")
        event = verify_and_normalize_etsy_order_event(raw_body, headers, secret, "12345", now=1700000000)
        first = record_etsy_order_event(self.session, event)
        replay = record_etsy_order_event(self.session, event)
        self.assertEqual(first["status"], "accepted")
        self.assertEqual(replay["status"], "duplicate")

        other_payload = {**payload, "resource_url": payload["resource_url"].replace("98765", "98766")}
        other_body, other_headers, other_secret = self._signed_etsy_order_webhook(
            other_payload, webhook_id="delivery-key"
        )
        other_event = verify_and_normalize_etsy_order_event(
            other_body, other_headers, other_secret, "12345", now=1700000000
        )
        with self.assertRaisesRegex(EtsyOrderEventConflict, "webhook ID"):
            record_etsy_order_event(self.session, other_event)

    def test_etsy_webhook_endpoint_accepts_signed_event_without_dashboard_auth(self):
        from web import app as dashboard
        raw_body, headers, secret = self._signed_etsy_order_webhook({
            "event_type": "order.paid",
            "resource_url": "https://api.etsy.com/v3/application/shops/12345/receipts/98765",
            "shop_id": "12345",
        }, timestamp=str(int(time.time())))
        with patch.object(dashboard.config, "ETSY_ORDER_WEBHOOK_ENABLED", True), \
             patch.object(dashboard.config, "ETSY_WEBHOOK_SIGNING_SECRET", secret), \
             patch.object(dashboard.config, "ETSY_WEBHOOK_SHOP_ID", "12345"), \
             patch.object(dashboard.config, "DASHBOARD_PASSWORD", "dashboard-password"), \
             patch.object(dashboard, "SessionLocal", sessionmaker(bind=self.engine)):
            client = dashboard.app.test_client()
            response = client.post("/webhooks/etsy/orders", data=raw_body, headers=headers)
            replay = client.post("/webhooks/etsy/orders", data=raw_body, headers=headers)

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json, {"status": "accepted"})
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json, {"status": "duplicate"})
        stored = self.session.query(EtsyOrderEventReceipt).one()
        self.assertEqual(stored.status, "pending")

    def test_etsy_webhook_endpoint_fails_closed_when_disabled_or_invalid(self):
        from web import app as dashboard
        raw_body, headers, secret = self._signed_etsy_order_webhook({
            "event_type": "order.paid",
            "resource_url": "https://api.etsy.com/v3/application/shops/12345/receipts/98765",
            "shop_id": "12345",
        })
        with patch.object(dashboard.config, "ETSY_ORDER_WEBHOOK_ENABLED", False):
            disabled = dashboard.app.test_client().post("/webhooks/etsy/orders", data=raw_body, headers=headers)
        self.assertEqual(disabled.status_code, 404)

        invalid_headers = dict(headers, **{"Webhook-Signature": "v1,invalid"})
        with patch.object(dashboard.config, "ETSY_ORDER_WEBHOOK_ENABLED", True), \
             patch.object(dashboard.config, "ETSY_WEBHOOK_SIGNING_SECRET", secret), \
             patch.object(dashboard.config, "ETSY_WEBHOOK_SHOP_ID", "12345"):
            invalid = dashboard.app.test_client().post(
                "/webhooks/etsy/orders", data=raw_body, headers=invalid_headers
            )
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(self.session.query(EtsyOrderEventReceipt).count(), 0)

    def test_etsy_order_worker_moves_only_verified_metadata_into_durable_lookup_queue(self):
        from services.etsy_order_events import record_etsy_order_event, verify_and_normalize_etsy_order_event
        from services.etsy_order_worker import enqueue_pending_etsy_receipts, list_etsy_receipt_lookup_queue
        raw_body, headers, secret = self._signed_etsy_order_webhook({
            "event_type": "order.paid",
            "resource_url": "https://api.etsy.com/v3/application/shops/12345/receipts/98765",
            "shop_id": "12345",
            "buyer": {"name": "PRIVATE TEST BUYER"},
        })
        event = verify_and_normalize_etsy_order_event(
            raw_body, headers, secret, "12345", now=1700000000
        )
        record_etsy_order_event(self.session, event)

        tasks = enqueue_pending_etsy_receipts(self.session, limit=5)
        self.assertEqual(len(tasks), 1)
        self.assertEqual((tasks[0].shop_id, tasks[0].receipt_id), ("12345", "98765"))
        self.assertEqual(tasks[0].event_type, "order.paid")
        self.assertEqual(self.session.query(EtsyOrderEventReceipt).one().status, "awaiting_receipt")
        self.assertEqual(len(list_etsy_receipt_lookup_queue(self.session)), 1)
        self.assertEqual(enqueue_pending_etsy_receipts(self.session), [])
        self.assertFalse(hasattr(tasks[0], "buyer"))
        with self.assertRaisesRegex(ValueError, "limit"):
            enqueue_pending_etsy_receipts(self.session, limit=0)

    def _queued_etsy_paid_event(self):
        from services.etsy_order_events import record_etsy_order_event, verify_and_normalize_etsy_order_event
        from services.etsy_order_worker import enqueue_pending_etsy_receipts
        raw_body, headers, secret = self._signed_etsy_order_webhook({
            "event_type": "order.paid",
            "resource_url": "https://api.etsy.com/v3/application/shops/12345/receipts/98765",
            "shop_id": "12345",
        })
        event = verify_and_normalize_etsy_order_event(
            raw_body, headers, secret, "12345", now=1700000000
        )
        record_etsy_order_event(self.session, event)
        return enqueue_pending_etsy_receipts(self.session)[0]

    def test_etsy_receipt_adapter_dry_run_maps_and_deduplicates_without_network(self):
        from services.etsy_order_events import EtsyOrderEventConflict
        from services.etsy_printful_dry_run import prepare_etsy_printful_dry_run
        from services.etsy_receipt_adapter import EtsyReceiptSnapshot
        from services.partner_order_flow import PrintfulVariantMapping

        class FakeReceiptReader:
            def __init__(self, snapshot):
                self.snapshot = snapshot
                self.calls = []

            def fetch_receipt(self, *, shop_id, receipt_id):
                self.calls.append((shop_id, receipt_id))
                return self.snapshot

        task = self._queued_etsy_paid_event()
        snapshot = EtsyReceiptSnapshot(
            shop_id="12345",
            receipt_id="98765",
            is_paid=True,
            external_order_id="receipt-98765",
            recipient={"name": "Synthetic Buyer", "address1": "1 Test Way", "city": "Austin",
                       "state_code": "TX", "country_code": "US", "zip": "78701"},
            order_items=[{"listing_id": "listing-1", "partner_variant_id": "size-m",
                          "external_line_id": "line-1", "quantity": 1}],
        )
        reader = FakeReceiptReader(snapshot)
        mappings = [PrintfulVariantMapping("etsy", "listing-1", "size-m", 1234, "catalog", 9001)]
        with patch("services.printful_service.requests.get") as printful_get:
            first = prepare_etsy_printful_dry_run(
                self.session, task=task, variant_mappings=mappings, receipt_reader=reader
            )
            repeated = prepare_etsy_printful_dry_run(
                self.session, task=task, variant_mappings=mappings, receipt_reader=reader
            )

        self.assertEqual(first["status"], "prepared")
        self.assertEqual(repeated["status"], "duplicate")
        self.assertEqual(first["payload"], repeated["payload"])
        self.assertEqual(first["payload"]["items"][0]["variant_id"], 1234)
        self.assertEqual(first["payload"]["external_id"], "etsy_receipt-98765")
        self.assertEqual(reader.calls, [("12345", "98765"), ("12345", "98765")])
        printful_get.assert_not_called()
        self.assertEqual(self.session.query(EtsyFulfillmentDryRun).count(), 1)
        stored = self.session.query(EtsyFulfillmentDryRun).one()
        self.assertEqual(stored.event_receipt_id, task.receipt_row_id)
        self.assertEqual(stored.payload_sha256, first["payload_sha256"])
        self.assertFalse(hasattr(stored, "payload"))
        self.assertFalse(hasattr(stored, "recipient"))

        changed_snapshot = EtsyReceiptSnapshot(
            **{**snapshot.__dict__, "recipient": {**snapshot.recipient, "address1": "2 Changed Way"}}
        )
        with self.assertRaisesRegex(EtsyOrderEventConflict, "different content"):
            prepare_etsy_printful_dry_run(
                self.session,
                task=task,
                variant_mappings=mappings,
                receipt_reader=FakeReceiptReader(changed_snapshot),
            )
        self.assertEqual(self.session.query(EtsyFulfillmentDryRun).count(), 1)

    def test_etsy_receipt_dry_run_fails_closed_without_reader_and_rejects_mismatch(self):
        from services.etsy_printful_dry_run import EtsyReceiptMismatch, prepare_etsy_printful_dry_run
        from services.etsy_receipt_adapter import (
            EtsyReceiptReaderNotConfigured,
            EtsyReceiptSnapshot,
        )
        from services.partner_order_flow import PrintfulVariantMapping
        task = self._queued_etsy_paid_event()
        mappings = [PrintfulVariantMapping("etsy", "listing-1", "size-m", 1234, "catalog", 9001)]
        with patch("services.etsy_receipt_adapter.config.ETSY_RECEIPT_FETCH_ENABLED", False), \
             patch("services.etsy_receipt_adapter.requests.get") as etsy_get:
            with self.assertRaisesRegex(EtsyReceiptReaderNotConfigured, "no request was sent"):
                prepare_etsy_printful_dry_run(
                    self.session, task=task, variant_mappings=mappings
                )
        etsy_get.assert_not_called()

        class FakeReceiptReader:
            def __init__(self, snapshot):
                self.snapshot = snapshot

            def fetch_receipt(self, *, shop_id, receipt_id):
                return self.snapshot

        unpaid = EtsyReceiptSnapshot(
            shop_id="12345", receipt_id="98765", is_paid=False,
            external_order_id="receipt-98765", recipient={}, order_items=[],
        )
        with self.assertRaisesRegex(EtsyReceiptMismatch, "not currently paid"):
            prepare_etsy_printful_dry_run(
                self.session, task=task, variant_mappings=mappings,
                receipt_reader=FakeReceiptReader(unpaid),
            )
        wrong_receipt = EtsyReceiptSnapshot(
            shop_id="12345", receipt_id="99999", is_paid=True,
            external_order_id="receipt-99999", recipient={}, order_items=[],
        )
        with self.assertRaisesRegex(EtsyReceiptMismatch, "does not match"):
            prepare_etsy_printful_dry_run(
                self.session, task=task, variant_mappings=mappings,
                receipt_reader=FakeReceiptReader(wrong_receipt),
            )
        self.assertEqual(self.session.query(EtsyFulfillmentDryRun).count(), 0)

    def test_etsy_receipt_http_adapter_uses_fixed_read_only_request_and_minimizes_response(self):
        from services.etsy_receipt_adapter import EtsyReceiptHttpClient
        response = Mock()
        response.status_code = 200
        payload = {
            "receipt_id": 98765,
            "status": "paid",
            "is_paid": True,
            "seller_email": "seller@example.invalid",
            "buyer_email": "buyer@example.invalid",
            "name": "Synthetic Buyer",
            "first_line": "1 Test Way",
            "second_line": "Suite 2",
            "city": "Austin",
            "state": "TX",
            "zip": "78701",
            "country_iso": "US",
            "transactions": [{
                "transaction_id": 111,
                "listing_id": 222,
                "product_id": 333,
                "quantity": 2,
            }],
        }
        encoded = json.dumps(payload).encode("utf-8")
        response.headers = {"Content-Length": str(len(encoded))}
        response.iter_content.return_value = [encoded]
        with patch("services.etsy_receipt_adapter.requests.get", return_value=response) as get:
            snapshot = EtsyReceiptHttpClient(
                enabled=True, api_key="test-key:test-shared-secret",
                user_id="54321",
                access_token="synthetic-token",
            ).fetch_receipt(shop_id="12345", receipt_id="98765")

        self.assertTrue(snapshot.is_paid)
        self.assertEqual((snapshot.shop_id, snapshot.receipt_id), ("12345", "98765"))
        self.assertEqual(snapshot.recipient["address2"], "Suite 2")
        self.assertEqual(snapshot.order_items, [{
            "listing_id": "222", "partner_variant_id": "333",
            "external_line_id": "111", "quantity": 2,
        }])
        self.assertFalse(hasattr(snapshot, "buyer_email"))
        self.assertFalse(hasattr(snapshot, "seller_email"))
        get.assert_called_once()
        args, kwargs = get.call_args
        self.assertEqual(args[0], "https://api.etsy.com/v3/application/shops/12345/receipts/98765")
        self.assertEqual(kwargs["headers"]["x-api-key"], "test-key:test-shared-secret")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer 54321.synthetic-token")
        self.assertEqual(kwargs["timeout"], (2.0, 5.0))
        self.assertFalse(kwargs["allow_redirects"])
        self.assertTrue(kwargs["stream"])
        response.close.assert_called_once()

    def test_etsy_receipt_http_adapter_safe_error_classes_and_no_redirects(self):
        import requests
        from services.etsy_receipt_adapter import (
            EtsyReceiptAuthenticationError,
            EtsyReceiptNotFound,
            EtsyReceiptPermissionError,
            EtsyReceiptRateLimited,
            EtsyReceiptRedirectRejected,
            EtsyReceiptUnavailable,
            EtsyReceiptTimeout,
            EtsyReceiptHttpClient,
        )
        cases = [
            (401, EtsyReceiptAuthenticationError),
            (403, EtsyReceiptPermissionError),
            (404, EtsyReceiptNotFound),
            (429, EtsyReceiptRateLimited),
            (302, EtsyReceiptRedirectRejected),
            (500, EtsyReceiptUnavailable),
        ]
        client = EtsyReceiptHttpClient(enabled=True, api_key="synthetic", user_id="12345", access_token="fake-token")
        for status_code, expected_error in cases:
            with self.subTest(status_code=status_code):
                response = Mock()
                response.status_code = status_code
                response.headers = {}
                response.text = "PRIVATE RESPONSE BODY SHOULD NOT ESCAPE"
                with patch("services.etsy_receipt_adapter.requests.get", return_value=response) as get:
                    with self.assertRaises(expected_error) as raised:
                        client.fetch_receipt(shop_id="12345", receipt_id="98765")
                self.assertNotIn("PRIVATE RESPONSE BODY", str(raised.exception))
                self.assertNotIn("fake-token", str(raised.exception))
                self.assertFalse(get.call_args.kwargs["allow_redirects"])
                response.close.assert_called_once()

        with patch(
            "services.etsy_receipt_adapter.requests.get",
            side_effect=requests.Timeout("synthetic timeout"),
        ):
            with self.assertRaisesRegex(EtsyReceiptTimeout, "timed out"):
                client.fetch_receipt(shop_id="12345", receipt_id="98765")

    def test_etsy_receipt_http_adapter_disabled_bad_ids_and_address_restrictions(self):
        from services.etsy_receipt_adapter import (
            EtsyReceiptDataUnavailable,
            EtsyReceiptHttpClient,
            EtsyReceiptReaderNotConfigured,
        )
        disabled = EtsyReceiptHttpClient(enabled=False, api_key="synthetic", access_token="fake-token")
        with patch("services.etsy_receipt_adapter.requests.get") as get:
            with self.assertRaises(EtsyReceiptReaderNotConfigured):
                disabled.fetch_receipt(shop_id="12345", receipt_id="98765")
            with self.assertRaises(ValueError):
                EtsyReceiptHttpClient(enabled=True, api_key="synthetic", user_id="12345", access_token="fake").fetch_receipt(
                    shop_id="12345/../../other", receipt_id="98765"
                )
        get.assert_not_called()

        for invalid_user_id in ("", "0", "12.3", "12345678901234567890"):
            with self.subTest(user_id=invalid_user_id):
                with patch("services.etsy_receipt_adapter.requests.get") as get:
                    client = EtsyReceiptHttpClient(
                        enabled=True, api_key="synthetic", user_id=invalid_user_id,
                        access_token="fake-token",
                    )
                    with self.assertRaises(EtsyReceiptReaderNotConfigured):
                        client.fetch_receipt(shop_id="12345", receipt_id="98765")
                get.assert_not_called()

        payload = {
            "receipt_id": 98765, "status": "paid", "is_paid": True,
            "name": "Synthetic Buyer", "first_line": None, "city": "Austin",
            "state": "TX", "zip": "78701", "country_iso": "US", "transactions": [],
        }
        encoded = json.dumps(payload).encode()
        response = Mock(status_code=200, headers={"Content-Length": str(len(encoded))})
        response.iter_content.return_value = [encoded]
        with patch("services.etsy_receipt_adapter.requests.get", return_value=response):
            with self.assertRaisesRegex(EtsyReceiptDataUnavailable, "fulfillment fields"):
                EtsyReceiptHttpClient(enabled=True, api_key="synthetic", user_id="12345", access_token="fake").fetch_receipt(
                    shop_id="12345", receipt_id="98765"
                )


    def test_etsy_receipt_dry_run_rejects_non_paid_webhook_before_fetch(self):
        from services.etsy_order_events import record_etsy_order_event, verify_and_normalize_etsy_order_event
        from services.etsy_printful_dry_run import EtsyReceiptMismatch, prepare_etsy_printful_dry_run
        from services.etsy_order_worker import enqueue_pending_etsy_receipts
        from services.partner_order_flow import PrintfulVariantMapping

        raw_body, headers, secret = self._signed_etsy_order_webhook({
            "event_type": "order.canceled",
            "resource_url": "https://api.etsy.com/v3/application/shops/12345/receipts/98765",
            "shop_id": "12345",
        })
        event = verify_and_normalize_etsy_order_event(
            raw_body, headers, secret, "12345", now=1700000000
        )
        record_etsy_order_event(self.session, event)
        task = enqueue_pending_etsy_receipts(self.session)[0]

        class MustNotFetch:
            def fetch_receipt(self, **kwargs):
                raise AssertionError("non-paid event must not fetch a receipt")

        with self.assertRaisesRegex(EtsyReceiptMismatch, "Only paid"):
            prepare_etsy_printful_dry_run(
                self.session,
                task=task,
                variant_mappings=[PrintfulVariantMapping("etsy", "1", "2", 3, "catalog", 4)],
                receipt_reader=MustNotFetch(),
            )
        self.assertEqual(self.session.query(EtsyFulfillmentDryRun).count(), 0)

    def test_etsy_receipt_worker_retries_due_tasks_idempotently_without_persisting_pii(self):
        from datetime import datetime, timedelta
        import requests
        from services.etsy_order_worker import run_etsy_receipt_worker
        from services.etsy_receipt_adapter import EtsyReceiptSnapshot
        from services.partner_order_flow import PrintfulVariantMapping

        task = self._queued_etsy_paid_event()
        now = datetime(2026, 11, 29, 12, 0, 0)
        mappings = [PrintfulVariantMapping("etsy", "listing-1", "size-m", 1234, "catalog", 9001)]

        class RetryThenSuccessReader:
            def __init__(self):
                self.calls = 0

            def fetch_receipt(self, *, shop_id, receipt_id):
                self.calls += 1
                if self.calls == 1:
                    raise requests.Timeout("synthetic private details")
                return EtsyReceiptSnapshot(
                    shop_id=shop_id, receipt_id=receipt_id, is_paid=True,
                    external_order_id="receipt-98765",
                    recipient={"name": "PRIVATE BUYER", "address1": "PRIVATE ADDRESS", "city": "Austin",
                               "state_code": "TX", "country_code": "US", "zip": "78701"},
                    order_items=[{"listing_id": "listing-1", "partner_variant_id": "size-m",
                                  "external_line_id": "line-1", "quantity": 1}],
                )

        class RetryableReader(RetryThenSuccessReader):
            def fetch_receipt(self, *, shop_id, receipt_id):
                self.calls += 1
                if self.calls == 1:
                    from services.etsy_receipt_adapter import EtsyReceiptTimeout
                    raise EtsyReceiptTimeout("synthetic private details")
                return super().fetch_receipt(shop_id=shop_id, receipt_id=receipt_id)

        reader = RetryableReader()
        first = run_etsy_receipt_worker(
            self.session, variant_mappings=mappings, receipt_reader=reader, now=now
        )
        row = self.session.get(EtsyOrderEventReceipt, task.receipt_row_id)
        self.assertEqual(first["results"], [{"receipt_row_id": row.id, "status": "retry_scheduled"}])
        self.assertEqual(row.status, "awaiting_receipt")
        self.assertEqual(row.receipt_attempts, 1)
        self.assertEqual(row.receipt_next_attempt_at, now + timedelta(seconds=30))
        self.assertEqual(row.receipt_last_error, "timeout")

        too_early = run_etsy_receipt_worker(
            self.session, variant_mappings=mappings, receipt_reader=reader,
            now=now + timedelta(seconds=29),
        )
        self.assertEqual(too_early["processed"], 0)
        second = run_etsy_receipt_worker(
            self.session, variant_mappings=mappings, receipt_reader=reader,
            now=now + timedelta(seconds=30),
        )
        self.assertEqual(second["results"], [{"receipt_row_id": row.id, "status": "prepared"}])
        self.session.refresh(row)
        self.assertEqual(row.status, "dry_run_ready")
        self.assertEqual(row.receipt_attempts, 2)
        self.assertIsNone(row.receipt_next_attempt_at)
        self.assertIsNone(row.receipt_lease_until)
        self.assertIsNone(row.receipt_last_error)
        self.assertNotIn("PRIVATE BUYER", json.dumps(second))
        self.assertNotIn("PRIVATE ADDRESS", json.dumps(second))
        self.assertEqual(self.session.query(EtsyFulfillmentDryRun).count(), 1)

    def test_etsy_receipt_worker_default_disabled_and_retry_limit(self):
        from datetime import datetime
        from services.etsy_order_worker import run_etsy_receipt_worker
        from services.etsy_receipt_adapter import EtsyReceiptTimeout
        from services.partner_order_flow import PrintfulVariantMapping

        task = self._queued_etsy_paid_event()
        mappings = [PrintfulVariantMapping("etsy", "listing-1", "size-m", 1234, "catalog", 9001)]
        with patch("services.etsy_order_worker.configured_etsy_receipt_reader") as configured:
            from services.etsy_receipt_adapter import DisabledEtsyReceiptReader
            configured.return_value = DisabledEtsyReceiptReader()
            result = run_etsy_receipt_worker(self.session, variant_mappings=mappings)
        self.assertEqual(result["status"], "disabled")
        row = self.session.get(EtsyOrderEventReceipt, task.receipt_row_id)
        self.assertEqual(row.status, "awaiting_receipt")
        self.assertEqual(row.receipt_attempts, 0)

        class AlwaysTimeout:
            def fetch_receipt(self, **kwargs):
                raise EtsyReceiptTimeout("synthetic timeout")

        result = run_etsy_receipt_worker(
            self.session, variant_mappings=mappings, receipt_reader=AlwaysTimeout(),
            now=datetime(2026, 11, 29, 12, 0), max_attempts=1,
        )
        self.assertEqual(result["results"][0]["status"], "failed")
        self.session.refresh(row)
        self.assertEqual(row.status, "receipt_failed")
        self.assertEqual(row.receipt_attempts, 1)
        self.assertEqual(row.receipt_last_error, "timeout")

    def test_etsy_receipt_worker_reclaims_expired_lease_and_rejects_stale_attempt(self):
        from datetime import datetime
        from services.etsy_order_worker import claim_due_etsy_receipt_tasks
        from services.etsy_printful_dry_run import EtsyReceiptMismatch, prepare_etsy_printful_dry_run
        from services.partner_order_flow import PrintfulVariantMapping

        self._queued_etsy_paid_event()
        now = datetime(2026, 11, 29, 13, 0)
        first = claim_due_etsy_receipt_tasks(self.session, now=now)[0]
        row = self.session.get(EtsyOrderEventReceipt, first.receipt_row_id)
        row.receipt_lease_until = now
        self.session.commit()
        second = claim_due_etsy_receipt_tasks(self.session, now=now)[0]
        self.assertEqual((first.attempt, second.attempt), (1, 2))

        class MustNotFetch:
            def fetch_receipt(self, **kwargs):
                raise AssertionError("a stale lease must be rejected before fetching")

        with self.assertRaisesRegex(EtsyReceiptMismatch, "no longer eligible"):
            prepare_etsy_printful_dry_run(
                self.session,
                task=first,
                variant_mappings=[PrintfulVariantMapping("etsy", "listing-1", "size-m", 1234, "catalog", 9001)],
                receipt_reader=MustNotFetch(),
            )
        self.session.refresh(row)
        self.assertEqual(row.status, "receipt_processing")
        self.assertEqual(row.receipt_attempts, 2)

    def test_printful_order_writer_is_disabled_by_default_and_creates_only_unconfirmed_draft(self):
        from services.printful_order_writer import (
            PrintfulHttpOrderWriter,
            PrintfulOrderWriterDisabled,
        )
        payload = {
            "external_id": "etsy_receipt-98765",
            "recipient": {"name": "Synthetic", "address1": "1 Test Way", "city": "Austin",
                          "state_code": "TX", "country_code": "US", "zip": "78701"},
            "items": [{"variant_id": 1234, "quantity": 1, "files": [{"id": 9001}]}],
        }
        with patch("services.printful_order_writer.config.PRINTFUL_ORDER_CREATE_ENABLED", False), \
             patch("services.printful_order_writer.requests.get") as get, \
             patch("services.printful_order_writer.requests.post") as post:
            from services.printful_order_writer import configured_printful_order_writer
            with self.assertRaises(PrintfulOrderWriterDisabled):
                configured_printful_order_writer().create_draft_order(payload)
        get.assert_not_called()
        post.assert_not_called()

        def mock_response(status, result=None):
            response = Mock()
            response.status_code = status
            response.headers = {}
            response.iter_content.return_value = [json.dumps({"result": result or {}}).encode()]
            return response

        writer = PrintfulHttpOrderWriter(enabled=True, token="synthetic-token", store_id="12345")
        with patch("services.printful_order_writer.requests.get", return_value=mock_response(404)) as get, \
             patch("services.printful_order_writer.requests.post", return_value=mock_response(200, {
                 "id": 987, "external_id": "etsy_receipt-98765", "status": "draft",
             })) as post:
            result = writer.create_draft_order(payload)
        self.assertEqual((result.order_id, result.external_id, result.status), ("987", "etsy_receipt-98765", "draft"))
        self.assertEqual(get.call_args.args[0], "https://api.printful.com/orders/@etsy_receipt-98765")
        self.assertEqual(get.call_args.kwargs["headers"]["X-PF-Store-Id"], "12345")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertEqual(post.call_args.kwargs["params"], {"confirm": False, "update_existing": False})
        self.assertFalse(post.call_args.kwargs["allow_redirects"])

        with patch("services.printful_order_writer.requests.get", return_value=mock_response(200, {
            "id": 987, "external_id": "etsy_receipt-98765", "status": "draft",
        })) as get, patch("services.printful_order_writer.requests.post") as post:
            duplicate = writer.create_draft_order(payload)
        self.assertEqual(duplicate.order_id, result.order_id)
        get.assert_called_once()
        post.assert_not_called()

    def test_printful_order_writer_rejects_non_draft_and_bad_external_ids(self):
        from services.printful_order_writer import (
            PrintfulHttpOrderWriter,
            PrintfulOrderAlreadySubmitted,
        )
        writer = PrintfulHttpOrderWriter(enabled=True, token="synthetic-token", store_id="12345")
        payload = {
            "external_id": "etsy_receipt-98765",
            "recipient": {"name": "Synthetic", "address1": "1 Test Way", "city": "Austin",
                          "state_code": "TX", "country_code": "US", "zip": "78701"},
            "items": [{"variant_id": 1234, "quantity": 1, "files": [{"id": 9001}]}],
        }
        with self.assertRaises(ValueError):
            writer.create_draft_order({**payload, "external_id": "bad:external"})
        with patch("services.printful_order_writer.requests.get") as get, \
             patch("services.printful_order_writer.requests.post") as post:
            with self.assertRaises(PrintfulOrderAlreadySubmitted):
                # Existing submitted orders are detected before any create request.
                response = Mock(status_code=200, headers={})
                response.iter_content.return_value = [json.dumps({"result": {
                    "id": 987, "external_id": "etsy_receipt-98765", "status": "pending",
                }}).encode()]
                get.return_value = response
                writer.create_draft_order(payload)
        post.assert_not_called()

    def test_printful_order_writer_reconciles_ambiguous_post_by_external_id_without_reposting(self):
        import requests
        from services.printful_order_writer import PrintfulHttpOrderWriter
        writer = PrintfulHttpOrderWriter(enabled=True, token="synthetic-token", store_id="12345")
        payload = {
            "external_id": "etsy_receipt-98765",
            "recipient": {"name": "Synthetic", "address1": "1 Test Way", "city": "Austin",
                          "state_code": "TX", "country_code": "US", "zip": "78701"},
            "items": [{"variant_id": 1234, "quantity": 1, "files": [{"id": 9001}]}],
        }

        def response(status, result=None):
            item = Mock(status_code=status, headers={})
            item.iter_content.return_value = [json.dumps({"result": result or {}}).encode()]
            return item

        existing = response(200, {"id": 987, "external_id": "etsy_receipt-98765", "status": "draft"})
        with patch("services.printful_order_writer.requests.get", side_effect=[response(404), existing]) as get, \
             patch("services.printful_order_writer.requests.post", side_effect=requests.Timeout("private transport detail")) as post:
            result = writer.create_draft_order(payload)
        self.assertEqual(result.order_id, "987")
        self.assertEqual(get.call_count, 2)
        post.assert_called_once()

    def test_database_init_migrates_retry_metadata_without_replacing_existing_receipts(self):
        from sqlalchemy import inspect
        legacy_engine = create_engine(f"sqlite:///{self.tempdir.name}/legacy.db")
        with legacy_engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE etsy_order_event_receipts ("
                "id INTEGER PRIMARY KEY, channel VARCHAR(30) NOT NULL, shop_id VARCHAR(32) NOT NULL, "
                "receipt_id VARCHAR(32) NOT NULL, event_type VARCHAR(50) NOT NULL, "
                "webhook_id VARCHAR(255) NOT NULL, payload_sha256 VARCHAR(64) NOT NULL, "
                "webhook_timestamp INTEGER NOT NULL, status VARCHAR(30) NOT NULL, created_at DATETIME NOT NULL)"
            )
            connection.exec_driver_sql(
                "INSERT INTO etsy_order_event_receipts "
                "(id, channel, shop_id, receipt_id, event_type, webhook_id, payload_sha256, "
                "webhook_timestamp, status, created_at) VALUES (1, 'etsy', '1', '2', 'order.paid', "
                "'delivery-1', 'hash', 1, 'awaiting_receipt', '2026-11-29 00:00:00')"
            )
        with patch.object(database, "engine", legacy_engine):
            database.init_db()
        columns = {column["name"] for column in inspect(legacy_engine).get_columns("etsy_order_event_receipts")}
        self.assertTrue({"receipt_attempts", "receipt_next_attempt_at", "receipt_lease_until", "receipt_last_error"}.issubset(columns))
        with legacy_engine.connect() as connection:
            row = connection.exec_driver_sql(
                "SELECT status, receipt_attempts FROM etsy_order_event_receipts WHERE id=1"
            ).one()
        self.assertEqual(tuple(row), ("awaiting_receipt", 0))
        legacy_engine.dispose()

if __name__ == "__main__":
    unittest.main()
