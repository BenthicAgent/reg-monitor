# Agent Notes

## Core State Machine

Reg Monitor uses a single polling state machine:

1. Load settings and initialize SQLite tables.
2. Seed default regulatory sources if they are missing.
3. Fetch each enabled source with a bounded HTTP timeout.
4. Parse source payloads into normalized documents.
5. Insert only unseen `(agency, external_id)` documents.
6. Summarize each new document immediately after insertion.
7. Persist structured summary fields and refresh full-text search.
8. Match active subscribers by agency, topic tag, and industry.
9. Queue or send email, webhook, and Slack alerts according to plan limits.
10. Record source health and delivery attempts explicitly.

## Safety Notes

- External email, webhook, and Slack delivery is disabled by default and written to
  the SQLite `outbox` table until `ALLOW_NETWORK_DELIVERY=true`.
- Secrets are read only from environment variables or local `.env`, and `.env` is
  ignored by git.
- Subscriber dashboards use an unguessable access token in the URL. This is
  adequate for the MVP but should be replaced with authenticated accounts before
  multi-tenant production use.
