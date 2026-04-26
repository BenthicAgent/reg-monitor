"""AI and deterministic fallback summarization for regulatory documents."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any, Dict, Iterable, List

from .config import Settings
from .models import ScrapedDocument, Summary


INDUSTRY_KEYWORDS = {
    "Financial services": ["securities", "broker", "investment", "fund", "swap", "bank"],
    "Healthcare and life sciences": ["drug", "device", "clinical", "patient", "fda", "medical"],
    "Telecommunications": ["fcc", "spectrum", "broadband", "telecommunications", "wireless"],
    "Banking": ["capital", "liquidity", "eba", "banking", "credit institution"],
    "Crypto and commodities": ["crypto", "digital asset", "commodity", "futures", "cftc"],
    "Food and consumer products": ["food", "recall", "allergen", "labeling", "consumer"],
    "Energy and climate": ["emission", "energy", "climate", "carbon", "renewable"],
}

TOPIC_KEYWORDS = {
    "enforcement": ["enforcement", "charges", "settlement", "penalty", "fraud", "sanction"],
    "rulemaking": ["rule", "regulation", "proposed", "final rule", "amendment"],
    "guidance": ["guidance", "advisory", "interpretation", "faq"],
    "deadline": ["deadline", "effective", "compliance date", "comment period"],
    "safety": ["safety", "recall", "risk", "warning", "hazard"],
    "reporting": ["report", "disclosure", "filing", "recordkeeping"],
    "licensing": ["license", "authorization", "registration", "permit"],
}

MAJOR_KEYWORDS = [
    "final rule",
    "major",
    "requires",
    "shall",
    "effective date",
    "compliance date",
    "penalty",
    "ban",
    "revokes",
    "enforcement action",
]

MODERATE_KEYWORDS = [
    "proposed rule",
    "guidance",
    "advisory",
    "consultation",
    "comment period",
    "settlement",
]


def _sentences(text: str) -> List[str]:
    """Split text into a small set of readable sentences for fallback summaries."""

    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return []
    parts = re.split(r"(?<=[.!?])\s+", cleaned)
    return [part.strip() for part in parts if part.strip()]


def _keyword_matches(text: str, mapping: Dict[str, Iterable[str]]) -> List[str]:
    """Return labels whose keywords appear in a lower-cased document body."""

    lower = text.lower()
    matches = []
    for label, keywords in mapping.items():
        if any(keyword in lower for keyword in keywords):
            matches.append(label)
    return matches


def _effective_date(text: str, published_at: str | None) -> str:
    """Extract an explicit effective date when the source text exposes one."""

    patterns = [
        r"effective\s+(?:on\s+)?([A-Z][a-z]+\s+\d{1,2},\s+\d{4})",
        r"effective\s+(?:date\s+)?(?:is\s+)?(\d{4}-\d{2}-\d{2})",
        r"comments?\s+(?:are\s+)?due\s+(?:by\s+)?([A-Z][a-z]+\s+\d{1,2},\s+\d{4})",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return match.group(1)
    return published_at or "Not specified"


def fallback_summary(document: ScrapedDocument) -> Summary:
    """Generate a deterministic summary when no AI provider is configured."""

    body = f"{document.title}. {document.raw_text}".strip()
    sentences = _sentences(body)
    summary_text = " ".join(sentences[:3]) or document.title
    industries = _keyword_matches(body, INDUSTRY_KEYWORDS) or ["General compliance"]
    tags = _keyword_matches(body, TOPIC_KEYWORDS) or ["monitoring"]
    lower = body.lower()
    score = 20
    score += sum(16 for keyword in MAJOR_KEYWORDS if keyword in lower)
    score += sum(7 for keyword in MODERATE_KEYWORDS if keyword in lower)
    score += 20 if "final rule" in lower or "enforcement" in lower else 0
    impact_score = max(1, min(score, 100))
    if impact_score >= 70:
        label = "major"
    elif impact_score >= 40:
        label = "moderate"
    else:
        label = "minor"
    action = (
        "Review obligations, deadlines, and customer or operating impacts."
        if label in {"major", "moderate"}
        else "Monitor for follow-up guidance or enforcement activity."
    )
    return Summary(
        title=document.title,
        summary=summary_text[:1200],
        affected_industries=industries,
        effective_date=_effective_date(body, document.published_at),
        action_required=action,
        topic_tags=tags,
        impact_score=impact_score,
        impact_label=label,
        model_used="fallback-keyword-summarizer",
    )


def _normalize_ai_summary(data: Dict[str, Any], document: ScrapedDocument, model: str) -> Summary:
    """Validate and coerce AI JSON into the Summary dataclass."""

    def as_list(value: Any, fallback: List[str]) -> List[str]:
        if isinstance(value, list):
            cleaned = [str(item).strip() for item in value if str(item).strip()]
            return cleaned or fallback
        if isinstance(value, str) and value.strip():
            return [value.strip()]
        return fallback

    impact_score = data.get("impact_score", 30)
    try:
        impact_score = int(impact_score)
    except (TypeError, ValueError):
        impact_score = 30
    impact_score = max(1, min(impact_score, 100))
    impact_label = str(data.get("impact_label") or "").lower()
    if impact_label not in {"minor", "moderate", "major"}:
        impact_label = "major" if impact_score >= 70 else "moderate" if impact_score >= 40 else "minor"
    return Summary(
        title=str(data.get("title") or document.title)[:300],
        summary=str(data.get("summary") or document.raw_text or document.title)[:2000],
        affected_industries=as_list(data.get("affected_industries"), ["General compliance"]),
        effective_date=str(data.get("effective_date") or document.published_at or "Not specified")[:120],
        action_required=str(data.get("action_required") or "Review for applicability.")[:600],
        topic_tags=as_list(data.get("topic_tags"), ["monitoring"]),
        impact_score=impact_score,
        impact_label=impact_label,
        model_used=model,
    )


def openai_summary(document: ScrapedDocument, settings: Settings) -> Summary:
    """Call an OpenAI-compatible chat-completions endpoint and require JSON output."""

    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is not configured")
    prompt = {
        "agency": document.agency,
        "title": document.title,
        "published_at": document.published_at,
        "url": document.url,
        "text": document.raw_text[:6000],
    }
    payload = {
        "model": settings.openai_model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You summarize regulatory updates for compliance teams. "
                    "Return strict JSON with keys: title, summary, affected_industries, "
                    "effective_date, action_required, topic_tags, impact_score, impact_label. "
                    "impact_score must be 1-100 and impact_label must be minor, moderate, or major."
                ),
            },
            {"role": "user", "content": json.dumps(prompt)},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
    }
    request = urllib.request.Request(
        settings.openai_chat_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {settings.openai_api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(
            request, timeout=settings.request_timeout_seconds
        ) as response:
            response_data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"OpenAI summarization failed with HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"OpenAI summarization network error: {exc.reason}") from exc
    content = response_data["choices"][0]["message"]["content"]
    return _normalize_ai_summary(json.loads(content), document, settings.openai_model)


def summarize_document(document: ScrapedDocument, settings: Settings) -> Summary:
    """Summarize with AI when configured, otherwise use the deterministic fallback."""

    if not settings.openai_api_key:
        return fallback_summary(document)
    try:
        return openai_summary(document, settings)
    except Exception as exc:
        fallback = fallback_summary(document)
        fallback.summary = f"{fallback.summary} AI summarization failed: {exc}"
        fallback.model_used = "fallback-after-ai-error"
        return fallback
