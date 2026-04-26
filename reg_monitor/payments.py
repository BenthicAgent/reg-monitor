"""Stripe subscription checkout integration."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from .config import PLAN_LIMITS, Settings


class PaymentNotConfigured(RuntimeError):
    """Raised when checkout is requested before Stripe env vars are present."""


def create_checkout_session(settings: Settings, plan: str, email: str) -> str:
    """Create a Stripe Checkout Session and return its hosted checkout URL."""

    if plan not in PLAN_LIMITS:
        raise ValueError("unsupported plan")
    price_id = settings.stripe_prices.get(plan, "")
    if not settings.stripe_secret_key or not price_id:
        raise PaymentNotConfigured("Stripe secret key or plan price id is missing")
    form = {
        "mode": "subscription",
        "customer_email": email,
        "success_url": settings.stripe_success_url,
        "cancel_url": settings.stripe_cancel_url,
        "line_items[0][price]": price_id,
        "line_items[0][quantity]": "1",
        "metadata[plan]": plan,
        "metadata[email]": email,
    }
    request = urllib.request.Request(
        "https://api.stripe.com/v1/checkout/sessions",
        data=urllib.parse.urlencode(form).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {settings.stripe_secret_key}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(
            request, timeout=settings.request_timeout_seconds
        ) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"Stripe returned HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Stripe network error: {exc.reason}") from exc
    checkout_url = data.get("url")
    if not checkout_url:
        raise RuntimeError("Stripe response did not include a checkout URL")
    return str(checkout_url)
