"""Application configuration and safe environment loading.

The module intentionally avoids a dependency on python-dotenv.  The loader reads a
local .env file when present, keeps existing process variables authoritative, and
never logs secret values.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, Optional


PLAN_LIMITS = {
    "starter": {
        "label": "Starter",
        "price": "$99/mo",
        "agency_limit": 3,
        "email": True,
        "webhook": False,
        "slack": False,
        "api": False,
    },
    "pro": {
        "label": "Pro",
        "price": "$299/mo",
        "agency_limit": None,
        "email": True,
        "webhook": True,
        "slack": True,
        "api": False,
    },
    "enterprise": {
        "label": "Enterprise",
        "price": "$999/mo",
        "agency_limit": None,
        "email": True,
        "webhook": True,
        "slack": True,
        "api": True,
    },
}


def load_env_file(path: Path) -> None:
    """Load simple KEY=VALUE lines from a .env file without overriding env vars.

    Values may be quoted with single or double quotes.  Empty lines and comments
    are ignored.  This parser deliberately does not support shell expansion so a
    checked-in example cannot trigger surprising behavior.
    """

    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _int_env(name: str, default: int, *, minimum: Optional[int] = None) -> int:
    """Read an integer environment variable with validation and a lower bound."""

    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if minimum is not None and value < minimum:
        return minimum
    return value


def _bool_env(name: str, default: bool = False) -> bool:
    """Read a boolean environment variable using common truthy values."""

    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Runtime settings derived from environment variables."""

    database_path: Path
    host: str
    port: int
    poll_interval_minutes: int
    max_items_per_source: int
    request_timeout_seconds: int
    app_base_url: str
    flask_secret_key: str
    admin_token: str
    resend_api_key: str
    resend_from_email: str
    openai_api_key: str
    openai_model: str
    openai_chat_url: str
    stripe_secret_key: str
    stripe_success_url: str
    stripe_cancel_url: str
    stripe_price_starter: str
    stripe_price_pro: str
    stripe_price_enterprise: str
    allow_network_delivery: bool

    @property
    def stripe_prices(self) -> Dict[str, str]:
        """Return configured Stripe price ids keyed by internal plan slug."""

        return {
            "starter": self.stripe_price_starter,
            "pro": self.stripe_price_pro,
            "enterprise": self.stripe_price_enterprise,
        }


def load_settings(project_root: Optional[Path] = None) -> Settings:
    """Create a Settings object after reading an optional project .env file."""

    root = project_root or Path.cwd()
    load_env_file(root / ".env")
    return Settings(
        database_path=Path(os.getenv("REG_MONITOR_DB", "reg_monitor.sqlite3")),
        host=os.getenv("REG_MONITOR_HOST", "127.0.0.1"),
        port=_int_env("REG_MONITOR_PORT", 8000, minimum=1),
        poll_interval_minutes=_int_env("POLL_INTERVAL_MINUTES", 15, minimum=15),
        max_items_per_source=_int_env("MAX_ITEMS_PER_SOURCE", 25, minimum=1),
        request_timeout_seconds=_int_env("REQUEST_TIMEOUT_SECONDS", 20, minimum=3),
        app_base_url=os.getenv("APP_BASE_URL", "http://127.0.0.1:8000"),
        flask_secret_key=os.getenv("FLASK_SECRET_KEY", "dev-only-change-me"),
        admin_token=os.getenv("ADMIN_TOKEN", ""),
        resend_api_key=os.getenv("RESEND_API_KEY", ""),
        resend_from_email=os.getenv("RESEND_FROM_EMAIL", "alerts@example.com"),
        openai_api_key=os.getenv("OPENAI_API_KEY", ""),
        openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        openai_chat_url=os.getenv(
            "OPENAI_CHAT_URL", "https://api.openai.com/v1/chat/completions"
        ),
        stripe_secret_key=os.getenv("STRIPE_SECRET_KEY", ""),
        stripe_success_url=os.getenv(
            "STRIPE_SUCCESS_URL", "http://127.0.0.1:8000/payment/success"
        ),
        stripe_cancel_url=os.getenv(
            "STRIPE_CANCEL_URL", "http://127.0.0.1:8000/payment/cancel"
        ),
        stripe_price_starter=os.getenv("STRIPE_PRICE_STARTER", ""),
        stripe_price_pro=os.getenv("STRIPE_PRICE_PRO", ""),
        stripe_price_enterprise=os.getenv("STRIPE_PRICE_ENTERPRISE", ""),
        allow_network_delivery=_bool_env("ALLOW_NETWORK_DELIVERY", False),
    )


def allowed_agencies_for_plan(plan: str, selected: Iterable[str]) -> list[str]:
    """Apply the Starter agency cap while preserving user selection order."""

    cleaned = [agency.strip().upper() for agency in selected if agency.strip()]
    limit = PLAN_LIMITS.get(plan, PLAN_LIMITS["starter"])["agency_limit"]
    if limit is None:
        return cleaned
    return cleaned[: int(limit)]
