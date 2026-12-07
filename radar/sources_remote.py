"""Remote, early-career tech jobs (internships, new-grad, junior, trainee) from free public feeds and APIs.

Two groups:
  * early-career variants of providers already in sources.py (server-side entry-level / intern / junior queries)
  * additional remote job boards (RSS / JSON) that are filtered here to tech + early-career.

Every fetcher returns Job records with remote="remote" and a location string that carries the real restriction so
classify.remote_info can derive the scope. Obvious senior roles and postings asking for 2+ years are dropped here;
the pipeline still does the authoritative classification.
"""
from __future__ import annotations

import logging
import re
from urllib.parse import quote

import feedparser

from .classify import experience_years, salary_from_text, structured_salary
from .http import Http
from .models import Job
from .registry import Source
from .util import html_to_text, iso, parse_time

log = logging.getLogger("radar.sources_remote")

# ------------------------------------------------------------------ shared filters

EARLY_RX = re.compile(
    r"\b(intern|internship|new[- ]?grad|graduate|entry[- ]level|junior|jr|trainee|apprentice|fresher|campus|early career|associate)\b"
    r"|0\s*[-–]\s*[12]\s*years|no experience", re.I)
TECH_RX = re.compile(
    r"software|developer|engineer|programmer|\bswe\b|\bsde\b|devops|\bsre\b|\bdata\b|machine learning|\bml\b|\bai\b|\bllm\b|"
    r"artificial|python|java\b|golang|backend|back-end|front-?end|full[- ]?stack|\bweb\b|mobile|\bios\b|android|cloud|security|"
    r"cyber|\bqa\b|quality assurance|\btest(er|ing)?\b|sdet|analyst|scientist|research|computer vision|\bnlp\b|automation|"
    r"it support|technical support|platform|infrastructure|sysadmin|database|\bdba\b|blockchain|embedded|firmware|network|"
    r"react|node|rust|\.net|php|ruby|kotlin|swift|typescript|javascript|ui/ux|\bcoder\b|technolog", re.I)
LEVEL1_RX = re.compile(r"\b(engineer|developer|scientist|analyst|swe|sde)\s*(i|1)\b(?!\w)", re.I)
SENIOR_RX = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|head of|director|vp|vice president|manager|architect|chief|distinguished|"
    r"expert|specialist iii|ii|iii|iv)\b", re.I)


def _emp(v) -> str:
    v = (v or "").lower().replace("_", " ").replace("-", " ")
    if "intern" in v:
        return "intern"
    if "contract" in v or "freelance" in v or "temporary" in v:
        return "contract"
    if "part" in v:
        return "part-time"
    if "full" in v:
        return "full-time"
    return ""


def _is_early(job: Job) -> bool:
    hay = f"{job.title} {job.extra.get('level_hint', '')} {job.employment_type} {job.description[:600]}"
    return bool(EARLY_RX.search(hay) or LEVEL1_RX.search(job.title))


def _keep(job: Job, require_early: bool, cat: str = "") -> bool:
    """Tech + not senior + no 2+ years required; optionally require early-career evidence."""
    if not job.title or not job.url:
        return False
    if not TECH_RX.search(f"{job.title} {cat}"):
        return False
    if SENIOR_RX.search(job.title) and not re.search(r"\b(intern|internship|junior|graduate|trainee)\b", job.title, re.I):
        return False
    try:
        exp = experience_years(job.description)
    except Exception:  # noqa: BLE001
        exp = None
    if exp and exp[0] >= 2:
        return False
    if re.search(r"\bintern(ship)?\b", job.title, re.I):
        job.employment_type, job.extra["level_hint"] = "intern", "internship"
    if require_early and not _is_early(job):
        return False
    return True


def _time(v):
    try:
        if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
            return iso(parse_time(int(v)))
        return iso(parse_time(v))
    except Exception:  # noqa: BLE001
        return None


def _dedupe(jobs: list[Job]) -> list[Job]:
    seen, out = set(), []
    for j in jobs:
        k = (j.source, j.source_id)
        if k not in seen:
            seen.add(k)
            out.append(j)
    return out


def _safe(fn, *a):
    try:
        return fn(*a)
    except Exception as exc:  # noqa: BLE001
        log.warning("%s%s failed: %s", getattr(fn, "__name__", "fn"), a[:2], exc)
        return None


# ------------------------------------------------------------------ early-career variants of existing providers

def himalayas_early(http: Http) -> list[Job]:
    """Himalayas search endpoint with seniority=Entry-level and employment_type=Intern (20 per page)."""
    plan = [("software engineer", "", 2), ("machine learning", "", 1), ("artificial intelligence", "", 1), ("data", "", 1),
            ("developer", "", 1), ("devops security qa", "", 1), ("software", "Intern", 2), ("machine learning", "Intern", 1),
            ("data", "Intern", 1), ("engineer", "Intern", 1)]
    out = []
    for q, etype, pages in plan:
        for page in range(1, pages + 1):
            url = f"https://himalayas.app/jobs/api/search?q={quote(q)}&seniority=Entry-level&page={page}"
            if etype:
                url += f"&employment_type={etype}"
            data = _safe(http.get_json, url)
            for j in (data or {}).get("jobs", []):
                try:
                    locs = j.get("locationRestrictions") or []
                    sen = j.get("seniority") or []
                    sen = sen if isinstance(sen, list) else [sen]
                    emp = _emp(j.get("employmentType"))
                    job = Job(source="himalayas", source_id=str(j.get("guid") or j.get("applicationLink")),
                              company=j.get("companyName", ""), title=j.get("title", ""),
                              url=j.get("applicationLink") or j.get("guid", ""),
                              location="Remote (" + (", ".join(locs) if locs else "Worldwide") + ")", remote="remote",
                              posted_at=_time(j.get("pubDate")), description=html_to_text(j.get("description"), 4000),
                              employment_type=emp,
                              salary=structured_salary(j.get("minSalary"), j.get("maxSalary"), j.get("currency") or "USD",
                                                       j.get("salaryPeriod") or "year", source="himalayas"))
                    if emp == "intern":
                        job.extra["level_hint"] = "internship"
                    elif [s.lower() for s in sen] == ["entry-level"]:
                        job.extra["level_hint"] = "entry_level"
                    if _keep(job, False, " ".join(j.get("categories") or [])):
                        out.append(job)
                except Exception:  # noqa: BLE001
                    continue
    return _dedupe(out)


def jobicy_early(http: Http) -> list[Job]:
    out = []
    for q in ("industry=dev&level=junior", "industry=data-science&level=junior", "industry=engineering&level=junior",
              "industry=devops-sysadmin&level=junior", "level=junior"):
        data = _safe(http.get_json, f"https://jobicy.com/api/v2/remote-jobs?count=100&{q}")
        for j in (data or {}).get("jobs", []):
            try:
                jt = j.get("jobType")
                geo = j.get("jobGeo") or "Worldwide"
                lvl = (j.get("jobLevel") or "").lower()
                job = Job(source="jobicy", source_id=str(j.get("id")), company=j.get("companyName", ""),
                          title=html_to_text(j.get("jobTitle", "")), url=j.get("url", ""),
                          location=f"Remote ({geo})", remote="remote", posted_at=_time(j.get("pubDate")),
                          description=html_to_text(j.get("jobDescription") or j.get("jobExcerpt"), 4000),
                          employment_type=_emp(" ".join(jt) if isinstance(jt, list) else jt),
                          salary=structured_salary(j.get("salaryMin") or j.get("annualSalaryMin"),
                                                   j.get("salaryMax") or j.get("annualSalaryMax"),
                                                   j.get("salaryCurrency") or "USD", j.get("salaryPeriod") or "year",
                                                   source="jobicy"))
                if "intern" in lvl:
                    job.extra["level_hint"] = "internship"
                elif "junior" in lvl or "entry" in lvl:
                    job.extra["level_hint"] = "entry_level"
                elif lvl in ("senior", "director", "executive"):
                    job.extra["level_hint"] = "senior"
                if _keep(job, False):
                    out.append(job)
            except Exception:  # noqa: BLE001
                continue
    return _dedupe(out)


def arbeitnow_early(http: Http, pages: int = 5) -> list[Job]:
    """Arbeitnow has no server-side level filter; page the board and keep early-career tech postings."""
    out = []
    for page in range(1, pages + 1):
        data = _safe(http.get_json, f"https://www.arbeitnow.com/api/job-board-api?page={page}")
        rows = (data or {}).get("data") or []
        if not rows:
            break
        for j in rows:
            try:
                types = " ".join(j.get("job_types") or [])
                tags = " ".join(j.get("tags") or [])
                loc = j.get("location") or ""
                job = Job(source="arbeitnow", source_id=j.get("slug", ""), company=j.get("company_name", ""),
                          title=html_to_text(j.get("title", "")), url=j.get("url", ""),
                          location=(f"Remote ({loc})" if j.get("remote") and loc else "Remote (Europe)" if j.get("remote") else loc),
                          remote="remote" if j.get("remote") else "", posted_at=_time(j.get("created_at")),
                          description=html_to_text(j.get("description"), 3000),
                          employment_type=_emp(types) or _emp(tags))
                if "intern" in f"{types} {tags}".lower():
                    job.extra["level_hint"] = "internship"
                if "visa" in tags.lower():
                    job.description += " visa sponsorship available"
                if _keep(job, True):
                    out.append(job)
            except Exception:  # noqa: BLE001
                continue
    return _dedupe(out)


def remoteok_early(http: Http) -> list[Job]:
    out = []
    for tag in ("junior", "entry-level", "intern", "internship"):
        data = _safe(http.get_json, f"https://remoteok.com/api?tag={tag}")
        for j in (data or [])[1:]:
            try:
                if not isinstance(j, dict) or not j.get("position"):
                    continue
                loc = j.get("location") or ""
                job = Job(source="remoteok", source_id=str(j.get("id")), company=j.get("company", ""),
                          title=j.get("position", ""), url=j.get("url") or j.get("apply_url", ""),
                          location=f"Remote ({loc})" if loc else "Remote (Worldwide)", remote="remote",
                          posted_at=_time(j.get("date")), description=html_to_text(j.get("description"), 4000),
                          tags=[t for t in (j.get("tags") or []) if isinstance(t, str)][:8],
                          salary=structured_salary(j.get("salary_min") or None, j.get("salary_max") or None, "USD", "year",
                                                   source="remoteok"))
                if tag in ("intern", "internship"):
                    job.extra["level_hint"] = "internship"
                elif tag in ("junior", "entry-level", "entry", "graduate"):
                    job.extra["level_hint"] = "entry_level"
                if _keep(job, True):
                    out.append(job)
            except Exception:  # noqa: BLE001
                continue
    return _dedupe(out)


# ------------------------------------------------------------------ new providers

def working_nomads(http: Http) -> list[Job]:
    """Working Nomads' public search index (robots.txt allows everything) has an experience_level field."""
    out = []
    queries = [
        "experience_level:ENTRY_LEVEL AND (category_name:Development OR category_name:\"System Administration\" OR category_name:Design)",
        "(title:intern OR title:internship OR title:junior OR title:graduate OR title:trainee OR title:\"new grad\" OR title:apprentice)"
        " AND (category_name:Development OR category_name:\"System Administration\")",
        "experience_level:ENTRY_LEVEL",
    ]
    for q in queries:
        data = _safe(http.get_json, f"https://workingnomads.com/jobsapi/_search?size=100&q={quote(q)}")
        for h in ((data or {}).get("hits") or {}).get("hits", []):
            try:
                j = h.get("_source") or {}
                if j.get("expired") in (True, "True"):
                    continue
                locs = j.get("locations") or []
                loc = ", ".join(locs) if isinstance(locs, list) else str(locs)
                loc = loc or j.get("location_base") or "Worldwide"
                url = j.get("apply_url") or f"https://www.workingnomads.com/jobs?ids={j.get('id')}"
                job = Job(source="workingnomads", source_id=str(j.get("id")), company=j.get("company", ""),
                          title=html_to_text(j.get("title", "")), url=url, location=f"Remote ({loc})", remote="remote",
                          posted_at=_time(j.get("pub_date")), description=html_to_text(j.get("description"), 4000),
                          employment_type={"ft": "full-time", "pt": "part-time", "ct": "contract", "in": "intern"}.get(j.get("position_type") or "", ""),
                          tags=[t for t in (j.get("tags") or []) if isinstance(t, str)][:8],
                          department=j.get("category_name") or "")
                if j.get("salary_range"):
                    job.salary = salary_from_text(j["salary_range"])
                    job.extra["salary_text"] = j["salary_range"]
                lvl = (j.get("experience_level") or "")
                if lvl == "ENTRY_LEVEL":
                    job.extra["level_hint"] = "entry_level"
                elif lvl in ("SENIOR_LEVEL", "MID_LEVEL"):
                    job.extra["level_hint"] = "mid_senior_level"
                if re.search(r"\bintern(ship)?\b", job.title, re.I):
                    job.employment_type, job.extra["level_hint"] = "intern", "internship"
                if job.extra.get("level_hint") == "mid_senior_level":
                    continue
                if _keep(job, False, job.department):
                    out.append(job)
            except Exception:  # noqa: BLE001
                continue
    return _dedupe(out)


WWR_CATEGORIES = ("remote-programming-jobs", "remote-full-stack-programming-jobs", "remote-back-end-programming-jobs",
                  "remote-front-end-programming-jobs", "remote-devops-sysadmin-jobs", "remote-product-jobs")


def _feed(http: Http, url: str):
    text = http.get_text(url)
    return feedparser.parse(text.encode("utf-8", "ignore")).entries


def weworkremotely(http: Http) -> list[Job]:
    out = []
    for cat in WWR_CATEGORIES:
        entries = _safe(_feed, http, f"https://weworkremotely.com/categories/{cat}.rss") or []
        for e in entries:
            try:
                title = html_to_text(e.get("title", ""))
                company, _, role = title.partition(": ")
                if not role:
                    company, role = "", title
                region = e.get("region") or ""
                desc = html_to_text(e.get("summary") or "", 4000)
                m = re.search(r"Headquarters:\s*([^\n]+)", desc)
                loc = region or "Worldwide"
                job = Job(source="weworkremotely", source_id=e.get("id") or e.get("link", ""), company=company,
                          title=role, url=e.get("link", ""), location=f"Remote ({loc})", remote="remote",
                          posted_at=_time(e.get("published")), description=desc,
                          employment_type=_emp(e.get("type") or ""), department=e.get("category") or "")
                if m:
                    job.extra["headquarters"] = m.group(1).strip()
                if _keep(job, True, job.department):
                    out.append(job)
            except Exception:  # noqa: BLE001
                continue
    return _dedupe(out)


def jobspresso(http: Http, pages: int = 3) -> list[Job]:
    out = []
    for page in range(1, pages + 1):
        entries = _safe(_feed, http, f"https://jobspresso.co/feed/?post_type=job_listing&paged={page}") or []
        if not entries:
            break
        for e in entries:
            try:
                company, _, loc = (e.get("author") or "").partition("⚲")
                company = html_to_text(company.replace("<br>", " ")).strip()
                loc = html_to_text(loc).strip().replace("\xa0", " ") or "Worldwide"
                job = Job(source="jobspresso", source_id=e.get("id") or e.get("link", ""), company=company,
                          title=html_to_text(e.get("title", "")), url=e.get("link", ""), location=f"Remote ({loc})",
                          remote="remote", posted_at=_time(e.get("published")),
                          description=html_to_text(e.get("summary") or "", 3000))
                if _keep(job, True):
                    out.append(job)
            except Exception:  # noqa: BLE001
                continue
    return _dedupe(out)


def nodesk(http: Http) -> list[Job]:
    out = []
    for e in _feed(http, "https://nodesk.co/remote-jobs/index.xml"):
        try:
            title = html_to_text(e.get("title", ""))
            role, _, company = title.rpartition(" at ")
            if not role:
                role, company = title, ""
            job = Job(source="nodesk", source_id=e.get("id") or e.get("link", ""), company=company, title=role,
                      url=e.get("link", ""), location="Remote (Worldwide)", remote="remote",
                      posted_at=_time(e.get("published")), description=html_to_text(e.get("summary") or "", 3000))
            if _keep(job, True):
                out.append(job)
        except Exception:  # noqa: BLE001
            continue
    return _dedupe(out)


def real_work_from_anywhere(http: Http) -> list[Job]:
    out = []
    for e in _feed(http, "https://www.realworkfromanywhere.com/rss.xml"):
        try:
            title = html_to_text(e.get("title", ""))
            role, _, company = title.rpartition(" at ")
            if not role:
                role, company = title, ""
            role = re.sub(r"\s*\((Remote|Worldwide)[^)]*\)\s*$", "", role, flags=re.I)
            desc = html_to_text(e.get("summary") or e.get("description") or "", 3000)
            loc = e.get("location") or e.get("region") or "Worldwide"
            job = Job(source="realworkfromanywhere", source_id=e.get("id") or e.get("link", ""), company=company,
                      title=role, url=e.get("link", ""), location=f"Remote ({loc})", remote="remote",
                      posted_at=_time(e.get("published")), description=desc,
                      employment_type=_emp(e.get("type") or ""))
            if _keep(job, True):
                out.append(job)
        except Exception:  # noqa: BLE001
            continue
    return _dedupe(out)


def jobscollider(http: Http, pages: int = 5) -> list[Job]:
    """Remote First Jobs / JobsCollider public API: 100 per page, max 5 pages, has a seniority field."""
    out = []
    tech_cats = {"software_development", "data", "devops", "qa", "cybersecurity", "it", "engineering", "ai", "product"}
    for page in range(pages):
        data = _safe(http.get_json, f"https://jobscollider.com/api/search-jobs?page={page}")
        rows = (data or {}).get("jobs") or []
        if not rows:
            break
        for j in rows:
            try:
                sen = (j.get("seniority") or "").lower()
                locs = j.get("locations") or []
                loc = ", ".join(locs) if isinstance(locs, list) and locs else "Worldwide"
                job = Job(source="jobscollider", source_id=str(j.get("id")), company=j.get("company_name", ""),
                          title=html_to_text(j.get("title", "")), url=j.get("url", ""), location=f"Remote ({loc})",
                          remote="remote", posted_at=_time(j.get("published_at")),
                          description=html_to_text(j.get("description"), 4000), department=j.get("category") or "")
                try:
                    lo, hi = float(j.get("salary_min") or 0), float(j.get("salary_max") or 0)
                    if lo or hi:
                        job.salary = structured_salary(lo or None, hi or None, "USD", "year", source="jobscollider")
                except (TypeError, ValueError):
                    pass
                if sen == "intern":
                    job.employment_type, job.extra["level_hint"] = "intern", "internship"
                elif sen == "entry_level":
                    job.extra["level_hint"] = "entry_level"
                elif sen in ("middle", "senior", "staff", "principal", "manager", "director", "executive"):
                    job.extra["level_hint"] = "mid_senior_level"
                    continue
                if job.department not in tech_cats and not TECH_RX.search(job.title):
                    continue
                if _keep(job, True, job.department):
                    out.append(job)
            except Exception:  # noqa: BLE001
                continue
    return _dedupe(out)


SOURCES = [
    Source("himalayas", "Himalayas (entry-level)", "jobs", himalayas_early),
    Source("jobicy", "Jobicy (junior)", "jobs", jobicy_early),
    Source("arbeitnow", "Arbeitnow (early-career)", "jobs", arbeitnow_early),
    Source("remoteok", "RemoteOK (junior/intern)", "jobs", remoteok_early),
    Source("workingnomads", "Working Nomads (entry-level)", "jobs", working_nomads),
    Source("weworkremotely", "We Work Remotely (early-career)", "jobs", weworkremotely),
    Source("jobspresso", "Jobspresso (early-career)", "jobs", jobspresso),
    Source("nodesk", "NoDesk (early-career)", "jobs", nodesk),
    Source("realworkfromanywhere", "Real Work From Anywhere (early-career)", "jobs", real_work_from_anywhere),
    Source("jobscollider", "JobsCollider (early-career)", "jobs", jobscollider),
]
