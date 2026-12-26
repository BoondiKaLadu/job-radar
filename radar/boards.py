"""Board registry and scheduler: every public ATS job board the radar knows, fetched by how useful it has been.

A *board* is one company's public job board on an applicant-tracking system (greenhouse:stripe, ashby:ramp, ...).
data/boards.json keeps every board together with its yield; each run fetches only the boards that are due, so
coverage can grow to thousands of companies without every run paying for all of them:

  hot boards   (produced fresher-eligible jobs)     every run (instant alerts)
  watched      (tech openings right now, or a       about hourly: each fast run looks at the longest-unseen ones,
               company we track by name)            each full run at all of them
  warm boards  (jobs, but no tech ones)             a few times a day (daily on systems without "not modified")
  cold boards  (no jobs right now)                  every 1-3 days
  new boards   (never fetched)                      probed in priority order up to a per-run budget
  dead boards  (404)                                once-live ones asked again after a day, then ever more rarely; the rest
                                                    after 30 days; flaky ones back off exponentially

Looking often is cheap because Greenhouse, Lever and Ashby answer "304 Not Modified" (an empty reply) when a board has
not changed since the ETag we stored. Once a day the ETag is ignored, so every open job is still re-read daily.

Where boards come from: the seed list + earlier detection (companies.json), the Common Crawl harvest
(tools/bootstrap_boards.py -> data/board_seeds.json), YC / funded-startup discovery by company-name slug probing
(`discover`), and the Workday tenant catalogue in radar/bigtech.py.

Sharding: a full run can hand the board scan to N parallel runners (`python -m radar boards-shard --shard I --of N`).
Each takes the boards whose stable hash lands in its partition, fetches them with the same worker logic, and writes
shard-I.json; the main run then merges those files (`apply_shards`) instead of fetching the same boards itself.
"""
from __future__ import annotations

import glob
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout

from . import aifin, ats
from .classify import TECH_FAMILIES, classify_job, may_be_tech
from .http import Http, HttpError
from .models import Job, Partial
from .util import atomic_write_json, code_version, company_key, domain_of, iso, load_json, now_utc, parse_time

log = logging.getLogger("radar.boards")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOARDS_PATH = os.path.join(ROOT, "data", "boards.json")
SEEDS_PATH = os.path.join(ROOT, "data", "board_seeds.json")
PROBED_PATH = os.path.join(ROOT, "data", "board_probes.json")

PRIORITY = {"seed": 0, "bigtech": 0, "aifin": 0, "funding": 1, "yc": 2, "crawl": 3}
# among harvested boards: the systems that host the most tech startups first; Workday tenants are mostly non-tech
ATS_ORDER = {"ashby": 0, "greenhouse": 1, "lever": 2, "workable": 3, "gem": 3, "rippling": 3, "smartrecruiters": 4,
             "bamboohr": 6, "workday-early": 7}
# API hosts of the big ATSs are built for embeds and tolerate several requests per second
HOST_INTERVALS = {"boards-api.greenhouse.io": 0.12, "api.lever.co": 0.12, "api.eu.lever.co": 0.2, "api.ashbyhq.com": 0.12,
                  "apply.workable.com": 0.6, "api.smartrecruiters.com": 0.2}
CRAWL_ATS = ("greenhouse", "lever", "ashby", "workable", "smartrecruiters", "gem", "rippling", "workday-early", "bamboohr")
HEALTH_KEY = "Company job boards (ATS)"
SHARD_VERSION = 1
# the fields one fetch changes on a board record (see _fetch_boards / _fetch_one); a shard hands back exactly these
FETCH_FIELDS = ("status", "last_try", "last_ok", "fails", "jobs", "fresher", "tech", "etag", "last_body")
COND_ATS = {"greenhouse", "lever", "ashby"}  # answer 304 to If-None-Match: an unchanged board costs one empty response
WATCH_MIN_AGE_H = 0.25    # never look at the same board twice within 15 minutes
WATCH_PER_FAST_RUN = 1500  # env RADAR_WATCH_BOARDS: watched boards per fast run, longest-unseen first (~1.5-3 min)


# Stored ETags carry this, so after a rule change every board is read in full once instead of staying "unchanged"
# under the old rules.
RULES = code_version("ats.py", "classify.py", "config.py", "boards.py", "aifin.py", "../data/aifin_companies.json")


def make_http() -> Http:
    return Http(host_intervals=HOST_INTERVALS)


# ----------------------------------------------------------------- registry

def load() -> dict:
    return load_json(BOARDS_PATH, {}) or {}


def save(boards: dict) -> None:
    atomic_write_json(BOARDS_PATH, boards, indent=None)


def prepare(path: str | None = None) -> dict:
    """The registry as a run sees it just before fetching: data/boards.json (or `path`, read only) synced with the seed
    companies, the Common Crawl harvest and the Workday catalogue. No network, nothing written."""
    boards = load_json(path or BOARDS_PATH, {}) or {}
    companies = load_json(os.path.join(ROOT, "data", "companies.json"), []) or []
    sync(boards, companies, extra_boards())
    return boards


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
    for c in aifin.boards():
        _add(boards, c["ats"], c["slug"], "aifin", c["name"], c.get("domain", ""))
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


def _spread(b: dict, lo: float, hi: float) -> float:
    """A refresh age between lo and hi hours, fixed per board: boards read in the same run drift apart instead of all
    coming due together again."""
    return lo + (hi - lo) * shard_of(board_key(b) + "#age", 1000) / 999


def _watched(b: dict) -> bool:
    """Looked at many times a day: a company with tech openings right now, or one we track by name (seed, big tech,
    funded, YC). Only on systems that answer "not modified", so looking is nearly free for both sides."""
    return b["ats"] in COND_ATS and (b.get("tech", 0) > 0 or PRIORITY.get(b.get("src"), 9) <= 2)


def _refresh_age(b: dict) -> float:
    """Hours after which a full run reads a live board again when it is neither hot nor watched."""
    if _low_value_workday(b):
        return 24 * 14  # ~11k such boards, 2 fresher jobs ever: a fortnightly look is plenty
    if PRIORITY.get(b.get("src"), 9) <= 2:
        return 5.5      # big employers on Workday & co. (no cheap "not modified" there)
    cond, busy = b["ats"] in COND_ATS, b.get("jobs", 0) > 0
    if cond and busy:
        return 0 if "tech" not in b else _spread(b, 6, 10)  # tech openings never counted yet: due at once
    if cond:
        return _spread(b, 24, 48)
    return _spread(b, 18, 26) if busy else _spread(b, 66, 84)


def select_due(boards: dict, mode: str, new_budget: int, hot_cap: int = 500) -> list[dict]:
    now = now_utc()
    hot, watch, rest, fresh, low = [], [], [], [], []
    for b in boards.values():
        age = _age_h(b.get("last_try"), now)
        fails = b.get("fails", 0)
        if fails and age < min(2 ** fails, 72):
            continue
        st = b.get("status", "new")
        if st == "dead":
            # a board that was live once is often back after a short 404: ask after a day, then at growing intervals
            if age >= min(24 * 30, max(24, _age_h(b.get("last_ok"), now) / 4)):
                fresh.append(b)
            continue
        if st == "new":
            fresh.append(b)
        elif b.get("fresher", 0) > 0:
            if b["ats"] in COND_ATS or age >= 0.9:  # elsewhere a look means many requests: at most about hourly
                hot.append(b)
        elif _watched(b):
            if age >= WATCH_MIN_AGE_H:
                watch.append(b)
        elif mode == "full" and age >= _refresh_age(b):
            (low if _low_value_workday(b) else rest).append(b)
    hot.sort(key=lambda b: -b.get("fresher", 0))
    watch.sort(key=lambda b: b.get("last_try") or "")  # longest unseen first, so every board gets its turn
    fresh.sort(key=lambda b: (PRIORITY.get(b.get("src"), 9), ATS_ORDER.get(b["ats"], 9), b["slug"]))
    if mode != "full":
        # fast runs: the hot boards (instant alerts), a turn of the watched ones, and brand-new boards we care about
        turn = watch[:int(os.environ.get("RADAR_WATCH_BOARDS", WATCH_PER_FAST_RUN))]
        new = [b for b in fresh if b.get("status") == "new" and PRIORITY.get(b.get("src"), 9) <= 1][:60]
        return hot[:hot_cap] + new + turn
    low.sort(key=lambda b: _age_h(b.get("last_try"), now), reverse=True)  # longest-unchecked first
    return hot + watch + rest + fresh[:new_budget] + low  # low-value Workday last: first to be deferred if time runs out


# ------------------------------------------------------------------ fetching

def _tech_title(job) -> bool:
    # titles that do not say what the work is ("Grad Intern", "Engineer I") go on to classify_job, which reads the description
    return may_be_tech(job.title, job.department or "")


def board_key(b: dict) -> str:
    return f"{b['ats']}:{b['slug'].lower()}"


def extra_boards() -> list[dict]:
    """Boards that come from code rather than data files: the Workday catalogue and verified high-pay ATS boards."""
    out: list[dict] = []
    try:
        from . import bigtech
        out += [{**w, "ats": "workday-early"} for w in getattr(bigtech, "WORKDAY_BOARDS", [])]
    except Exception:  # noqa: BLE001
        log.exception("bigtech Workday catalogue failed to load")
    try:
        from . import bigtech_more
        out += [dict(b) for b in getattr(bigtech_more, "PRIORITY_BOARDS", [])]
    except Exception:  # noqa: BLE001
        log.exception("bigtech_more priority boards failed to load")
    return out


# Workday's Cloudflare limit is shared by all *.myworkdayjobs.com tenants per IP: never run many tenants at once,
# and once this machine is being blocked, stop spending the run's time on low-value (bulk-list) Workday boards.
_WD_SEM = threading.BoundedSemaphore(4)
_WD_LOCK = threading.Lock()
_WD_BLOCKS = {"n": 0}
WD_BLOCK_LIMIT = 6


def _low_value_workday(b: dict) -> bool:
    """A Workday board from the bulk crawl lists that has never had a fresher job (hospitals, colleges, utilities...)."""
    return b["ats"].startswith("workday") and b.get("src") == "crawl" and not b.get("fresher", 0)


def reset_workday_breaker() -> None:
    with _WD_LOCK:
        _WD_BLOCKS["n"] = 0


class NotModified(Exception):
    """The board answered 304: nothing changed since the ETag we sent."""


class _Conditional:
    """Stands in for Http during one board fetch: sends the board's stored ETag and remembers the new one."""

    def __init__(self, http: Http, etag: str):
        self._http, self._etag, self.new_etag = http, etag, ""

    def __getattr__(self, name):
        return getattr(self._http, name)

    def get(self, url: str, **kw):
        if self._etag:
            kw["headers"] = {**(kw.get("headers") or {}), "If-None-Match": self._etag}
        resp = self._http.get(url, **kw)
        if resp.status_code == 304:
            raise NotModified()
        if resp.status_code == 200:
            self.new_etag = resp.headers.get("ETag") or ""
        return resp

    def get_json(self, url: str, **kw):
        resp = self.get(url, **kw)
        if resp.status_code != 200:
            raise HttpError(url, resp.status_code, resp.text[:300])
        return resp.json()


def _usable_etag(b: dict) -> str:
    """The stored ETag, unless the rules changed since or the board is due for its daily full read (which refreshes
    last_seen on its jobs and heals anything a lost run left out)."""
    rules, _, etag = (b.get("etag") or "").partition(" ")
    if not etag or rules != RULES or _age_h(b.get("last_body"), now_utc()) >= _spread(b, 18, 30):
        return ""
    return etag


def _fetch_one(http: Http, b: dict, keep):
    """One board -> (board, (open jobs, kept jobs), None | "partial") | (board, None, "unchanged" | "dead" | "deferred" | error)."""
    fn = ats.ADAPTERS.get(b["ats"])
    cond = _Conditional(http, _usable_etag(b)) if b["ats"] in COND_ATS else None
    first_fetch = b.get("status", "new") in ("new", "dead")  # whole backlog looks new: alert only on recent postings
    try:
        if b["ats"].startswith("workday"):
            if _low_value_workday(b) and _WD_BLOCKS["n"] >= WD_BLOCK_LIMIT:
                return b, None, "deferred"  # blocked this run: leave the board untouched for a later run
            with _WD_SEM:
                jobs = fn(http, b["slug"], b.get("name") or "")
        else:
            jobs = fn(cond or http, b["slug"], b.get("name") or "")
    except NotModified:
        return b, None, "unchanged"
    except HttpError as exc:
        if b["ats"].startswith("workday") and exc.status in (403, 429):
            with _WD_LOCK:
                _WD_BLOCKS["n"] += 1
        return b, None, ("dead" if exc.status in (404, 410) else f"http {exc.status}")
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        return b, None, ("dead" if "not found" in msg.lower() else msg[:80] or exc.__class__.__name__)
    total, kept, tech = len(jobs), [], 0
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
            tech += j.role_family in TECH_FAMILIES
            if keep(j):
                j.extra["board"] = board_key(b)
                if first_fetch:
                    j.extra["first_fetch"] = True
                kept.append(j)
        except Exception:  # noqa: BLE001
            continue
    b["tech"], b["last_body"] = tech, iso(now_utc())
    if cond and cond.new_etag:
        b["etag"] = f"{RULES} {cond.new_etag}"
    else:
        b.pop("etag", None)
    return b, (total, kept), "partial" if isinstance(jobs, Partial) else None


def _fetch_boards(http: Http, due: list[dict], keep, seconds: int = 0, workers: int = 16, grace: float | None = None) -> dict:
    """Fetch `due` boards in parallel and update their records in place. No board is started after the time budget
    (`seconds`, else env RADAR_BOARD_SECONDS); those count as deferred. With `grace`, in-flight fetches still running
    `grace` seconds after the budget are abandoned (their boards untouched) so a hung host cannot stall the caller.
    An unchanged board (304) counts as looked at but not as fetched: its jobs stay as they are. So does one that could
    only be read in part: its jobs are added, but none is taken for closed.
    Returns {jobs, per_company, fetched, touched, counts{ok, same, dead, failed, skipped, abandoned}, seconds}."""
    now = iso(now_utc())
    budget = seconds or int(os.environ.get("RADAR_BOARD_SECONDS", 14 * 60))
    deadline = time.time() + budget
    kept_all, per_company, done, touched = [], {}, set(), []
    counts = Counter(ok=0, same=0, dead=0, failed=0, skipped=0, abandoned=0)
    t0 = time.time()

    def work(b):
        if time.time() > deadline:
            return b, None, "deferred"
        try:
            return _fetch_one(http, b, keep)
        except Exception as exc:  # noqa: BLE001  one malformed board record must never end the scan
            return b, None, (str(exc)[:80] or exc.__class__.__name__)

    pool = ThreadPoolExecutor(max(1, workers))
    futs = [pool.submit(work, b) for b in due]
    handled = 0
    try:
        for f in as_completed(futs, timeout=None if grace is None else budget + grace):
            handled += 1
            b, res, err = f.result()
            if err == "deferred":
                counts["skipped"] += 1
                continue
            b["last_try"] = now
            touched.append(b)
            if err is None:
                total, kept = res
                b.update(status="live", last_ok=now, fails=0, jobs=total, fresher=len(kept))
                counts["ok"] += 1
                done.add(board_key(b))
                per_company[b.get("company_key", "")] = per_company.get(b.get("company_key", ""), 0) + total
                kept_all.extend(kept)
            elif err == "partial":
                total, kept = res
                b.update(status="live", last_ok=now, fails=0, jobs=max(total, b.get("jobs") or 0), fresher=max(len(kept), b.get("fresher") or 0))
                counts["ok"] += 1
                kept_all.extend(kept)
            elif err == "unchanged":
                b.update(last_ok=now, fails=0)
                counts["same"] += 1
            elif err == "dead":
                b.update(status="dead", fails=0, jobs=0, fresher=0, tech=0)
                b.pop("etag", None)
                counts["dead"] += 1
                done.add(board_key(b))
            else:
                b["fails"] = min(b.get("fails", 0) + 1, 8)
                counts["failed"] += 1
    except FuturesTimeout:
        counts["abandoned"] = len(futs) - handled
        log.warning("boards: %d fetch(es) still running %ss after the time budget; abandoned", counts["abandoned"], grace)
    finally:
        pool.shutdown(wait=grace is None, cancel_futures=grace is not None)
    return {"jobs": kept_all, "per_company": per_company, "fetched": done, "touched": touched, "counts": dict(counts),
            "seconds": round(time.time() - t0, 1)}


def _report(boards: dict, health: dict, stats: dict, counts: dict, kept: int, seconds: float, prefix: str = "",
            **extra) -> None:
    """The one Status-tab line (and stats row) for the board scan."""
    live = sum(1 for b in boards.values() if b.get("status") == "live")
    new_left = sum(1 for b in boards.values() if b.get("status") == "new")
    skipped = counts.get("skipped", 0) + counts.get("abandoned", 0)
    same = counts.get("same", 0)
    health[HEALTH_KEY] = (f"ok ({prefix}{counts.get('ok', 0) + same} boards checked, {same} unchanged, {kept} fresher-eligible jobs "
                          f"on the changed ones; {live} live, "
                          f"{new_left} not yet probed, {counts.get('dead', 0)} newly dead, {counts.get('failed', 0)} flaky, "
                          f"{skipped} deferred) {seconds:.0f}s")
    stats[HEALTH_KEY] = {"kind": "jobs", "status": "ok", "fetched": kept, "seconds": round(seconds, 1), **extra}


def fetch_due(http: Http, boards: dict, mode: str, keep, health: dict, stats: dict, new_budget: int = 1500,
              seconds: int = 0, workers: int = 16) -> tuple[list, dict, set]:
    """Fetch the boards that are due. Jobs are classified and filtered in the worker (`keep(job) -> bool`) so only
    fresher-eligible ones are held in memory. Returns (kept jobs, {company_key: open_role_count},
    {board keys fetched OK or newly found dead this run}): the last is the evidence used to close missing jobs."""
    due = select_due(boards, mode, new_budget)
    res = _fetch_boards(http, due, keep, seconds, workers)
    _report(boards, health, stats, res["counts"], len(res["jobs"]), res["seconds"])
    return res["jobs"], res["per_company"], res["fetched"]


# ------------------------------------------------------------------ sharding
# A full run's board scan split over N runners (separate machines, separate IPs, separate ATS rate limits).

def shard_of(key: str, of: int) -> int:
    """Stable partition of a board key: hashlib, because Python salts str hash() per process."""
    digest = hashlib.blake2b((key or "").lower().encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") % max(1, int(of))


def select_shard(boards: dict, shard: int, of: int, new_budget: int) -> list[dict]:
    """What a full run would fetch (hot + rest + new), restricted to partition `shard` of `of`; the new-board budget
    applies within the partition, so N shards together can probe N x new_budget never-fetched boards."""
    part = {k: b for k, b in boards.items() if shard_of(k, of) == shard}
    return select_due(part, "full", new_budget)


def run_shard(http: Http, boards: dict, shard: int, of: int, keep, new_budget: int, seconds: int = 0,
              workers: int = 24, grace: float = 120) -> dict:
    """Scan one shard and return the JSON-ready payload written to shard-I.json: the touched board records, the kept
    jobs (Job.to_dict, rebuilt with Job.from_dict), per-company open-role counts, fetched board keys and stats."""
    t0 = time.time()
    due = select_shard(boards, shard, of, new_budget)
    res = _fetch_boards(http, due, keep, seconds, workers, grace=grace)
    st = {**res["counts"], "selected": len(due), "kept": len(res["jobs"]), "seconds": round(time.time() - t0, 1)}
    payload = {
        "version": SHARD_VERSION, "shard": int(shard), "of": int(of), "created_at": iso(now_utc()), "new_budget": new_budget,
        "due": [board_key(b) for b in due],
        "boards": {board_key(b): dict(b) for b in res["touched"]},
        "jobs": [j.to_dict() for j in res["jobs"]],
        "per_company": res["per_company"],
        "fetched": sorted(res["fetched"]),
        "stats": st,
    }
    payload["health"] = (f"shard {shard}/{of}: {st['ok']} boards fetched + {st['same']} unchanged of {st['selected']} due, {st['kept']} fresher-eligible "
                         f"jobs, {st['dead']} newly dead, {st['failed']} flaky, {st['skipped']} deferred, "
                         f"{st['abandoned']} abandoned, {st['seconds']:.0f}s")
    log.info("boards %s", payload["health"])
    return payload


def shard_path(out_dir: str, shard: int) -> str:
    return os.path.join(out_dir, f"shard-{int(shard)}.json")


def write_shard(out_dir: str, payload: dict) -> str:
    path = shard_path(out_dir, payload["shard"])
    atomic_write_json(path, payload, indent=None)
    return path


def load_shards(path: str, max_age_h: float | None = None) -> list[dict]:
    """Valid shard payloads under `path` (searched recursively, so per-artifact sub-folders work too). Unreadable,
    foreign-version or stale (> max_age_h, env RADAR_SHARD_MAX_AGE_H, default 6 h) files are skipped; for a repeated
    (of, shard) the newest wins. A missing or empty directory gives []."""
    if not path or not os.path.isdir(path):
        return []
    max_age_h = max_age_h if max_age_h is not None else float(os.environ.get("RADAR_SHARD_MAX_AGE_H", 6))
    now = now_utc()
    best: dict = {}
    for fp in sorted(glob.glob(os.path.join(path, "**", "shard-*.json"), recursive=True)):
        try:
            with open(fp, encoding="utf-8") as fh:
                p = json.load(fh)
            of, shard = int(p["of"]), int(p["shard"])
            if p.get("version") != SHARD_VERSION or not 0 <= shard < of:
                raise ValueError(f"version {p.get('version')!r}, shard {shard}/{of}")
            if _age_h(p.get("created_at"), now) > max_age_h:
                log.warning("boards: shard file %s is stale (%s), ignored", os.path.basename(fp), p.get("created_at"))
                continue
        except Exception as exc:  # noqa: BLE001
            log.warning("boards: shard file %s unusable: %s", os.path.basename(fp), str(exc)[:120])
            continue
        cur = best.get((of, shard))
        if cur is None or (p.get("created_at") or "") > (cur.get("created_at") or ""):
            best[(of, shard)] = p
    return [best[k] for k in sorted(best)]


def _merge_board(boards: dict, key: str, rec: dict) -> None:
    """Fold a shard's fetch result for one board into the registry: only what a fetch changes, so whatever this run
    learned meanwhile (a better src or name from discovery/sync) survives."""
    cur = boards.get(key)
    if cur is None:
        if rec.get("ats") and rec.get("slug"):
            boards[key] = dict(rec)
        return
    for f in FETCH_FIELDS:
        if f in rec:
            cur[f] = rec[f]
    for f in ("name", "company_key"):
        if rec.get(f) and not cur.get(f):
            cur[f] = rec[f]


def apply_shards(http: Http, boards: dict, shards: list[dict], keep, health: dict, stats: dict, new_budget: int = 1500,
                 seconds: int = 0, workers: int = 16) -> tuple[list, dict, set]:
    """Use shard results in place of fetch_due: merge board records (status / backoff persist), rebuild the kept jobs,
    union per-company counts and fetched boards. Then fetch, within a small time budget (`seconds`, else env
    RADAR_SHARD_RESIDUAL_SECONDS, default 300), only what no shard covered: due boards of partitions whose shard file
    is missing, and brand-new boards of known companies added after the shards ran (YC / funding discovery).
    Same return value as fetch_due."""
    kept_all: list = []
    per_company: dict = {}
    done: set = set()
    claimed: set = set()
    counts = Counter(ok=0, same=0, dead=0, failed=0, skipped=0, abandoned=0)
    wall = 0.0
    bad = 0
    for p in shards:
        for key, rec in (p.get("boards") or {}).items():
            if isinstance(rec, dict):
                _merge_board(boards, key, rec)
        for d in p.get("jobs") or []:
            try:
                kept_all.append(Job.from_dict(d))
            except Exception:  # noqa: BLE001
                bad += 1
        for k, v in (p.get("per_company") or {}).items():
            per_company[k] = per_company.get(k, 0) + int(v or 0)
        done.update(p.get("fetched") or [])
        claimed.update(p.get("due") or [])
        st = p.get("stats") or {}
        for k in counts:
            counts[k] += int(st.get(k) or 0)
        wall = max(wall, float(st.get("seconds") or 0))
    if bad:
        log.warning("boards: %d shard job record(s) could not be rebuilt", bad)
    parts = {(int(p["of"]), int(p["shard"])) for p in shards}

    def uncovered(key: str, b: dict) -> bool:
        if key in claimed:
            return False
        if not any(shard_of(key, of) == i for of, i in parts):
            return True  # its shard failed or never ran
        return b.get("status", "new") == "new" and not b.get("last_try") and PRIORITY.get(b.get("src"), 9) <= 2

    rest = {k: b for k, b in boards.items() if uncovered(k, b)}
    due = select_due(rest, "full", new_budget) if rest else []
    residual = 0
    if due:
        res = _fetch_boards(http, due, keep, seconds or int(os.environ.get("RADAR_SHARD_RESIDUAL_SECONDS", 300)), workers)
        kept_all.extend(res["jobs"])
        for k, v in res["per_company"].items():
            per_company[k] = per_company.get(k, 0) + v
        done |= res["fetched"]
        for k in counts:
            counts[k] += res["counts"].get(k, 0)
        wall += res["seconds"]
        residual = len(due)
    of_n = max((of for of, _ in parts), default=0)
    prefix = f"{len(parts)}/{of_n} shards" + (f" + {residual} unsharded" if residual else "") + ": "
    _report(boards, health, stats, counts, len(kept_all), wall, prefix, shards=len(parts), unsharded=residual)
    log.info("boards: merged %d shard file(s): %d fresher-eligible jobs, %d boards fetched, %d residual",
             len(parts), len(kept_all), counts["ok"], residual)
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
