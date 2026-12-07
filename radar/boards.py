"""Board registry and scheduler: every public ATS job board the radar knows, fetched by how useful it has been.

A *board* is one company's public job board on an applicant-tracking system (greenhouse:stripe, ashby:ramp, ...).
data/boards.json keeps every board together with its yield; each run fetches only the boards that are due, so
coverage can grow to thousands of companies without every run paying for all of them:

  hot boards   (produced fresher-eligible jobs)     every full run, and every fast run (instant alerts)
  warm boards  (jobs, but none a fresher can take)  about daily
  cold boards  (no jobs right now)                  every ~3 days
  new boards   (never fetched)                      probed in priority order up to a per-run budget
  dead boards  (404)                                re-probed after 30 days; flaky ones back off exponentially

Where boards come from: the seed list + earlier detection (companies.json), the Common Crawl harvest
(tools/bootstrap_boards.py -> data/board_seeds.json), YC / funded-startup discovery by company-name slug probing
(`discover`), and the Workday tenant catalogue in radar/bigtech.py.
"""
from __future__ import annotations

import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import ats
from .classify import TECH_FAMILIES, classify_job, role_family
from .http import Http, HttpError
from .util import atomic_write_json, company_key, domain_of, iso, load_json, now_utc, parse_time

log = logging.getLogger("radar.boards")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOARDS_PATH = os.path.join(ROOT, "data", "boards.json")
SEEDS_PATH = os.path.join(ROOT, "data", "board_seeds.json")
PROBED_PATH = os.path.join(ROOT, "data", "board_probes.json")

PRIORITY = {"seed": 0, "bigtech": 0, "funding": 1, "yc": 2, "crawl": 3}
# among harvested boards: the systems that host the most tech startups first; Workday tenants are mostly non-tech
ATS_ORDER = {"ashby": 0, "greenhouse": 1, "lever": 2, "workable": 3, "gem": 3, "rippling": 3, "smartrecruiters": 4,
             "bamboohr": 6, "workday-early": 7}
# API hosts of the big ATSs are built for embeds and tolerate several requests per second
HOST_INTERVALS = {"boards-api.greenhouse.io": 0.12, "api.lever.co": 0.12, "api.eu.lever.co": 0.2, "api.ashbyhq.com": 0.12,
                  "apply.workable.com": 0.6, "api.smartrecruiters.com": 0.2}
CRAWL_ATS = ("greenhouse", "lever", "ashby", "workable", "smartrecruiters", "gem", "rippling", "workday-early", "bamboohr")


def make_http() -> Http:
    return Http(host_intervals=HOST_INTERVALS)


# ----------------------------------------------------------------- registry

def load() -> dict:
    return load_json(BOARDS_PATH, {}) or {}


def save(boards: dict) -> None:
    atomic_write_json(BOARDS_PATH, boards, indent=None)


def pretty(slug: str) -> str:
    s = re.sub(r"[-_.]+", " ", slug or "").strip()
    return " ".join(w if w.isupper() else w.capitalize() for w in s.split()) or slug


def _add(boards: dict, ats_name: str, slug: str, src: str, name: str = "", domain: str = "", cat: str = "") -> dict | None:
    if ats_name not in ats.ADAPTERS or not slug:
        return None
    key = f"{ats_name}:{slug.lower()}"
    b = boards.get(key)
    if b is None:
        b = {"ats": ats_name, "slug": slug, "src": src, "status": "new"}  # kept tiny: tens of thousands of these
        boards[key] = b
    if name and (b.get("src") == "crawl" or not b.get("name")):
        b["name"], b["company_key"] = name, company_key(name)
    if domain and not b.get("domain"):
        b["domain"] = domain
    if cat and not b.get("cat"):
        b["cat"] = cat
    if PRIORITY.get(src, 9) < PRIORITY.get(b.get("src"), 9):
        b["src"] = src
    return b


def sync(boards: dict, companies: list[dict], extra: list[dict] | None = None) -> None:
    """Merge the seed/detected companies, the Common Crawl harvest and the Workday catalogue into the registry."""
    for c in companies:
        if c.get("ats") and c.get("slug"):
            b = _add(boards, c["ats"], c["slug"], "seed", c["name"], c.get("domain", ""), c.get("cat", ""))
            if b:
                b["company_key"] = c["key"]
    for c in extra or []:
        _add(boards, c["ats"], c["slug"], "bigtech", c["name"], c.get("domain", ""), c.get("cat", "bigtech"))
    seeds = load_json(SEEDS_PATH, {}) or {}
    for ats_name in CRAWL_ATS:
        for slug in seeds.get(ats_name, []):
            _add(boards, ats_name, slug, "crawl")
    missing: dict = {}
    for c in companies:
        if c.get("ats") and c.get("slug") and c["ats"] not in ats.ADAPTERS:
            missing[c["ats"]] = missing.get(c["ats"], 0) + 1
    for ats_name, slugs in seeds.items():
        if isinstance(slugs, list) and slugs and ats_name not in ats.ADAPTERS:
            missing[ats_name] = missing.get(ats_name, 0) + len(slugs)
    for ats_name, n in sorted(missing.items()):
        log.warning("boards: no adapter for ATS %r, %d seed board(s) skipped", ats_name, n)


# ---------------------------------------------------------------- scheduling

def _age_h(value, now) -> float:
    dt = parse_time(value)
    return (now - dt).total_seconds() / 3600 if dt else 1e9


def select_due(boards: dict, mode: str, new_budget: int, hot_cap: int = 500) -> list[dict]:
    now = now_utc()
    hot, rest, fresh = [], [], []
    for b in boards.values():
        age = _age_h(b.get("last_try"), now)
        fails = b.get("fails", 0)
        if fails and age < min(2 ** fails, 72):
            continue
        st = b.get("status", "new")
        if st == "dead":
            if age >= 24 * 30:
                fresh.append(b)
            continue
        if st == "new":
            fresh.append(b)
        elif b.get("fresher", 0) > 0:
            hot.append(b)
        elif mode == "full":
            if b.get("jobs", 0) > 0 and age >= 20:
                rest.append(b)
            elif b.get("jobs", 0) == 0 and age >= 72:
                rest.append(b)
    hot.sort(key=lambda b: -b.get("fresher", 0))
    fresh.sort(key=lambda b: (PRIORITY.get(b.get("src"), 9), ATS_ORDER.get(b["ats"], 9), b["slug"]))
    if mode != "full":
        # fast runs: the hot boards (instant alerts) plus brand-new boards of companies we care about
        return hot[:hot_cap] + [b for b in fresh if b.get("status") == "new" and PRIORITY.get(b.get("src"), 9) <= 1][:60]
    return hot + rest + fresh[:new_budget]


# ------------------------------------------------------------------ fetching

def _tech_title(job) -> bool:
    return role_family(job.title, job.department or "", "") in TECH_FAMILIES


def board_key(b: dict) -> str:
    return f"{b['ats']}:{b['slug'].lower()}"


def _fetch_one(http: Http, b: dict, keep):
    fn = ats.ADAPTERS.get(b["ats"])
    first_fetch = b.get("status", "new") in ("new", "dead")  # whole backlog looks new: alert only on recent postings
    try:
        jobs = fn(http, b["slug"], b.get("name") or "")
    except HttpError as exc:
        return b, None, ("dead" if exc.status in (404, 410) else f"http {exc.status}")
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        return b, None, ("dead" if "not found" in msg.lower() else msg[:80] or exc.__class__.__name__)
    total, kept = len(jobs), []
    if not b.get("name"):
        b["name"] = next((j.company for j in jobs if j.company), "") or pretty(b["slug"].split("|")[0])
        b["company_key"] = company_key(b["name"])
    for j in jobs:
        try:
            j.company = j.company or b["name"]
            if not _tech_title(j):
                continue
            j.company_key = b.get("company_key") or company_key(j.company)
            j.company_domain = b.get("domain", "")
            j.extra["cat"] = b.get("cat", "")
            classify_job(j)
            if keep(j):
                j.extra["board"] = board_key(b)
                if first_fetch:
                    j.extra["first_fetch"] = True
                kept.append(j)
        except Exception:  # noqa: BLE001
            continue
    return b, (total, kept), None


def fetch_due(http: Http, boards: dict, mode: str, keep, health: dict, stats: dict, new_budget: int = 1500,
              seconds: int = 0, workers: int = 16) -> tuple[list, dict, set]:
    """Fetch the boards that are due. Jobs are classified and filtered in the worker (`keep(job) -> bool`) so only
    fresher-eligible ones are held in memory. Returns (kept jobs, {company_key: open_role_count},
    {board keys fetched OK or newly found dead this run}): the last is the evidence used to close missing jobs."""
    due = select_due(boards, mode, new_budget)
    now = iso(now_utc())
    deadline = time.time() + (seconds or int(os.environ.get("RADAR_BOARD_SECONDS", 14 * 60)))
    kept_all, per_company, done = [], {}, set()
    ok = dead = failed = skipped = 0
    t0 = time.time()

    def work(b):
        if time.time() > deadline:
            return b, None, "deferred"
        return _fetch_one(http, b, keep)

    with ThreadPoolExecutor(workers) as pool:
        futs = [pool.submit(work, b) for b in due]
        for f in as_completed(futs):
            b, res, err = f.result()
            if err == "deferred":
                skipped += 1
                continue
            b["last_try"] = now
            if err is None:
                total, kept = res
                b.update(status="live", last_ok=now, fails=0, jobs=total, fresher=len(kept))
                ok += 1
                done.add(board_key(b))
                per_company[b.get("company_key", "")] = per_company.get(b.get("company_key", ""), 0) + total
                kept_all.extend(kept)
            elif err == "dead":
                b.update(status="dead", fails=0, jobs=0, fresher=0)
                dead += 1
                done.add(board_key(b))
            else:
                b["fails"] = min(b.get("fails", 0) + 1, 8)
                failed += 1
    live = sum(1 for b in boards.values() if b.get("status") == "live")
    new_left = sum(1 for b in boards.values() if b.get("status") == "new")
    health["Company job boards (ATS)"] = (f"ok ({ok} boards fetched, {len(kept_all)} fresher-eligible jobs; {live} live, "
                                          f"{new_left} not yet probed, {dead} newly dead, {failed} flaky, {skipped} deferred) "
                                          f"{time.time() - t0:.0f}s")
    stats["Company job boards (ATS)"] = {"kind": "jobs", "status": "ok", "fetched": len(kept_all), "seconds": round(time.time() - t0, 1)}
    return kept_all, per_company, done


# ----------------------------------------------------------------- discovery

def _slug_candidates(name: str, domain: str) -> list[str]:
    try:
        from .ats_more import slug_candidates  # smarter guesses, when that module is present
        out = slug_candidates(name, domain)
        if out:
            return out[:8]
    except Exception:  # noqa: BLE001
        pass
    return [s for s in ats.guess_slugs(name, domain) if len(s) >= 4][:6]


def _similar(a: str, b: str) -> bool:
    f = lambda s: re.sub(r"[^a-z0-9]", "", (s or "").lower())
    a, b = f(a), f(b)
    return bool(a and b and (a == b or a.startswith(b) or b.startswith(a) or (len(a) >= 5 and a in b) or (len(b) >= 5 and b in a)))


def _probe(http: Http, ats_name: str, slug: str, name: str, domain: str) -> str | None:
    """Return the board's own display name if `slug` is a live board of this company on `ats_name`, else None."""
    stem = (domain or "").split(".")[0].lower()
    exact = slug.lower() in (stem, re.sub(r"[^a-z0-9]", "", (name or "").lower()))
    try:
        if ats_name == "greenhouse":
            r = http.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}", retries=0, timeout=(6, 15))
            if r.status_code == 200 and (r.json().get("name")):
                board_name = r.json()["name"]
                return board_name if (_similar(board_name, name) or exact) else None
        elif ats_name == "lever":
            r = http.get(f"https://api.lever.co/v0/postings/{slug}?mode=json&limit=1", retries=0, timeout=(6, 15))
            if r.status_code == 200 and isinstance(r.json(), list) and (r.json() or exact):
                return name if exact else None
        elif ats_name == "ashby":
            r = http.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", retries=0, timeout=(6, 15))
            if r.status_code == 200 and "jobs" in r.json():
                return name if exact else None
    except Exception:  # noqa: BLE001
        return None
    return None


def discover(http: Http, boards: dict, candidates: list[dict], src: str, budget: int, workers: int = 12) -> int:
    """Find the job boards of companies we only know by name/domain (YC, funding news). A guessed slug is accepted
    only if it is the company's own domain stem / compact name (Lever, Ashby) or the board's name matches (Greenhouse)."""
    probed = load_json(PROBED_PATH, {}) or {}
    known = {b.get("company_key") for b in boards.values() if b.get("status") != "dead" and b.get("src") != "crawl"}
    now = now_utc()
    todo = []
    for c in candidates:
        key = c.get("key") or company_key(c["name"])
        if key in known or _age_h(probed.get(key), now) < 24 * 21:
            continue
        todo.append({**c, "key": key})
        if len(todo) >= budget:
            break

    def one(c):
        for slug in _slug_candidates(c["name"], c.get("domain", "")):
            for ats_name in ("greenhouse", "lever", "ashby"):
                board_name = _probe(http, ats_name, slug, c["name"], c.get("domain", ""))
                if board_name:
                    return c, ats_name, slug, board_name
        return c, None, None, None

    found = 0
    stamp = iso(now)
    with ThreadPoolExecutor(workers) as pool:
        for fut in as_completed([pool.submit(one, c) for c in todo]):
            c, ats_name, slug, board_name = fut.result()
            probed[c["key"]] = stamp
            if ats_name:
                b = _add(boards, ats_name, slug, src, c["name"], c.get("domain", ""), c.get("cat", ""))
                if b:
                    b["company_key"] = c["key"]
                    found += 1
    atomic_write_json(PROBED_PATH, probed, indent=None)
    log.info("board discovery (%s): probed %d companies, found %d boards", src, len(todo), found)
    return found


def yc_candidates(yc: list[dict], limit: int = 4000) -> list[dict]:
    """YC companies worth probing: hiring ones first, then India, then the newest batches."""
    from .pipeline import _batch_order  # local import: pipeline imports this module

    def rank(c):
        return (0 if c.get("hiring") else 1, 0 if c.get("india") else 1, tuple(-x for x in _batch_order(c.get("batch") or "")))

    pool = [c for c in yc if (c.get("team_size") or 0) <= 150 or c.get("india") or c.get("hiring")]
    pool.sort(key=rank)
    return [{"name": c["name"], "key": c["key"], "domain": domain_of(c.get("website") or ""), "cat": "yc"} for c in pool[:limit]]


def update_yield(boards: dict, kept_jobs: list[dict]) -> None:
    """After filtering: remember how many fresher-eligible jobs each fetched board gave (drives its refresh rate)."""
    counts: dict = {}
    by_board: dict = {}
    for j in kept_jobs:
        counts[(j.get("company_key"), j.get("source"))] = counts.get((j.get("company_key"), j.get("source")), 0) + 1
        bk = (j.get("extra") or {}).get("board")
        if bk:
            by_board[bk] = by_board.get(bk, 0) + 1
    for key, b in boards.items():
        if b.get("status") == "live" and b.get("last_try") == b.get("last_ok"):
            b["fresher"] = by_board[key] if key in by_board else counts.get((b.get("company_key"), b["ats"]), b.get("fresher", 0))
