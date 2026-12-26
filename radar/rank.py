"""Scoring. Every score is 0-100 with a breakdown so the site can show *why* something ranks high.

Jobs are ranked pay-first (global scale, normalised to INR LPA), then fit for a fresher,
role match (AI/ML > SWE/quant > data > infra), freshness, and whether you can take it from India.
"""
from __future__ import annotations

import math

from .comp import estimate, normalise_salary, tier_of_lpa
from .util import age_days, now_utc, parse_time

ROLE_WEIGHT = {"ai-ml": 1.0, "swe": 0.9, "quant": 0.9, "data": 0.7, "devops": 0.6, "security": 0.55, "qa": 0.4,
               "product": 0.3, "design": 0.2, "other": 0.1}
ELIG_WEIGHT = {"yes": 1.0, "relocation": 0.85, "maybe": 0.5, "abroad": 0.4, "no": 0.0}


def _pay_points(lpa_mid: float | None) -> float:
    """0..1. Log-scaled so 8 LPA -> ~0.35, 20 -> ~0.6, 50 -> ~0.85, 100+ -> 1."""
    if not lpa_mid or lpa_mid <= 0:
        return 0.0
    return max(0.0, min(1.0, math.log(lpa_mid / 3) / math.log(100 / 3)))


def _freshness(posted, first_seen) -> float:
    age = age_days(posted)
    if age is None:
        age = age_days(first_seen)
        if age is None:
            return 0.5
        age += 3  # unknown posting date: treat as a few days old
    for limit, pts in ((1, 1.0), (3, 0.85), (7, 0.65), (14, 0.45), (30, 0.25)):
        if age <= limit:
            return pts
    return 0.1


def job_comp(job, fx: dict, company: dict | None, stage: str = "") -> dict:
    posted = normalise_salary(job.salary, fx)
    if posted:
        if posted.get("is_stipend"):
            posted["note"] = "monthly stipend, annualised"
        posted["tier"] = tier_of_lpa(posted["lpa_high"])
        return posted
    cat = (company or {}).get("cat", "")
    return estimate(job.company_key, cat, job.title, fx, intern=job.employment_type == "intern", stage=stage,
                    countries=job.countries or (["US"] if job.eligible_india == "relocation" else None))


def pay_part(comp: dict | None, employment_type: str) -> float:
    """Points for the pay, 0..35."""
    comp, lpa_mid = comp or {}, None
    if comp.get("lpa_low") is not None:
        lpa_mid = (comp["lpa_low"] + comp["lpa_high"]) / 2
    pay = _pay_points(lpa_mid)
    if comp.get("is_stipend"):  # below the yearly scale, but Rs 30,000 a month still beats Rs 5,000
        pay = max(pay, min(0.2, lpa_mid / 6 * 0.2))
    if comp.get("source") != "posted":
        pay *= 0.85  # estimates count a bit less than posted numbers
    if employment_type == "intern" and comp.get("source") != "posted":
        pay *= 0.6
    if comp.get("period") == "hour" and employment_type in ("contract", "part-time", "freelance", ""):
        pay *= 0.6  # hourly contract gigs: "x 2000 h/yr" overstates what is usually part-time, short-term work
    return round(35 * pay, 1)


def refresh_pay(job: dict, fx: dict) -> None:
    """Pay of a stored job: what the link check read in the posting itself, else today's estimate (its board may not be
    read again for hours). A salary that came with the job stays. Safe to call repeatedly."""
    comp = job.get("comp") or {}
    if (comp.get("source") == "posted" and not comp.get("read")) or str(comp.get("source")).startswith("funding stage"):
        return
    new = normalise_salary((job.get("req") or {}).get("pay"), fx)
    if new:
        new["read"] = True  # may be read again later, and differently
        if new.get("is_stipend"):
            new["note"] = "monthly stipend, annualised"
        new["tier"] = tier_of_lpa(new["lpa_high"])
    else:
        new = estimate(job.get("company_key") or "", job.get("cat") or "", job.get("title") or "", fx, intern=job.get("employment_type") == "intern",
                       countries=job.get("countries") or (["US"] if job.get("eligible_india") == "relocation" else None))
    job["comp"] = new
    if job.get("score_parts"):
        job["score_parts"] = {**job["score_parts"], "pay": pay_part(new, job.get("employment_type") or "")}
        job["score"] = round(sum(job["score_parts"].values()), 1)


def score_job(job, signals: dict | None = None) -> None:
    signals = signals or {}
    parts = {
        "pay": pay_part(job.comp, job.employment_type),
        "fresher_fit": round(20 * (job.fresher_fit or 0), 1),
        "role": round(15 * ROLE_WEIGHT.get(job.role_family, 0.1), 1),
        "fresh": round(15 * _freshness(job.posted_at, job.first_seen), 1),
        "eligible": round(10 * ELIG_WEIGHT.get(job.eligible_india, 0.3), 1),
        "signal": 0.0,
    }
    sig = 0.0
    if signals.get("funded_recently"):
        sig += 3
    if signals.get("yc"):
        sig += 2
    if (job.extra or {}).get("deadline"):
        sig += 1
    parts["signal"] = min(5.0, sig)
    if (job.extra or {}).get("via") in ("internshala", "instahyre"):
        parts["host"] = -5.0  # job-board-hosted listing, mostly low-stipend: below the company's own careers page
    if (job.extra or {}).get("evergreen"):
        parts["stale"] = -15.0  # ATS posting older than a year: likely an evergreen talent pool
    job.score_parts = parts
    job.score = round(sum(parts.values()), 1)


ROUND_SMALL = {"pre-seed": 1.0, "seed": 1.0, "angel": 1.0, "pre-series-a": 0.95, "series-a": 0.85, "bridge": 0.7,
               "series-b": 0.55, "grant": 0.5, "venture-debt": 0.3, "debt": 0.25, "series-c": 0.3, "growth": 0.15}
STAGE_BAND = {"pre-seed": "<20", "seed": "<20", "angel": "<20", "pre-series-a": "20-50", "series-a": "20-50",
              "bridge": "20-50", "series-b": "50-100", "series-c": "100-250", "series-d": "250+", "growth": "250+"}


def headcount_band(n: int | None) -> str:
    if n is None:
        return ""
    return "<20" if n < 20 else "20-50" if n <= 50 else "50-100" if n <= 100 else "100-250" if n <= 250 else "250+"


def funding_is_small(ev, max_headcount: int = 100) -> bool:
    if ev.get("headcount"):
        return ev["headcount"] <= max_headcount
    band = ev.get("headcount_band") or STAGE_BAND.get(ev.get("round", ""), "")
    if band in ("<20", "20-50", "50-100"):
        return True
    amt = ev.get("amount_usd")
    return bool(amt and amt <= 25_000_000)


def score_funding(ev: dict) -> None:
    small = ROUND_SMALL.get(ev.get("round", ""), 0.5 if not ev.get("amount_usd") else
                            (0.9 if ev["amount_usd"] <= 5e6 else 0.7 if ev["amount_usd"] <= 25e6 else 0.3))
    if ev.get("headcount"):
        small = max(small, 1.0 if ev["headcount"] <= 50 else 0.8 if ev["headcount"] <= 100 else 0.2)
    sectors = ev.get("sectors") or []
    sector = 1.0 if "ai" in sectors else 0.8 if ev.get("is_tech") else 0.2
    age = age_days(ev.get("published_at") or ev.get("first_seen"))
    fresh = 1.0 if age is None or age <= 1 else 0.8 if age <= 3 else 0.6 if age <= 7 else 0.35 if age <= 30 else 0.1
    region = {"india": 1.0, "us": 0.9, "uk": 0.85, "europe": 0.85, "canada": 0.75, "global": 0.6}.get(ev.get("region", ""), 0.6)
    status = 1.0 if ev.get("status") == "raised" else 0.8
    hiring = 1.0 if (ev.get("careers") or {}).get("open_roles") else 0.4
    parts = {"small_team": round(30 * small, 1), "ai_tech": round(25 * sector, 1), "fresh": round(20 * fresh, 1),
             "region": round(10 * region, 1), "hiring": round(10 * hiring, 1), "confirmed": round(5 * status, 1)}
    ev["score_parts"] = parts
    ev["score"] = round(sum(parts.values()), 1)


def score_event(ev: dict) -> None:
    pri = {"P1": 60, "P2": 45, "P3": 30}.get(ev.get("priority", ""), 15)
    close = ev.get("registration_close") or ev.get("end") or ev.get("start")
    left = days_until(close)
    soon = 0.0
    if left is not None and left >= 0:
        days_left = left
        soon = 25 if days_left <= 7 else 20 if days_left <= 21 else 12 if days_left <= 60 else 6
    cat = 15 if ev.get("category") in ("ai-ml", "dev") else 8
    ev["score"] = pri + soon + cat


def days_until(value) -> float | None:
    dt = parse_time(value)
    if not dt:
        return None
    return (dt - now_utc()).total_seconds() / 86400.0
