# Reg Monitor

Reg Monitor is a Python MVP for continuously scraping regulatory bodies, summarizing new documents, scoring likely impact, and delivering subscriber alerts by email, webhook, and Slack-compatible webhook.

Brief excerpt: "Continuously scrape major regulatory bodies (SEC, FDA, FCC, CFTC, EU Commission, EBA) for new filings, rule changes, guidance documents, and enforcement actions. Summarize changes using AI and deliver real-time alerts to subscribers filtered by industry/topic."

## What Ships

- Live source polling for SEC, FDA, CFTC, EU Commission, EBA, and FCC-specific Federal Register documents.
- Configurable polling interval with a 15 minute lower bound.
- Immediate summary generation for newly discovered documents, using OpenAI-compatible chat completions when configured and a deterministic local fallback otherwise.
- Structured alert records: title, summary, affected industries, effective date, action required, topic tags, and impact score.
- Subscriber signup and tokenized preference dashboard.
- Plan-aware alert delivery:
  - Starter: $99/mo, 3 agencies, email alerts.
  - Pro: $299/mo, all agencies, email, webhooks, Slack.
  - Enterprise: $999/mo, all agencies, delivery channels, API/export-ready data.
- Stripe Checkout integration through environment-configured price ids.
- Searchable archive backed by SQLite FTS5.
- CLI worker for cron-style polling and a Flask dashboard.

## Architecture

```text
reg_monitor/
  cli.py          CLI entry point: init-db, poll, worker, serve
  pipeline.py     polling state machine
  scrapers.py     RSS/Atom and Federal Register parsers
  summarizer.py   OpenAI-compatible summarizer plus local fallback
  delivery.py     subscriber matching, email/webhook/Slack delivery, outbox
  payments.py     Stripe Checkout session creation
  db.py           SQLite schema and persistence helpers
  app.py          Flask dashboard and JSON API
```

The critical path is:

```text
source fetch -> document normalize -> idempotent insert -> summarize -> score -> match subscribers -> queue/send alerts
```

External delivery is intentionally safe by default. Email, webhook, and Slack payloads are written to SQLite `outbox` until `ALLOW_NETWORK_DELIVERY=true` is set.

## Setup

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -m reg_monitor.cli init-db
```

Optional integrations:

- Set `OPENAI_API_KEY` to enable AI summarization. Without it, summaries use deterministic keyword logic.
- Set `RESEND_API_KEY`, `RESEND_FROM_EMAIL`, and `ALLOW_NETWORK_DELIVERY=true` to send email through Resend.
- Set `STRIPE_SECRET_KEY` plus `STRIPE_PRICE_STARTER`, `STRIPE_PRICE_PRO`, and `STRIPE_PRICE_ENTERPRISE` for checkout.

Never commit `.env`; it is ignored by git.

## Usage

Run one scrape pass:

```bash
python -m reg_monitor.cli poll
```

Run continuous polling:

```bash
python -m reg_monitor.cli worker
```

Start the dashboard:

```bash
python -m reg_monitor.cli serve --host 127.0.0.1 --port 8000
```

Then open:

```text
http://127.0.0.1:8000
```

Useful endpoints:

- `GET /` dashboard with filters, signup, source health, and recent alerts.
- `POST /signup` create or update a subscriber.
- `GET /subscriber/<token>` manage subscriber preferences.
- `POST /admin/poll` run a poll from the dashboard. If `ADMIN_TOKEN` is configured, include it as form field `admin_token` or header `X-Admin-Token`.
- `GET /api/alerts?agency=SEC&topic=rulemaking&q=disclosure` JSON archive search.
- `GET /health` basic health check.

## Regulatory Sources

Default sources are stored in `reg_monitor/db.py` and seeded into SQLite:

- SEC Press Releases: `https://www.sec.gov/news/pressreleases.rss`
- FDA Press Announcements: `https://www.fda.gov/about-fda/contact-fda/stay-informed/rss-feeds/press-releases/rss.xml`
- CFTC General Press Releases: `https://www.cftc.gov/RSS/RSSGP/rssgp.xml`
- EU Commission Press Corner: `https://ec.europa.eu/commission/presscorner/api/rss?language=en`
- EBA News: `https://www.eba.europa.eu/rss.xml`
- FCC Federal Register documents through the official Federal Register API, filtered to `federal-communications-commission`

## Payments

The pricing model is represented in `reg_monitor/config.py`. Stripe Checkout is active when all required Stripe variables are set:

```bash
STRIPE_SECRET_KEY=
STRIPE_PRICE_STARTER=price_...
STRIPE_PRICE_PRO=price_...
STRIPE_PRICE_ENTERPRISE=price_...
```

Checkout links are available from subscriber dashboards. In local/demo mode without Stripe credentials, the app reports that checkout is wired but not configured.

## Testing

```bash
python -m unittest discover -s tests
python -m compileall reg_monitor tests
```

The tests avoid live network calls and cover feed parsing, fallback summarization, idempotent inserts, and subscriber preference matching.

## Production Notes

This is a working MVP, not a hardened SaaS. Before production:

- Add real account authentication and CSRF protection for multi-tenant use.
- Move background polling into systemd, cron, or a managed worker.
- Add Stripe webhook verification to synchronize subscription status.
- Add retry/backoff queues for delivery failures.
- Add source-specific parsers for deeper filings beyond public feeds.
- Use Postgres when concurrent writes or high-volume archive search outgrow SQLite.
