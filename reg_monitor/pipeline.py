"""Polling pipeline that connects scraping, summarization, persistence, and delivery."""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from typing import List

from .config import Settings
from .db import (
    connect,
    get_document,
    init_db,
    insert_document_if_new,
    list_sources,
    save_summary,
    seed_default_sources,
    update_source_status,
)
from .delivery import deliver_document_alerts
from .scrapers import scrape_source
from .summarizer import summarize_document


@dataclass
class PollResult:
    """Summary of one source polling attempt."""

    agency: str
    source_name: str
    fetched: int
    inserted: int
    delivered: int
    error: str = ""


def poll_all(conn: sqlite3.Connection, settings: Settings) -> List[PollResult]:
    """Poll every enabled source and process newly discovered documents."""

    results: list[PollResult] = []
    for source in list_sources(conn, enabled_only=True):
        inserted = 0
        delivered = 0
        try:
            documents = scrape_source(source, settings)
            for document in documents:
                document_id = insert_document_if_new(conn, source, document)
                if document_id is None:
                    continue
                inserted += 1
                summary = summarize_document(document, settings)
                save_summary(conn, document_id, summary)
                persisted = get_document(conn, document_id)
                delivered += deliver_document_alerts(conn, persisted, settings)
            update_source_status(conn, source.id, success=True, error=None)
            results.append(
                PollResult(
                    agency=source.agency,
                    source_name=source.name,
                    fetched=len(documents),
                    inserted=inserted,
                    delivered=delivered,
                )
            )
        except Exception as exc:
            message = str(exc)[:1000]
            update_source_status(conn, source.id, success=False, error=message)
            results.append(
                PollResult(
                    agency=source.agency,
                    source_name=source.name,
                    fetched=0,
                    inserted=inserted,
                    delivered=delivered,
                    error=message,
                )
            )
    return results


def prepare_database(settings: Settings) -> None:
    """Initialize tables and seed default sources for a configured database."""

    conn = connect(settings.database_path)
    try:
        init_db(conn)
        seed_default_sources(conn, settings.poll_interval_minutes)
    finally:
        conn.close()


def poll_once(settings: Settings) -> List[PollResult]:
    """Open the configured database and run a single polling pass."""

    conn = connect(settings.database_path)
    try:
        init_db(conn)
        seed_default_sources(conn, settings.poll_interval_minutes)
        return poll_all(conn, settings)
    finally:
        conn.close()


def poll_forever(settings: Settings) -> None:
    """Run polling on a cron-like interval until the process receives a signal."""

    while True:
        poll_once(settings)
        time.sleep(settings.poll_interval_minutes * 60)
