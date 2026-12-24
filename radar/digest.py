"""Daily apply digest: the N best jobs to apply to today, sent once a day around 08:00 IST.

Instant alerts tell you what is NEW; the digest tells you what is BEST and still worth your time: open (not closed
by the liveness check), fresher-eligible, reachable from India, ranked by score with pay counted again on top,
closing deadlines pulled forward, and never a job you were already sent in a digest during the last week.
Items come out in the alert shape notify.describe() renders ({**job, "_kind": "job"}).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import evidence
from .classify import TECH_FAMILIES
from .rank import _pay_points
from .util import iso, parse_time

IST = timezone(timedelta(hours=5, minutes=30))
NO_REPEAT = timedelta(days=7)
SEND_WINDOW_IST = (8, 10)        # [start, end) hour: the 08:00 run sends; a missed or failed one retries until 10:00
MIN_FIT = 0.8
ELIGIBLE = ("yes", "relocation", "maybe")
MAX_PER_COMPANY = 2
MAX_AGE_DAYS = 45                # older postings are mostly filled even when the page is still up


def _lpa_mid(job: dict) -> float | None:
    comp = job.get("comp") or {}
    lo, hi = comp.get("lpa_low"), comp.get("lpa_high")
    if lo is None and hi is None:
        return None
    lo = lo if lo is not None else hi
    hi = hi if hi is not None else lo
    return (lo + hi) / 2


def _deadline(job: dict):
    return parse_time((job.get("extra") or {}).get("deadline") or job.get("deadline"))


def digest_score(job: dict, now: datetime) -> float:
    """Job score (already pay-first) + pay again (posted pay counts fully, estimates 70%) + deadline urgency + a small
    bonus when the liveness check saw the posting open + freshness; old postings sink."""
    s = float(job.get("score") or 0)
    pay = _pay_points(_lpa_mid(job))
    if (job.get("comp") or {}).get("source") != "posted":
        pay *= 0.7
    s += 30 * pay
    dl = _deadline(job)
    if dl:
        days = (dl - now).total_seconds() / 86400
        if 0 <= days <= 2:
            s += 15
        elif days <= 7:
            s += 10
        elif days <= 14:
            s += 4
    live = job.get("live") or {}
    if live.get("status") == "open":
        s += 6 if live.get("via") == "api" else 3
    posted = parse_time(job.get("posted_at")) or parse_time(job.get("first_seen"))
    if posted:
        age = (now - posted).total_seconds() / 86400
        s += 5 if age <= 3 else 2 if age <= 7 else 0
        if age > 30:
            s -= 8
    return round(s, 1)


def eligible(job: dict, now: datetime, history: dict | None = None) -> bool:
    if job.get("closed_at") or (job.get("live") or {}).get("status") == "closed":
        return False
    if (job.get("fresher_fit") or 0) < MIN_FIT or job.get("role_family") not in TECH_FAMILIES:
        return False
    if job.get("eligible_india") not in ELIGIBLE or not evidence.confirmed(job):
        return False  # the daily list holds only roles whose level the company's own words back up
    ex = job.get("extra") or {}
    if ex.get("evergreen"):
        return False
    dl = _deadline(job)
    if dl and dl < now:
        return False
    posted = parse_time(job.get("posted_at"))
    if posted and (now - posted).days > MAX_AGE_DAYS:
        return False
    if not (job.get("url") or job.get("apply_url")):
        return False
    if history:
        for key in (job.get("id"), job.get("dkey")):
            at = parse_time(history.get(key)) if key else None
            if at and now - at < NO_REPEAT:
                return False
    return True


def build_digest(state_jobs: dict, now: datetime, n: int = 15, history: dict | None = None) -> list[dict]:
    """Top `n` jobs to apply to today, best first, at most MAX_PER_COMPANY per company, as alert items.
    `history` is state["digest"]["sent"] ({job id or dkey: iso time it was sent})."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    ranked = sorted(((digest_score(j, now), j) for j in state_jobs.values() if eligible(j, now, history)),
                    key=lambda x: (-x[0], -(x[1].get("score") or 0), x[1].get("id") or ""))
    out, per_co = [], {}
    for ds, j in ranked:
        co = j.get("company_key") or (j.get("company") or "").lower()
        if per_co.get(co, 0) >= MAX_PER_COMPANY:
            continue
        per_co[co] = per_co.get(co, 0) + 1
        out.append({**j, "_kind": "job", "digest_score": ds})
        if len(out) >= n:
            break
    return out


def _ist(now) -> datetime:
    if now.tzinfo is None:
        return now.replace(tzinfo=IST)
    return now.astimezone(IST)


def should_send_digest(state: dict, now_ist: datetime) -> bool:
    """True once per IST day, inside SEND_WINDOW_IST, until mark_sent() records today's digest."""
    now_ist = _ist(now_ist)
    start, end = SEND_WINDOW_IST
    if not start <= now_ist.hour < end:
        return False
    last = parse_time(((state.get("digest") or {}).get("last_sent")))
    return not last or _ist(last).date() != now_ist.date()


def mark_sent(state: dict, items: list[dict], now: datetime) -> None:
    """Record a delivered digest: last_sent + every item's id/dkey (pruned after NO_REPEAT)."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    d = state.setdefault("digest", {})
    sent = d.setdefault("sent", {})
    stamp = iso(now)
    for it in items:
        for key in (it.get("id"), it.get("dkey")):
            if key:
                sent[key] = stamp
    d["last_sent"] = stamp
    cutoff = now - NO_REPEAT - timedelta(days=1)
    d["sent"] = {k: v for k, v in sent.items() if (parse_time(v) or now) >= cutoff}


def subject(items: list[dict]) -> str:
    if not items:
        return "Job Radar: no new jobs to apply to today"
    top = items[0]
    return f"Top {len(items)} jobs to apply today: {top.get('company')} — {top.get('title')}"[:180]
