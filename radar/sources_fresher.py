"""Early-career-by-construction job sources (internships, new-grad, graduate programmes), worldwide and India.

Everything here is a list or query that is *already* restricted to students / new graduates, so nearly every
record is a role a fresh graduate can apply to. Each record still passes through `_not_fresher_title` so a stray
"Senior", "Staff", "II/III", "PhD-only" title never reaches the site.

Free and keyless unless stated: GitHub-hosted community lists (raw.githubusercontent.com), Hacker News job
stories (official Firebase API), FresherFlow (India). Adzuna and Jooble are optional (free API keys).
"""
from __future__ import annotations

import html as _html
import logging
import os
import re
from datetime import timedelta

from .classify import detect_countries, remote_info, seniority, structured_salary
from .http import Http
from .models import Job
from .util import html_to_text, iso, now_utc, parse_time

log = logging.getLogger("radar.sources_fresher")

RAW = "https://raw.githubusercontent.com"

# ------------------------------------------------------------------ guards

# titles that cannot be a fresher role even inside a student/new-grad list
_NOT_FRESHER_RX = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|leader|manager|director|head of|vp|avp|vice president|architect|distinguished|smts|lmts|pmts)\b"
    r"|\bph\.?d\b"
    r"|(?<![\w-])(ii|iii|iv)(?![\w])"
    r"|\b(engineer|developer|scientist|analyst|swe|sde|consultant)[\s,-]+(ii|iii|iv|2|3|4)\b"
    r"|\blevel\s*[3-9]\b|\bl[4-9]\b",
    re.I,
)
_INTERN_WORD_RX = re.compile(r"\b(intern|internship|co-?op|trainee|apprentice)\b", re.I)


def _not_fresher_title(title: str) -> bool:
    t = title or ""
    if _INTERN_WORD_RX.search(t) and not re.search(r"\bph\.?d\b", t, re.I):
        return bool(re.search(r"\b(senior|staff|principal|director)\b", t, re.I))
    return bool(_NOT_FRESHER_RX.search(t))


def _fix_mojibake(s):
    if isinstance(s, str) and ("â" in s or "Ã" in s):
        try:
            return s.encode("cp1252").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return s
    return s


def _epoch_iso(v):
    try:
        return iso(parse_time(v))
    except Exception:  # noqa: BLE001
        return None


def _finish(job: Job, locs: list[str], extra_countries: list[str] | None = None) -> Job:
    text = "; ".join(l for l in locs if l)
    job.locations = [l for l in locs if l]
    job.location = job.location or text
    try:
        job.countries = detect_countries(job.locations or [job.location], extra_countries or [])
    except Exception:  # noqa: BLE001
        job.countries = list(extra_countries or [])
    if not job.remote:
        job.remote, job.remote_scope = remote_info(text)
    return job


# =================================================== 1. SimplifyJobs (JSON)

_SPONSOR = {
    "offers sponsorship": ("visa sponsorship available", True),
    "u.s. citizenship is required": ("US citizenship required", False),
    "does not offer sponsorship": ("does not offer sponsorship", False),
}
_TERM_END_MONTH = {"winter": 2, "spring": 5, "summer": 8, "fall": 11, "autumn": 11}


def _past_term(term: str, now=None) -> bool:
    """'Summer 2026' is past once its season has ended (Spring from June, Summer from September, Fall from December)."""
    m = re.match(r"^\s*(winter|spring|summer|fall|autumn)\s+(20\d\d)\s*$", term or "", re.I)
    if not m:
        return False
    now = now or now_utc()
    year, end = int(m.group(2)), _TERM_END_MONTH[m.group(1).lower()]
    return year < now.year or (year == now.year and now.month > end)


def _simplify_listings(http: Http, repo: str, kind: str, label: str) -> list[Job]:
    """Parse a SimplifyJobs-format listings.json (also used by other forks with the same schema)."""
    data = http.get_json(f"{RAW}/{repo}/dev/.github/scripts/listings.json")
    intern = kind == "internship"
    out: list[Job] = []
    for x in data:
        try:
            if not x.get("active") or x.get("is_visible") is False:
                continue
            terms = [str(t) for t in (x.get("terms") or []) if t]
            if terms and all(_past_term(t) for t in terms):
                continue
            title = (x.get("title") or "").strip()
            url = x.get("url") or ""
            if not title or not url or _not_fresher_title(title):
                continue
            locs = [str(l) for l in (x.get("locations") or []) if l]
            spons, ok = _SPONSOR.get((x.get("sponsorship") or "").strip().lower(), ("", False))
            bits = [f"{label}.", f"Category: {x.get('category')}." if x.get("category") else "",
                    f"Terms: {', '.join(terms)}." if terms else "", f"Sponsorship: {spons}." if spons else "",
                    f"Degrees: {', '.join(x['degrees'])}." if x.get("degrees") else ""]
            job = Job(source="simplify", source_id=str(x.get("id") or url), company=(x.get("company_name") or "").strip(),
                      title=title, url=url, apply_url=url, posted_at=_epoch_iso(x.get("date_posted")),
                      description=" ".join(b for b in bits if b),
                      employment_type="intern" if intern else "full-time", visa_sponsorship=ok,
                      department=x.get("category") or "")
            job.extra["level_hint"] = "internship" if intern else "entry_level"
            job.extra["terms"] = terms
            job.extra["list"] = repo
            if x.get("company_url"):
                job.links = [{"label": "Company", "url": x["company_url"]}]
            out.append(_finish(job, locs))
        except Exception as exc:  # noqa: BLE001
            log.debug("simplify item skipped: %s", exc)
    return out


_REPO_CACHE: dict[str, bool] = {}


def hiring_cycle(now=None) -> int:
    """Recruiting season year: Summer<next year> internships / class-of-<next year> new grads from August on."""
    now = now or now_utc()
    return now.year + 1 if now.month >= 8 else now.year


def _repo_exists(http: Http, repo: str, file: str, branch: str) -> bool:
    url = f"{RAW}/{repo}/{branch}/{file}"
    if url not in _REPO_CACHE:
        try:
            _REPO_CACHE[url] = http.request("HEAD", url, retries=1, timeout=(8, 20)).status_code == 200
        except Exception as exc:  # noqa: BLE001
            log.debug("probe %s: %s", repo, exc)
            return False  # network trouble: not cached, retried next run
    return _REPO_CACHE[url]


def newest_repos(http: Http, pattern: str, file: str = ".github/scripts/listings.json", branch: str = "dev",
                 both: bool = True) -> list[tuple[str, int]]:
    """Season-named repos ('SimplifyJobs/Summer{y}-Internships') that exist, newest first.

    Returns the current and (once it appears) next cycle's repos; when neither exists yet, falls back to the newest
    older one, so a list that is late to roll over never goes dark. `both=False` returns only the newest."""
    cycle = hiring_cycle()
    picked = [(pattern.format(y=y), y) for y in (cycle + 1, cycle) if _repo_exists(http, pattern.format(y=y), file, branch)]
    if not picked:  # older cycles are probed only when needed (one HEAD request each)
        picked = next(([(pattern.format(y=y), y)] for y in (cycle - 1, cycle - 2)
                       if _repo_exists(http, pattern.format(y=y), file, branch)), [])
    return picked if both else picked[:1]


def simplify_internships(http: Http) -> list[Job]:
    """Current-cycle internships list(s): Summer<next year> from August, Summer<this year> before; newest existing
    repo as a fallback (a missing next-season repo is normal, not an error)."""
    out, ok = [], 0
    for repo, y in newest_repos(http, "SimplifyJobs/Summer{y}-Internships"):
        try:
            out.extend(_simplify_listings(http, repo, "internship", f"SimplifyJobs Summer {y} internships list"))
            ok += 1
        except Exception as exc:  # noqa: BLE001
            log.warning("%s unavailable: %s", repo, exc)
    if not ok:
        raise RuntimeError("no SimplifyJobs internships repo reachable")
    return out


def simplify_newgrad(http: Http) -> list[Job]:
    return _simplify_listings(http, "SimplifyJobs/New-Grad-Positions", "newgrad", "SimplifyJobs new-grad list")


# ============================================ 2. dreamworkhq (JSON, interns)

_DW_PATTERN = "dreamworkhq/Open-Tech-Internships-{y}"


def dreamwork_internships(http: Http) -> list[Job]:
    """Open-Tech-Internships-<cycle>: US list (with salary) and an international list (96 India roles etc.)."""
    out: list[Job] = []
    repos = newest_repos(http, _DW_PATTERN, file="data/listings.json", branch="main", both=False)
    repo = repos[0][0] if repos else _DW_PATTERN.format(y=hiring_cycle())
    base = f"{RAW}/{repo}/main/data"
    for fname, intl in (("listings.json", False), ("international-listings.json", True)):
        try:
            data = http.get_json(f"{base}/{fname}")
        except Exception as exc:  # noqa: BLE001
            log.warning("dreamwork %s: %s", fname, exc)
            continue
        for x in data.get("listings") or []:
            try:
                title = (x.get("title") or "").strip()
                url = x.get("url") or ""
                if not title or not url or _not_fresher_title(title):
                    continue
                loc = (x.get("location") or "").strip()
                cc = x.get("locationCountryCode") or ("" if intl else "US")
                sal = None
                if x.get("salaryMin") or x.get("salaryMax"):
                    sal = structured_salary(x.get("salaryMin"), x.get("salaryMax"), "USD" if not intl else None,
                                            "year" if x.get("salaryPeriod") in (None, "annual") else x.get("salaryPeriod"),
                                            source="dreamwork")
                job = Job(source="dreamwork", source_id=str(x.get("id") or url), company=(x.get("company") or "").strip(),
                          title=title, url=url, apply_url=url, location=loc, posted_at=x.get("postedAt"),
                          employment_type="intern", salary=sal,
                          description=f"{repo.split('/', 1)[1]} list (student internships)."
                                      + (f" Role kind: {x['aiRoleKind']}." if x.get("aiRoleKind") else ""),
                          remote=(x.get("remoteType") or ("remote" if x.get("globalRemote") else "")))
                if job.remote == "remote" or x.get("globalRemote"):
                    job.remote, job.remote_scope = "remote", ("worldwide" if x.get("globalRemote") else "unspecified")
                job.extra["level_hint"] = "internship"
                if x.get("companyDomain"):
                    job.company_domain = x["companyDomain"]
                out.append(_finish(job, [loc] if loc else [], [cc] if cc else None))
            except Exception as exc:  # noqa: BLE001
                log.debug("dreamwork item skipped: %s", exc)
    if not out:
        raise RuntimeError("dreamwork lists returned nothing")
    return out


# ======================================== 3. speedyapply (README tables)

_SA_FILES = (("README.md", "internship", "USA"), ("INTERN_INTL.md", "internship", "International"),
             ("NEW_GRAD_USA.md", "newgrad", "USA"), ("NEW_GRAD_INTL.md", "newgrad", "International"))
_SA_REPOS = (("{y}-SWE-College-Jobs", "SWE"), ("{y}-AI-College-Jobs", "AI/ML"))
_HREF_RX = re.compile(r'href="([^"]+)"')
_TAG_RX = re.compile(r"<[^>]+>")


def _sa_salary(text: str):
    m = re.search(r"\$\s*([\d,.]+)\s*(k)?\s*/\s*(hr|yr)", text or "", re.I)
    if not m:
        return None
    v = float(m.group(1).replace(",", ""))
    if m.group(2):
        v *= 1000
    return structured_salary(v, v, "USD", "hour" if m.group(3).lower() == "hr" else "year", text=m.group(0), source="speedyapply")


def parse_speedyapply(md: str, kind: str, region: str, topic: str, repo: str) -> list[Job]:
    out: list[Job] = []
    now = now_utc()
    prev_company = ""
    for line in md.splitlines():
        if not line.startswith("| <a") and not line.startswith("| ↳") and not line.startswith("| **"):
            continue
        try:
            cells = [c.strip() for c in line.strip().strip("|").split(" | ")]
            if len(cells) < 5:
                continue
            has_sal = len(cells) >= 6
            company = _html.unescape(_TAG_RX.sub("", cells[0])).strip()
            if company.startswith("↳") or not company:
                company = prev_company
            prev_company = company
            title = _html.unescape(_TAG_RX.sub("", cells[1])).strip()
            loc = _html.unescape(_TAG_RX.sub(" ", cells[2])).strip()
            sal_txt = cells[3] if has_sal else ""
            link = _HREF_RX.search(cells[4 if has_sal else 3])
            age = re.search(r"(\d+)\s*d", cells[-1])
            if not link or not title or _not_fresher_title(title):
                continue
            url = _html.unescape(link.group(1))
            posted = iso(now - timedelta(days=int(age.group(1)))) if age else None
            intern = kind == "internship"
            job = Job(source="speedyapply", source_id=url, company=company, title=title, url=url, apply_url=url,
                      location=loc, posted_at=posted, employment_type="intern" if intern else "full-time",
                      salary=_sa_salary(sal_txt),
                      description=f"speedyapply {topic} college jobs list ({region} {'internships' if intern else 'new graduate'}).")
            job.extra["level_hint"] = "internship" if intern else "entry_level"
            job.extra["list"] = f"speedyapply/{repo}"
            out.append(_finish(job, [loc] if loc else [], ["US"] if region == "USA" else None))
        except Exception as exc:  # noqa: BLE001
            log.debug("speedyapply row skipped: %s", exc)
    return out


def speedyapply(http: Http) -> list[Job]:
    out: list[Job] = []
    for pattern, topic in _SA_REPOS:
        found = newest_repos(http, "speedyapply/" + pattern, file="README.md", branch="main", both=False)
        repo = (found[0][0] if found else "speedyapply/" + pattern.format(y=hiring_cycle())).split("/", 1)[1]
        for fname, kind, region in _SA_FILES:
            try:
                md = http.get_text(f"{RAW}/speedyapply/{repo}/main/{fname}")
            except Exception as exc:  # noqa: BLE001
                log.warning("speedyapply %s/%s: %s", repo, fname, exc)
                continue
            out.extend(parse_speedyapply(md, kind, region, topic, repo))
    if not out:
        raise RuntimeError("speedyapply returned nothing")
    return out


# ================================================== 4. FresherFlow (India)

_PERIOD = {"MONTHLY": "month", "ANNUAL": "year", "YEARLY": "year", "HOURLY": "hour"}
# re-posted HN/YC headlines ("Sava Trust (YC F25) Is Hiring a Founding Engineer in NYC"): not India roles, not fresher-vetted
_YC_HEADLINE_RX = re.compile(r"\((?:YC|Y Combinator)\s*[A-Z]*\d{2}\)\s*(?:is|are)\s+hiring", re.I)


def fresherflow_india(http: Http) -> list[Job]:
    """FresherFlow/India-Jobs-Internships: community list of entry-level + internship roles in India (JSON in repo)."""
    data = http.get_json(f"{RAW}/FresherFlow/India-Jobs-Internships/main/data/jobs.json")
    out: list[Job] = []
    for x in data.get("jobs") or []:
        try:
            if (x.get("status") or "").upper() != "PUBLISHED":
                continue
            title = _fix_mojibake((x.get("title") or "").strip())
            url = x.get("applyLink") or ""
            if not title or not url or _not_fresher_title(title) or _YC_HEADLINE_RX.search(title):
                continue
            if (x.get("experienceMin") or 0) >= 1:
                continue
            years = [int(y) for y in (x.get("allowedPassoutYears") or []) if str(y).isdigit()]
            if years and min(years) >= 2027:  # explicitly for the next batch only
                continue
            intern = (x.get("type") or "").upper() == "INTERNSHIP"
            sal = None
            rng = _fix_mojibake(x.get("salaryRange") or "")
            nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", rng)]
            if nums:
                sal = structured_salary(min(nums), max(nums), "INR", _PERIOD.get((x.get("salaryPeriod") or "").upper(), "month"),
                                        text=rng, source="fresherflow")
            locs = [l for l in (x.get("locations") or []) if l]
            mode = (x.get("workMode") or "").lower()
            # an India list, so a bare location means India; but not when the record contradicts itself ("Remote" yet
            # ONSITE) or its locations name only other countries
            other = detect_countries(locs)
            in_hint = [] if ((mode == "onsite" and locs and all(l.strip().lower() == "remote" for l in locs))
                             or (other and "IN" not in other)) else ["IN"]
            desc = " ".join(p for p in (_fix_mojibake(x.get("notesHighlights") or ""),
                                        f"Eligible batches: {', '.join(map(str, years))}." if years else "",
                                        f"Skills: {', '.join(x['requiredSkills'])}." if x.get("requiredSkills") else "",
                                        "FresherFlow India fresher list.") if p)
            job = Job(source="fresherflow", source_id=str(x.get("id") or url), company=(x.get("company") or "").strip(),
                      title=title, url=url, apply_url=url, posted_at=x.get("postedAt") or x.get("dateAdded"),
                      employment_type="intern" if intern else "full-time", salary=sal, description=desc,
                      remote=mode if mode in ("remote", "hybrid", "onsite") else "",
                      department=x.get("jobFunction") or "")
            job.extra["level_hint"] = "internship" if intern else "entry_level"
            if x.get("companyWebsite"):
                job.links = [{"label": "Company", "url": x["companyWebsite"]}]
            out.append(_finish(job, locs, in_hint))
        except Exception as exc:  # noqa: BLE001
            log.debug("fresherflow item skipped: %s", exc)
    return out


# ================================================ 5. Hacker News job stories

_HN_EARLY_RX = re.compile(
    r"\b(interns?|internships?|new[- ]?grads?|new graduates?|graduates?|entry[- ]level|junior|jr\.?|early[- ]career|"
    r"apprentice(ship)?|trainee|fresh(er)?s?|no experience|recent grads?|co-?op|campus|college students?|students?)\b",
    re.I,
)
_HN_SENIOR_RX = re.compile(r"\b(senior|sr\.?|staff|principal|head of|director|vp|lead|founding|manager|experts?)\b", re.I)
_HN_CO_RX = re.compile(r"^(.*?)\s*(\((?:YC|Y Combinator)[^)]*\)\s*)?\b(?:is|are)\s+(?:hiring|looking)", re.I)


def hn_jobs(http: Http, limit: int = 40) -> list[Job]:
    """Official job stories (mostly YC companies). Kept only when title/text signals early career. 1 + `limit` requests."""
    ids = http.get_json("https://hacker-news.firebaseio.com/v0/jobstories.json") or []
    out: list[Job] = []
    for i in ids[:limit]:
        try:
            it = http.get_json(f"https://hacker-news.firebaseio.com/v0/item/{i}.json") or {}
            if it.get("dead") or it.get("deleted") or it.get("type") != "job":
                continue
            title = (it.get("title") or "").strip()
            text = html_to_text(it.get("text") or "", 3000)
            if not _HN_EARLY_RX.search(title) and not _HN_EARLY_RX.search(text):
                continue
            if not re.search(r"\b(hiring|hire|join|looking for|seeking|careers?|openings?|roles?)\b", title, re.I):
                continue  # e.g. a company blog post filed under /jobs
            if _HN_SENIOR_RX.search(title) and not _HN_EARLY_RX.search(title):
                continue
            m = _HN_CO_RX.match(title)
            company = (m.group(1) if m and m.group(1) else title.split(" is hiring")[0].split(" Is Hiring")[0]).strip()
            url = it.get("url") or f"https://news.ycombinator.com/item?id={it['id']}"
            job = Job(source="hn_jobs", source_id=str(it["id"]), company=company, title=title[:140], url=url,
                      apply_url=url, posted_at=_epoch_iso(it.get("time")), description=(text or title)[:3000],
                      links=[{"label": "HN post", "url": f"https://news.ycombinator.com/item?id={it['id']}"}])
            if _HN_EARLY_RX.search(title) and re.search(r"intern", title, re.I):
                job.employment_type = "intern"
                job.extra["level_hint"] = "internship"
            elif _HN_EARLY_RX.search(title):
                job.extra["level_hint"] = "entry_level"
            out.append(_finish(job, []))
        except Exception as exc:  # noqa: BLE001
            log.debug("hn item %s skipped: %s", i, exc)
    return out


# ===================================== 6. optional free-key: Adzuna, Jooble

_ADZ_COUNTRIES = (("in", "INR"), ("us", "USD"), ("gb", "GBP"), ("ca", "CAD"), ("au", "AUD"), ("de", "EUR"), ("sg", "SGD"))
_ADZ_WHAT = "intern graduate entry level junior trainee fresher"


def _early_enough(job: Job, level_hint: str = "") -> bool:
    if _not_fresher_title(job.title) and not _INTERN_WORD_RX.search(job.title):
        return False
    sen, fit, _ = seniority(job.title, job.description, job.employment_type, level_hint)
    return fit >= 0.8


def parse_adzuna(data: dict, country: str, currency: str) -> list[Job]:
    out: list[Job] = []
    for r in data.get("results") or []:
        try:
            title = html_to_text(r.get("title") or "", 200)
            loc = (r.get("location") or {}).get("display_name") or ""
            area = [a for a in ((r.get("location") or {}).get("area") or []) if a]
            sal = None
            if str(r.get("salary_is_predicted")) != "1" and (r.get("salary_min") or r.get("salary_max")):
                sal = structured_salary(r.get("salary_min"), r.get("salary_max"), currency, "year", source="adzuna")
            ct = (r.get("contract_time") or "").lower()
            emp = "part-time" if ct == "part_time" else ("full-time" if ct == "full_time" else "")
            if re.search(r"\bintern", title, re.I):
                emp = "intern"
            job = Job(source="adzuna", source_id=str(r.get("id")), company=(r.get("company") or {}).get("display_name") or "",
                      title=title, url=r.get("redirect_url") or "", location=loc, posted_at=_epoch_iso(r.get("created")),
                      description=html_to_text(r.get("description") or "", 3000), salary=sal, employment_type=emp,
                      department=(r.get("category") or {}).get("label") or "")
            if not job.url or not job.title or not _early_enough(job):
                continue
            job.extra["level_hint"] = "internship" if emp == "intern" else "entry_level"
            out.append(_finish(job, [loc] if loc else area[-2:], [country.upper()]))
        except Exception as exc:  # noqa: BLE001
            log.debug("adzuna item skipped: %s", exc)
    return out


def adzuna(http: Http) -> list[Job]:
    """Adzuna search API (free key). ADZUNA_APP_ID + ADZUNA_APP_KEY. 7 requests (one per country)."""
    app_id, app_key = os.environ.get("ADZUNA_APP_ID", ""), os.environ.get("ADZUNA_APP_KEY", "")
    if not (app_id and app_key):
        return []
    out: list[Job] = []
    for cc, cur in _ADZ_COUNTRIES:
        try:
            data = http.get_json(f"https://api.adzuna.com/v1/api/jobs/{cc}/search/1", params={
                "app_id": app_id, "app_key": app_key, "results_per_page": 50, "what_or": _ADZ_WHAT,
                "category": "it-jobs", "max_days_old": 14, "sort_by": "date", "content-type": "application/json"})
        except Exception as exc:  # noqa: BLE001
            log.warning("adzuna %s: %s", cc, exc)
            continue
        out.extend(parse_adzuna(data, cc, cur))
    return out


_JOOBLE_SEARCHES = (("India", "fresher OR intern OR graduate software engineer"), ("India", "machine learning intern OR fresher"),
                    ("United States", "new grad OR intern software engineer"), ("United Kingdom", "graduate OR intern software engineer"),
                    ("Canada", "new grad OR intern software developer"), ("Singapore", "graduate OR intern software engineer"),
                    ("Germany", "intern OR graduate software engineer"), ("Australia", "graduate OR intern software engineer"))


def parse_jooble(data: dict) -> list[Job]:
    out: list[Job] = []
    for r in data.get("jobs") or []:
        try:
            title = html_to_text(r.get("title") or "", 200)
            loc = (r.get("location") or "").strip()
            typ = (r.get("type") or "").lower()
            emp = "intern" if re.search(r"\bintern", title + " " + typ, re.I) else ("part-time" if "part" in typ else ("full-time" if "full" in typ else ""))
            job = Job(source="jooble", source_id=str(r.get("id")), company=(r.get("company") or "").strip(), title=title,
                      url=r.get("link") or "", location=loc, posted_at=_epoch_iso(r.get("updated")), employment_type=emp,
                      description=html_to_text(r.get("snippet") or "", 3000))
            if r.get("salary"):
                job.extra["salary_text"] = str(r["salary"])
            if not job.url or not job.title or not _early_enough(job):
                continue
            job.extra["level_hint"] = "internship" if emp == "intern" else "entry_level"
            out.append(_finish(job, [loc] if loc else []))
        except Exception as exc:  # noqa: BLE001
            log.debug("jooble item skipped: %s", exc)
    return out


def jooble(http: Http) -> list[Job]:
    """Jooble REST API (free key): POST https://jooble.org/api/{key}. JOOBLE_API_KEY. 8 requests."""
    key = os.environ.get("JOOBLE_API_KEY", "")
    if not key:
        return []
    out: list[Job] = []
    for loc, kw in _JOOBLE_SEARCHES:
        try:
            data = http.post_json(f"https://jooble.org/api/{key}", json={"keywords": kw, "location": loc, "page": "1"})
        except Exception as exc:  # noqa: BLE001
            log.warning("jooble %s: %s", loc, exc)
            continue
        out.extend(parse_jooble(data))
    return out


# ================================================================ REGISTRY
from .registry import Source  # noqa: E402  (bottom import: registry never imports this module at load time)

SOURCES = [
    Source("simplify", "Simplify internships", "jobs", simplify_internships),
    Source("simplify", "Simplify new-grad", "jobs", simplify_newgrad),
    Source("dreamwork", "Open-Tech-Internships", "jobs", dreamwork_internships),
    Source("speedyapply", "SpeedyApply college jobs", "jobs", speedyapply),
    Source("fresherflow", "FresherFlow India", "jobs", fresherflow_india),
    Source("hn_jobs", "HN job stories", "jobs", hn_jobs),
    Source("adzuna", "Adzuna fresher", "jobs", adzuna, optional_env=("ADZUNA_APP_ID", "ADZUNA_APP_KEY")),
    Source("jooble", "Jooble fresher", "jobs", jooble, optional_env=("JOOBLE_API_KEY",)),
]
