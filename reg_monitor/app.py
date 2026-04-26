"""Flask dashboard and JSON API for Reg Monitor."""

from __future__ import annotations

import json
import re
from typing import Iterable, List

try:
    from flask import Flask, jsonify, redirect, render_template_string, request, url_for
except ImportError as exc:  # pragma: no cover - exercised only without Flask installed.
    raise RuntimeError("Flask is required to run the web dashboard") from exc

from .config import PLAN_LIMITS, Settings
from .db import (
    connect,
    count_rows,
    create_or_update_subscriber,
    get_subscriber_by_token,
    get_subscriber_preferences,
    init_db,
    list_documents,
    list_sources,
    seed_default_sources,
)
from .payments import PaymentNotConfigured, create_checkout_session
from .pipeline import poll_all


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SAFE_TAG_RE = re.compile(r"^[A-Za-z0-9 ._/-]{1,80}$")

AGENCIES = ["SEC", "FDA", "FCC", "CFTC", "EU", "EBA"]
TOPICS = ["enforcement", "rulemaking", "guidance", "deadline", "safety", "reporting", "licensing", "monitoring"]
INDUSTRIES = [
    "Financial services",
    "Healthcare and life sciences",
    "Telecommunications",
    "Banking",
    "Crypto and commodities",
    "Food and consumer products",
    "Energy and climate",
    "General compliance",
]


BASE_TEMPLATE = """
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Reg Monitor</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f6f7f9;
      --panel: #ffffff;
      --text: #17212b;
      --muted: #667085;
      --line: #d8dee6;
      --accent: #0d6efd;
      --good: #087443;
      --warn: #9a5b00;
      --bad: #b42318;
    }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--text); }
    header { background: #17212b; color: #fff; padding: 18px 24px; }
    header h1 { margin: 0; font-size: 22px; letter-spacing: 0; }
    header p { margin: 6px 0 0; color: #d8dee6; font-size: 14px; }
    main { width: min(1240px, calc(100vw - 32px)); margin: 24px auto 48px; display: grid; gap: 20px; }
    section { background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 18px; }
    h2 { margin: 0 0 14px; font-size: 18px; }
    h3 { margin: 0 0 10px; font-size: 15px; }
    a { color: var(--accent); text-decoration: none; }
    a:hover { text-decoration: underline; }
    .stats { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 12px; }
    .stat { border: 1px solid var(--line); border-radius: 8px; padding: 12px; background: #fbfcfd; }
    .stat strong { display: block; font-size: 24px; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; align-items: start; }
    .filters, .form-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
    label { display: block; font-size: 13px; color: var(--muted); margin-bottom: 6px; }
    input, select, textarea { width: 100%; padding: 9px 10px; border: 1px solid var(--line); border-radius: 6px; font: inherit; background: #fff; }
    textarea { min-height: 78px; resize: vertical; }
    button, .button { display: inline-flex; align-items: center; justify-content: center; min-height: 38px; padding: 8px 12px; border: 1px solid var(--accent); background: var(--accent); color: #fff; border-radius: 6px; font: inherit; cursor: pointer; }
    .button.secondary, button.secondary { background: #fff; color: var(--accent); }
    .checks { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 10px; margin-bottom: 12px; }
    .checks label { display: flex; gap: 7px; align-items: center; margin: 0; color: var(--text); }
    .checks input { width: auto; }
    table { width: 100%; border-collapse: collapse; font-size: 14px; }
    th, td { border-bottom: 1px solid var(--line); padding: 10px 8px; text-align: left; vertical-align: top; }
    th { color: var(--muted); font-weight: 600; }
    .badge { display: inline-flex; padding: 2px 8px; border-radius: 999px; font-size: 12px; border: 1px solid var(--line); background: #fff; }
    .major { color: var(--bad); border-color: #f0b8b2; background: #fff5f4; }
    .moderate { color: var(--warn); border-color: #f3ca8c; background: #fff8eb; }
    .minor { color: var(--good); border-color: #a6d8bf; background: #effaf4; }
    .muted { color: var(--muted); }
    .message { border-left: 4px solid var(--accent); padding: 10px 12px; background: #eff6ff; }
    @media (max-width: 900px) {
      .stats, .grid, .filters, .form-grid { grid-template-columns: 1fr; }
      .checks { grid-template-columns: 1fr; }
      table { display: block; overflow-x: auto; white-space: nowrap; }
    }
  </style>
</head>
<body>
  <header>
    <h1>Reg Monitor</h1>
    <p>Live regulatory scraping, AI-ready summaries, scored alerts, subscriber preferences, and delivery outbox.</p>
  </header>
  <main>
    {{ body|safe }}
  </main>
</body>
</html>
"""


def _render(body: str, **context: object) -> str:
    """Render page content inside the shared shell."""

    return render_template_string(BASE_TEMPLATE, body=render_template_string(body, **context))


def _json_list(value: str) -> List[str]:
    """Decode list fields for HTML display."""

    try:
        parsed = json.loads(value or "[]")
    except json.JSONDecodeError:
        return []
    return [str(item) for item in parsed if str(item)]


def _selected(form_key: str) -> List[str]:
    """Read and validate repeated checkbox values from form data."""

    values = []
    for value in request.form.getlist(form_key):
        cleaned = value.strip()
        if cleaned and SAFE_TAG_RE.match(cleaned):
            values.append(cleaned)
    return values


def _validate_email(email: str) -> str:
    """Normalize and validate a subscriber email address."""

    cleaned = email.strip().lower()
    if not EMAIL_RE.match(cleaned):
        raise ValueError("Enter a valid email address.")
    return cleaned


def _conn(settings: Settings):
    """Open an initialized application database connection."""

    conn = connect(settings.database_path)
    init_db(conn)
    seed_default_sources(conn, settings.poll_interval_minutes)
    return conn


def create_app(settings: Settings) -> Flask:
    """Create the Flask application with configured routes."""

    app = Flask(__name__)
    app.config["SECRET_KEY"] = settings.flask_secret_key

    @app.get("/")
    def index():
        conn = _conn(settings)
        try:
            agency = request.args.get("agency", "")
            topic = request.args.get("topic", "")
            industry = request.args.get("industry", "")
            query = request.args.get("q", "")
            documents = list_documents(
                conn,
                agency=agency,
                topic=topic,
                industry=industry,
                query=query,
                limit=80,
            )
            sources = list_sources(conn)
            stats = {
                "sources": count_rows(conn, "sources"),
                "documents": count_rows(conn, "documents"),
                "subscribers": count_rows(conn, "subscribers"),
                "deliveries": count_rows(conn, "alert_deliveries"),
                "outbox": count_rows(conn, "outbox"),
            }
            body = """
            {% if request.args.get('message') %}<section class="message">{{ request.args.get('message') }}</section>{% endif %}
            <section class="stats">
              {% for label, value in stats.items() %}
              <div class="stat"><span class="muted">{{ label }}</span><strong>{{ value }}</strong></div>
              {% endfor %}
            </section>
            <section>
              <h2>Recent Alerts</h2>
              <form method="get" class="filters">
                <div><label>Agency</label><select name="agency"><option value="">All</option>{% for a in agencies %}<option value="{{ a }}" {% if a == request.args.get('agency') %}selected{% endif %}>{{ a }}</option>{% endfor %}</select></div>
                <div><label>Topic</label><select name="topic"><option value="">All</option>{% for t in topics %}<option value="{{ t }}" {% if t == request.args.get('topic') %}selected{% endif %}>{{ t }}</option>{% endfor %}</select></div>
                <div><label>Industry</label><select name="industry"><option value="">All</option>{% for i in industries %}<option value="{{ i }}" {% if i == request.args.get('industry') %}selected{% endif %}>{{ i }}</option>{% endfor %}</select></div>
                <div><label>Search</label><input name="q" value="{{ request.args.get('q', '') }}" placeholder="rule, guidance, penalty"></div>
                <button type="submit">Filter</button>
              </form>
              <table>
                <thead><tr><th>Agency</th><th>Title</th><th>Impact</th><th>Tags</th><th>Effective</th><th>Published</th></tr></thead>
                <tbody>
                {% for doc in documents %}
                  <tr>
                    <td>{{ doc.agency }}</td>
                    <td><a href="{{ doc.url }}" rel="noopener">{{ doc.summary_title or doc.title }}</a><br><span class="muted">{{ doc.summary or doc.raw_text }}</span></td>
                    <td><span class="badge {{ doc.impact_label }}">{{ doc.impact_label }} {{ doc.impact_score }}</span></td>
                    <td>{% for tag in json_list(doc.topic_tags) %}<span class="badge">{{ tag }}</span> {% endfor %}</td>
                    <td>{{ doc.effective_date or 'Not specified' }}</td>
                    <td>{{ doc.published_at or doc.created_at }}</td>
                  </tr>
                {% else %}
                  <tr><td colspan="6" class="muted">No alerts yet. Run a poll from the CLI or the admin endpoint.</td></tr>
                {% endfor %}
                </tbody>
              </table>
            </section>
            <section class="grid">
              <div>
                <h2>Subscriber Signup</h2>
                <form action="{{ url_for('signup') }}" method="post">
                  <div class="form-grid">
                    <div><label>Email</label><input name="email" type="email" required placeholder="ops@example.com"></div>
                    <div><label>Plan</label><select name="plan">{% for slug, plan in plans.items() %}<option value="{{ slug }}">{{ plan.label }} - {{ plan.price }}</option>{% endfor %}</select></div>
                    <div><label>Webhook URL</label><input name="webhook_url" placeholder="https://example.com/reg-alerts"></div>
                    <div><label>Slack Webhook</label><input name="slack_webhook_url" placeholder="https://hooks.slack.com/..."></div>
                  </div>
                  <h3>Agencies</h3><div class="checks">{% for a in agencies %}<label><input type="checkbox" name="agencies" value="{{ a }}" checked>{{ a }}</label>{% endfor %}</div>
                  <h3>Topics</h3><div class="checks">{% for t in topics %}<label><input type="checkbox" name="topics" value="{{ t }}">{{ t }}</label>{% endfor %}</div>
                  <h3>Industries</h3><div class="checks">{% for i in industries %}<label><input type="checkbox" name="industries" value="{{ i }}">{{ i }}</label>{% endfor %}</div>
                  <button type="submit">Create Subscriber</button>
                </form>
              </div>
              <div>
                <h2>Sources</h2>
                <table>
                  <thead><tr><th>Agency</th><th>Source</th><th>Status</th></tr></thead>
                  <tbody>{% for source in sources %}<tr><td>{{ source.agency }}</td><td>{{ source.name }}</td><td>{% if source.last_error %}<span class="badge major">error</span><br><span class="muted">{{ source.last_error }}</span>{% else %}<span class="badge minor">ready</span>{% endif %}</td></tr>{% endfor %}</tbody>
                </table>
                <form action="{{ url_for('admin_poll') }}" method="post" style="margin-top: 14px;"><button class="secondary" type="submit">Run Poll Now</button></form>
              </div>
            </section>
            """
            return _render(
                body,
                stats=stats,
                documents=documents,
                sources=sources,
                agencies=AGENCIES,
                topics=TOPICS,
                industries=INDUSTRIES,
                plans=PLAN_LIMITS,
                json_list=_json_list,
            )
        finally:
            conn.close()

    @app.post("/signup")
    def signup():
        conn = _conn(settings)
        try:
            email = _validate_email(request.form.get("email", ""))
            plan = request.form.get("plan", "starter")
            if plan not in PLAN_LIMITS:
                raise ValueError("Unsupported plan.")
            subscriber = create_or_update_subscriber(
                conn,
                email=email,
                plan=plan,
                agencies=_selected("agencies"),
                topics=_selected("topics"),
                industries=_selected("industries"),
                webhook_url=request.form.get("webhook_url", "").strip(),
                slack_webhook_url=request.form.get("slack_webhook_url", "").strip(),
            )
            return redirect(url_for("subscriber_dashboard", token=subscriber["access_token"]))
        except ValueError as exc:
            return redirect(url_for("index", message=str(exc)))
        finally:
            conn.close()

    @app.route("/subscriber/<token>", methods=["GET", "POST"])
    def subscriber_dashboard(token: str):
        conn = _conn(settings)
        try:
            subscriber = get_subscriber_by_token(conn, token)
            message = ""
            if request.method == "POST":
                plan = request.form.get("plan", subscriber["plan"])
                if plan not in PLAN_LIMITS:
                    raise ValueError("Unsupported plan.")
                subscriber = create_or_update_subscriber(
                    conn,
                    email=subscriber["email"],
                    plan=plan,
                    agencies=_selected("agencies"),
                    topics=_selected("topics"),
                    industries=_selected("industries"),
                    webhook_url=request.form.get("webhook_url", "").strip(),
                    slack_webhook_url=request.form.get("slack_webhook_url", "").strip(),
                )
                message = "Preferences updated."
            prefs = get_subscriber_preferences(conn, subscriber["id"])
            body = """
            {% if message %}<section class="message">{{ message }}</section>{% endif %}
            <section>
              <h2>Subscriber Dashboard</h2>
              <p class="muted">{{ subscriber.email }} | {{ subscriber.plan }} | {{ subscriber.status }}</p>
              <form method="post">
                <div class="form-grid">
                  <div><label>Plan</label><select name="plan">{% for slug, plan in plans.items() %}<option value="{{ slug }}" {% if slug == subscriber.plan %}selected{% endif %}>{{ plan.label }} - {{ plan.price }}</option>{% endfor %}</select></div>
                  <div><label>Webhook URL</label><input name="webhook_url" value="{{ subscriber.webhook_url or '' }}"></div>
                  <div><label>Slack Webhook</label><input name="slack_webhook_url" value="{{ subscriber.slack_webhook_url or '' }}"></div>
                </div>
                <h3>Agencies</h3><div class="checks">{% for a in agencies %}<label><input type="checkbox" name="agencies" value="{{ a }}" {% if a in prefs.agency %}checked{% endif %}>{{ a }}</label>{% endfor %}</div>
                <h3>Topics</h3><div class="checks">{% for t in topics %}<label><input type="checkbox" name="topics" value="{{ t }}" {% if t in prefs.topic %}checked{% endif %}>{{ t }}</label>{% endfor %}</div>
                <h3>Industries</h3><div class="checks">{% for i in industries %}<label><input type="checkbox" name="industries" value="{{ i }}" {% if i in prefs.industry %}checked{% endif %}>{{ i }}</label>{% endfor %}</div>
                <button type="submit">Save Preferences</button>
                <a class="button secondary" href="{{ url_for('checkout', plan=subscriber.plan, email=subscriber.email) }}">Open Checkout</a>
              </form>
            </section>
            """
            return _render(
                body,
                subscriber=subscriber,
                prefs=prefs,
                plans=PLAN_LIMITS,
                agencies=AGENCIES,
                topics=TOPICS,
                industries=INDUSTRIES,
                message=message,
            )
        except LookupError:
            return redirect(url_for("index", message="Subscriber token was not found."))
        finally:
            conn.close()

    @app.get("/checkout/<plan>")
    def checkout(plan: str):
        email = request.args.get("email", "")
        try:
            email = _validate_email(email)
            checkout_url = create_checkout_session(settings, plan, email)
            return redirect(checkout_url)
        except PaymentNotConfigured:
            return redirect(
                url_for(
                    "index",
                    message="Stripe checkout is wired but requires STRIPE_SECRET_KEY and STRIPE_PRICE_* values.",
                )
            )
        except Exception as exc:
            return redirect(url_for("index", message=str(exc)))

    @app.get("/payment/success")
    def payment_success():
        return redirect(url_for("index", message="Payment completed."))

    @app.get("/payment/cancel")
    def payment_cancel():
        return redirect(url_for("index", message="Payment canceled."))

    @app.post("/admin/poll")
    def admin_poll():
        supplied_token = request.headers.get("X-Admin-Token") or request.form.get("admin_token", "")
        if settings.admin_token and supplied_token != settings.admin_token:
            return jsonify({"error": "unauthorized"}), 401
        conn = _conn(settings)
        try:
            results = poll_all(conn, settings)
            inserted = sum(result.inserted for result in results)
            errors = [result.error for result in results if result.error]
            if request.accept_mimetypes.best == "application/json":
                return jsonify([result.__dict__ for result in results])
            message = f"Poll complete. Inserted {inserted} new documents."
            if errors:
                message += f" {len(errors)} source errors recorded."
            return redirect(url_for("index", message=message))
        finally:
            conn.close()

    @app.get("/api/alerts")
    def api_alerts():
        conn = _conn(settings)
        try:
            rows = list_documents(
                conn,
                agency=request.args.get("agency", ""),
                topic=request.args.get("topic", ""),
                industry=request.args.get("industry", ""),
                query=request.args.get("q", ""),
                limit=min(int(request.args.get("limit", 100)), 500),
            )
            return jsonify(
                [
                    {
                        "id": row["id"],
                        "agency": row["agency"],
                        "title": row["summary_title"] or row["title"],
                        "summary": row["summary"],
                        "url": row["url"],
                        "published_at": row["published_at"],
                        "effective_date": row["effective_date"],
                        "action_required": row["action_required"],
                        "affected_industries": _json_list(row["affected_industries"]),
                        "topic_tags": _json_list(row["topic_tags"]),
                        "impact_score": row["impact_score"],
                        "impact_label": row["impact_label"],
                    }
                    for row in rows
                ]
            )
        finally:
            conn.close()

    @app.get("/health")
    def health():
        conn = _conn(settings)
        try:
            return jsonify(
                {
                    "ok": True,
                    "sources": count_rows(conn, "sources"),
                    "documents": count_rows(conn, "documents"),
                    "subscribers": count_rows(conn, "subscribers"),
                }
            )
        finally:
            conn.close()

    return app
