"""Subscriber matching and alert delivery."""

from __future__ import annotations

import json
import sqlite3
import urllib.error
import urllib.request
from typing import Any, Dict, List
from urllib.parse import urlparse

from .config import PLAN_LIMITS, Settings
from .db import (
    get_subscriber_preferences,
    list_active_subscribers,
    record_delivery,
    write_outbox,
)


def _json_list(value: str) -> List[str]:
    """Decode JSON list fields stored on document rows."""

    try:
        parsed = json.loads(value or "[]")
    except json.JSONDecodeError:
        return []
    return [str(item) for item in parsed if str(item)]


def _url_is_safe(value: str) -> bool:
    """Permit only http(s) delivery targets with a hostname."""

    if not value:
        return False
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def document_payload(document: sqlite3.Row) -> Dict[str, Any]:
    """Build the JSON payload sent to webhooks and rendered in email bodies."""

    return {
        "id": document["id"],
        "agency": document["agency"],
        "title": document["summary_title"] or document["title"],
        "summary": document["summary"],
        "url": document["url"],
        "published_at": document["published_at"],
        "effective_date": document["effective_date"],
        "action_required": document["action_required"],
        "affected_industries": _json_list(document["affected_industries"]),
        "topic_tags": _json_list(document["topic_tags"]),
        "impact_score": document["impact_score"],
        "impact_label": document["impact_label"],
    }


def subscriber_matches(
    conn: sqlite3.Connection, subscriber: sqlite3.Row, document: sqlite3.Row
) -> bool:
    """Evaluate agency, topic, and industry preferences against a document."""

    preferences = get_subscriber_preferences(conn, int(subscriber["id"]))
    agencies = {value.upper() for value in preferences.get("agency", [])}
    topics = {value.lower() for value in preferences.get("topic", [])}
    industries = {value.lower() for value in preferences.get("industry", [])}
    doc_topics = {value.lower() for value in _json_list(document["topic_tags"])}
    doc_industries = {
        value.lower() for value in _json_list(document["affected_industries"])
    }
    if agencies and document["agency"].upper() not in agencies:
        return False
    if topics and not topics.intersection(doc_topics):
        return False
    if industries and not industries.intersection(doc_industries):
        return False
    return True


def _post_json(url: str, payload: Dict[str, Any], settings: Settings) -> None:
    """POST a JSON payload to an external webhook."""

    if not _url_is_safe(url):
        raise ValueError("invalid webhook URL")
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "reg-monitor/0.1"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(
            request, timeout=settings.request_timeout_seconds
        ) as response:
            if response.status >= 300:
                raise RuntimeError(f"webhook returned HTTP {response.status}")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"webhook returned HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"webhook network error: {exc.reason}") from exc


def _send_resend_email(
    email: str, subject: str, body: str, settings: Settings
) -> None:
    """Send an email through Resend's HTTP API when credentials are configured."""

    payload = {
        "from": settings.resend_from_email,
        "to": [email],
        "subject": subject,
        "text": body,
    }
    request = urllib.request.Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {settings.resend_api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(
            request, timeout=settings.request_timeout_seconds
        ) as response:
            if response.status >= 300:
                raise RuntimeError(f"Resend returned HTTP {response.status}")
    except urllib.error.HTTPError as exc:
        body_text = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Resend returned HTTP {exc.code}: {body_text}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Resend network error: {exc.reason}") from exc


def _format_email(payload: Dict[str, Any]) -> tuple[str, str]:
    """Render a compact plain-text email for a regulatory alert."""

    subject = f"[{payload['impact_label'].upper()}] {payload['agency']}: {payload['title']}"
    body = "\n".join(
        [
            f"{payload['agency']} regulatory alert",
            "",
            f"Title: {payload['title']}",
            f"Impact: {payload['impact_label']} ({payload['impact_score']}/100)",
            f"Effective date: {payload['effective_date']}",
            f"Industries: {', '.join(payload['affected_industries'])}",
            f"Topics: {', '.join(payload['topic_tags'])}",
            "",
            payload["summary"] or "",
            "",
            f"Action required: {payload['action_required']}",
            f"Source: {payload['url']}",
        ]
    )
    return subject, body


def deliver_document_alerts(
    conn: sqlite3.Connection, document: sqlite3.Row, settings: Settings
) -> int:
    """Fan out a summarized document to subscribers that match preferences."""

    payload = document_payload(document)
    delivered_attempts = 0
    for subscriber in list_active_subscribers(conn):
        if not subscriber_matches(conn, subscriber, document):
            continue
        plan = PLAN_LIMITS.get(subscriber["plan"], PLAN_LIMITS["starter"])
        subject, body = _format_email(payload)
        if plan["email"]:
            if settings.resend_api_key and settings.allow_network_delivery:
                try:
                    _send_resend_email(subscriber["email"], subject, body, settings)
                    record_delivery(
                        conn,
                        document_id=document["id"],
                        subscriber_id=subscriber["id"],
                        channel="email",
                        status="sent",
                    )
                except Exception as exc:
                    record_delivery(
                        conn,
                        document_id=document["id"],
                        subscriber_id=subscriber["id"],
                        channel="email",
                        status="failed",
                        error=str(exc),
                    )
            else:
                write_outbox(
                    conn,
                    channel="email",
                    recipient=subscriber["email"],
                    subject=subject,
                    body=body,
                )
                record_delivery(
                    conn,
                    document_id=document["id"],
                    subscriber_id=subscriber["id"],
                    channel="email",
                    status="queued",
                )
            delivered_attempts += 1
        if plan["webhook"] and subscriber["webhook_url"]:
            if settings.allow_network_delivery:
                try:
                    _post_json(subscriber["webhook_url"], payload, settings)
                    status, error = "sent", ""
                except Exception as exc:
                    status, error = "failed", str(exc)
            else:
                write_outbox(
                    conn,
                    channel="webhook",
                    recipient=subscriber["webhook_url"],
                    subject=None,
                    body=json.dumps(payload),
                )
                status, error = "queued", ""
            record_delivery(
                conn,
                document_id=document["id"],
                subscriber_id=subscriber["id"],
                channel="webhook",
                status=status,
                error=error,
            )
            delivered_attempts += 1
        if plan["slack"] and subscriber["slack_webhook_url"]:
            slack_payload = {
                "text": f"{payload['agency']} {payload['impact_label']} alert: {payload['title']}\n{payload['url']}"
            }
            if settings.allow_network_delivery:
                try:
                    _post_json(subscriber["slack_webhook_url"], slack_payload, settings)
                    status, error = "sent", ""
                except Exception as exc:
                    status, error = "failed", str(exc)
            else:
                write_outbox(
                    conn,
                    channel="slack",
                    recipient=subscriber["slack_webhook_url"],
                    subject=None,
                    body=json.dumps(slack_payload),
                )
                status, error = "queued", ""
            record_delivery(
                conn,
                document_id=document["id"],
                subscriber_id=subscriber["id"],
                channel="slack",
                status=status,
                error=error,
            )
            delivered_attempts += 1
    return delivered_attempts
