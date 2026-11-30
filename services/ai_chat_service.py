"""Small, server-side adapters for OpenAI Responses and Gemini Interactions."""

from typing import Any

import requests

from config import config


SYSTEM_INSTRUCTIONS = """Sen ABD alıcı pazarına odaklanan bir Etsy/POD araştırma yardımcısısın.
Kullanıcıyla Türkçe konuş. Güncel Etsy arama hacmi, rekabeti veya ürün maliyeti
hakkında kaynağı olmayan sayı üretme. Marketplace Insights verisi yoksa bunu açıkça
söyle; tahminleri gerçek veri gibi sunma. Fikirleri doğrulanmış bulgulardan ayır.
Satıcı ülkesine bağlı Etsy ücretlerini ABD alıcı pazarından çıkarım yaparak
varsayma. Ürün yayımlama, Printify taslağı oluşturma veya satın alma işlemi yapma."""


class AIChatError(Exception):
    """A sanitized provider error safe to return to the dashboard."""


def ai_chat_status() -> dict:
    provider = config.AI_PROVIDER
    key_configured = (
        bool(config.OPENAI_API_KEY) if provider == "openai"
        else bool(config.GEMINI_API_KEY) if provider == "gemini"
        else False
    )
    enabled = config.AI_CHAT_ENABLED and key_configured
    reason = None
    if not config.AI_CHAT_ENABLED:
        reason = "AI sohbeti kapalı. API kullanımı ve olası maliyet oluşturmaz."
    elif provider not in {"openai", "gemini"}:
        reason = "AI_PROVIDER için openai veya gemini seçilmemiş."
    elif not key_configured:
        reason = "Seçilen sağlayıcının API anahtarı sunucu secret alanında yok."
    return {
        "enabled": enabled,
        "provider": provider if provider in {"openai", "gemini"} else None,
        "web_search_enabled": bool(enabled and config.AI_WEB_SEARCH_ENABLED),
        "reason": reason,
    }


def _transcript(history: list[dict[str, str]], latest_message: str) -> str:
    lines = ["Önceki sohbet mesajları:"]
    for item in history:
        role = "Kullanıcı" if item["role"] == "user" else "Asistan"
        lines.append(f"{role}: {item['content']}")
    lines.append(f"Kullanıcı: {latest_message}")
    lines.append("Asistan:")
    return "\n".join(lines)


def _openai_response(history: list[dict[str, str]], message: str) -> tuple[str, list[dict[str, str]], str]:
    payload: dict[str, Any] = {
        "model": config.OPENAI_MODEL,
        "instructions": SYSTEM_INSTRUCTIONS,
        "input": _transcript(history, message),
        "max_output_tokens": config.AI_MAX_OUTPUT_TOKENS,
        "store": False,
    }
    if config.AI_WEB_SEARCH_ENABLED:
        payload["tools"] = [{"type": "web_search"}]

    try:
        response = requests.post(
            "https://api.openai.com/v1/responses",
            headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
            json=payload,
            timeout=(10, 60),
        )
    except requests.RequestException as exc:
        raise AIChatError("OpenAI API'ye bağlanılamadı.") from exc

    if not response.ok:
        raise AIChatError(_http_error_message("OpenAI", response.status_code))
    try:
        data = response.json()
    except requests.exceptions.JSONDecodeError as exc:
        raise AIChatError("OpenAI geçerli bir yanıt döndürmedi.") from exc
    answer = data.get("output_text") or _openai_output_text(data)
    if not answer:
        raise AIChatError("OpenAI boş yanıt verdi.")
    return answer, _openai_citations(data), config.OPENAI_MODEL


def _openai_output_text(data: dict) -> str:
    parts = []
    for item in data.get("output", []):
        for content in item.get("content", []):
            if content.get("type") == "output_text" and content.get("text"):
                parts.append(content["text"])
    return "\n".join(parts).strip()


def _openai_citations(data: dict) -> list[dict[str, str]]:
    sources = []
    for item in data.get("output", []):
        for content in item.get("content", []):
            for annotation in content.get("annotations", []):
                if annotation.get("type") in {"url_citation", "url_citation_preview"}:
                    url = annotation.get("url")
                    if isinstance(url, str) and url.startswith(("https://", "http://")):
                        sources.append({"title": annotation.get("title") or url, "url": url})
    return _unique_sources(sources)


def _gemini_response(history: list[dict[str, str]], message: str) -> tuple[str, list[dict[str, str]], str]:
    payload: dict[str, Any] = {
        "model": config.GEMINI_MODEL,
        "system_instruction": SYSTEM_INSTRUCTIONS,
        "input": _transcript(history, message),
        "generation_config": {"max_output_tokens": config.AI_MAX_OUTPUT_TOKENS},
        "store": False,
    }
    if config.AI_WEB_SEARCH_ENABLED:
        payload["tools"] = [{"type": "google_search"}]

    try:
        response = requests.post(
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            headers={"x-goog-api-key": config.GEMINI_API_KEY},
            json=payload,
            timeout=(10, 60),
        )
    except requests.RequestException as exc:
        raise AIChatError("Gemini API'ye bağlanılamadı.") from exc

    if not response.ok:
        raise AIChatError(_http_error_message("Gemini", response.status_code))
    try:
        data = response.json()
    except requests.exceptions.JSONDecodeError as exc:
        raise AIChatError("Gemini geçerli bir yanıt döndürmedi.") from exc
    answer = data.get("output_text") or _gemini_output_text(data)
    if not answer:
        raise AIChatError("Gemini boş yanıt verdi.")
    return answer, _gemini_citations(data), config.GEMINI_MODEL


def _gemini_output_text(data: dict) -> str:
    parts = []
    for step in data.get("steps", []):
        if step.get("type") != "model_output":
            continue
        for content in step.get("content", []):
            if content.get("type") in {"text", "output_text"} and content.get("text"):
                parts.append(content["text"])
    return "\n".join(parts).strip()


def _gemini_citations(data: dict) -> list[dict[str, str]]:
    sources = []
    for step in data.get("steps", []):
        for content in step.get("content", []):
            for annotation in content.get("annotations", []):
                if annotation.get("type") == "url_citation":
                    url = annotation.get("url")
                    if isinstance(url, str) and url.startswith(("https://", "http://")):
                        sources.append({"title": annotation.get("title") or url, "url": url})
    return _unique_sources(sources)


def _unique_sources(sources: list[dict[str, str]]) -> list[dict[str, str]]:
    seen = set()
    unique = []
    for source in sources:
        if source["url"] not in seen:
            seen.add(source["url"])
            unique.append(source)
    return unique


def _http_error_message(provider: str, status_code: int) -> str:
    if status_code == 401 or status_code == 403:
        return f"{provider} API anahtarı veya erişim yetkisi geçersiz."
    if status_code == 429:
        return f"{provider} kullanım sınırına ulaşıldı. Tekrar denemeden önce limitleri kontrol et."
    if status_code >= 500:
        return f"{provider} hizmeti şu anda yanıt vermiyor."
    return f"{provider} isteği reddetti (HTTP {status_code})."


def ask_ai(history: list[dict[str, str]], message: str) -> tuple[str, list[dict[str, str]], str, str]:
    status = ai_chat_status()
    if not status["enabled"]:
        raise AIChatError(status["reason"] or "AI sohbeti kullanılamıyor.")
    if config.AI_PROVIDER == "openai":
        answer, sources, model = _openai_response(history, message)
    else:
        answer, sources, model = _gemini_response(history, message)
    return answer, sources, config.AI_PROVIDER, model
