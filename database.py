import json
from datetime import datetime
from sqlalchemy import create_engine, Column, Integer, String, Float, Text, DateTime, Boolean, ForeignKey, Numeric, UniqueConstraint, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker
from config import config

Base = declarative_base()

class TrendMetric(Base):
    __tablename__ = "trend_metrics"

    id = Column(Integer, primary_key=True, autoincrement=True)
    keyword = Column(String(255), unique=True, nullable=False, index=True)
    niche = Column(String(100), nullable=False)
    estimated_monthly_searches = Column(Integer, default=0)
    competition_count = Column(Integer, default=0)
    opportunity_score = Column(Float, default=0.0) # 0 - 100
    competition_level = Column(String(50), default="Medium") # Low, Medium, High
    bsr_signal = Column(String(50), default="Rising") # Hot, Rising, Stable
    source = Column(String(100), nullable=False, default="unverified_legacy", server_default="unverified_legacy")
    source_url = Column(Text, nullable=True)
    verified = Column(Boolean, nullable=False, default=False, server_default="FALSE")
    last_checked = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "keyword": self.keyword,
            "niche": self.niche,
            "estimated_monthly_searches": self.estimated_monthly_searches,
            "competition_count": self.competition_count,
            "opportunity_score": round(self.opportunity_score, 1),
            "competition_level": self.competition_level,
            "bsr_signal": self.bsr_signal,
            "source": self.source,
            "source_url": self.source_url,
            "verified": bool(self.verified),
            "last_checked": self.last_checked.strftime("%Y-%m-%d %H:%M") if self.last_checked else ""
        }

class ProductCandidate(Base):
    __tablename__ = "product_candidates"

    id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String(255), nullable=False)
    niche = Column(String(100), nullable=False)
    blank_model = Column(String(100), default="Bella+Canvas 3001")
    print_provider = Column(String(100), default="Monster Digital (US)")
    
    # Financials (USD)
    suggested_retail_usd = Column(Float, default=25.99)
    base_cost_usd = Column(Float, default=8.95)
    shipping_cost_usd = Column(Float, default=4.75)
    etsy_fees_usd = Column(Float, default=2.45)
    net_profit_usd = Column(Float, default=9.84)
    profit_margin_pct = Column(Float, default=37.8)
    
    # Content & SEO
    tags_json = Column(Text, default="[]")
    description = Column(Text, default="")
    ai_design_prompt = Column(Text, default="")
    
    # Status: pending_approval, approved, rejected, published_draft
    status = Column(String(50), default="pending_approval", index=True)
    rejection_reason = Column(Text, nullable=True)
    evidence_status = Column(String(50), nullable=False, default="unverified", server_default="unverified")
    
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    @property
    def tags(self):
        try:
            return json.loads(self.tags_json) if self.tags_json else []
        except Exception:
            return []

    @tags.setter
    def tags(self, value):
        self.tags_json = json.dumps(value or [])

    def to_dict(self):
        return {
            "id": self.id,
            "title": self.title,
            "niche": self.niche,
            "blank_model": self.blank_model,
            "print_provider": self.print_provider,
            "suggested_retail_usd": round(self.suggested_retail_usd, 2),
            "base_cost_usd": round(self.base_cost_usd, 2),
            "shipping_cost_usd": round(self.shipping_cost_usd, 2),
            "etsy_fees_usd": round(self.etsy_fees_usd, 2),
            "net_profit_usd": round(self.net_profit_usd, 2),
            "profit_margin_pct": round(self.profit_margin_pct, 1),
            "tags": self.tags,
            "description": self.description,
            "ai_design_prompt": self.ai_design_prompt,
            "status": self.status,
            "rejection_reason": self.rejection_reason,
            "evidence_status": self.evidence_status,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M") if self.created_at else ""
        }

class AutomationLog(Base):
    __tablename__ = "automation_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_type = Column(String(50), default="scheduled_scan")
    status = Column(String(50), default="success")
    items_scanned = Column(Integer, default=0)
    items_created = Column(Integer, default=0)
    message = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        legacy_unverified = self.run_type == "us_trend_scan" and self.status == "success"
        return {
            "id": self.id,
            "run_type": self.run_type,
            "status": "unverified_legacy" if legacy_unverified else self.status,
            "items_scanned": self.items_scanned,
            "items_created": self.items_created,
            "message": (
                "Eski tarayıcı sentetik arama değerleri üretmiş olabilir; bu kayıt canlı Etsy verisi olarak doğrulanmadı."
                if legacy_unverified else self.message
            ),
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M:%S") if self.created_at else ""
        }


class ChatMessage(Base):
    __tablename__ = "chat_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(String(36), nullable=False, index=True)
    role = Column(String(20), nullable=False)
    content = Column(Text, nullable=False)
    provider = Column(String(30), nullable=False)
    model = Column(String(100), nullable=False)
    sources_json = Column(Text, nullable=False, default="[]")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)

    def to_dict(self):
        try:
            sources = json.loads(self.sources_json or "[]")
        except (TypeError, json.JSONDecodeError):
            sources = []
        return {
            "id": self.id,
            "role": self.role,
            "content": self.content,
            "provider": self.provider,
            "model": self.model,
            "sources": sources,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M:%S") if self.created_at else "",
        }


class AIRequestLog(Base):
    __tablename__ = "ai_request_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(String(36), nullable=False, index=True)
    provider = Column(String(30), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)


class EtsyListingImport(Base):
    """Immutable receipt for one official Etsy listings CSV import."""

    __tablename__ = "etsy_listing_imports"

    id = Column(String(36), primary_key=True)
    source_filename = Column(String(255), nullable=False)
    source_sha256 = Column(String(64), nullable=False, unique=True, index=True)
    status = Column(String(30), nullable=False)
    listing_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class EtsyListingSnapshot(Base):
    """Listing fields copied from Etsy's "Currently for Sale Listings" CSV."""

    __tablename__ = "etsy_listing_snapshots"
    __table_args__ = (
        UniqueConstraint("import_id", "source_row_number", name="uq_etsy_listing_import_row"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    import_id = Column(String(36), ForeignKey("etsy_listing_imports.id"), nullable=False, index=True)
    source_row_number = Column(Integer, nullable=False)
    title = Column(String(500), nullable=False)
    description = Column(Text, nullable=False, default="")
    price = Column(Numeric(12, 2), nullable=False)
    currency_code = Column(String(3), nullable=False)
    quantity = Column(Integer, nullable=False)
    tags_raw = Column(Text, nullable=False, default="")
    materials_raw = Column(Text, nullable=False, default="")
    image_urls_json = Column(Text, nullable=False, default="[]")
    variations_json = Column(Text, nullable=False, default="[]")
    sku = Column(String(255), nullable=False, default="")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class EtsyOrderEventReceipt(Base):
    """PII-free receipt used to deduplicate signed Etsy order webhooks."""

    __tablename__ = "etsy_order_event_receipts"
    __table_args__ = (
        UniqueConstraint(
            "channel", "shop_id", "receipt_id", "event_type",
            name="uq_etsy_order_event_identity",
        ),
        UniqueConstraint("channel", "webhook_id", name="uq_etsy_webhook_delivery"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    channel = Column(String(30), nullable=False, default="etsy")
    shop_id = Column(String(32), nullable=False)
    receipt_id = Column(String(32), nullable=False)
    event_type = Column(String(50), nullable=False)
    webhook_id = Column(String(255), nullable=False)
    payload_sha256 = Column(String(64), nullable=False)
    webhook_timestamp = Column(Integer, nullable=False)
    status = Column(String(30), nullable=False, default="pending")
    receipt_attempts = Column(Integer, nullable=False, default=0, server_default="0")
    receipt_next_attempt_at = Column(DateTime, nullable=True)
    receipt_lease_until = Column(DateTime, nullable=True)
    receipt_last_error = Column(String(40), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class EtsyFulfillmentDryRun(Base):
    """PII-free idempotency receipt for a locally prepared Printful payload."""

    __tablename__ = "etsy_fulfillment_dry_runs"
    __table_args__ = (
        UniqueConstraint("event_receipt_id", name="uq_etsy_fulfillment_dry_run_event"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_receipt_id = Column(
        Integer, ForeignKey("etsy_order_event_receipts.id"), nullable=False, index=True
    )
    payload_sha256 = Column(String(64), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class GoogleTrendScan(Base):
    """One successful or failed read of Google's public Trending Now RSS feed."""

    __tablename__ = "google_trend_scans"

    id = Column(Integer, primary_key=True, autoincrement=True)
    region = Column(String(8), nullable=False, index=True)
    source_url = Column(String(500), nullable=False)
    status = Column(String(30), nullable=False)
    item_count = Column(Integer, nullable=False, default=0)
    error_code = Column(String(40), nullable=True)
    fetched_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)


class GoogleTrendObservation(Base):
    """A query and approximate traffic band observed in one Trends feed snapshot."""

    __tablename__ = "google_trend_observations"
    __table_args__ = (
        UniqueConstraint("scan_id", "query", name="uq_google_trend_scan_query"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    scan_id = Column(Integer, ForeignKey("google_trend_scans.id"), nullable=False, index=True)
    query = Column(String(255), nullable=False, index=True)
    traffic_label = Column(String(40), nullable=False)
    traffic_floor = Column(Integer, nullable=False)
    published_at = Column(DateTime, nullable=True)

# Database engine & session setup
engine = create_engine(
    config.DATABASE_URL,
    echo=False,
    connect_args={"check_same_thread": False} if "sqlite" in config.DATABASE_URL else {}
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

def init_db():
    Base.metadata.create_all(bind=engine)
    # create_all does not add columns to existing databases. Add provenance fields
    # without dropping or rewriting any existing production records.
    additions = {
        "trend_metrics": {
            "source": "VARCHAR(100) NOT NULL DEFAULT 'unverified_legacy'",
            "source_url": "TEXT",
            "verified": "BOOLEAN NOT NULL DEFAULT FALSE",
        },
        "product_candidates": {
            "evidence_status": "VARCHAR(50) NOT NULL DEFAULT 'unverified'",
        },
        "etsy_order_event_receipts": {
            "receipt_attempts": "INTEGER NOT NULL DEFAULT 0",
            # TIMESTAMP is accepted by both SQLite and PostgreSQL.
            "receipt_next_attempt_at": "TIMESTAMP",
            "receipt_lease_until": "TIMESTAMP",
            "receipt_last_error": "VARCHAR(40)",
        },
    }
    inspector = inspect(engine)
    with engine.begin() as connection:
        existing_tables = set(inspector.get_table_names())
        for table, columns in additions.items():
            if table not in existing_tables:
                continue
            existing_columns = {column["name"] for column in inspect(connection).get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing_columns:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
