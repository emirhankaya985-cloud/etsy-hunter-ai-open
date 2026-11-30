import hmac
import json
import secrets
import uuid
from datetime import datetime
from flask import Flask, Response, render_template, jsonify, request, session
from config import config
from database import (
    SessionLocal, init_db, ProductCandidate, AutomationLog,
    ChatMessage, AIRequestLog, GoogleTrendScan,
)
from services.google_trends import get_scored_trends
from services.us_trend_hunter import discover_us_trends
from services.printify_service import printify_client
from services.ai_chat_service import AIChatError, ai_chat_status, ask_ai
from services.etsy_order_events import (
    EtsyOrderEventConflict,
    EtsyWebhookError,
    record_etsy_order_event,
    verify_and_normalize_etsy_order_event,
)

app = Flask(__name__)
if config.PUBLIC_DEPLOYMENT and (not config.SECRET_KEY or not config.DASHBOARD_PASSWORD or not config.COOKIE_SECURE):
    raise RuntimeError("Public deployment requires SECRET_KEY, DASHBOARD_PASSWORD and COOKIE_SECURE=true.")
app.secret_key = config.SECRET_KEY or secrets.token_urlsafe(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=config.COOKIE_SECURE,
    MAX_CONTENT_LENGTH=256 * 1024,
)


@app.before_request
def require_dashboard_auth():
    if request.endpoint == "etsy_order_webhook":
        return None
    if not config.DASHBOARD_PASSWORD:
        return None
    auth = request.authorization
    username_ok = bool(auth and hmac.compare_digest(auth.username or "", config.DASHBOARD_USERNAME))
    password_ok = bool(auth and hmac.compare_digest(auth.password or "", config.DASHBOARD_PASSWORD))
    if username_ok and password_ok:
        return None
    return Response(
        "Authentication required", 401,
        {"WWW-Authenticate": 'Basic realm="Etsy Hunter", charset="UTF-8"'},
    )

@app.route("/webhooks/etsy/orders", methods=["POST"])
def etsy_order_webhook():
    if not config.ETSY_ORDER_WEBHOOK_ENABLED:
        return jsonify({"error": "not_found"}), 404
    if not config.ETSY_WEBHOOK_SIGNING_SECRET or not config.ETSY_WEBHOOK_SHOP_ID:
        return jsonify({"error": "webhook_not_configured"}), 503

    # Keep the exact bytes for HMAC verification; never parse and reserialize
    # the body before verifying Etsy's signature.
    raw_body = request.get_data(cache=False, as_text=False)
    try:
        event = verify_and_normalize_etsy_order_event(
            raw_body,
            request.headers,
            config.ETSY_WEBHOOK_SIGNING_SECRET,
            config.ETSY_WEBHOOK_SHOP_ID,
        )
    except EtsyWebhookError:
        return jsonify({"error": "invalid_webhook"}), 400

    db = SessionLocal()
    try:
        try:
            result = record_etsy_order_event(db, event)
        except EtsyOrderEventConflict:
            return jsonify({"error": "webhook_conflict"}), 409
        status_code = 200 if result["status"] == "duplicate" else 202
        return jsonify({"status": result["status"]}), status_code
    finally:
        db.close()

@app.route("/")
def index():
    return render_template("dashboard.html")

@app.route("/api/stats")
def api_stats():
    db = SessionLocal()
    try:
        pending_count = db.query(ProductCandidate).filter(ProductCandidate.status == "pending_approval").count()
        approved_count = db.query(ProductCandidate).filter(
            ProductCandidate.status == "approved",
            ProductCandidate.evidence_status == "verified",
        ).count()
        rejected_count = db.query(ProductCandidate).filter(ProductCandidate.status == "rejected").count()
        latest_scan = (
            db.query(GoogleTrendScan)
            .filter(GoogleTrendScan.region == config.GOOGLE_TRENDS_REGION, GoogleTrendScan.status == "success")
            .order_by(GoogleTrendScan.fetched_at.desc())
            .first()
        )
        trend_count = latest_scan.item_count if latest_scan else 0
        
        # Calculate total potential profit of approved products
        approved_products = db.query(ProductCandidate).filter(ProductCandidate.status == "approved").all()
        total_potential_profit = sum(
            p.net_profit_usd for p in approved_products if p.evidence_status == "verified"
        )
        
        return jsonify({
            "pending_count": pending_count,
            "approved_count": approved_count,
            "rejected_count": rejected_count,
            "trend_count": trend_count,
            "total_potential_profit_usd": round(total_potential_profit, 2),
            "target_market": "US (Domestic)",
            "currency": "USD",
            "trend_source_configured": config.GOOGLE_TRENDS_ENABLED,
            "trend_scan_enabled": config.ENABLE_TREND_SCAN,
        })
    finally:
        db.close()

@app.route("/api/candidates")
def api_candidates():
    status = request.args.get("status", "all")
    db = SessionLocal()
    try:
        query = db.query(ProductCandidate)
        if status != "all":
            query = query.filter(ProductCandidate.status == status)
        candidates = query.order_by(ProductCandidate.id.desc()).all()
        return jsonify([c.to_dict() for c in candidates])
    finally:
        db.close()

@app.route("/api/candidates/<int:candidate_id>/approve", methods=["POST"])
def approve_candidate(candidate_id):
    db = SessionLocal()
    try:
        candidate = db.query(ProductCandidate).filter(ProductCandidate.id == candidate_id).first()
        if not candidate:
            return jsonify({"status": "error", "message": "Candidate not found"}), 404
            
        if candidate.evidence_status != "verified":
            return jsonify({
                "status": "error",
                "message": "Bu adayın kaynak ve maliyet kanıtı doğrulanmadı; onay kapalı.",
            }), 409

        candidate.status = "approved"
        db.commit()
        return jsonify({"status": "success", "candidate": candidate.to_dict()})
    finally:
        db.close()

@app.route("/api/candidates/<int:candidate_id>/reject", methods=["POST"])
def reject_candidate(candidate_id):
    data = request.json or {}
    reason = data.get("reason", "Not aligned with shop aesthetic")
    
    db = SessionLocal()
    try:
        candidate = db.query(ProductCandidate).filter(ProductCandidate.id == candidate_id).first()
        if not candidate:
            return jsonify({"status": "error", "message": "Candidate not found"}), 404
            
        candidate.status = "rejected"
        candidate.rejection_reason = reason
        db.commit()
        return jsonify({"status": "success", "candidate": candidate.to_dict()})
    finally:
        db.close()

@app.route("/api/trends")
def api_trends():
    db = SessionLocal()
    try:
        trends = get_scored_trends(db, config.GOOGLE_TRENDS_REGION)
        return jsonify(trends)
    finally:
        db.close()

@app.route("/api/scan-now", methods=["POST"])
def api_scan_now():
    db = SessionLocal()
    try:
        result = discover_us_trends(db, max_candidates_per_run=3)
        return jsonify(result)
    finally:
        db.close()

@app.route("/api/logs")
def api_logs():
    db = SessionLocal()
    try:
        logs = db.query(AutomationLog).order_by(AutomationLog.id.desc()).limit(20).all()
        return jsonify([l.to_dict() for l in logs])
    finally:
        db.close()

@app.route("/api/printify-status")
def printify_status():
    res = printify_client.check_connection()
    return jsonify(res)


@app.route("/api/chat/status")
def api_chat_status():
    return jsonify(ai_chat_status())


@app.route("/api/chat/history")
def api_chat_history():
    conversation_id = session.get("chat_conversation_id")
    if not conversation_id:
        return jsonify([])
    db = SessionLocal()
    try:
        rows = (
            db.query(ChatMessage)
            .filter(ChatMessage.conversation_id == conversation_id)
            .order_by(ChatMessage.id.desc())
            .limit(40)
            .all()
        )
        return jsonify([row.to_dict() for row in reversed(rows)])
    finally:
        db.close()


@app.route("/api/chat", methods=["POST"])
def api_chat():
    status = ai_chat_status()
    if not status["enabled"]:
        return jsonify({"error": status["reason"]}), 503

    body = request.get_json(silent=True) or {}
    message = body.get("message")
    if not isinstance(message, str) or not message.strip():
        return jsonify({"error": "Mesaj boş olamaz."}), 400
    message = message.strip()
    if len(message) > config.AI_MAX_INPUT_CHARS:
        return jsonify({"error": f"Mesaj en fazla {config.AI_MAX_INPUT_CHARS} karakter olabilir."}), 413

    conversation_id = session.get("chat_conversation_id")
    if not conversation_id:
        conversation_id = str(uuid.uuid4())
        session["chat_conversation_id"] = conversation_id

    db = SessionLocal()
    try:
        midnight_utc = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        calls_today = db.query(AIRequestLog).filter(AIRequestLog.created_at >= midnight_utc).count()
        if config.AI_DAILY_CALL_LIMIT <= 0 or calls_today >= config.AI_DAILY_CALL_LIMIT:
            return jsonify({"error": "Günlük AI API çağrı sınırına ulaşıldı."}), 429

        db.add(AIRequestLog(
            conversation_id=conversation_id,
            provider=config.AI_PROVIDER,
        ))
        db.commit()

        history_rows = (
            db.query(ChatMessage)
            .filter(ChatMessage.conversation_id == conversation_id)
            .order_by(ChatMessage.id.desc())
            .limit(config.AI_MAX_HISTORY_MESSAGES)
            .all()
        )
        history = [
            {"role": row.role, "content": row.content}
            for row in reversed(history_rows)
            if row.role in {"user", "assistant"}
        ]
        try:
            answer, sources, provider, model = ask_ai(history, message)
        except AIChatError as exc:
            return jsonify({"error": str(exc)}), 502

        db.add_all([
            ChatMessage(
                conversation_id=conversation_id,
                role="user",
                content=message,
                provider=provider,
                model=model,
                sources_json="[]",
            ),
            ChatMessage(
                conversation_id=conversation_id,
                role="assistant",
                content=answer,
                provider=provider,
                model=model,
                sources_json=json.dumps(sources, ensure_ascii=False),
            ),
        ])
        db.commit()
        return jsonify({
            "answer": answer,
            "sources": sources,
            "provider": provider,
            "model": model,
            "web_search_used": bool(status["web_search_enabled"]),
        })
    finally:
        db.close()
