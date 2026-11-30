from dataclasses import dataclass
from typing import Dict
from config import config

@dataclass
class BlankSpec:
    model_name: str
    provider_name: str
    base_cost_usd: float
    us_shipping_usd: float
    default_retail_usd: float
    target_demographic: str

BLANK_CATALOG: Dict[str, BlankSpec] = {
    "Bella+Canvas 3001": BlankSpec(
        model_name="Bella+Canvas 3001",
        provider_name="Monster Digital (US)",
        base_cost_usd=8.95,
        us_shipping_usd=4.75,
        default_retail_usd=25.99,
        target_demographic="Unisex modern fit, everyday casual, gift buyers"
    ),
    "Comfort Colors 1717": BlankSpec(
        model_name="Comfort Colors 1717",
        provider_name="SwiftPOD (US)",
        base_cost_usd=14.20,
        us_shipping_usd=4.99,
        default_retail_usd=34.99,
        target_demographic="Premium vintage, retro aesthetic, oversized streetwear"
    ),
    "Gildan 18000": BlankSpec(
        model_name="Gildan 18000",
        provider_name="Monster Digital (US)",
        base_cost_usd=14.50,
        us_shipping_usd=6.99,
        default_retail_usd=39.99,
        target_demographic="Fall/Winter crewneck sweatshirt, cozy lifestyle"
    ),
    "Gildan 5000": BlankSpec(
        model_name="Gildan 5000",
        provider_name="Monster Digital (US)",
        base_cost_usd=7.95,
        us_shipping_usd=4.75,
        default_retail_usd=21.99,
        target_demographic="Budget friendly, event / bachelor / family reunion"
    )
}

def calculate_us_profit(retail_price: float, blank_key: str = "Bella+Canvas 3001") -> dict:
    """
    Calculates a legacy illustrative estimate, not a verified seller quote.

    The hard-coded Printify costs and US payment processing fee are assumptions.
    They must not be presented as net profit until a selected variant quote and
    the seller account's actual Etsy fee profile are supplied and verified.
    """
    blank = BLANK_CATALOG.get(blank_key, BLANK_CATALOG["Bella+Canvas 3001"])
    
    # 1. Total order value paid by buyer
    order_total = retail_price
    
    # 2. Printify production & shipping cost
    printify_cost = blank.base_cost_usd + blank.us_shipping_usd
    
    # 3. Legacy Etsy fee assumptions (US seller profile only; not verified here)
    # - Listing fee: $0.20 per transaction
    # - Transaction fee: 6.5% of total (item + shipping charged)
    # - Payment processing fee: 3.0% + $0.25 (US domestic payment rate)
    etsy_listing_fee = config.ETSY_LISTING_FEE_USD
    etsy_tx_fee = order_total * config.ETSY_TRANSACTION_FEE_PCT
    etsy_payment_fee = (order_total * config.ETSY_PAYMENT_FEE_PCT) + config.ETSY_PAYMENT_FEE_FIXED
    total_etsy_fees = etsy_listing_fee + etsy_tx_fee + etsy_payment_fee
    
    # 4. Total Out-of-Pocket Expense
    total_expenses = printify_cost + total_etsy_fees
    
    # 5. Net Profit
    net_profit = order_total - total_expenses
    profit_margin_pct = (net_profit / order_total) * 100 if order_total > 0 else 0
    
    return {
        "calculation_status": "unverified_estimate",
        "verified": False,
        "verification_required": [
            "Printify product variant quote and shipping price",
            "Seller-country Etsy payment processing rate and applicable fees",
            "Taxes, currency conversion, and advertising charges",
        ],
        "blank_model": blank.model_name,
        "print_provider": blank.provider_name,
        "retail_price_usd": round(retail_price, 2),
        "base_cost_usd": round(blank.base_cost_usd, 2),
        "shipping_cost_usd": round(blank.us_shipping_usd, 2),
        "total_printify_usd": round(printify_cost, 2),
        "etsy_fees_usd": round(total_etsy_fees, 2),
        "total_expenses_usd": round(total_expenses, 2),
        "net_profit_usd": round(net_profit, 2),
        "profit_margin_pct": round(profit_margin_pct, 1)
    }
