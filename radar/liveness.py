"""Link liveness: is a stored job still open, so you never waste an application on a dead posting?

Aggregators (SpeedyApply, FresherFlow, Open-Tech-Internships, Unstop, Himalayas, Simplify, WWR, ...) keep listing a
role long after the company closed it. check_jobs() asks the source of truth, cheapest and most certain first:

  1. a deadline in the record that passed more than a day ago             -> closed (no request)
  2. the ATS's own public API for that one posting                         -> open | closed
       Greenhouse boards-api, Lever postings API, Ashby posting GraphQL, Workday cxs, SmartRecruiters, Workable,
       Dover, Eightfold (Microsoft, Qualcomm, NVIDIA, ...), Oracle HCM (Oracle, JPMorgan, Honeywell, ...), Unstop
       Dover, Amazon job search too. A 404 counts as closed only once the board itself is shown to exist (a wrong slug
       must not kill a live job).
  3. the posting page itself (first READ_LIMIT bytes only): 404/410, a redirect to a generic careers/listing page,
     or a closed-text marker ("no longer accepting applications", "this job has expired", ...)

Timeouts, 401/403/429, 5xx and bot walls are never "closed": they are "unknown". Hosts the radar must not scrape
(LinkedIn, Indeed, Naukri, Glassdoor, ...) are never fetched.

apply_liveness() stores the verdict on each job (job["live"], shown on the site) and drops a job only when it was
seen closed by two checks at least CONFIRM_GAP apart (one flaky page never removes a good job).
"""
from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timedelta
from html import unescape
from urllib.parse import parse_qs, unquote, urlsplit

from . import evidence
from .util import iso, now_utc, parse_time

log = logging.getLogger("radar.liveness")

READ_LIMIT = 400_000            # bytes of a posting page we read at most
API_TIMEOUT = (6, 15)
PAGE_TIMEOUT = (6, 15)
READ_LIMITS = {"www.google.com": 1_400_000, "www.amazon.jobs": 1_000_000}  # these put megabytes of code before the posting
RECHECK_AFTER = timedelta(days=3)       # an open verdict is trusted this long
RECHECK_UNKNOWN = timedelta(days=1)     # an unknown verdict is retried sooner
CONFIRM_GAP = timedelta(hours=6)        # two closed verdicts this far apart drop the job
DEADLINE_GRACE = timedelta(days=1)
WORKERS = 8
PER_HOST = 2                    # concurrent checks against one host (Http also paces each host)
TOMBSTONE_DAYS = 60
SHARED_ZONES = ("myworkdayjobs.com", "oraclecloud.com", "greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com")
SERIAL = {"myworkdayjobs.com"}  # one request at a time: Workday's edge answers bursts with a 429 bot challenge

# never fetched (the user's standing rule), so a link there can only be "unknown"
NO_FETCH = ("linkedin.com", "indeed.com", "indeed.co.in", "naukri.com", "glassdoor.", "ambitionbox.com", "wellfound.com",
            "angel.co", "reddit.com", "ycombinator.com", "workatastartup.com")

CLOSED_MARKERS = (
    "no longer accepting applications", "no longer accepting responses",
    "is no longer accepting", "position has been filled", "role has been filled", "vacancy has been filled",
    "job is no longer available", "job is no longer open", "position is no longer available", "role is no longer available",
    "posting is no longer available", "job posting is no longer", "job you are looking for is no longer",
    "job you're looking for is no longer", "this job has expired", "this job posting has expired", "this posting has expired",
    "job has expired", "job listing has expired", "this position has expired", "this job is closed", "this position is closed",
    "this role is closed", "job has been closed", "position has been closed", "applications are closed",
    "applications have closed", "applications for this job are closed", "applications for this role are closed",
    "this opportunity is no longer", "opportunity has expired", "requisition is no longer", "no longer hiring for this",
    "this job is no longer", "this position is no longer", "this role is no longer", "job not available anymore",
)
_MARKER_RX = re.compile("|".join(re.escape(m) for m in CLOSED_MARKERS))
_SCRIPT_RX = re.compile(r"<(script|style|noscript|template)\b.*?</\1\s*>", re.I | re.S)
_TAG_RX = re.compile(r"<[^>]+>")
_WS_RX = re.compile(r"\s+")
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

# careers / listing pages a dead posting typically redirects to
_GENERIC_LAST = {"", "careers", "career", "jobs", "job", "openings", "positions", "opportunities", "vacancies", "join-us",
                 "joinus", "search", "job-search", "jobsearch", "search-jobs", "all-jobs", "en", "en-us", "en_us", "home",
                 "open-positions", "current-openings", "work-with-us", "company", "404", "not-found", "notfound", "error"}
_ERROR_QUERY = ("error=true", "not_found=true", "notfound", "jobnotfound", "job_not_found", "expired=true", "closed=true")

EIGHTFOLD = {  # career host -> domain parameter of /api/pcsx/position_details (same hosts as bigtech.py)
    "apply.careers.microsoft.com": "microsoft.com", "careers.qualcomm.com": "qualcomm.com", "jobs.nvidia.com": "nvidia.com",
    "paypal.eightfold.ai": "paypal.com", "micron.eightfold.ai": "micron.com", "morganstanley.eightfold.ai": "morganstanley.com",
    "citi.eightfold.ai": "citi.com",
}
ORACLE_ALIAS = {"careers.oracle.com": "eeho.fa.us2.oraclecloud.com"}  # Oracle's own site fronts its HCM tenant

_ASHBY_JOB_Q = ("query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) { "
                "jobPosting(organizationHostedJobsPageName: $organizationHostedJobsPageName, jobPostingId: $jobPostingId) "
                "{ id title isListed descriptionHtml } }")
_ASHBY_ORG_Q = ("query ApiOrganizationFromHostedJobsPageName($organizationHostedJobsPageName: String!) { organization: "
                "organizationFromHostedJobsPageName(organizationHostedJobsPageName: $organizationHostedJobsPageName) { name } }")


class Verdict(dict):
    """{"status": open|closed|unknown, "why": str, "checked_at": iso, "via": api|page|record, "url": checked url}"""


def _v(status: str, why: str, via: str, url: str = "", now: datetime | None = None) -> Verdict:
    return Verdict(status=status, why=why[:160], checked_at=iso(now or now_utc()), via=via, url=_safe(url))


def _safe(url: str) -> str:
    return (url or "").split("#", 1)[0].split("?", 1)[0][:300]


def _host(url: str) -> str:
    try:
        return urlsplit(url).netloc.lower().split("@")[-1].split(":")[0]
    except ValueError:
        return ""


def _no_fetch(host: str) -> bool:
    return any(host == d or host.endswith("." + d) or (d.endswith(".") and d in host) for d in NO_FETCH)


def family(host: str) -> str:
    """Concurrency key: hosts of one provider share a gate (every Workday tenant sits behind one Cloudflare zone)."""
    for suffix in SHARED_ZONES:
        if host == suffix or host.endswith("." + suffix):
            return suffix
    return host


def _soft_fail(status: int) -> bool:
    """Responses that say nothing about the job: rate limits, bot walls, server trouble."""
    return status in (401, 403, 405, 406, 408, 409, 425, 429, 451) or status >= 500


# ------------------------------------------------------------------ context

class _Ctx:
    """Per-call caches (does this board exist?) and per-host concurrency gates."""

    def __init__(self, http, now: datetime):
        self.http = http
        self.now = now
        self._boards: dict[str, bool | None] = {}
        self._lock = threading.Lock()
        self._gates: dict[str, threading.Semaphore] = {}
        self._blocked: set[str] = set()
        self._seen = threading.local()  # what this thread last read: the posting's API answer or page

    def remember(self, kind: str, url: str, content) -> None:
        self._seen.last = (kind, url, content)

    def recall(self) -> tuple[str, str, object]:
        return getattr(self._seen, "last", None) or ("", "", None)

    def gate(self, host: str) -> threading.Semaphore:
        fam = family(host)
        with self._lock:
            return self._gates.setdefault(fam, threading.Semaphore(1 if fam in SERIAL else PER_HOST))

    def board_exists(self, key: str, fn) -> bool | None:
        """Cached fn() -> True (board answers) | False (board missing) | None (could not tell)."""
        with self._lock:
            if key in self._boards:
                return self._boards[key]
        try:
            res = fn()
        except Exception:  # noqa: BLE001
            res = None
        with self._lock:
            self._boards[key] = res
        return res

    # thin wrappers: never raise, return (status, body_text, json_or_None)
    def get(self, url: str, **kw):
        return self._call("get", url, **kw)

    def post(self, url: str, **kw):
        return self._call("post", url, **kw)

    def block(self, url: str) -> None:
        with self._lock:
            self._blocked.add(_host(url))

    def blocked(self, url: str) -> bool:
        with self._lock:
            return _host(url) in self._blocked

    def _call(self, method: str, url: str, **kw):
        """A host that rate-limited us (429) or put up a bot wall (403, Cloudflare challenge) is not asked again this
        call: its remaining jobs come back "unknown" and are retried a day later. Walls are never bypassed."""
        if self.blocked(url):
            return 429, "skipped: host rate-limited earlier in this check", None
        kw.setdefault("timeout", API_TIMEOUT)
        kw.setdefault("retries", 0)
        headers = {"Accept": "application/json"}
        headers.update(kw.pop("headers", None) or {})
        try:
            resp = getattr(self.http, method)(url, headers=headers, **kw)
        except Exception as exc:  # noqa: BLE001  timeouts, connection errors, too large
            return -1, type(exc).__name__, None
        if resp.status_code in (403, 429):
            self.block(url)
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001
            data = None
        if resp.status_code == 200 and data is not None:
            self.remember("api", url, data)
        return resp.status_code, (resp.text or "")[:400], data


def _exists_status(ctx: _Ctx, url: str, ok=lambda d: True) -> bool | None:
    code, _, data = ctx.get(url)
    if code == 200:
        return bool(ok(data))
    if code == 404:
        return False
    return None


def _api_verdict(ctx: _Ctx, url: str, code: int, body: str, board_key: str | None, board_fn, name: str) -> Verdict:
    """Shared reading of an ATS 'one posting' response: 200 open, 404 closed if the board exists, else unknown."""
    if code == 200:
        return _v("open", f"{name} API lists it", "api", url, ctx.now)
    if code in (404, 410):
        if board_key is None:
            return _v("closed", f"{name} API: posting not found ({code})", "api", url, ctx.now)
        exists = ctx.board_exists(board_key, board_fn)
        if exists:
            return _v("closed", f"{name} API: posting gone, board still live", "api", url, ctx.now)
        return _v("unknown", f"{name} API 404 and board not confirmed", "api", url, ctx.now)
    if code < 0:
        return _v("unknown", f"{name} API {body}", "api", url, ctx.now)
    return _v("unknown", f"{name} API HTTP {code}", "api", url, ctx.now)


# --------------------------------------------------------- per-ATS checkers
# each: (ctx, url, job) -> Verdict | None   (None: this checker does not handle the URL)

def _gh_board_from_job(job: dict) -> str:
    board = str((job.get("extra") or {}).get("board") or "")
    return board.split(":", 1)[1] if board.startswith("greenhouse:") else ""


def check_greenhouse(ctx: _Ctx, url: str, job: dict) -> Verdict | None:
    host, parts = _host(url), urlsplit(url)
    path = [p for p in parts.path.split("/") if p]
    slug = jid = ""
    if "greenhouse.io" in host and not host.startswith("boards-api"):
        if len(path) >= 3 and path[1] == "jobs" and path[2].isdigit():
            slug, jid = path[0], path[2]
        elif path[:2] == ["embed", "job_app"]:
            q = parse_qs(parts.query)
            slug, jid = (q.get("for") or [""])[0], (q.get("token") or [""])[0]
    if not jid:
        q = parse_qs(parts.query)
        gh = (q.get("gh_jid") or [""])[0]
        if gh.isdigit():
            slug, jid = _gh_board_from_job(job), gh
    if not jid:
        return None
    if not slug:
        return _v("unknown", "greenhouse job id without a known board", "api", url, ctx.now)
    api = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{jid}"
    code, body, _ = ctx.get(api)
    return _api_verdict(ctx, api, code, body, f"gh:{slug.lower()}",
                        lambda: _exists_status(ctx, f"https://boards-api.greenhouse.io/v1/boards/{slug}"), "Greenhouse")


def check_lever(ctx: _Ctx, url: str, job: dict) -> Verdict | None:
    host = _host(url)
    if host not in ("jobs.lever.co", "jobs.eu.lever.co"):
        return None
    path = [p for p in urlsplit(url).path.split("/") if p]
    if len(path) < 2 or not re.fullmatch(_UUID, path[1], re.I):
        return None
    api_host = "api.eu.lever.co" if ".eu." in host else "api.lever.co"
    slug, pid = path[0], path[1]
    api = f"https://{api_host}/v0/postings/{slug}/{pid}"
    code, body, _ = ctx.get(api)
    return _api_verdict(ctx, api, code, body, f"lever:{api_host}:{slug.lower()}",
                        lambda: _exists_status(ctx, f"https://{api_host}/v0/postings/{slug}?limit=1&mode=json"), "Lever")


def check_ashby(ctx: _Ctx, url: str, job: dict) -> Verdict | None:
    if _host(url) != "jobs.ashbyhq.com":
        return None
    path = [p for p in urlsplit(url).path.split("/") if p]
    if len(path) < 2 or not re.fullmatch(_UUID, path[1], re.I):
        return None
    slug, pid = unquote(path[0]), path[1]
    gql = "https://jobs.ashbyhq.com/api/non-user-graphql"
    code, body, data = ctx.post(f"{gql}?op=ApiJobPosting", json={
        "operationName": "ApiJobPosting", "query": _ASHBY_JOB_Q,
        "variables": {"organizationHostedJobsPageName": slug, "jobPostingId": pid}})
    if code != 200 or not isinstance(data, dict) or "data" not in data:
        return _v("unknown", f"Ashby API HTTP {code}" if code > 0 else f"Ashby API {body}", "api", url, ctx.now)
    if (data.get("data") or {}).get("jobPosting"):
        return _v("open", "Ashby API lists it", "api", url, ctx.now)

    def org():
        c, _, d = ctx.post(f"{gql}?op=ApiOrganizationFromHostedJobsPageName", json={
            "operationName": "ApiOrganizationFromHostedJobsPageName", "query": _ASHBY_ORG_Q,
            "variables": {"organizationHostedJobsPageName": slug}})
        if c != 200 or not isinstance(d, dict):
            return None
        return bool((d.get("data") or {}).get("organization"))

    if ctx.board_exists(f"ashby:{slug.lower()}", org):
        return _v("closed", "Ashby API: posting gone, board still live", "api", url, ctx.now)
    return _v("unknown", "Ashby posting missing and board not confirmed", "api", url, ctx.now)


def check_workday(ctx: _Ctx, url: str, job: dict) -> Verdict | None:
    host = _host(url)
    if not host.endswith(".myworkdayjobs.com"):
        return None
    path = [p for p in urlsplit(url).path.split("/") if p]
    if path and re.fullmatch(r"[a-z]{2}(-[A-Za-z]{2})?", path[0]):
        path = path[1:]  # locale prefix
    if "job" not in path or path.index("job") != 1 or len(path) < 3:
        return None
    tenant, site, rest = host.split(".")[0], path[0], "/".join(path[2:])
    api = f"https://{host}/wday/cxs/{tenant}/{site}/job/{rest}"
    code, body, data = ctx.get(api)
    if code == 200 and isinstance(data, dict):
        info = data.get("jobPostingInfo") or {}
        if info and (info.get("canApply") is False or info.get("posted") is False):
            return _v("closed", "Workday: posting no longer accepts applications", "api", api, ctx.now)
        if info:
            return _v("open", "Workday API lists it", "api", api, ctx.now)
        return _v("unknown", "Workday API: empty answer", "api", api, ctx.now)
    if code == 404 and ("not found" in body.lower() or "errorCode" in body):
        return _v("closed", "Workday API: posting not found", "api", api, ctx.now)
    return _v("unknown", f"Workday API HTTP {code}" if code > 0 else f"Workday API {body}", "api", api, ctx.now)


def check_smartrecruiters(ctx: _Ctx, url: str, job: dict) -> Verdict | None:
    if _host(url) not in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com"):
        return None
    path = [p for p in urlsplit(url).path.split("/") if p]
    if len(path) < 2:
        return None
    m = re.match(r"(\d{6,})", path[1])
    if not m:
        return None
    company, pid = path[0], m.group(1)
    api = f"https://api.smartrecruiters.com/v1/companies/{company}/postings/{pid}"
    code, body, _ = ctx.get(api)
    return _api_verdict(ctx, api, code, body, f"sr:{company.lower()}", lambda: _exists_status(
        ctx, f"https://api.smartrecruiters.com/v1/companies/{company}/postings?limit=1",
        lambda d: isinstance(d, dict) and (d.get("totalFound") or 0) > 0), "SmartRecruiters")


def check_workable(ctx: _Ctx, url: str, job: dict) -> Verdict | None:
    if _host(url) != "apply.workable.com":
        return None
    path = [p for p in urlsplit(url).path.split("/") if p]
    if len(path) < 3 or path[1] != "j":
        return None
    slug, code_ = path[0], path[2]
    api = f"https://apply.workable.com/api/v2/accounts/{slug}/jobs/{code_}"
    code, body, _ = ctx.get(api)
    return _api_verdict(ctx, api, code, body, f"workable:{slug.lower()}",
                        lambda: _exists_status(ctx, f"https://apply.workable.com/api/v1/widget/accounts/{slug}"), "Workable")


def check_dover(ctx: _Ctx, url: str, job: dict) -> Verdict | None:
    host = _host(url)
    if host not in ("app.dover.io", "jobs.dover.com"):
        return None
    m = re.search(_UUID, urlsplit(url).path, re.I)
    if not m:
        return None
    api = f"https://app.dover.io/api/v1/inbound/application-portal-job/{m.group(0)}"
    code, body, data = ctx.get(api)
    if code == 200 and isinstance(data, dict):
        if data.get("active") is False:
            return _v("closed", "Dover: job marked inactive", "api", api, ctx.now)
        return _v("open", "Dover API lists it", "api", api, ctx.now)
    if code == 404:
        return _v("closed", "Dover API: posting not found", "api", api, ctx.now)
    return _v("unknown", f"Dover API HTTP {code}" if code > 0 else f"Dover API {body}", "api", api, ctx.now)


def check_eightfold(ctx: _Ctx, url: str, job: dict) -> Verdict | None:
    host = _host(url)
    if host not in EIGHTFOLD:
        return None
    m = re.search(r"/job/(\d{6,})", urlsplit(url).path)
    if not m:
        return None
    api = f"https://{host}/api/pcsx/position_details"
    code, body, data = ctx.get(api, params={"position_id": m.group(1), "domain": EIGHTFOLD[host], "hl": "en"})
    if code == 200 and isinstance(data, dict) and (data.get("data") or {}).get("id"):
        return _v("open", "career-site API lists it", "api", api, ctx.now)
    if code == 404 and "not found" in body.lower():
        return _v("closed", "career-site API: position not found", "api", api, ctx.now)
    return _v("unknown", f"career-site API HTTP {code}" if code > 0 else f"career-site API {body}", "api", api, ctx.now)


def check_oracle(ctx: _Ctx, url: str, job: dict) -> Verdict | None:
    host = _host(url)
    api_host = ORACLE_ALIAS.get(host) or (host if host.endswith(".oraclecloud.com") else "")
    if not api_host:
        return None
    full = url if host not in ORACLE_ALIAS else url.replace("#", "/")
    m = re.search(r"/sites/([A-Za-z0-9_]+)/(?:job|requisitions/preview)/(\d+)", full)
    if not m:
        return None
    site, rid = m.group(1), m.group(2)
    api = f"https://{api_host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
    code, body, data = ctx.get(api, params={"onlyData": "true", "finder": f'ById;Id="{rid}",siteNumber={site}'})
    if code == 200 and isinstance(data, dict) and "items" in data:
        if data.get("items"):
            return _v("open", "Oracle HCM API lists it", "api", api, ctx.now)
        return _v("closed", "Oracle HCM API: requisition no longer posted", "api", api, ctx.now)
    return _v("unknown", f"Oracle HCM API HTTP {code}" if code > 0 else f"Oracle HCM API {body}", "api", api, ctx.now)


def check_unstop(ctx: _Ctx, url: str, job: dict) -> Verdict | None:
    if _host(url) not in ("unstop.com", "www.unstop.com"):
        return None
    m = re.search(r"-(\d{5,})/?$", urlsplit(url).path)
    if not m:
        return None
    api = f"https://unstop.com/api/public/competition/{m.group(1)}"
    code, body, data = ctx.get(api)
    comp = ((data or {}).get("data") or {}).get("competition") if isinstance(data, dict) else None
    if code == 200 and isinstance(comp, dict):
        req = comp.get("regnRequirements") or {}
        end = parse_time(req.get("end_regn_dt"))
        if comp.get("regn_open") in (0, False, "0"):
            return _v("closed", "Unstop: registrations closed", "api", api, ctx.now)
        if end and end + timedelta(hours=1) < ctx.now:
            return _v("closed", f"Unstop: registration ended {str(req.get('end_regn_dt'))[:10]}", "api", api, ctx.now)
        return _v("open", "Unstop API: registrations open", "api", api, ctx.now)
    if code == 404:
        return _v("closed", "Unstop API: listing not found", "api", api, ctx.now)
    return _v("unknown", f"Unstop API HTTP {code}" if code > 0 else f"Unstop API {body}", "api", api, ctx.now)


def check_amazon(ctx: _Ctx, url: str, job: dict) -> Verdict | None:
    """Amazon's posting pages answer 200 for any number, even one that never existed: only its job search tells."""
    if _host(url) not in ("www.amazon.jobs", "amazon.jobs", "atoz.amazon"):
        return None
    m = re.search(r"/jobs?/(\d{6,})", urlsplit(url).path)
    if not m:
        return None
    api = "https://www.amazon.jobs/en/search.json"
    code, body, data = ctx.get(api, params={"base_query": m.group(1), "result_limit": 5})
    if code == 200 and isinstance(data, dict) and isinstance(data.get("jobs"), list):
        hit = next((x for x in data["jobs"] if str(x.get("id_icims")) == m.group(1)), None)
        if hit:
            ctx.remember("api", api, hit)
            return _v("open", "Amazon's job search lists it", "api", url, ctx.now)
        try:  # student programmes are missing from the search, but their page still names the job
            _, final, _, text = _fetch_page(ctx.http, url)
        except Exception as exc:  # noqa: BLE001
            return _v("unknown", f"Amazon posting page: {type(exc).__name__}", "page", url, ctx.now)
        if f"Job ID: {m.group(1)}" in text:
            ctx.remember("page", final, text)
            return _v("open", "Amazon's posting page still shows it", "page", url, ctx.now)
        return _v("closed", "Amazon's job search no longer lists it", "api", url, ctx.now)
    return _v("unknown", f"Amazon job search HTTP {code}" if code > 0 else f"Amazon job search {body}", "api", url, ctx.now)


CHECKERS = (check_greenhouse, check_lever, check_ashby, check_workday, check_smartrecruiters, check_workable,
            check_dover, check_eightfold, check_oracle, check_unstop, check_amazon)


def _by_api(ctx: _Ctx, url: str, job: dict) -> Verdict | None:
    """The first checker that knows this URL, or None."""
    for fn in CHECKERS:
        try:
            v = fn(ctx, url, job)
        except Exception as exc:  # noqa: BLE001
            v = _v("unknown", f"{fn.__name__} failed: {type(exc).__name__}", "api", url, ctx.now)
        if v is not None:
            return v
    return None


# ------------------------------------------------------------ page fallback

def _fetch_page(http, url: str):
    """(status, final_url, n_redirects, text<=READ_LIMIT). Streams and stops after READ_LIMIT bytes when the client
    exposes its session (radar.http.Http); otherwise falls back to a plain get (test fakes)."""
    session, pace = getattr(http, "session", None), getattr(http, "_pace", None)
    if session is None or pace is None:
        resp = http.get(url, timeout=PAGE_TIMEOUT, retries=0, headers={"Accept": "text/html,*/*;q=0.8"})
        return resp.status_code, getattr(resp, "url", url) or url, len(getattr(resp, "history", []) or []), \
            (resp.text or "")[:READ_LIMIT]
    host = _host(url)
    pace(host)
    resp = session.get(url, timeout=PAGE_TIMEOUT, stream=True, allow_redirects=True,
                       headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
    try:
        buf = bytearray()
        limit = READ_LIMITS.get(host, READ_LIMIT)
        for chunk in resp.iter_content(32768):
            buf.extend(chunk)
            if len(buf) >= limit:
                break
        enc = resp.encoding or "utf-8"
        try:
            text = bytes(buf).decode(enc, errors="replace")
        except LookupError:
            text = bytes(buf).decode("utf-8", errors="replace")
        try:
            stats = getattr(http, "stats", None)
            if stats is not None:
                stats[f"{host}:{resp.status_code}"] += 1
        except Exception:  # noqa: BLE001
            pass
        return resp.status_code, resp.url or url, len(resp.history or []), text
    finally:
        resp.close()


def _segments(url: str) -> list[str]:
    return [p for p in urlsplit(url).path.lower().split("/") if p]


def generic_redirect(orig: str, final: str) -> bool:
    """True when a posting URL ended up on an error/listing page: '?error=true', the site root, a bare /careers or
    /jobs page, or a strict parent of the original path."""
    if not final or _safe(final).rstrip("/").lower() == _safe(orig).rstrip("/").lower():
        return False
    fq = (urlsplit(final).query or "").lower()
    if any(k in fq for k in _ERROR_QUERY):
        return True
    o, f = _segments(orig), _segments(final)
    if not o and not parse_qs(urlsplit(orig).query):
        return False  # the stored link was already a generic page
    if not f:
        return True
    if len(f) < len(o) and o[:len(f)] == f:
        return True
    return len(f) <= 2 and f[-1] in _GENERIC_LAST and len(o) > len(f)


def page_text(html_text: str) -> str:
    s = _SCRIPT_RX.sub(" ", html_text)
    s = _TAG_RX.sub(" ", s)
    return _WS_RX.sub(" ", unescape(s)).lower().replace("’", "'")


def closed_marker(html_text: str) -> str:
    m = _MARKER_RX.search(page_text(html_text))
    return m.group(0) if m else ""


def check_page(ctx: _Ctx, url: str, job: dict, follow: bool = True) -> Verdict:
    host = _host(url)
    if not host:
        return _v("unknown", "no usable link", "page", url, ctx.now)
    if _no_fetch(host):
        return _v("unknown", f"{host} is never fetched", "page", url, ctx.now)
    if ctx.blocked(url):
        return _v("unknown", "host rate-limited earlier in this check", "page", url, ctx.now)
    try:
        code, final, hops, text = _fetch_page(ctx.http, url)
    except Exception as exc:  # noqa: BLE001
        return _v("unknown", f"page fetch failed: {type(exc).__name__}", "page", url, ctx.now)
    if code in (403, 429):
        ctx.block(url)
    if code in (404, 410):
        return _v("closed", f"posting page HTTP {code}", "page", url, ctx.now)
    if _soft_fail(code) or code >= 400:
        return _v("unknown", f"posting page HTTP {code}", "page", url, ctx.now)
    if hops and generic_redirect(url, final):
        return _v("closed", f"redirected to a generic page ({_safe(final)[:80]})", "page", url, ctx.now)
    if hops and code == 200 and _host(final) != host:  # a short link (zapply, vansh): ask the system it leads to
        v = _by_api(ctx, final, job)
        if v is not None and v["status"] != "unknown":
            return v
    if code == 200:
        if "just a moment" in text[:3000].lower() and "challenge" in text.lower():
            return _v("unknown", "bot wall", "page", url, ctx.now)
        official = evidence.official_link(_host(final), text) if follow else ""
        if official and not _no_fetch(_host(official)):  # a relay page: the company's own posting decides
            v = _by_api(ctx, official, job) or check_page(ctx, official, job, follow=False)
            v["official"] = official
            if v["status"] != "unknown":
                return v
        ctx.remember("page", final, text)
        mk = closed_marker(text)
        if mk:
            return _v("closed", f'page says "{mk}"', "page", url, ctx.now)
        v = _v("open", "page loads, no closed notice", "page", url, ctx.now)
        if official:
            v["official"] = official
        return v
    return _v("unknown", f"posting page HTTP {code}", "page", url, ctx.now)


# ------------------------------------------------------------------ driver

def _deadline_passed(job: dict, now: datetime) -> str:
    dl = (job.get("extra") or {}).get("deadline") or job.get("deadline")
    dt = parse_time(dl) if dl else None
    if dt and dt + DEADLINE_GRACE < now:
        return str(dl)[:10]
    return ""


def links_of(job: dict) -> list[str]:
    """Links to check, most authoritative first: the apply link when it points at an ATS, then the posting URL."""
    out = []
    for u in (job.get("official_url"), job.get("apply_url"), job.get("url")):
        u = (u or "").strip()
        if u.startswith(("http://", "https://")) and u not in out:
            out.append(u)
    return out


def check_one(ctx: _Ctx, job: dict) -> Verdict:
    """Verdict for one job, with what its posting asks for (v["req"], see evidence.py) when it is open."""
    ctx.remember("", "", None)
    v = _status(ctx, job)
    if v["status"] == "open":
        kind, url, content = ctx.recall()
        try:
            if kind == "api":
                v["req"] = evidence.judge(job, evidence.api_text(url, content))
            elif kind == "page":
                v["req"] = evidence.judge(job, *evidence.page_text(_host(url), content))
        except Exception as exc:  # noqa: BLE001
            log.debug("requirements of %s unreadable: %s", job.get("url"), exc)
        v.setdefault("req", {"status": "unread", "why": "", "rules": evidence.RULES})
    return v


def _status(ctx: _Ctx, job: dict) -> Verdict:
    """Open, closed or unknown. An API answer on any of its links wins; otherwise the first fetchable page decides."""
    dl = _deadline_passed(job, ctx.now)
    if dl:
        v = _v("closed", f"deadline {dl} has passed", "record", job.get("url", ""), ctx.now)
        v["certain"] = True
        return v
    links = links_of(job)
    fallback: Verdict | None = None
    api_handled = set()
    for u in links:
        v = _by_api(ctx, u, job)
        if v is None:
            continue
        if v["status"] != "unknown":
            return v
        api_handled.add(u)  # its page is a JS shell / the same backend: a page fetch would prove nothing
        fallback = fallback or v
    for u in links:
        if u in api_handled or _no_fetch(_host(u)):
            continue
        v = check_page(ctx, u, job)
        if v["status"] != "unknown":
            return v
        fallback = fallback or v
    return fallback or _v("unknown", "no fetchable link", "page", links[0] if links else "", ctx.now)


def due(job: dict, now: datetime) -> int | None:
    """Priority bucket (lower first) or None when the job needs no check now.
    0: closed once, waiting for its confirming check; 1: never checked; 2: its requirements were never read; 3: stale."""
    if job.get("closed_at") or not links_of(job):
        return None
    live = job.get("live") or {}
    at = parse_time(live.get("checked_at"))
    if not at:
        return 1
    age = now - at
    if live.get("status") == "closed":
        return 0 if age >= CONFIRM_GAP else None
    if live.get("status") == "open" and (job.get("req") or {}).get("rules") != evidence.RULES:
        return 2  # never read, or read under older rules
    limit = RECHECK_UNKNOWN if live.get("status") == "unknown" else RECHECK_AFTER
    return 3 if age >= limit else None


def check_jobs(http, jobs: list[dict], budget_seconds: int = 240, max_checks: int = 150,
               now: datetime | None = None) -> dict[str, dict]:
    """Check the most important due jobs within the time budget. Returns {job_id: verdict}; jobs not reached (budget
    or max_checks) are simply absent and stay due for the next run."""
    now = now or now_utc()
    t_end = time.monotonic() + max(1, budget_seconds)
    picked = []
    for j in jobs:
        b = due(j, now) if j.get("id") else None
        if b is not None:
            picked.append((b, -(j.get("score") or 0), j))
    picked.sort(key=lambda x: (x[0], x[1]))
    queue = [j for _, _, j in picked[:max(0, max_checks)]]
    if not queue:
        return {}
    ctx = _Ctx(http, now)
    out: dict[str, dict] = {}

    def task(job: dict):
        if time.monotonic() > t_end:
            return job["id"], None
        host = _host((links_of(job) or [""])[0])
        with ctx.gate(host):
            if time.monotonic() > t_end:
                return job["id"], None
            links = links_of(job)
            if links and all(ctx.blocked(u) for u in links):
                return job["id"], None  # never asked: stays due instead of counting as checked for a day
            return job["id"], check_one(ctx, job)

    pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="liveness")
    try:
        pending = {pool.submit(task, j) for j in queue}
        while pending:
            left = t_end - time.monotonic()
            if left <= 0:
                break
            done, pending = wait(pending, timeout=left, return_when=FIRST_COMPLETED)
            for f in done:
                try:
                    jid, v = f.result()
                except Exception as exc:  # noqa: BLE001
                    log.debug("liveness task failed: %s", exc)
                    continue
                if v is not None:
                    out[jid] = dict(v)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    c = {s: sum(1 for v in out.values() if v["status"] == s) for s in ("open", "closed", "unknown")}
    log.info("liveness: checked %d of %d due (%s)", len(out), len(picked), c)
    return out


# ----------------------------------------------------------------- results

def _tomb_keys(job: dict) -> list[str]:
    """id and exact posting links. Never company+title: big employers reuse one title for many live requisitions."""
    keys = [f"id:{job.get('id')}"] if job.get("id") else []
    for u in links_of(job):
        # many career sites have one page for all jobs and the number in the query (stripe.com/jobs/search?gh_jid=8332467)
        q = "&".join(sorted(f"{k}={v}".lower() for k, vs in parse_qs(urlsplit(u).query).items() for v in vs
                            if re.search(r"\d{4,}", v) and not k.lower().startswith(("utm_", "gh_src"))))
        keys.append(f"url:{_safe(u).rstrip('/').lower()}" + (f"?{q}" if q else ""))
    return keys


def is_dead(job: dict, tombstones: dict | None) -> bool:
    """True when this (freshly fetched) job was confirmed closed earlier: same id or same posting link."""
    if not tombstones:
        return False
    for k in _tomb_keys(job):
        if k in tombstones:
            _, _, rules = str(tombstones[k]).partition("|")
            if not rules or rules == evidence.RULES:  # ruled out under older rules: judged afresh
                return True
    return False


def forget_rule_tombstones(state: dict) -> int:
    """Once: tombstones from before they said why they were made. Those on company APIs were mostly set by a rule (138 of 156
    postings were still open), and a posting that did close is not on its board to come back."""
    if state.get("tombstones_v") == 2:
        return 0
    state["tombstones_v"], dead = 2, state.get("dead_jobs") or {}
    old = [k for k in dead if k.startswith("id:") or re.search(r"greenhouse\.io|lever\.co|ashbyhq\.com|smartrecruiters\.com|gh_jid=", k)]
    for k in old:
        del dead[k]
    return len(old)


def bury_by_rule(job: dict, tombstones: dict) -> None:
    _bury(job, tombstones, now_utc(), evidence.RULES)


def _bury(job: dict, tombstones: dict | None, now: datetime, rules: str = "") -> None:
    if tombstones is not None:
        for k in _tomb_keys(job):
            tombstones[k] = iso(now) + (f"|{rules}" if rules else "")


def apply_liveness(state_jobs: dict, results: dict, now: datetime | None = None,
                   tombstones: dict | None = None, refuted: dict | None = None) -> dict:
    """Store each verdict on its job (job["live"]) and drop jobs confirmed closed: two closed verdicts at least
    CONFIRM_GAP apart, or one certain one (deadline passed). Dropped jobs are remembered in `tombstones`
    (state["dead_jobs"]) so an aggregator that still lists them can't bring them back. A job whose own posting asks for
    experience goes the same way at once, and its company|title is noted in `refuted`. Returns counts."""
    now = now or now_utc()
    counts = {"open": 0, "closed_once": 0, "dropped": 0, "unknown": 0, "not_fresher": 0}
    for jid, v in (results or {}).items():
        job = state_jobs.get(jid)
        if not job or not isinstance(v, dict):
            continue
        prev = job.get("live") or {}
        live = {k: v.get(k) for k in ("status", "why", "checked_at", "via", "url") if v.get(k) is not None}
        if v.get("status") == "closed":
            first = prev.get("closed_since") if prev.get("status") == "closed" else None
            live["closed_since"] = first or v.get("checked_at")
            live["closed_checks"] = (prev.get("closed_checks") or 0) + 1 if prev.get("status") == "closed" else 1
            t0, t1 = parse_time(live["closed_since"]), parse_time(v.get("checked_at")) or now
            confirmed = v.get("certain") or (live["closed_checks"] >= 2 and t0 is not None and t1 - t0 >= CONFIRM_GAP)
            if confirmed:
                _bury(job, tombstones, now)
                del state_jobs[jid]
                counts["dropped"] += 1
                continue
            counts["closed_once"] += 1
        else:
            counts[v.get("status") if v.get("status") in ("open", "unknown") else "unknown"] += 1
            if v.get("status") == "unknown" and prev.get("status") == "closed":
                # a flaky re-check neither confirms nor clears a closed verdict: keep it pending
                live = {**prev, "last_try": v.get("checked_at")}
        if v.get("official"):
            job["official_url"] = v["official"]
        req = v.get("req") or {}
        if v.get("status") == "open" and req.get("status") == "no":
            _bury(job, tombstones, now, evidence.RULES)
            if refuted is not None and job.get("dkey") and evidence.refutes_level(req):
                refuted[job["dkey"]] = f"{iso(now)}|{evidence.RULES}"
            del state_jobs[jid]
            counts["not_fresher"] += 1
            continue
        old = job.get("req") or {}
        if req and req.get("status") == "unread" and old.get("status") in ("ok", "vague", "unstated"):
            job["req"] = {**old, "rules": req.get("rules")}  # unreadable this time: what we knew stands
        elif req:
            job["req"] = {**req, "at": v.get("checked_at")}
        job["live"] = live
    if tombstones is not None:
        cutoff = now - timedelta(days=TOMBSTONE_DAYS)
        for k in [k for k, at in tombstones.items() if (parse_time(str(at).partition("|")[0]) or now) < cutoff]:
            del tombstones[k]
    return counts
