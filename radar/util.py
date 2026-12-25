"""Small shared helpers: time parsing, ids, company keys, HTML to text, JSON files."""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

# ---------------------------------------------------------------------- time


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


_REL_RX = re.compile(
    r"(?:posted\s+)?(?:(today|just now|yesterday)|(\d+)\+?\s*(minute|min|hour|hr|day|week|month|year)s?\s+ago)",
    re.I,
)


def parse_time(value, now: datetime | None = None) -> datetime | None:
    """Parse epoch seconds/ms, ISO 8601, RFC 2822 or relative strings like 'Posted 3 Days Ago'."""
    if value is None or value == "":
        return None
    now = now or now_utc()
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:  # milliseconds
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    s = str(value).strip()
    if not s:
        return None
    if s.isdigit():
        return parse_time(int(s), now)
    m = _REL_RX.search(s)
    if m:
        if m.group(1):
            word = m.group(1).lower()
            return now - timedelta(days=1) if word == "yesterday" else now
        n = int(m.group(2))
        unit = m.group(3).lower()
        delta = {
            "minute": timedelta(minutes=n),
            "min": timedelta(minutes=n),
            "hour": timedelta(hours=n),
            "hr": timedelta(hours=n),
            "day": timedelta(days=n),
            "week": timedelta(weeks=n),
            "month": timedelta(days=30 * n),
            "year": timedelta(days=365 * n),
        }[unit]
        return now - delta
    s = re.sub(r"\s*(?:GMT|UTC)([+-]\d{2}):?(\d{2})$", r"\1:\2", s)  # '2026-12-17 18:01:00 GMT+0530' (Unstop)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, IndexError):
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d %b %Y", "%b %d, %Y", "%d/%m/%Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def code_version(*names: str) -> str:
    """Fingerprint of some radar modules. Kept next to stored results so that a rule change makes them stale by itself."""
    h = hashlib.blake2b(digest_size=4)
    for name in names:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), name), "rb") as fh:
                h.update(fh.read())
        except OSError:
            pass
    return h.hexdigest()


def to_int(value) -> int | None:
    """A whole number from an API field that should be one; anything else (text, markup, None) is None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value or "").strip().replace(",", "")
    return int(s) if s.isdigit() else None


def age_days(value, now: datetime | None = None) -> float | None:
    dt = parse_time(value, now)
    if not dt:
        return None
    return max(0.0, ((now or now_utc()) - dt).total_seconds() / 86400.0)


# ----------------------------------------------------------------------- ids


def norm_text(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip().lower()


def stable_id(*parts) -> str:
    raw = "|".join(norm_text(p) for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


_CO_SUFFIX = re.compile(
    r"\b(inc|incorporated|llc|l\.l\.c|ltd|limited|pvt|private|corp|corporation|co|company|"
    r"technologies|technology|tech|labs?|software|solutions|systems|hq|group|holdings|plc|"
    r"gmbh|s\.a|sa|bv|ag|oy|ab|as|sas|srl|pte|pty|k\.k|ai|io)\b\.?",
    re.I,
)


def company_key(name: str) -> str:
    """Normalised key used to join the same company across sources.

    'Sarvam AI Pvt. Ltd.' -> 'sarvam'; 'Eternal (Zomato)' -> 'eternal'.
    """
    raw = norm_text(name)
    if raw.strip().startswith("confluent solutions"):
        return "confluentsolutions"  # a small Indian firm, not Confluent
    s = re.sub(r"\(.*?\)", " ", raw)
    s = _CO_SUFFIX.sub(" ", s)
    s = re.sub(r"[^a-z0-9]+", "", s)
    if not s:
        s = re.sub(r"[^a-z0-9]+", "", raw)
    return s


def domain_of(url: str) -> str:
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    host = urlparse(url).netloc.lower().split("@")[-1].split(":")[0]
    return host[4:] if host.startswith("www.") else host


# ---------------------------------------------------------------------- text

_TAG_RX = re.compile(r"<[^>]+>")
_BLOCK_RX = re.compile(r"</?(p|div|br|li|ul|ol|h[1-6]|tr|section|article)[^>]*>", re.I)


def html_to_text(s: str | None, limit: int | None = None) -> str:
    if not s:
        return ""
    s = html.unescape(s)
    if "<" in s and ">" in s:
        s = _BLOCK_RX.sub("\n", s)
        s = _TAG_RX.sub(" ", s)
        s = html.unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n", s).strip()
    if limit and len(s) > limit:
        s = s[:limit].rsplit(" ", 1)[0] + " …"
    return s


def truncate(s: str, n: int) -> str:
    s = s or ""
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"


_EMAIL_RX = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}\b")
_EMAIL_BAD = re.compile(
    r"(\.(png|jpe?g|gif|svg|webp|css|js)$)|(@(example|domain|email|test|sentry)\.)|"
    r"^(no-?reply|donotreply|privacy|abuse|postmaster|security|legal|gdpr|unsubscribe)@",
    re.I,
)


def find_emails(text: str) -> list[str]:
    out: list[str] = []
    for m in _EMAIL_RX.finditer(text or ""):
        e = m.group(0).strip(".").lower()
        if _EMAIL_BAD.search(e) or e in out:
            continue
        out.append(e)
    return out


# ---------------------------------------------------------------- json files


def load_json(path: str, default=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default
    except json.JSONDecodeError:
        # keep a copy of the corrupt file for debugging, start fresh
        os.replace(path, path + ".corrupt")
        return default


def atomic_write_json(path: str, data, indent: int | None = 1) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=indent, sort_keys=False, default=str)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
