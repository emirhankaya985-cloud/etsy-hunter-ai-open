"""Read-only Printful API adapter for catalog and synced store products."""

from __future__ import annotations

from typing import Any

import requests

from config import config

PRINTFUL_BASE_URL = "https://api.printful.com"
MAX_PAGE_SIZE = 100
SYNC_PRODUCT_STATUSES = {
    "all", "synced", "unsynced", "ignored", "imported", "discontinued", "out_of_stock",
}


class PrintfulNotConfigured(RuntimeError):
    """Raised before network access when required local credentials are absent."""


class PrintfulClient:
    """Small V1 GET-only client; intentionally exposes no write/order methods."""

    def __init__(self, token: str | None = None, store_id: str | None = None):
        self.token = token if token is not None else config.PRINTFUL_API_TOKEN
        self.store_id = store_id if store_id is not None else config.PRINTFUL_STORE_ID

    @property
    def configured(self) -> bool:
        return bool(self.token)

    def _get(self, path: str, *, params: dict[str, Any] | None = None, store: bool = False) -> dict:
        if not self.token:
            raise PrintfulNotConfigured("PRINTFUL_API_TOKEN is not configured; no request was sent")
        if store and not self.store_id:
            raise PrintfulNotConfigured("PRINTFUL_STORE_ID is required for store product reads")

        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        if store:
            headers["X-PF-Store-Id"] = str(self.store_id)
        response = requests.get(
            f"{PRINTFUL_BASE_URL}{path}", headers=headers, params=params, timeout=15
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("Printful returned a non-object JSON response")
        return payload

    @staticmethod
    def _pagination(limit: int, offset: int) -> dict[str, int]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_PAGE_SIZE:
            raise ValueError(f"limit must be between 1 and {MAX_PAGE_SIZE}")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer")
        return {"limit": limit, "offset": offset}

    def list_catalog_products(self, *, limit: int = 20, offset: int = 0) -> dict:
        """Read Printful's blank product catalog; no store or design is changed."""
        return self._get("/products", params=self._pagination(limit, offset))

    def get_catalog_product(self, product_id: int) -> dict:
        """Read a catalog product and its variants; order payloads require variant IDs."""
        if isinstance(product_id, bool) or not isinstance(product_id, int) or product_id <= 0:
            raise ValueError("product_id must be a positive integer")
        return self._get(f"/products/{product_id}")

    def list_store_products(
        self, *, limit: int = 20, offset: int = 0, status: str = "all"
    ) -> dict:
        """Read products already synced to the configured Printful store."""
        if not isinstance(status, str) or status not in SYNC_PRODUCT_STATUSES:
            raise ValueError("unsupported Printful synced product status")
        params = self._pagination(limit, offset)
        params["status"] = status
        return self._get("/store/products", params=params, store=True)


printful_client = PrintfulClient()
