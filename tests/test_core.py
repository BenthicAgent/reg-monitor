"""Core tests for parsing, summarization, persistence, and delivery matching."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from reg_monitor.config import load_settings
from reg_monitor.db import (
    connect,
    count_rows,
    create_or_update_subscriber,
    get_document,
    init_db,
    insert_document_if_new,
    list_sources,
    save_summary,
    seed_default_sources,
)
from reg_monitor.delivery import deliver_document_alerts, subscriber_matches
from reg_monitor.models import ScrapedDocument
from reg_monitor.scrapers import parse_feed
from reg_monitor.summarizer import fallback_summary


RSS_SAMPLE = b"""<?xml version="1.0"?>
<rss version="2.0">
  <channel>
    <item>
      <title>Final rule requires new compliance reporting</title>
      <link>https://example.gov/rule</link>
      <guid>abc-123</guid>
      <pubDate>Fri, 24 Apr 2026 12:00:00 GMT</pubDate>
      <description><![CDATA[The agency adopted a final rule with an effective date of May 1, 2026.]]></description>
    </item>
  </channel>
</rss>"""


class CoreTests(unittest.TestCase):
    """Exercise critical behavior without requiring network access."""

    def test_rss_parser_normalizes_document(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = load_settings(Path(tmp))
            conn = connect(Path(tmp) / "test.sqlite3")
            init_db(conn)
            seed_default_sources(conn)
            source = list_sources(conn)[0]
            docs = parse_feed(RSS_SAMPLE, source, settings.max_items_per_source)
            self.assertEqual(len(docs), 1)
            self.assertEqual(docs[0].external_id, "abc-123")
            self.assertIn("effective date", docs[0].raw_text.lower())

    def test_fallback_summary_scores_major_rule(self) -> None:
        document = ScrapedDocument(
            agency="SEC",
            source_name="sample",
            external_id="1",
            url="https://example.gov",
            title="Final rule requires new compliance reporting",
            published_at="2026-04-24T12:00:00+00:00",
            raw_text="The final rule requires broker dealers to update disclosure filings.",
        )
        summary = fallback_summary(document)
        self.assertGreaterEqual(summary.impact_score, 70)
        self.assertEqual(summary.impact_label, "major")
        self.assertIn("Financial services", summary.affected_industries)

    def test_document_insert_is_idempotent_and_matchable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = load_settings(Path(tmp))
            conn = connect(Path(tmp) / "test.sqlite3")
            init_db(conn)
            seed_default_sources(conn)
            source = list_sources(conn)[0]
            document = ScrapedDocument(
                agency=source.agency,
                source_name=source.name,
                external_id="dupe",
                url="https://example.gov/doc",
                title="Guidance for broker filings",
                published_at=None,
                raw_text="Guidance for broker filing and disclosure teams.",
            )
            first_id = insert_document_if_new(conn, source, document)
            second_id = insert_document_if_new(conn, source, document)
            self.assertIsNotNone(first_id)
            self.assertIsNone(second_id)
            save_summary(conn, int(first_id), fallback_summary(document))
            subscriber = create_or_update_subscriber(
                conn,
                email="ops@example.com",
                plan="starter",
                agencies=[source.agency],
                topics=["guidance"],
                industries=["Financial services"],
            )
            persisted = get_document(conn, int(first_id))
            self.assertTrue(subscriber_matches(conn, subscriber, persisted))
            attempts = deliver_document_alerts(conn, persisted, settings)
            self.assertEqual(attempts, 1)
            self.assertEqual(count_rows(conn, "outbox"), 1)
            self.assertEqual(count_rows(conn, "alert_deliveries"), 1)


if __name__ == "__main__":
    unittest.main()
