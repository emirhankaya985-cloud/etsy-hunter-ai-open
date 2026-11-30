import requests
from typing import Dict, Any, Optional
from config import config

PRINTIFY_BASE_URL = "https://api.printify.com/v1"

# Blueprint IDs on Printify
BLUEPRINT_MAP = {
    "Bella+Canvas 3001": 12,       # Unisex Jersey Short Sleeve Tee
    "Comfort Colors 1717": 780,     # Garment-Dyed Heavyweight T-Shirt
    "Gildan 18000": 384,           # Heavy Blend Crewneck Sweatshirt
    "Gildan 5000": 6               # Heavy Cotton Tee
}

# Top US Print Provider IDs
PROVIDER_MAP = {
    "Monster Digital (US)": 29,    # Monster Digital (El Paso, TX)
    "SwiftPOD (US)": 39            # SwiftPOD (San Jose, CA & FL)
}

class PrintifyClient:
    def __init__(self, token: Optional[str] = None, shop_id: Optional[str] = None):
        self.token = token or config.PRINTIFY_API_TOKEN
        self.shop_id = shop_id or config.PRINTIFY_SHOP_ID

    @property
    def headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "User-Agent": "EtsyHunterAI-US/1.0"
        }

    def check_connection(self) -> Dict[str, Any]:
        """Validates API token and fetches shop list."""
        if not self.token:
            return {"status": "unconfigured", "message": "Printify API token is not configured; no shop connection has been verified."}
            
        try:
            resp = requests.get(f"{PRINTIFY_BASE_URL}/shops.json", headers=self.headers, timeout=10)
            if resp.status_code == 200:
                shops = resp.json()
                return {"status": "connected", "shops": shops}
            else:
                return {"status": "error", "code": resp.status_code, "message": resp.text}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def create_product_draft(self, candidate_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Creates a draft product on Printify in 'draft' mode so it never auto-publishes without review.
        """
        if candidate_data.get("evidence_status") != "verified":
            return {
                "status": "blocked",
                "message": "Candidate source and cost evidence are not verified; no Printify request was sent.",
            }

        if not candidate_data.get("variants") or not candidate_data.get("print_areas"):
            return {
                "status": "blocked",
                "message": "Printify variants and print areas are not configured; no product draft was created.",
            }

        if not self.token or not self.shop_id:
            return {
                "status": "unconfigured",
                "message": "Printify credentials are not configured; no product draft was created.",
            }

        blueprint_id = BLUEPRINT_MAP.get(candidate_data.get("blank_model"), 12)
        provider_id = PROVIDER_MAP.get(candidate_data.get("print_provider"), 29)

        payload = {
            "title": candidate_data.get("title"),
            "description": candidate_data.get("description"),
            "tags": candidate_data.get("tags", []),
            "blueprint_id": blueprint_id,
            "print_provider_id": provider_id,
            "variants": candidate_data["variants"],
            "print_areas": candidate_data["print_areas"]
        }

        try:
            url = f"{PRINTIFY_BASE_URL}/shops/{self.shop_id}/products.json"
            resp = requests.post(url, json=payload, headers=self.headers, timeout=15)
            if resp.status_code in (200, 201):
                return {"status": "success", "printify_product": resp.json()}
            else:
                return {"status": "error", "code": resp.status_code, "message": resp.text}
        except Exception as e:
            return {"status": "error", "message": str(e)}

printify_client = PrintifyClient()
