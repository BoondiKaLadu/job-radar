"""One radar run: fetch -> classify -> rank -> merge with history -> alert on what's new -> write site data.

Modes
  fast : funding news, job boards with APIs (Unstop, remote boards, HN), hackathons  (~1-3 min; run every 30 min)
  full : fast + every company career page (ATS) + YC directory                       (~10-20 min; run every 3 h)
"""
from __future__ import annotations

import logging
import os
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit

import yaml

from . import aifin, ats, boards, digest, evidence, liveness, notify, rank, registry, sources
from .classify import (TECH_FAMILIES, classify_job, detect_countries, eligible_for_india, may_be_tech, remote_info, seniority_detail,
                       role_family)
from .config import ROOT, secret
from .contacts import cold_email, hunter_domain, job_links, people
from .http import Http
from .models import Event, FundingEvent, Job
from .util import age_days, atomic_write_json, company_key, iso, load_json, norm_text, now_utc, parse_time, stable_id

log = logging.getLogger("radar")

DATA = os.path.join(ROOT, "data")
SITE_DATA = os.path.join(ROOT, "site", "data")
STATE_PATH = os.path.join(DATA, "state.json")
PRIVATE_PATH = os.path.join(DATA, "private")  # gitignored: hunter contacts, alert log
CONTACTS_PATH = os.path.join(PRIVATE_PATH, "contacts.json")  # Hunter results by domain; never copied to site/

SEASON = {"winter": 0, "spring": 1, "summer": 2, "fall": 3, "autumn": 3}


# ------------------------------------------------------------------ helpers

def _safe(name: str, fn, health: dict, *a, **kw):
    t = time.time()
    try:
        res = fn(*a, **kw)
        n = len(res[0]) if isinstance(res, tuple) else len(res)
        health[name] = f"ok ({n}) {time.time() - t:.0f}s"
        return res
    except Exception as exc:  # noqa: BLE001
        health[name] = f"error: {str(exc)[:160]}"
        log.warning("%s failed: %s", name, exc)
        return None


def _batch_order(batch: str) -> tuple:
    m = re.match(r"(winter|spring|summer|fall|autumn)\s+(\d{4})", (batch or "").lower())
    if m:
        return int(m.group(2)), SEASON[m.group(1)]
    m = re.match(r"([wsfx])(\d{2})$", (batch or "").lower())
    if m:
        return 2000 + int(m.group(2)), {"w": 0, "x": 1, "s": 2, "f": 3}[m.group(1)]
    return (0, 0)


def _in_quiet_hours(cfg: dict) -> bool:
    q = cfg["alerts"].get("quiet_hours_ist") or []
    if len(q) != 2:
        return False
    h = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).hour
    a, b = q
    return a <= h < b if a < b else (h >= a or h < b)


# -------------------------------------------------------------------- state

def load_state() -> dict:
    st = load_json(STATE_PATH, None) or {}
    st.setdefault("jobs", {})
    st.setdefault("funding", {})
    st.setdefault("events", {})
    st.setdefault("notified", {})
    st.setdefault("runs", 0)
    st.setdefault("hunter_month", {})
    return st


def _merge(store: dict, rec: dict, now: str) -> bool:
    """Insert or refresh a record. Returns True when it's new."""
    old = store.get(rec["id"])
    if old:
        merged = dict(old)
        for k, v in rec.items():
            if v not in (None, "", [], {}) or k not in old:
                merged[k] = v
        merged["first_seen"] = old.get("first_seen") or now
        merged["last_seen"] = now
        merged["closed_at"] = None
        store[rec["id"]] = merged
        return False
    rec["first_seen"] = rec.get("first_seen") or now
    rec["last_seen"] = now
    store[rec["id"]] = rec
    return True


# ------------------------------------------------- cross-source duplicates
# The same posting arrives from its ATS board and from aggregators (Simplify, SpeedyApply, FresherFlow, ...). It is
# one job: one row on the site, one alert. Match on company + title (dkey) or on the canonical posting URL.

_TRACKING = {"ref", "refs", "referrer", "ref_src", "source", "src", "gh_src", "lever-source", "lever-origin", "lever-via",
             "trk", "trackingid", "_gl", "mc_cid", "mc_eid", "campaign", "medium", "s", "workplacetype"}
_EMPTY = (None, "", [], {})


def _title_key(title) -> str:
    return re.sub(r"[^a-z0-9]+", " ", norm_text(title)).strip()


def _dkey(x: dict) -> str:
    return f"{x.get('company_key') or company_key(x.get('company') or '')}|{_title_key(x.get('title'))}"


def canon_url(url) -> str:
    """host+path lower-cased, tracking params dropped, id params (gh_jid, ...) kept. '' for a bare home page."""
    if not url or "://" not in str(url):
        return ""
    try:
        p = urlsplit(str(url).strip())
    except ValueError:
        return ""
    host = p.netloc.lower().split("@")[-1].split(":")[0]
    host = host[4:] if host.startswith("www.") else host
    path = p.path.lower().rstrip("/")
    q = sorted((k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith(("utm_", "hsa_"))
               and k.lower() not in _TRACKING and not k.lower().endswith("clid"))
    if not host or (not path and not q):
        return ""
    return host + path + ("?" + urlencode(q) if q else "")


def _countries_ok(a: dict, b: dict) -> bool:
    """Two rows can be the same posting unless both name countries and none overlap (e.g. one role, US and CA reqs)."""
    ca, cb = set(a.get("countries") or []), set(b.get("countries") or [])
    return not ca or not cb or bool(ca & cb)


def _similar_title(a, b) -> bool:
    ta, tb = set(_title_key(a).split()), set(_title_key(b).split())
    return bool(ta and tb) and (ta == tb or len(ta & tb) / len(ta | tb) >= 0.7)


def _is_ats(x: dict) -> bool:
    return x.get("source") in ats.ADAPTERS


def _absorb(base: dict, other: dict) -> dict:
    """Fold duplicate `other` into `base`. base keeps its id/first_seen; the ATS copy's link and source win;
    countries/emails are merged and the higher score is kept."""
    out = dict(base)
    for k, v in other.items():
        if k != "closed_at" and out.get(k) in _EMPTY and v not in _EMPTY:
            out[k] = v
    if _is_ats(other) and not _is_ats(base):
        for k in ("source", "source_id", "url", "apply_url"):
            out[k] = other.get(k) or out.get(k)
        bx, ox = dict(base.get("extra") or {}), other.get("extra") or {}
        if ox.get("board"):
            bx["board"] = ox["board"]
        out["extra"] = bx
    out["countries"] = list(dict.fromkeys((base.get("countries") or []) + (other.get("countries") or [])))
    out["emails"] = list(dict.fromkeys((base.get("emails") or []) + (other.get("emails") or [])))
    if (other.get("score") or 0) > (out.get("score") or 0):
        out["score"], out["score_parts"] = other["score"], other.get("score_parts") or {}
    if (other.get("last_seen") or "") > (out.get("last_seen") or ""):
        out["last_seen"] = other["last_seen"]
    return out


def _combine(a: dict, b: dict) -> dict:
    """Same posting seen twice in one run: build on the ATS copy (else the better-scored one)."""
    if (_is_ats(b) and not _is_ats(a)) or (_is_ats(a) == _is_ats(b) and (b.get("score") or 0) > (a.get("score") or 0)):
        a, b = b, a
    return _absorb(a, b)


def _new_index() -> dict:
    return {"dkey": defaultdict(list), "url": defaultdict(list)}


def _index_add(idx: dict, rec: dict) -> None:
    idx["dkey"][rec.get("dkey") or _dkey(rec)].append(rec["id"])
    for u in {canon_url(rec.get("url")), canon_url(rec.get("apply_url")), canon_url(rec.get("official_url"))} - {""}:
        idx["url"][u].append(rec["id"])


def _find_dup(idx: dict, store: dict, d: dict) -> str | None:
    """id of an open stored job that is the same posting as `d` (under another id), else None."""
    for jid in idx["dkey"].get(d.get("dkey") or _dkey(d), []):
        r = store.get(jid)
        if r and jid != d["id"] and not r.get("closed_at") and _countries_ok(r, d):
            return jid
    for u in {canon_url(d.get("url")), canon_url(d.get("apply_url"))} - {""}:
        for jid in idx["url"].get(u, []):
            r = store.get(jid)
            if r and jid != d["id"] and not r.get("closed_at") and _similar_title(r.get("title"), d.get("title")):
                return jid
    return None


def _dedupe_state_jobs(state: dict) -> int:
    """Fold duplicate open jobs already in state into the oldest copy (keeps its id, first_seen and alert status)."""
    store, notified = state["jobs"], state["notified"]
    idx, removed = _new_index(), 0
    for rec in sorted([r for r in store.values() if not r.get("closed_at")], key=lambda r: r.get("first_seen") or ""):
        rec["dkey"] = rec.get("dkey") or _dkey(rec)
        keep_id = _find_dup(idx, store, rec)
        if not keep_id:
            _index_add(idx, rec)
            continue
        merged = _absorb(store[keep_id], rec)
        store[keep_id] = merged
        if rec["id"] in notified or rec["dkey"] in notified:
            stamp = notified.get(rec["id"]) or notified.get(rec["dkey"])
            notified.setdefault(keep_id, stamp)
            notified.setdefault(merged["dkey"], stamp)
        del store[rec["id"]]
        _index_add(idx, merged)
        removed += 1
    for r in store.values():  # records alerted before dkeys existed
        if r["id"] in notified and r.get("dkey") and r["dkey"] not in notified:
            notified[r["dkey"]] = notified[r["id"]]
        if r["id"] in notified and _req_key(r):
            notified.setdefault(_req_key(r), notified[r["id"]])
    if removed:
        log.info("state: folded %d duplicate jobs", removed)
    return removed


def merge_jobs(state: dict, jobs: list[dict], now: str) -> list[dict]:
    """Merge this run's processed jobs into state; returns the records that are new. A job already stored under
    another id (other source, same company+title or same posting URL) refreshes that record instead, so its id,
    first_seen and alert status survive, and an aggregator copy never replaces the ATS link."""
    store = state["jobs"]
    _dedupe_state_jobs(state)
    idx = _new_index()
    for r in store.values():
        if not r.get("closed_at"):
            _index_add(idx, r)
    new_jobs = []
    for d in jobs:
        d["dkey"] = d.get("dkey") or _dkey(d)
        tid = d["id"] if d["id"] in store else _find_dup(idx, store, d)
        if tid and (tid != d["id"] or (_is_ats(store[tid]) and not _is_ats(d))):
            m = _absorb(d, store[tid])
            m.update(id=tid, score=d.get("score", 0.0), score_parts=d.get("score_parts") or {})
            d = m
        if _merge(store, d, now):
            new_jobs.append(store[d["id"]])
        _index_add(idx, store[d["id"]])
    return new_jobs


SAME_ROLE_DAYS = 3  # the same company + title under another id within this time is the same posting from another source


def _req_key(x: dict) -> str:
    """company|title + the requisition number in the link: the same posting even when a list swaps its links."""
    nums = [n for n in re.findall(r"\d{4,}", canon_url(x.get("url"))) if not re.fullmatch(r"20[23]\d", n)]
    return f"req:{x['dkey']}|{nums[-1]}" if nums and x.get("dkey") else ""


def _was_notified(state: dict, x: dict) -> bool:
    """Already alerted: this very record, or its twin from another source (same company and title, same country, within
    a few days). The same title weeks later, or in another country, is a new opening and gets its own alert."""
    n = state["notified"]
    if x.get("id") in n or _req_key(x) in n:
        return True
    dk = x.get("dkey")
    if not dk or dk not in n or (age_days(n[dk]) or 0) > SAME_ROLE_DAYS:
        return False
    told = (state.get("notified_countries") or {}).get(dk)
    same = not told or not x.get("countries") or bool(set(told) & set(x["countries"]))
    if same and x.get("id"):
        n[x["id"]] = n[dk]  # settle the twin now, or it would alert once the window ends
    return same


def _mark_notified(state: dict, x: dict, now: str) -> None:
    state["notified"][x["id"]] = now
    dk = x.get("dkey")
    if dk:
        told = state.setdefault("notified_countries", {})
        seen = told.get(dk, []) if (age_days(state["notified"].get(dk)) or 99) <= SAME_ROLE_DAYS else []
        told[dk] = sorted(set(seen) | set(x.get("countries") or []))
        state["notified"][dk] = now
        if _req_key(x):
            state["notified"][_req_key(x)] = now


# --------------------------------------------------------------- collection

def fresher_keep(cfg: dict):
    """The fresher-only gate for classified jobs: a tech role, positive evidence that someone with NO work experience may
    apply (classify.seniority_detail), and reachable from India (India-based, remote-friendly, or visa/relocation offered)."""
    jcfg = cfg["jobs"]
    fams = set(jcfg.get("families") or TECH_FAMILIES)
    elig = set(jcfg.get("eligibility") or [])
    gate = jcfg.get("min_fresher_fit", 0.8)

    def keep(j) -> bool:
        return j.role_family in fams and j.fresher_fit >= gate and (not elig or j.eligible_india in elig or j.eligible_india == "abroad")

    return keep


def collect_jobs(http: Http, cfg: dict, mode: str, boards_reg: dict, health: dict, stats: dict) -> tuple[list[Job], dict, set]:
    """Feeds/APIs from the source registry + the due company job boards.
    Full runs: when env RADAR_SHARDS_DIR holds shard-*.json files from `radar boards-shard` (parallel CI runners), the
    boards they covered come from those files instead of being fetched here (boards.apply_shards); no files, the
    usual single-runner scan. Fast runs never use shards.
    Returns (jobs, {company_key: open_roles}, {board keys fetched OK or newly dead this run})."""
    feed_jobs, _ = registry.collect("jobs", http, cfg, mode, health, stats)
    board_jobs, per_company, fetched_boards = [], {}, set()
    if cfg["sources"].get("ats", True):
        new_budget = int(os.environ.get("RADAR_NEW_BOARDS", 1500))
        shards = boards.load_shards(os.environ.get("RADAR_SHARDS_DIR", "")) if mode == "full" else []
        if shards:
            board_jobs, per_company, fetched_boards = boards.apply_shards(
                http, boards_reg, shards, fresher_keep(cfg), health, stats, new_budget=new_budget)
        else:
            board_jobs, per_company, fetched_boards = boards.fetch_due(
                http, boards_reg, mode, fresher_keep(cfg), health, stats, new_budget=new_budget)
    return list(feed_jobs) + board_jobs, per_company, fetched_boards


def collect_events(http: Http, cfg: dict, mode: str, health: dict, stats: dict) -> list[Event]:
    out, _ = registry.collect("events", http, cfg, mode, health, stats)
    out = list(out)
    out.extend(curated_events())
    return out


def curated_events() -> list[Event]:
    path = os.path.join(DATA, "events_curated.yaml")
    if not os.path.exists(path):
        return []
    out = []
    try:
        rows = yaml.safe_load(open(path, encoding="utf-8")) or []
    except yaml.YAMLError as exc:
        log.error("events_curated.yaml has a syntax error, skipping it: %s", exc)
        return []
    for row in rows:
        until = parse_time(str(row["until"])) if row.get("until") else None
        if until and until < now_utc():
            continue  # a card about one edition (GATE 2027) leaves the site when that edition is over
        ev = Event.from_dict({**row, "source": "curated"})
        ev.id = stable_id("curated", ev.name)
        out.append(ev)
    return out


# ------------------------------------------------------------------ process

def process_jobs(jobs: list[Job], cfg: dict, fx: dict, companies_by_key: dict, signals: dict) -> list[dict]:
    keep = fresher_keep(cfg)
    max_age = cfg["jobs"].get("max_post_age_days", 120)
    groups: dict[str, list[dict]] = {}
    for j in jobs:
        if not j.title or not j.url:
            continue
        j.company_key = j.company_key or company_key(j.company)
        j.id = j.id or stable_id(j.source, j.source_id or j.url)
        classify_job(j)
        if not keep(j):
            continue
        posted = parse_time(j.posted_at)  # one format everywhere: sources send epochs, "GMT+0530", "3 days ago", ...
        j.posted_at = iso(posted) if posted and posted < now_utc() + timedelta(days=1) else None
        age = age_days(j.posted_at)
        if age is not None and j.source not in ats.ADAPTERS and age > max_age:
            continue  # aggregators keep listing roles long after they close
        if age is not None and j.source in ats.ADAPTERS and age > 365:
            j.extra["evergreen"] = True  # still on the board after a year: talent pool, ranked down, never alerted
        co = companies_by_key.get(j.company_key)
        if co and j.source not in ats.ADAPTERS and not same_company(j.company, co["name"]):
            co = None  # e.g. "Confluent Solutions" is not Confluent
        j.comp = rank.job_comp(j, fx, co)
        rank.score_job(j, signals.get(j.company_key))
        d = j.to_dict()
        d["snippet"] = (j.description or "")[:300]
        d["fresher_why"] = j.extra.get("fresher_why", "")
        d.pop("description", None)
        d["cat"] = (companies_by_key.get(j.company_key) or {}).get("cat") or j.extra.get("cat", "")
        d["dkey"] = _dkey(d)
        rows = groups.setdefault(d["dkey"], [])
        for i, r in enumerate(rows):
            if _countries_ok(r, d):
                rows[i] = _combine(r, d)
                break
        else:
            rows.append(d)
    return [d for rows in groups.values() for d in rows]


def process_funding(events: list[FundingEvent], cfg: dict, yc_by_key: dict, companies_by_key: dict) -> list[dict]:
    tech_only = cfg["alerts"].get("funding_tech_only", True)
    merged: dict[str, dict] = {}
    for ev in events:
        if not ev.company or len(ev.company) < 2:
            continue
        d = ev.to_dict()
        key = ev.company_key
        if key in merged:
            m = merged[key]
            if all(s.get("url") != ev.url for s in m["sources"]) and m["url"] != ev.url:
                m["sources"].append({"name": ev.source, "url": ev.url, "headline": ev.headline})
            for f in ("round", "amount_text", "amount_usd", "headcount", "country"):
                if not m.get(f) and d.get(f):
                    m[f] = d[f]
            m["investors"] = list(dict.fromkeys(m["investors"] + d["investors"]))[:6]
            m["sectors"] = list(dict.fromkeys(m["sectors"] + d["sectors"]))
            m["is_tech"] = m["is_tech"] or d["is_tech"]
            if m.get("region") in ("", "global") and d.get("region") not in ("", "global"):
                m["region"] = d["region"]
            continue
        d["sources"] = []
        merged[key] = d
    out = []
    for key, d in merged.items():
        if tech_only and not d.get("is_tech") and key not in yc_by_key:
            continue
        yc = yc_by_key.get(key)
        if yc:
            d["yc"] = {k: yc.get(k) for k in ("batch", "url", "jobs_url", "team_size", "hiring")}
            if yc.get("team_size") and not d.get("headcount"):
                d["headcount"], d["headcount_source"] = yc["team_size"], "yc"
            d["domain"] = d.get("domain") or _host(yc.get("website"))
        co = companies_by_key.get(key)
        if co and co.get("ats"):
            d["careers"] = {"ats": co["ats"], "slug": co["slug"], "url": co.get("careers_url") or _board_url(co["ats"], co["slug"]),
                            "open_roles": co.get("open_roles", 0), "early_roles": co.get("early_roles", 0)}
            d["domain"] = d.get("domain") or co.get("domain", "")
        d["headcount_band"] = rank.headcount_band(d.get("headcount")) or rank.STAGE_BAND.get(d.get("round", ""), "")
        if not d.get("headcount") and d["headcount_band"]:
            d["headcount_source"] = "stage-estimate"
        d["small"] = rank.funding_is_small(d, cfg["alerts"].get("funding_max_headcount", 100))
        d["id"] = stable_id("funding", key)
        rank.score_funding(d)  # alerts are ordered by it
        out.append(d)
    return out


_LEGAL = re.compile(r"\b(inc|llc|ltd|limited|pvt|private|corp|corporation|co|gmbh|plc|pte|pty|bv|ag|sa|sas|"
                    r"software|technologies|technology|tech|india|labs?|ai|hq|io|\.com)\b\.?", re.I)


def same_company(a: str, b: str) -> bool:
    """Stricter than company_key: only legal suffixes and a few harmless words may differ."""
    f = lambda s: re.sub(r"[^a-z0-9]", "", _LEGAL.sub(" ", norm_text(re.sub(r"\(.*?\)", " ", s or ""))))
    return bool(f(a)) and f(a) == f(b)


def _host(url: str | None) -> str:
    from .util import domain_of
    return domain_of(url or "")


def _board_url(ats_name: str, slug: str) -> str:
    if ats_name in ("workday", "workday-early"):
        tenant, wd, site = (slug.split("|") + ["", ""])[:3]
        return f"https://{tenant}.{wd}.myworkdayjobs.com/{site}"
    try:
        from .ats_more import BOARD_URL as _more
    except Exception:  # noqa: BLE001
        _more = {}
    if ats_name in _more:
        return _more[ats_name].format(slug=slug)
    return {
        "greenhouse": f"https://job-boards.greenhouse.io/{slug}", "lever": f"https://jobs.lever.co/{slug}",
        "ashby": f"https://jobs.ashbyhq.com/{slug}", "workable": f"https://apply.workable.com/{slug}",
        "smartrecruiters": f"https://careers.smartrecruiters.com/{slug}", "recruitee": f"https://{slug}.recruitee.com",
    }.get(ats_name, "")


def enrich_new_funding(http: Http, fresh: list[dict], cap: int = 20) -> None:
    """For newly seen small funded startups with no known careers page, try to find their job board."""
    n = 0
    for d in fresh:
        if n >= cap or d.get("careers") or not d.get("small"):
            continue
        n += 1
        name = re.sub(r"\(.*?\)", "", d["company"]).strip().lower()
        slugs = [x for x in dict.fromkeys([(d.get("domain") or "").split(".")[0], re.sub(r"[^a-z0-9]", "", name),
                                             re.sub(r"[^a-z0-9]+", "-", name).strip("-")]) if len(x) >= 4]
        for slug in slugs:
            for name in ("ashby", "greenhouse", "lever", "workable"):
                try:
                    jobs = ats.ADAPTERS[name](http, slug, d["company"])
                except Exception:  # noqa: BLE001
                    continue
                for j in jobs:
                    classify_job(j)
                d["careers"] = {"ats": name, "slug": slug, "url": _board_url(name, slug), "open_roles": len(jobs),
                                "early_roles": sum(1 for j in jobs if j.fresher_fit >= 0.8),
                                "match": "name guess - check it is the same company",
                                "roles": [{"title": j.title, "url": j.url, "location": j.location} for j in jobs[:8]]}
                break
            if d.get("careers"):
                break


def process_events(events: list[Event]) -> list[dict]:
    seen: dict[str, dict] = {}
    for ev in events:
        d = ev.to_dict()
        close = d.get("registration_close") or d.get("end")
        left = rank.days_until(close)
        if left is not None and left < -1 and d.get("status") != "expected":
            continue
        rank.score_event(d)
        k = norm_text(re.sub(r"\b(20\d\d|season \d+)\b", "", d["name"] or ""))[:60]
        if k in seen and seen[k]["score"] >= d["score"]:
            continue
        seen[k] = d
    return list(seen.values())


# --------------------------------------------------------------------- run

def run(cfg: dict, mode: str = "full", notify_enabled: bool = True, site_url: str = "") -> dict:
    t0 = time.time()
    http = boards.make_http()
    health: dict = {}
    stats: dict = {}
    now = iso(now_utc())
    os.makedirs(SITE_DATA, exist_ok=True)
    os.makedirs(PRIVATE_PATH, exist_ok=True)
    state = load_state()
    first_run = state["runs"] == 0
    fx = sources.fx_rates(http)

    companies = load_json(os.path.join(DATA, "companies.json"), []) or []
    companies_by_key = {c["key"]: c for c in companies}
    boards_reg = boards.load()
    boards.sync(boards_reg, companies, boards.extra_boards())

    # YC directory: daily is enough; reuse the cached copy in fast mode
    yc_cache = os.path.join(DATA, "yc_cache.json")
    yc = load_json(yc_cache, None)
    if cfg["sources"].get("yc") and (mode == "full" or not yc):
        fresh_yc = _safe("YC directory (yc-oss)", sources.yc_companies, health, http)
        if fresh_yc:
            yc = fresh_yc
            atomic_write_json(yc_cache, yc, indent=None)
    yc = yc or []
    yc_by_key = {c["key"]: c for c in yc}

    # Funding first: it feeds job signals
    funding_raw, fhealth = registry.collect("funding", http, cfg, mode, health, stats, fx=fx)
    funding = process_funding(funding_raw, cfg, yc_by_key, companies_by_key)

    new_funding = []
    for d in funding:
        if _merge(state["funding"], d, now):
            new_funding.append(state["funding"][d["id"]])
    enrich_new_funding(http, [f for f in new_funding if not first_run] or new_funding[:10])

    # find job boards of startups we only know by name (YC in full runs, anything newly funded every run)
    if cfg["sources"].get("ats", True):
        if mode == "full":
            boards.discover(http, boards_reg, boards.yc_candidates(yc), "yc", budget=int(os.environ.get("RADAR_DISCOVER_BUDGET", 250)))
        funded = [{"name": f["company"], "key": f["company_key"], "domain": f.get("domain", ""), "cat": ""}
                  for f in state["funding"].values() if f.get("small")]
        boards.discover(http, boards_reg, funded, "funding", budget=40)
        boards.discover(http, boards_reg, [{"name": c["name"], "key": k, "domain": c.get("domain", ""), "cat": ""} for k, c in aifin.companies().items() if not c.get("slug")],
                        "aifin", budget=150 if mode == "full" else 40)
    for b in boards_reg.values():
        if b.get("status") == "live":
            companies_by_key.setdefault(b["company_key"], {"name": b["name"], "key": b["company_key"], "cat": b.get("cat", ""),
                                                           "domain": b.get("domain", ""), "ats": b["ats"], "slug": b["slug"]})

    signals: dict = {}
    for d in state["funding"].values():
        if (age_days(d.get("published_at") or d.get("first_seen")) or 0) <= 60:
            signals.setdefault(d["company_key"], {})["funded_recently"] = True
    for k, c in yc_by_key.items():
        signals.setdefault(k, {})["yc"] = True

    raw_jobs, per_company, fetched_boards = collect_jobs(http, cfg, mode, boards_reg, health, stats)
    jobs = process_jobs(raw_jobs, cfg, fx, companies_by_key, signals)
    gate = cfg["jobs"].get("min_fresher_fit", 0.8)
    fams = set(cfg["jobs"].get("families") or TECH_FAMILIES)
    def _fam_ok(j: dict) -> bool:
        if role_family(j.get("title", ""), j.get("department", ""), j.get("snippet", "")) in fams:
            return True
        if len(j.get("snippet") or "") < 300:
            return False  # the snippet was the whole description, and it does not say software
        # else: a vague title keeps the family its full description gave it (state doesn't keep that text)
        return j.get("role_family") in fams and may_be_tech(j.get("title", ""), j.get("department", ""))

    def _title_ok(j: dict) -> bool:  # senior, "2-4 years" or PhD-only by its title alone
        return seniority_detail(j.get("title") or "", "", j.get("employment_type") or "", "")[1] >= 0.5

    for jid in [i for i, j in state["jobs"].items() if (j.get("fresher_fit") or 0) < gate or not _fam_ok(j) or not _title_ok(j)]:
        del state["jobs"][jid]  # stored under an older, looser rule: not provably open to freshers / not a tech role
    elig = set(cfg["jobs"].get("eligibility") or [])
    for jid, j in list(state["jobs"].items()):  # re-check reachability from India with the current rules
        rem, scope = remote_info(j.get("location", ""))
        ctry = j.get("countries") or detect_countries(j.get("location", ""))
        if scope in ("", "unspecified") and j.get("remote_scope") in ("worldwide", "apac") and not ctry:
            scope = j["remote_scope"]  # the source said so; the location text alone does not
        if j.get("posted_at") and not isinstance(j["posted_at"], str):
            j["posted_at"] = iso(parse_time(j["posted_at"])) if parse_time(j["posted_at"]) else None
        j["remote"], j["remote_scope"] = rem or j.get("remote", ""), scope
        j["eligible_india"] = eligible_for_india(ctry, j["remote"], scope, bool(j.get("visa_sponsorship")))
        if aifin.member(j.get("company_key"), j.get("company_domain") or ""):
            j.setdefault("extra", {}).setdefault("aifin", aifin.member(j["company_key"])["what"] or "AI + finance")
        if j["eligible_india"] == "no" and (j.get("extra") or {}).get("aifin"):
            j["eligible_india"] = "abroad"
        if elig and j["eligible_india"] not in elig and j["eligible_india"] != "abroad":
            del state["jobs"][jid]
    dead = state.setdefault("dead_jobs", {})  # confirmed-closed links: an aggregator must not re-add them
    liveness.forget_rule_tombstones(state)
    refuted = state.setdefault("refuted_roles", {})  # company|title whose own posting asked for experience after all
    jobs = [d for d in jobs if not liveness.is_dead(d, dead) and not evidence.is_refuted(d, refuted)]
    new_jobs = merge_jobs(state, jobs, now)
    boards.update_yield(boards_reg, jobs)
    yields = {}
    raw_by, kept_by, new_by = (Counter(j.source for j in raw_jobs), Counter(d["source"] for d in jobs),
                               Counter(j["source"] for j in new_jobs))
    for src in set(raw_by) | set(kept_by):
        yields[src] = {"fetched": raw_by.get(src, 0), "kept": kept_by.get(src, 0), "new": new_by.get(src, 0)}

    events = process_events(collect_events(http, cfg, mode, health, stats))
    new_events = []
    for d in events:
        if _merge(state["events"], d, now):
            new_events.append(state["events"][d["id"]])

    _expire(state, cfg, mode, set(per_company), now, fetched_boards)

    # ----------------------------------------------- is the posting still open, and does the company itself take freshers?
    try:
        lt = time.time()
        budget = int(os.environ.get("RADAR_LIVENESS_BUDGET", 300 if mode == "full" else 120))
        live = liveness.check_jobs(http, list(state["jobs"].values()), budget_seconds=budget,
                                   max_checks=700 if mode == "full" else 300)
        lc = liveness.apply_liveness(state["jobs"], live, tombstones=dead, refuted=refuted)
        health["Posting checks"] = (f"ok ({len(live)} checked) {time.time() - lt:.0f}s: {lc['open'] - lc['not_fresher']} open, {lc['not_fresher']} "
                                    f"dropped (their own posting rules freshers out), {lc['dropped']} dropped (closed), {lc['closed_once']} "
                                    f"closed once, {lc['unknown']} unreadable")
    except Exception as exc:  # noqa: BLE001
        log.exception("posting checks failed")
        health["Posting checks"] = f"error: {str(exc)[:160]}"
    for k in [k for k, at in refuted.items() if (age_days(str(at).partition("|")[0]) or 0) > evidence.REFUTED_DAYS]:
        del refuted[k]
    for jid, j in list(state["jobs"].items()):
        rank.refresh_pay(j, fx)
        evidence.apply_score(j)
        if not evidence.bond_ok(j):
            liveness.bury_by_rule(j, dead)
            del state["jobs"][jid]
    # never alert a job that was just dropped or is waiting for a second closed verdict (and use its record as it is now)
    new_jobs = [state["jobs"][j["id"]] for j in new_jobs if j["id"] in state["jobs"]]
    new_jobs = [j for j in new_jobs if (j.get("live") or {}).get("status") != "closed"]

    # ------------------------------------------------------------- alerts
    alert_report = {}
    if first_run and not notify_enabled:
        # first run without alerts: still mark the backlog as seen so the next run doesn't flood you
        for coll in (new_jobs, new_funding, new_events):
            for x in coll:
                _mark_notified(state, x, now)
    elif notify_enabled:
        # this run's new items + anything from the last 2 days not yet delivered (held for quiet hours, send failed)
        alert_report = send_alerts(http, cfg, state, _pending(state, "jobs", new_jobs), _pending(state, "funding", new_funding),
                                   _pending(state, "events", new_events), first_run, site_url)

    # ------------------------------------------- daily "apply today" shortlist
    if notify_enabled and not first_run and digest.should_send_digest(state, now_utc()):
        try:
            d_items = digest.build_digest(state["jobs"], now_utc(), n=15, history=(state.get("digest") or {}).get("sent"))
            if not d_items:
                digest.mark_sent(state, [], now_utc())  # nothing new worth sending today; don't retry every run
            else:
                d_res = notify.send_all(cfg, http, f"Top {len(d_items)} jobs to apply today", d_items, site_url)
                alert_report["digest"] = d_res
                any_channel = any(cfg["alerts"].get(k) for k in ("email", "telegram", "ntfy", "whatsapp_callmebot"))
                if any(_delivered(v) for v in d_res.values()) or not any_channel:  # undelivered: retried inside the window
                    whole = not any_channel or _delivered(d_res.get("email")) or _delivered(d_res.get("whatsapp"))
                    digest.mark_sent(state, d_items if whole else [x for x in d_items if x.get("_sent")], now_utc())
        except Exception as exc:  # noqa: BLE001
            alert_report["digest"] = f"error: {type(exc).__name__}"

    if alert_report:
        state["last_alerts"] = {"at": now, "result": {k: ", ".join(f"{c} {r}" for c, r in v.items()) if isinstance(v, dict) else str(v)
                                                      for k, v in alert_report.items()}}
    _mark_idle(state, health, now)
    _mark_idle(state, fhealth, now, "feed: ")
    state["runs"] += 1
    state["last_run"] = {"at": now, "mode": mode, "seconds": round(time.time() - t0)}
    atomic_write_json(STATE_PATH, state, indent=None)
    boards.save(boards_reg)  # after the state: an ETag must never be stored for a board whose new jobs were not

    write_site(state, yc, companies, per_company, fx, health, fhealth, now, mode, boards_reg=boards_reg, yields=yields,
               stats=stats, gate=gate, channels=notify.channels(cfg))
    summary = {"mode": mode, "seconds": round(time.time() - t0), "jobs_total": len(jobs), "jobs_new": len(new_jobs),
               "funding_total": len(funding), "funding_new": len(new_funding), "events_total": len(events),
               "events_new": len(new_events), "alerts": alert_report, "first_run": first_run}
    log.info("run summary: %s", summary)
    return summary


_OK_RX = re.compile(r"ok \((?:\d+ rounds / )?(\d+)(?: items)?\)")
IDLE_DAYS = 3


def _mark_idle(state: dict, health: dict, now: str, prefix: str = "") -> None:
    """Rewrite "ok (0)" as "idle: nothing since <date>" once a source has answered but listed nothing for days, so a
    source that quietly dried up does not look healthy on the Status tab."""
    seen = state.setdefault("source_last_items", {})
    for name, line in health.items():
        m = _OK_RX.match(str(line))
        if not m:
            continue
        if int(m.group(1)):
            seen[prefix + name] = now
        else:
            since = seen.setdefault(prefix + name, now)  # never had any so far: count from the first time we looked
            if (age_days(since, parse_time(now)) or 0) > IDLE_DAYS:
                health[name] = f"idle: nothing since {since[:10]}"


ATS_SOURCES = {"greenhouse", "lever", "ashby", "workable", "smartrecruiters", "recruitee", "workday", "workday-early", "gem",
               "rippling", "breezy", "personio", "teamtailor", "pinpoint", "bamboohr", "join", "homerun", "comeet", "jazzhr",
               "zoho", "keka"}


def _pending(state: dict, coll: str, new: list[dict]) -> list[dict]:
    """Alert candidates: this run's new records plus open ones first seen in the last 2 days that were never delivered."""
    ids = {x["id"] for x in new}
    old = [x for x in state[coll].values() if x["id"] not in ids and not x.get("closed_at") and not _was_notified(state, x)
           and (age_days(x.get("first_seen")) or 0) <= 2]
    return list(new) + old


def _expire(state: dict, cfg: dict, mode: str, fetched_cos: set, run_start, fetched_boards: set | None = None) -> None:
    """Close a job only on evidence it is gone.

    ATS jobs: closed when this run fetched the job's own board OK (or found it dead) and the job was missing; never
    just because a full run was skipped or failed, or because another board of the same company was fetched.
    Records stored before jobs carried their board fall back to the company key. Feed/board jobs: refreshed every
    run, so closed after 2 days unseen, or once older than jobs.max_post_age_days. Dropped after keep_days unseen."""
    keep = cfg["jobs"].get("keep_days", 30)
    max_age = cfg["jobs"].get("max_post_age_days", 120)
    fetched_boards = fetched_boards or set()
    now = now_utc()
    if isinstance(run_start, str):
        run_start = parse_time(run_start) or now
    for jid, j in list(state["jobs"].items()):
        last = age_days(j.get("last_seen"), now) or 0
        if last > keep:
            del state["jobs"][jid]
            continue
        if j.get("source") in ATS_SOURCES or j.get("source") in ats.ADAPTERS:
            seen_now = (parse_time(j.get("last_seen")) or now) >= run_start
            board = (j.get("extra") or {}).get("board")
            if not seen_now and (board in fetched_boards if board else j.get("company_key") in fetched_cos):
                j["closed_at"] = j.get("closed_at") or iso(now)
        elif last > 2:
            j["closed_at"] = j.get("closed_at") or j.get("last_seen")
        elif (age_days(j.get("posted_at"), now) or 0) > max_age:
            j["closed_at"] = j.get("closed_at") or iso(now)
    for fid, f in list(state["funding"].items()):
        if (age_days(f.get("published_at") or f.get("first_seen"), now) or 0) > 120:
            del state["funding"][fid]
    for eid, e in list(state["events"].items()):
        close = e.get("registration_close") or e.get("end")
        left = rank.days_until(close)
        if (left is not None and left < -1 and e.get("source") != "curated") or (age_days(e.get("last_seen"), now) or 0) > 14:
            del state["events"][eid]
    cutoff = now - timedelta(days=150)
    state["notified"] = {k: v for k, v in state["notified"].items() if (parse_time(v) or now) > cutoff}
    state["notified_countries"] = {k: v for k, v in (state.get("notified_countries") or {}).items() if k in state["notified"]}


# ----------------------------------------------------------------- alerting

FLOOD_JOBS, FLOOD_SEND = 40, 15  # more job alerts than FLOOD_JOBS in one run: send the best FLOOD_SEND + one summary line


def pick_alerts(cfg: dict, state: dict, new_jobs, new_funding, new_events, silent: list | None = None) -> list[dict]:
    """Items worth an instant alert. `silent` collects jobs that must never alert (backlog of a newly probed board):
    send_alerts marks them notified without sending. A flood is cut to the best FLOOD_SEND jobs plus one summary item
    whose `_rest` jobs are marked notified once that summary is delivered."""
    a = cfg["alerts"]
    regions = set(a.get("funding_regions") or [])
    silent = [] if silent is None else silent
    items = []
    for f in new_funding:
        if _was_notified(state, f) or not f.get("small"):
            continue
        if regions and f.get("region") not in regions:
            continue
        if (age_days(f.get("published_at")) or 0) > 3:
            continue
        it = {**f, "_kind": "funding"}
        if not it.get("score"):
            rank.score_funding(it)
        items.append(it)
    jobs = []
    for j in sorted(new_jobs, key=lambda j: -(j.get("score") or 0)):
        if _was_notified(state, j) or (j.get("score") or 0) < a.get("job_min_score", 55) - (10 if (j.get("extra") or {}).get("aifin") else 0):
            continue
        if (j.get("live") or {}).get("status") == "closed" or not evidence.alertable(j):
            continue  # unconfirmed: stays pending for 2 days, so it alerts if a later check confirms it
        ex = j.get("extra") or {}
        posted = age_days(j.get("posted_at"))
        if ex.get("evergreen") or (posted or 0) > 7:
            continue
        if (ex.get("first_fetch") or (_is_ats(j) and posted is None)) and (posted is None or posted > 2):
            silent.append(j)  # a board seen for the first time: its whole backlog looks new, only recent posts alert
            continue
        jobs.append({**j, "_kind": "job"})
    if len(jobs) > FLOOD_JOBS:
        rest = jobs[FLOOD_SEND:]
        jobs = jobs[:FLOOD_SEND]
        items.append({"_kind": "summary", "id": "flood-summary", "name": f"{len(rest)} more new roles on the site",
                      "organizer": "Job Radar", "priority_reason": f"only the top {FLOOD_SEND} were sent", "url": "",
                      "score": 0, "_rest": rest})
    items.extend(jobs)
    events = [e for e in new_events if not _was_notified(state, e) and e.get("priority") in ("P1", "P2")
              and e.get("source") != "curated"]
    for e in sorted(events, key=lambda e: -(e.get("score") or 0))[:6]:
        items.append({**e, "_kind": "event"})
    return items


def _delivered(result) -> bool:
    """Channel result contract (notify): 'sent N/M' | 'sent' | 'error: X' | 'skipped ...' | 'held ...'."""
    v = str(result or "")
    m = re.match(r"^sent (\d+)/", v)
    return v == "sent" or bool(m and int(m.group(1)) > 0)


def send_alerts(http: Http, cfg: dict, state: dict, new_jobs, new_funding, new_events, first_run: bool, site_url: str) -> dict:
    now = iso(now_utc())
    silent: list = []
    items = pick_alerts(cfg, state, new_jobs, new_funding, new_events, silent)
    for x in silent:
        _mark_notified(state, x, now)
    if first_run:
        # Don't flood you with the whole backlog: mark it seen, send one "radar is live" message with the best few.
        for coll in (new_jobs, new_funding, new_events):
            for x in coll:
                _mark_notified(state, x, now)
        top = sorted([i for i in items if i["_kind"] != "summary"], key=lambda x: -(x.get("score") or 0))[:8]
        if not top:
            return {"first_run": "backlog marked as seen"}
        res = notify.send_all(cfg, http, f"Job Radar is live: top {len(top)} right now", top, site_url)
        return {"first_run": res}
    if not items:
        return {}
    if _in_quiet_hours(cfg):
        return {"held": f"{len(items)} alerts held for quiet hours"}  # still pending: picked up again next run
    _attach_private_contacts(http, cfg, state, items)
    cap = cfg["alerts"].get("max_instant_per_run", 15)
    funding_items = sorted([i for i in items if i["_kind"] == "funding"], key=lambda x: -(x.get("score") or 0))
    job_items = [i for i in items if i["_kind"] == "job"]
    event_items = [i for i in items if i["_kind"] == "event"]
    summary = [i for i in items if i["_kind"] == "summary"]
    for x in summary:
        x["url"] = site_url
    # jobs are the point: email gets everything, jobs first; phones get up to `cap`, jobs first with a few slots kept
    # for the best funded startups, then at most 2 hackathons
    ordered = job_items + funding_items + event_items + summary
    n_jobs = min(len(job_items), max(cap - 4, 0))
    ev_p = event_items[:2]
    fund_p = funding_items[:max(cap - n_jobs - len(ev_p), 0)]
    n_jobs = min(len(job_items), max(cap - len(fund_p) - len(ev_p), 0))
    phone = job_items[:n_jobs] + fund_p + ev_p + summary
    subject_bits = []
    if job_items:
        subject_bits.append(f"{len(job_items)} new role{'s' * (len(job_items) > 1)}")
    if funding_items:
        subject_bits.append(f"{len(funding_items)} newly funded startup{'s' * (len(funding_items) > 1)}")
    if event_items:
        subject_bits.append(f"{len(event_items)} hackathon{'s' * (len(event_items) > 1)}")
    if summary:
        subject_bits.append(f"+{len(summary[0]['_rest'])} more on the site")
    first = ordered[0]
    lead = first.get("company") or first.get("name") or ""
    subject = f"Job Radar: {lead} + " + ", ".join(subject_bits) if len(ordered) > 1 else f"Job Radar: {notify.describe(first)['head']}"
    a = dict(cfg["alerts"])
    cfg_email = {**cfg, "alerts": {**a, "telegram": False, "ntfy": False, "whatsapp_callmebot": False}}
    cfg_phone = {**cfg, "alerts": {**a, "email": False}}
    res_email = notify.send_all(cfg_email, http, subject, ordered, site_url)
    res_phone = notify.send_all(cfg_phone, http, subject, phone, site_url)
    res = {**res_email, **res_phone}
    # mark notified only what actually reached you on some channel; the rest stays pending for the next run
    if any(_delivered(v) for v in res_email.values()) or not any(
            cfg["alerts"].get(k) for k in ("email", "telegram", "ntfy", "whatsapp_callmebot")):
        done = ordered
    elif any(_delivered(v) for v in res_phone.values()):
        done = phone if _delivered(res_phone.get("whatsapp")) else [x for x in phone if x.get("_sent")]
    else:
        done = []
    for x in done:
        for y in (x.get("_rest") or []) if x["_kind"] == "summary" else [x]:
            _mark_notified(state, y, now)
    _log_alerts(ordered, res)
    return res


def _attach_private_contacts(http: Http, cfg: dict, state: dict, items: list[dict]) -> None:
    """Hunter contacts for funded startups (email alert only). Cached per domain in data/private so a domain is looked
    up once; never stored in state.json or site/."""
    month = now_utc().strftime("%Y-%m")
    used = state["hunter_month"].get(month, 0)
    have_key = bool(secret("HUNTER_API_KEY"))
    cache = load_json(CONTACTS_PATH, {}) or {}
    changed = False
    for it in items:
        dom = (it.get("domain") or "").lower()
        if it["_kind"] != "funding" or not dom:
            continue
        hit = cache.get(dom)
        if hit and (hit.get("contacts") or (age_days(hit.get("at")) or 0) <= 30):
            if hit.get("contacts"):
                it["contacts_private"] = hit["contacts"]
            continue
        if not have_key or used >= 20:
            continue
        found = hunter_domain(http, dom)
        used += 1
        cache[dom] = {"at": iso(now_utc()), "contacts": found}
        changed = True
        if found:
            it["contacts_private"] = found
    state["hunter_month"] = {month: used}
    if changed:
        os.makedirs(PRIVATE_PATH, exist_ok=True)
        atomic_write_json(CONTACTS_PATH, cache)


def _log_alerts(items: list[dict], res: dict) -> None:
    path = os.path.join(PRIVATE_PATH, "alerts_log.json")
    log_rows = load_json(path, []) or []
    log_rows.append({"at": iso(now_utc()), "result": res,
                     "items": [{"kind": i["_kind"], "id": i["id"], "head": notify.describe(i)["head"]} for i in items]})
    atomic_write_json(path, log_rows[-300:])


# --------------------------------------------------------------- site data

def _event_open(e: dict) -> bool:
    """Show an event only while you can still act on it: curated 'expected' (recurring) ones, or registration/end
    not yet past. A date-only deadline counts until the end of that day."""
    if e.get("status") == "expected":
        return True
    close = e.get("registration_close") or e.get("end")
    left = rank.days_until(close)
    if left is None:
        return True
    if len(str(close).strip()) <= 10:
        left += 1
    return left >= 0


JOB_FIELDS = ("id", "source", "company", "company_key", "title", "url", "apply_url", "location", "countries", "remote",
              "remote_scope", "employment_type", "posted_at", "first_seen", "seniority", "fresher_fit", "role_family",
              "eligible_india", "visa_sponsorship", "emails", "comp", "score", "score_parts", "cat", "snippet",
              "experience_years", "department", "live")


def write_site(state, yc, companies, per_company, fx, health, fhealth, now, mode, boards_reg=None, yields=None, stats=None,
               gate: float = 0.8, channels: dict | None = None) -> None:
    boards_reg = boards_reg or {}
    jobs = []
    for j in state["jobs"].values():
        if j.get("closed_at") or (j.get("fresher_fit") or 0) < gate:
            continue
        row = {k: j.get(k) for k in JOB_FIELDS}
        row["deadline"] = (j.get("extra") or {}).get("deadline")
        row["eligibility_tags"] = (j.get("extra") or {}).get("eligibility")
        row["new"] = (age_days(j.get("first_seen")) or 99) <= 1
        row["why"], row["confirmed"] = evidence.explain(j)
        if j.get("source") in evidence.RELAYS and not (j.get("req") or {}).get("visa"):
            row["visa_sponsorship"] = False  # a list's claim, not the company's
        row["perks"], row["aifin"] = evidence.perks(j), (j.get("extra") or {}).get("aifin") or ""
        row["bond"] = bool((j.get("req") or {}).get("bond"))
        row["apply_url"] = j.get("official_url") or j.get("apply_url")
        jobs.append(row)
    jobs.sort(key=lambda r: -(r.get("score") or 0))
    atomic_write_json(os.path.join(SITE_DATA, "jobs.json"), jobs, indent=None)

    jobs_by_co: dict = defaultdict(list)
    for r in jobs:
        jobs_by_co[r["company_key"]].append(r)
    boards_by_co: dict = {}
    for b in boards_reg.values():
        if b.get("status") == "live":
            cur = boards_by_co.get(b["company_key"])
            if not cur or b.get("jobs", 0) > cur.get("jobs", 0):
                boards_by_co[b["company_key"]] = b

    def careers_for(key: str) -> dict | None:
        b = boards_by_co.get(key)
        if not b:
            return None
        rows = sorted(jobs_by_co.get(key, []), key=lambda r: -(r.get("score") or 0))
        return {"ats": b["ats"], "slug": b["slug"], "url": _board_url(b["ats"], b["slug"]), "open_roles": b.get("jobs", 0),
                "early_roles": len(rows),
                "roles": [{"title": r["title"], "url": r["url"], "location": r["location"]} for r in rows[:6]]}

    funding = []
    for f in state["funding"].values():
        row = {k: v for k, v in f.items() if k not in ("contacts_private", "extra", "summary")}
        row["careers"] = careers_for(f["company_key"]) or row.get("careers")
        rank.score_funding(row)
        row["people"] = people(f["company"], f.get("domain", ""), f.get("founders"))
        row["links"] = job_links(f["company"])
        row["email_draft"] = cold_email(f["company"], news=f"your {f.get('round', '').replace('-', ' ')} round".replace("your  round", "the new funding"))
        funding.append(row)
    funding.sort(key=lambda r: (r.get("published_at") or r.get("first_seen") or ""), reverse=True)
    atomic_write_json(os.path.join(SITE_DATA, "funding.json"), funding, indent=None)

    events = sorted((e for e in state["events"].values() if _event_open(e)), key=lambda e: -(e.get("score") or 0))
    atomic_write_json(os.path.join(SITE_DATA, "events.json"), events, indent=None)

    # YC: every small (<=100) startup, all India ones, and the latest batches (raising now)
    batches = sorted({c.get("batch") for c in yc if c.get("batch")}, key=_batch_order, reverse=True)
    latest = set(batches[:4])  # current + upcoming batch and the two before it: Demo Day / seed round window
    funded_keys = {f["company_key"] for f in state["funding"].values()}
    US = {"United States of America", "America / Canada"}
    EU = {"Europe", "United Kingdom"}
    yc_rows = []
    for c in yc:
        ts = c.get("team_size")
        raising = c.get("batch") in latest
        if not (c.get("india") or raising or (ts and ts <= 100)):
            continue
        regs = set(c.get("regions") or [])
        yc_rows.append({k: c.get(k) for k in ("name", "key", "slug", "website", "one_liner", "batch", "team_size", "hiring",
                                              "india", "ai", "url", "jobs_url", "industries", "locations", "stage")}
                       | {"raising_now": raising, "us": bool(regs & US), "europe": bool(regs & EU),
                          "remote": bool(regs & {"Remote", "Fully Remote", "Partly Remote"}),
                          "funded_recently": c["key"] in funded_keys,
                          "fresher_roles": len(jobs_by_co.get(c["key"], [])),
                          "careers_url": (careers_for(c["key"]) or {}).get("url", ""),
                          "open_roles": (careers_for(c["key"]) or {}).get("open_roles", 0)})
    atomic_write_json(os.path.join(SITE_DATA, "yc.json"), {"latest_batches": sorted(latest, key=_batch_order, reverse=True),
                                                           "companies": yc_rows}, indent=None)

    openings: dict = {}
    for r in jobs:
        if r["aifin"]:
            openings.setdefault(r["company_key"], []).append(r)
    firms = {k: {f: c.get(f, "") for f in ("name", "domain", "country", "place", "segment", "what", "careers_url")} for k, c in aifin.companies().items()}
    for k, rs in openings.items():  # a company that calls itself AI + finance in its posting
        firms.setdefault(k, {"name": rs[0]["company"], "domain": "", "country": "", "place": rs[0].get("location") or "", "segment": "found by its own posting", "what": rs[0]["aifin"][:140], "careers_url": ""})
    for k, f in firms.items():
        b = boards_by_co.get(k) or {}
        f.update(key=k, fresher_roles=len(openings.get(k, [])), open_roles=b.get("jobs", 0), watched=bool(b),
                 careers_url=(_board_url(b["ats"], b["slug"]) if b else "") or f["careers_url"] or (f"https://{f['domain']}" if f["domain"] else ""))
    atomic_write_json(os.path.join(SITE_DATA, "aifin.json"), sorted(firms.values(), key=lambda f: (-f["fresher_roles"], -f["open_roles"], f["name"].lower())), indent=None)

    from .comp import estimate
    open_jobs_by_co: dict = {}
    for j in jobs:
        open_jobs_by_co[j["company_key"]] = open_jobs_by_co.get(j["company_key"], 0) + 1
    co_rows = []
    for c in companies:
        est = estimate(c["key"], c.get("cat", ""), "", fx)
        co_rows.append({"name": c["name"], "key": c["key"], "domain": c.get("domain"), "cat": c.get("cat"), "tags": c.get("tags", []),
                        "ats": c.get("ats"), "careers_url": c.get("careers_url") or (_board_url(c["ats"], c["slug"]) if c.get("ats") else ""),
                        "open_roles": per_company.get(c["key"], (boards_by_co.get(c["key"]) or {}).get("jobs", c.get("open_roles", 0))),
                        "matching_roles": open_jobs_by_co.get(c["key"], 0),
                        "tier": est.get("tier"), "lpa_low": est.get("lpa_low"), "lpa_high": est.get("lpa_high"),
                        "people": people(c["name"], c.get("domain", "")), "links": job_links(c["name"])})
    atomic_write_json(os.path.join(SITE_DATA, "companies.json"), co_rows, indent=None)

    meta = load_json(os.path.join(SITE_DATA, "meta.json"), {}) or {}
    if mode == "full":
        meta["health_full"] = dict(health)
    else:  # big-tech career sites & co. run in full scans only: keep showing how they did last time
        health = {**health, **{k: v for k, v in (meta.get("health_full") or {}).items() if k not in health}}
    live = [b for b in boards_reg.values() if b.get("status") == "live"]
    meta.update({"updated_at": now, "mode": mode, "fx_inr_per_usd": round(fx.get("INR", 0), 2),
                 "yield": yields or {}, "source_stats": stats or {},
                 "boards": {"live": len(live), "hot": sum(1 for b in live if b.get("fresher", 0) > 0),
                            "new": sum(1 for b in boards_reg.values() if b.get("status") == "new"),
                            "dead": sum(1 for b in boards_reg.values() if b.get("status") == "dead")},
                 "counts": {"jobs": len(jobs), "funding": len(funding), "events": len(events), "yc": len(yc_rows),
                            "companies": len(co_rows)},
                 "health": health, "funding_feeds": fhealth,
                 "alerts": {"channels": channels or {}, "last": state.get("last_alerts") or {}}})
    if mode == "full":
        meta["last_full_at"] = now
    atomic_write_json(os.path.join(SITE_DATA, "meta.json"), meta)
