"""Configuration: config.yaml (your preferences, kept out of git) + environment variables (secrets)."""
from __future__ import annotations

import os

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULTS = {
    "profile": {"name": "", "email": "", "phone": "", "graduation_year": None, "city": ""},
    "alerts": {
        "email": True,            # Gmail SMTP (needs SMTP_USER + SMTP_APP_PASSWORD secrets)
        "telegram": True,         # needs TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID
        "ntfy": True,             # needs NTFY_TOPIC (free app: ntfy.sh)
        "whatsapp_callmebot": True,  # needs CALLMEBOT_APIKEY (free, personal WhatsApp)
        "job_min_score": 55,      # instant alert threshold (0-100)
        "max_instant_per_run": 15,
        "funding_max_headcount": 100,
        "funding_regions": [],    # empty = whole world
        "funding_tech_only": True,
        "quiet_hours_ist": [],    # e.g. [0, 7] to hold alerts between midnight and 7am IST
    },
    "jobs": {
        "min_fresher_fit": 0.8,   # fresher-only: needs evidence a no-experience graduate can apply (see classify.seniority_detail)
        "families": ["ai-ml", "swe", "data", "quant", "devops", "security", "qa"],
        "eligibility": ["yes", "relocation", "maybe"],
        "keep_days": 30,
        "max_post_age_days": 120,  # feed/aggregator jobs posted earlier than this are dropped (likely closed)
    },
    "sources": {
        "ats": True, "remotive": True, "remoteok": True, "himalayas": True, "jobicy": True, "arbeitnow": True,
        "hn": True, "unstop": True, "yc": True, "funding": True, "devpost": True, "hackclub": True,
        "codeforces": True, "unstop_events": True,
    },
    "site": {"title": "Job Radar", "public": True},
}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def load(path: str | None = None) -> dict:
    path = path or os.environ.get("RADAR_CONFIG") or os.path.join(ROOT, "config.yaml")
    data = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    cfg = _merge(DEFAULTS, data)
    # environment overrides for things you may prefer to keep only in GitHub Secrets
    prof = cfg["profile"]
    prof["email"] = os.environ.get("ALERT_EMAIL_TO") or prof.get("email", "")
    prof["phone"] = os.environ.get("ALERT_PHONE") or prof.get("phone", "")
    return cfg


def secret(name: str) -> str:
    return os.environ.get(name, "").strip()
