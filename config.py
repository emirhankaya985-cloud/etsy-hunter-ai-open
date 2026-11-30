import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

class Config:
    TARGET_MARKET: str = os.getenv("TARGET_MARKET", "US")
    CURRENCY: str = os.getenv("CURRENCY", "USD")
    
    # Database
    DATABASE_URL: str = os.getenv("DATABASE_URL") or f"sqlite:///{BASE_DIR / 'etsy_hunter.db'}"
    # Render provides PostgreSQL URLs using postgres:// or postgresql://.
    # psycopg2 is installed in production, so normalize to its SQLAlchemy driver.
    if DATABASE_URL.startswith("postgres://"):
        DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg2://", 1)
    elif DATABASE_URL.startswith("postgresql://"):
        DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg2://", 1)
    
    # Printify
    PRINTIFY_API_TOKEN: str = os.getenv("PRINTIFY_API_TOKEN", "")
    PRINTIFY_SHOP_ID: str = os.getenv("PRINTIFY_SHOP_ID", "")

    # Printful catalog reads; draft-order writer is separately feature-gated.
    PRINTFUL_API_TOKEN: str = os.getenv("PRINTFUL_API_TOKEN", "")
    PRINTFUL_STORE_ID: str = os.getenv("PRINTFUL_STORE_ID", "")
    PRINTFUL_ORDER_CREATE_ENABLED: bool = os.getenv("PRINTFUL_ORDER_CREATE_ENABLED", "false").lower() == "true"

    # Etsy order webhook intake stays disabled until a public HTTPS receiver and
    # a shop-specific signing secret are deliberately configured.
    ETSY_ORDER_WEBHOOK_ENABLED: bool = os.getenv("ETSY_ORDER_WEBHOOK_ENABLED", "false").lower() == "true"
    ETSY_WEBHOOK_SIGNING_SECRET: str = os.getenv("ETSY_WEBHOOK_SIGNING_SECRET", "")
    ETSY_WEBHOOK_SHOP_ID: str = os.getenv("ETSY_WEBHOOK_SHOP_ID", "")
    ETSY_RECEIPT_FETCH_ENABLED: bool = os.getenv("ETSY_RECEIPT_FETCH_ENABLED", "false").lower() == "true"
    ETSY_API_KEY: str = os.getenv("ETSY_API_KEY", "")
    ETSY_USER_ID: str = os.getenv("ETSY_USER_ID", "")
    ETSY_ACCESS_TOKEN: str = os.getenv("ETSY_ACCESS_TOKEN", "")
    
    # AI Keys
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
    AI_PROVIDER: str = os.getenv("AI_PROVIDER", "").strip().lower()
    AI_CHAT_ENABLED: bool = os.getenv("AI_CHAT_ENABLED", "false").lower() == "true"
    AI_WEB_SEARCH_ENABLED: bool = os.getenv("AI_WEB_SEARCH_ENABLED", "false").lower() == "true"
    OPENAI_MODEL: str = os.getenv("OPENAI_MODEL", "gpt-6.2-astra")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
    AI_MAX_OUTPUT_TOKENS: int = int(os.getenv("AI_MAX_OUTPUT_TOKENS", "400"))
    AI_MAX_INPUT_CHARS: int = int(os.getenv("AI_MAX_INPUT_CHARS", "2000"))
    AI_MAX_HISTORY_MESSAGES: int = int(os.getenv("AI_MAX_HISTORY_MESSAGES", "10"))
    AI_DAILY_CALL_LIMIT: int = int(os.getenv("AI_DAILY_CALL_LIMIT", "10"))
    SECRET_KEY: str = os.getenv("SECRET_KEY", "")
    DASHBOARD_USERNAME: str = os.getenv("DASHBOARD_USERNAME", "admin")
    DASHBOARD_PASSWORD: str = os.getenv("DASHBOARD_PASSWORD", "")
    PUBLIC_DEPLOYMENT: bool = os.getenv("PUBLIC_DEPLOYMENT", "false").lower() == "true"
    COOKIE_SECURE: bool = os.getenv("COOKIE_SECURE", "false").lower() == "true"
    
    # Automation
    SCAN_INTERVAL_HOURS: int = int(os.getenv("SCAN_INTERVAL_HOURS", "3"))
    PORT: int = int(os.getenv("PORT", "5050"))
    ENABLE_TREND_SCAN: bool = os.getenv("ENABLE_TREND_SCAN", "false").lower() == "true"
    GOOGLE_TRENDS_ENABLED: bool = os.getenv("GOOGLE_TRENDS_ENABLED", "false").lower() == "true"
    GOOGLE_TRENDS_REGION: str = os.getenv("GOOGLE_TRENDS_REGION", "US").strip().upper()

    # US Domestic Etsy & Printify Constants
    ETSY_TRANSACTION_FEE_PCT: float = 0.065   # 6.5% Etsy transaction fee
    ETSY_LISTING_FEE_USD: float = 0.20       # $0.20 per listing
    ETSY_PAYMENT_FEE_PCT: float = 0.03       # 3% payment processing
    ETSY_PAYMENT_FEE_FIXED: float = 0.25     # $0.25 payment processing
    
    # Free shipping threshold recommendation for US buyers
    FREE_SHIPPING_ENABLED: bool = True

config = Config()
