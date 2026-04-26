"""SQLite persistence for sources, documents, subscribers, and deliveries."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from .config import allowed_agencies_for_plan
from .models import ScrapedDocument, Source, Summary, utc_now_iso


DEFAULT_SOURCES = [
    {
        "name": "SEC Press Releases",
        "agency": "SEC",
        "source_type": "rss",
        "url": "https://www.sec.gov/news/pressreleases.rss",
    },
    {
        "name": "FDA Press Announcements",
        "agency": "FDA",
        "source_type": "rss",
        "url": "https://www.fda.gov/about-fda/contact-fda/stay-informed/rss-feeds/press-releases/rss.xml",
    },
    {
        "name": "CFTC General Press Releases",
        "agency": "CFTC",
        "source_type": "rss",
        "url": "https://www.cftc.gov/RSS/RSSGP/rssgp.xml",
    },
    {
        "name": "EU Commission Press Corner",
        "agency": "EU",
        "source_type": "rss",
        "url": "https://ec.europa.eu/commission/presscorner/api/rss?language=en",
    },
    {
        "name": "European Banking Authority News",
        "agency": "EBA",
        "source_type": "rss",
        "url": "https://www.eba.europa.eu/rss.xml",
    },
    {
        "name": "FCC Federal Register Documents",
        "agency": "FCC",
        "source_type": "federal_register",
        "url": "https://www.federalregister.gov/api/v1/documents.json?conditions%5Bagencies%5D%5B%5D=federal-communications-commission&per_page=25&order=newest",
    },
]


def connect(database_path: Path) -> sqlite3.Connection:
    """Open a SQLite connection with foreign keys and dictionary-like rows."""

    conn = sqlite3.connect(database_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Create all database tables and indexes needed by the MVP."""

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            agency TEXT NOT NULL,
            source_type TEXT NOT NULL,
            url TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            interval_minutes INTEGER NOT NULL DEFAULT 15,
            last_checked_at TEXT,
            last_success_at TEXT,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (agency, name)
        );

        CREATE TABLE IF NOT EXISTS documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
            agency TEXT NOT NULL,
            external_id TEXT NOT NULL,
            url TEXT NOT NULL,
            title TEXT NOT NULL,
            published_at TEXT,
            raw_text TEXT NOT NULL,
            raw_payload_hash TEXT NOT NULL,
            summary_title TEXT,
            summary TEXT,
            affected_industries TEXT NOT NULL DEFAULT '[]',
            effective_date TEXT,
            action_required TEXT,
            topic_tags TEXT NOT NULL DEFAULT '[]',
            impact_score INTEGER NOT NULL DEFAULT 0,
            impact_label TEXT NOT NULL DEFAULT 'minor',
            model_used TEXT,
            summary_generated_at TEXT,
            created_at TEXT NOT NULL,
            UNIQUE (agency, external_id)
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS document_search
        USING fts5(title, summary, raw_text);

        CREATE TABLE IF NOT EXISTS subscribers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE,
            access_token TEXT NOT NULL UNIQUE,
            plan TEXT NOT NULL DEFAULT 'starter',
            status TEXT NOT NULL DEFAULT 'active',
            webhook_url TEXT,
            slack_webhook_url TEXT,
            stripe_customer_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS subscriber_preferences (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subscriber_id INTEGER NOT NULL REFERENCES subscribers(id) ON DELETE CASCADE,
            preference_type TEXT NOT NULL,
            preference_value TEXT NOT NULL,
            UNIQUE (subscriber_id, preference_type, preference_value)
        );

        CREATE TABLE IF NOT EXISTS alert_deliveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            subscriber_id INTEGER NOT NULL REFERENCES subscribers(id) ON DELETE CASCADE,
            channel TEXT NOT NULL,
            status TEXT NOT NULL,
            error TEXT,
            attempted_at TEXT NOT NULL,
            UNIQUE (document_id, subscriber_id, channel)
        );

        CREATE TABLE IF NOT EXISTS outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel TEXT NOT NULL,
            recipient TEXT NOT NULL,
            subject TEXT,
            body TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_documents_agency_published
            ON documents(agency, published_at);
        CREATE INDEX IF NOT EXISTS idx_documents_impact
            ON documents(impact_score DESC);
        CREATE INDEX IF NOT EXISTS idx_preferences_lookup
            ON subscriber_preferences(preference_type, preference_value);
        """
    )
    conn.commit()


def seed_default_sources(conn: sqlite3.Connection, interval_minutes: int = 15) -> None:
    """Insert default agency feeds while preserving local edits to existing rows."""

    now = utc_now_iso()
    for source in DEFAULT_SOURCES:
        conn.execute(
            """
            INSERT INTO sources
                (name, agency, source_type, url, enabled, interval_minutes, created_at, updated_at)
            VALUES (?, ?, ?, ?, 1, ?, ?, ?)
            ON CONFLICT(agency, name) DO UPDATE SET
                source_type = excluded.source_type,
                url = excluded.url,
                updated_at = excluded.updated_at
            """,
            (
                source["name"],
                source["agency"],
                source["source_type"],
                source["url"],
                interval_minutes,
                now,
                now,
            ),
        )
    conn.commit()


def _row_to_source(row: sqlite3.Row) -> Source:
    """Convert a SQLite row into a Source dataclass."""

    return Source(
        id=int(row["id"]),
        name=row["name"],
        agency=row["agency"],
        source_type=row["source_type"],
        url=row["url"],
        enabled=bool(row["enabled"]),
        interval_minutes=int(row["interval_minutes"]),
        last_checked_at=row["last_checked_at"],
        last_success_at=row["last_success_at"],
        last_error=row["last_error"],
    )


def list_sources(conn: sqlite3.Connection, enabled_only: bool = False) -> List[Source]:
    """Return configured sources sorted by agency and name."""

    query = "SELECT * FROM sources"
    params: list[Any] = []
    if enabled_only:
        query += " WHERE enabled = ?"
        params.append(1)
    query += " ORDER BY agency, name"
    return [_row_to_source(row) for row in conn.execute(query, params)]


def update_source_status(
    conn: sqlite3.Connection, source_id: int, *, success: bool, error: Optional[str] = None
) -> None:
    """Record source polling status for dashboard health reporting."""

    now = utc_now_iso()
    conn.execute(
        """
        UPDATE sources
        SET last_checked_at = ?,
            last_success_at = CASE WHEN ? THEN ? ELSE last_success_at END,
            last_error = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (now, 1 if success else 0, now, error, now, source_id),
    )
    conn.commit()


def _payload_hash(payload: Dict[str, Any]) -> str:
    """Hash the original payload to make source changes observable without storing blobs."""

    canonical = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def insert_document_if_new(
    conn: sqlite3.Connection, source: Source, document: ScrapedDocument
) -> Optional[int]:
    """Insert a document and return its id only when it has not been seen before."""

    now = utc_now_iso()
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO documents
            (source_id, agency, external_id, url, title, published_at, raw_text,
             raw_payload_hash, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            source.id,
            document.agency,
            document.external_id,
            document.url,
            document.title,
            document.published_at,
            document.raw_text,
            _payload_hash(document.raw_payload),
            now,
        ),
    )
    conn.commit()
    if cur.rowcount == 0:
        return None
    return int(cur.lastrowid)


def save_summary(conn: sqlite3.Connection, document_id: int, summary: Summary) -> None:
    """Persist a generated summary and refresh the full-text search index."""

    now = utc_now_iso()
    conn.execute(
        """
        UPDATE documents
        SET summary_title = ?,
            summary = ?,
            affected_industries = ?,
            effective_date = ?,
            action_required = ?,
            topic_tags = ?,
            impact_score = ?,
            impact_label = ?,
            model_used = ?,
            summary_generated_at = ?
        WHERE id = ?
        """,
        (
            summary.title,
            summary.summary,
            json.dumps(summary.affected_industries),
            summary.effective_date,
            summary.action_required,
            json.dumps(summary.topic_tags),
            summary.impact_score,
            summary.impact_label,
            summary.model_used,
            now,
            document_id,
        ),
    )
    row = conn.execute(
        "SELECT id, title, summary, raw_text FROM documents WHERE id = ?", (document_id,)
    ).fetchone()
    conn.execute("DELETE FROM document_search WHERE rowid = ?", (document_id,))
    conn.execute(
        "INSERT INTO document_search(rowid, title, summary, raw_text) VALUES (?, ?, ?, ?)",
        (row["id"], row["title"], row["summary"] or "", row["raw_text"]),
    )
    conn.commit()


def get_document(conn: sqlite3.Connection, document_id: int) -> sqlite3.Row:
    """Return a single persisted document by id or raise LookupError."""

    row = conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
    if row is None:
        raise LookupError(f"document {document_id} not found")
    return row


def list_documents(
    conn: sqlite3.Connection,
    *,
    agency: str = "",
    topic: str = "",
    industry: str = "",
    query: str = "",
    limit: int = 100,
) -> List[sqlite3.Row]:
    """Search documents with optional agency, topic, industry, and text filters."""

    params: list[Any] = []
    clauses: list[str] = []
    sql = "SELECT d.* FROM documents d"
    if query:
        sql += " JOIN document_search s ON s.rowid = d.id"
        clauses.append("document_search MATCH ?")
        params.append(query)
    if agency:
        clauses.append("d.agency = ?")
        params.append(agency.upper())
    if topic:
        clauses.append("d.topic_tags LIKE ?")
        params.append(f'%"{topic}"%')
    if industry:
        clauses.append("d.affected_industries LIKE ?")
        params.append(f'%"{industry}"%')
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY COALESCE(d.published_at, d.created_at) DESC LIMIT ?"
    params.append(limit)
    return list(conn.execute(sql, params))


def create_or_update_subscriber(
    conn: sqlite3.Connection,
    *,
    email: str,
    plan: str,
    agencies: Sequence[str],
    topics: Sequence[str],
    industries: Sequence[str],
    webhook_url: str = "",
    slack_webhook_url: str = "",
) -> sqlite3.Row:
    """Create or update a subscriber and replace their alert preferences."""

    now = utc_now_iso()
    token = secrets.token_urlsafe(24)
    conn.execute(
        """
        INSERT INTO subscribers
            (email, access_token, plan, status, webhook_url, slack_webhook_url, created_at, updated_at)
        VALUES (?, ?, ?, 'active', ?, ?, ?, ?)
        ON CONFLICT(email) DO UPDATE SET
            plan = excluded.plan,
            webhook_url = excluded.webhook_url,
            slack_webhook_url = excluded.slack_webhook_url,
            updated_at = excluded.updated_at
        """,
        (
            email.lower(),
            token,
            plan,
            webhook_url or None,
            slack_webhook_url or None,
            now,
            now,
        ),
    )
    subscriber = conn.execute(
        "SELECT * FROM subscribers WHERE email = ?", (email.lower(),)
    ).fetchone()
    conn.execute(
        "DELETE FROM subscriber_preferences WHERE subscriber_id = ?",
        (subscriber["id"],),
    )
    limited_agencies = allowed_agencies_for_plan(plan, agencies)
    for preference_type, values in (
        ("agency", limited_agencies),
        ("topic", topics),
        ("industry", industries),
    ):
        for value in values:
            cleaned = value.strip()
            if not cleaned:
                continue
            conn.execute(
                """
                INSERT OR IGNORE INTO subscriber_preferences
                    (subscriber_id, preference_type, preference_value)
                VALUES (?, ?, ?)
                """,
                (subscriber["id"], preference_type, cleaned),
            )
    conn.commit()
    return conn.execute("SELECT * FROM subscribers WHERE id = ?", (subscriber["id"],)).fetchone()


def get_subscriber_by_token(conn: sqlite3.Connection, token: str) -> sqlite3.Row:
    """Look up a subscriber by their unguessable dashboard token."""

    row = conn.execute(
        "SELECT * FROM subscribers WHERE access_token = ?", (token,)
    ).fetchone()
    if row is None:
        raise LookupError("subscriber not found")
    return row


def get_subscriber_preferences(conn: sqlite3.Connection, subscriber_id: int) -> Dict[str, List[str]]:
    """Return subscriber preferences grouped by type."""

    grouped = {"agency": [], "topic": [], "industry": []}
    rows = conn.execute(
        """
        SELECT preference_type, preference_value
        FROM subscriber_preferences
        WHERE subscriber_id = ?
        ORDER BY preference_type, preference_value
        """,
        (subscriber_id,),
    )
    for row in rows:
        grouped.setdefault(row["preference_type"], []).append(row["preference_value"])
    return grouped


def list_active_subscribers(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    """Return subscribers eligible to receive alerts."""

    return list(
        conn.execute(
            "SELECT * FROM subscribers WHERE status IN ('active', 'trialing') ORDER BY created_at"
        )
    )


def record_delivery(
    conn: sqlite3.Connection,
    *,
    document_id: int,
    subscriber_id: int,
    channel: str,
    status: str,
    error: str = "",
) -> None:
    """Store delivery attempts idempotently per document, subscriber, and channel."""

    conn.execute(
        """
        INSERT OR IGNORE INTO alert_deliveries
            (document_id, subscriber_id, channel, status, error, attempted_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (document_id, subscriber_id, channel, status, error or None, utc_now_iso()),
    )
    conn.commit()


def write_outbox(
    conn: sqlite3.Connection,
    *,
    channel: str,
    recipient: str,
    subject: Optional[str],
    body: str,
    status: str = "queued",
) -> None:
    """Store a delivery payload locally when external sending is disabled."""

    conn.execute(
        """
        INSERT INTO outbox(channel, recipient, subject, body, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (channel, recipient, subject, body, status, utc_now_iso()),
    )
    conn.commit()


def count_rows(conn: sqlite3.Connection, table: str) -> int:
    """Return row counts for known dashboard tables."""

    if table not in {"sources", "documents", "subscribers", "alert_deliveries", "outbox"}:
        raise ValueError("unsupported table")
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
