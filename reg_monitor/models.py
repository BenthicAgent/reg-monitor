"""Typed records shared by scraper, summarizer, and delivery code."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


def utc_now_iso() -> str:
    """Return a timezone-aware UTC timestamp in database-friendly ISO format."""

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class Source:
    """A configured regulatory source that can be polled by the scraper."""

    id: int
    name: str
    agency: str
    source_type: str
    url: str
    enabled: bool
    interval_minutes: int
    last_checked_at: Optional[str] = None
    last_success_at: Optional[str] = None
    last_error: Optional[str] = None


@dataclass
class ScrapedDocument:
    """A normalized document returned by a live source parser."""

    agency: str
    source_name: str
    external_id: str
    url: str
    title: str
    published_at: Optional[str]
    raw_text: str
    raw_payload: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Summary:
    """Structured summary fields persisted with each document."""

    title: str
    summary: str
    affected_industries: List[str]
    effective_date: str
    action_required: str
    topic_tags: List[str]
    impact_score: int
    impact_label: str
    model_used: str
