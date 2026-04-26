"""Live scraping and parsing for regulatory sources."""

from __future__ import annotations

import email.utils
import html
import json
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlparse

from .config import Settings
from .models import ScrapedDocument, Source


USER_AGENT = "reg-monitor/0.1 (+https://github.com/BenthicAgent/reg-monitor)"


def fetch_url(url: str, settings: Settings) -> tuple[bytes, str]:
    """Fetch a URL with timeouts and a descriptive user agent."""

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"invalid source URL: {url}")
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/rss+xml, application/atom+xml, application/json, text/xml, */*",
        },
    )
    try:
        with urllib.request.urlopen(
            request, timeout=settings.request_timeout_seconds
        ) as response:
            content_type = response.headers.get("Content-Type", "")
            return response.read(), content_type
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} while fetching {url}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"network error while fetching {url}: {exc.reason}") from exc


def clean_html(value: str) -> str:
    """Convert simple HTML fragments from feeds into readable plain text."""

    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", value or "")
    text = re.sub(r"(?is)<br\s*/?>", "\n", text)
    text = re.sub(r"(?is)</p\s*>", "\n", text)
    text = re.sub(r"(?is)<.*?>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def parse_datetime(value: Optional[str]) -> Optional[str]:
    """Parse common RSS, Atom, and API timestamps into ISO UTC strings."""

    if not value:
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        parsed_tuple = email.utils.parsedate_to_datetime(raw)
        if parsed_tuple:
            if parsed_tuple.tzinfo is None:
                parsed_tuple = parsed_tuple.replace(tzinfo=timezone.utc)
            return parsed_tuple.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    except (TypeError, ValueError, IndexError):
        pass
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            dt = datetime.strptime(raw, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()
        except ValueError:
            continue
    return raw


def _child_text(element: ET.Element, names: Iterable[str]) -> str:
    """Find the first matching child text while ignoring XML namespaces."""

    wanted = set(names)
    for child in list(element):
        tag = child.tag.split("}", 1)[-1]
        if tag in wanted:
            return "".join(child.itertext()).strip()
    return ""


def _child_attr(element: ET.Element, name: str, attr: str) -> str:
    """Find a child by local tag name and return one of its attributes."""

    for child in list(element):
        tag = child.tag.split("}", 1)[-1]
        if tag == name:
            return child.attrib.get(attr, "")
    return ""


def parse_feed(payload: bytes, source: Source, max_items: int) -> List[ScrapedDocument]:
    """Parse RSS or Atom payloads into normalized documents."""

    root = ET.fromstring(payload)
    root_tag = root.tag.split("}", 1)[-1].lower()
    if root_tag == "rss":
        items = root.findall("./channel/item")
    else:
        items = [
            element
            for element in root.iter()
            if element.tag.split("}", 1)[-1].lower() == "entry"
        ]
    documents: list[ScrapedDocument] = []
    for item in items[:max_items]:
        title = _child_text(item, ["title"]) or "Untitled regulatory update"
        link = _child_text(item, ["link"]) or _child_attr(item, "link", "href")
        guid = _child_text(item, ["guid", "id"]) or link or title
        published = parse_datetime(
            _child_text(item, ["pubDate", "published", "updated", "date"])
        )
        description = clean_html(
            _child_text(item, ["description", "summary", "content", "encoded"])
        )
        documents.append(
            ScrapedDocument(
                agency=source.agency,
                source_name=source.name,
                external_id=guid,
                url=link or source.url,
                title=clean_html(title),
                published_at=published,
                raw_text=description or clean_html(title),
                raw_payload={
                    "title": title,
                    "link": link,
                    "guid": guid,
                    "published": published,
                    "description": description,
                },
            )
        )
    return documents


def parse_federal_register(
    payload: bytes, source: Source, max_items: int
) -> List[ScrapedDocument]:
    """Parse Federal Register document API responses for agency-specific updates."""

    data = json.loads(payload.decode("utf-8"))
    results = data.get("results", [])
    documents: list[ScrapedDocument] = []
    for item in results[:max_items]:
        url = item.get("html_url") or item.get("pdf_url") or source.url
        title = item.get("title") or "Untitled Federal Register document"
        abstract = clean_html(item.get("abstract") or item.get("excerpts") or "")
        document_number = item.get("document_number") or url or title
        published = parse_datetime(item.get("publication_date"))
        doc_type = item.get("type") or ""
        documents.append(
            ScrapedDocument(
                agency=source.agency,
                source_name=source.name,
                external_id=f"federal-register:{document_number}",
                url=url,
                title=clean_html(title),
                published_at=published,
                raw_text=f"{doc_type}. {abstract}".strip(),
                raw_payload=item,
            )
        )
    return documents


def scrape_source(source: Source, settings: Settings) -> List[ScrapedDocument]:
    """Fetch and parse a single source according to its configured parser type."""

    payload, _content_type = fetch_url(source.url, settings)
    if source.source_type == "rss":
        return parse_feed(payload, source, settings.max_items_per_source)
    if source.source_type == "federal_register":
        return parse_federal_register(payload, source, settings.max_items_per_source)
    raise ValueError(f"unsupported source type: {source.source_type}")
