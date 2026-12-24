"""Adapters for public applicant-tracking-system (ATS) job-board APIs, plus auto-detection.

These are the official, unauthenticated endpoints companies use to embed their job boards,
so they are reliable, fast and free:

  greenhouse      https://boards-api.greenhouse.io/v1/boards/{slug}/jobs
  lever           https://api.lever.co/v0/postings/{slug}?mode=json
  ashby           https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true
  workable        https://apply.workable.com/api/v1/widget/accounts/{slug}
  smartrecruiters https://api.smartrecruiters.com/v1/companies/{slug}/postings
  recruitee       https://{slug}.recruitee.com/api/offers/
  workday         POST https://{tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs
"""
from __future__ import annotations

import logging
import re

from .classify import structured_salary
from .http import Http, HttpError
from .models import Job
from .util import html_to_text

log = logging.getLogger("radar.ats")
DESC_LIMIT = 6000


def _job(**kw) -> Job:
    return Job(**kw)


# ------------------------------------------------------------- greenhouse

def greenhouse(http: Http, slug: str, company: str) -> list[Job]:
    data = http.get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        offices = [o.get("name", "") for o in j.get("offices") or [] if o.get("name")]
        depts = [d.get("name", "") for d in j.get("departments") or [] if d.get("name")]
        desc = html_to_text(j.get("content", ""), DESC_LIMIT)
        out.append(_job(
            source="greenhouse", source_id=str(j.get("id")), company=company or j.get("company_name") or "", title=(j.get("title") or "").strip(),
            url=j.get("absolute_url", ""), location=loc, locations=offices, department=", ".join(depts),
            posted_at=j.get("first_published") or j.get("updated_at"), description=desc,
        ))
    return out


# ------------------------------------------------------------------ lever

def lever(http: Http, slug: str, company: str) -> list[Job]:
    data = None
    for base in ("https://api.lever.co", "https://api.eu.lever.co"):
        url = f"{base}/v0/postings/{slug}?mode=json"
        resp = http.get(url)
        if resp.status_code == 200:
            data = resp.json()
            break
        if resp.status_code not in (404, 410):
            raise HttpError(url, resp.status_code)  # outage or rate limit: try again later, the board is not gone
    if data is None:
        raise RuntimeError(f"lever board {slug} not found")
    out = []
    for p in data:
        cats = p.get("categories") or {}
        locs = cats.get("allLocations") or ([cats["location"]] if cats.get("location") else [])
        lists = " ".join(f"{li.get('text','')}: {html_to_text(li.get('content',''))}" for li in p.get("lists") or [])
        desc = html_to_text(" ".join([p.get("descriptionPlain") or "", lists, p.get("additionalPlain") or ""]), DESC_LIMIT)
        sr = p.get("salaryRange") or {}
        wt = (p.get("workplaceType") or "").lower()
        job = _job(
            source="lever", source_id=p.get("id", ""), company=company, title=(p.get("text") or "").strip(),
            url=p.get("hostedUrl", ""), apply_url=p.get("applyUrl", ""), location=", ".join(locs), locations=locs,
            countries=[p["country"]] if p.get("country") else [], department=cats.get("team") or cats.get("department") or "",
            employment_type=_emp(cats.get("commitment")), posted_at=p.get("createdAt"), description=desc,
            remote="remote" if wt == "remote" else "hybrid" if wt == "hybrid" else "onsite" if wt == "onsite" else "",
            salary=structured_salary(sr.get("min"), sr.get("max"), sr.get("currency"), sr.get("interval"), source="lever"),
        )
        job.extra["commitment"] = cats.get("commitment") or ""
        out.append(job)
    return out


# ------------------------------------------------------------------ ashby

def ashby(http: Http, slug: str, company: str) -> list[Job]:
    data = http.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true")
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        locs = [l for l in locs if l]
        addr = ((j.get("address") or {}).get("postalAddress") or {})
        country = addr.get("addressCountry") or ""
        sal = None
        for c in ((j.get("compensation") or {}).get("summaryComponents") or []):
            if (c.get("compensationType") or "").lower() == "salary":
                sal = structured_salary(c.get("minValue"), c.get("maxValue"), c.get("currencyCode"), c.get("interval"),
                                        (j.get("compensation") or {}).get("compensationTierSummary") or "", "ashby")
                break
        wt = (j.get("workplaceType") or "").lower()
        out.append(_job(
            source="ashby", source_id=j.get("id", ""), company=company, title=(j.get("title") or "").strip(),
            url=j.get("jobUrl", ""), apply_url=j.get("applyUrl", ""), location=", ".join(locs), locations=locs,
            countries=[country] if country else [], department=j.get("team") or j.get("department") or "",
            employment_type=_emp(j.get("employmentType")), posted_at=j.get("publishedAt"),
            description=(j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")))[:DESC_LIMIT],
            remote="remote" if (j.get("isRemote") or wt == "remote") else "hybrid" if wt == "hybrid" else "",
            salary=sal,
        ))
    return out


# --------------------------------------------------------------- workable

def workable(http: Http, slug: str, company: str) -> list[Job]:
    data = http.get_json(f"https://apply.workable.com/api/v1/widget/accounts/{slug}")
    out = []
    for j in data.get("jobs", []):
        locs = [", ".join(x for x in (l.get("city"), l.get("region"), l.get("country")) if x) for l in j.get("locations") or []]
        if not locs:
            locs = [", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)]
        codes = [l.get("countryCode") for l in j.get("locations") or [] if l.get("countryCode")]
        job = _job(
            source="workable", source_id=j.get("shortcode", ""), company=data.get("name") or company,
            title=(j.get("title") or "").strip(), url=j.get("url") or j.get("shortlink") or "",
            apply_url=j.get("application_url", ""), location="; ".join(l for l in locs if l), locations=[l for l in locs if l],
            countries=codes, department=j.get("department") or "", employment_type=_emp(j.get("employment_type")),
            posted_at=j.get("published_on") or j.get("created_at"), remote="remote" if j.get("telecommuting") else "",
        )
        job.extra["level_hint"] = (j.get("experience") or "").lower().replace(" ", "_")
        out.append(job)
    return out


# -------------------------------------------------------- smartrecruiters

def smartrecruiters(http: Http, slug: str, company: str) -> list[Job]:
    out, offset = [], 0
    while offset < 2000:
        data = http.get_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset={offset}")
        content = data.get("content") or []
        for p in content:
            loc = p.get("location") or {}
            ident = (p.get("company") or {}).get("identifier") or slug
            job = _job(
                source="smartrecruiters", source_id=p.get("id", ""), company=(p.get("company") or {}).get("name") or company,
                title=(p.get("name") or "").strip(), url=f"https://jobs.smartrecruiters.com/{ident}/{p.get('id')}",
                location=loc.get("fullLocation") or ", ".join(x for x in (loc.get("city"), loc.get("country")) if x),
                countries=[(loc.get("country") or "").upper()] if loc.get("country") else [],
                department=(p.get("department") or {}).get("label") or "",
                employment_type=_emp((p.get("typeOfEmployment") or {}).get("label")), posted_at=p.get("releasedDate"),
                remote="remote" if loc.get("remote") else "hybrid" if loc.get("hybrid") else "",
            )
            job.extra["level_hint"] = (p.get("experienceLevel") or {}).get("id", "")
            out.append(job)
        offset += 100
        if offset >= (data.get("totalFound") or 0) or not content:
            break
    return out


# -------------------------------------------------------------- recruitee

def recruitee(http: Http, slug: str, company: str) -> list[Job]:
    data = http.get_json(f"https://{slug}.recruitee.com/api/offers/")
    out = []
    for o in data.get("offers", []):
        s = o.get("salary") or {}
        job = _job(
            source="recruitee", source_id=str(o.get("id")), company=o.get("company_name") or company,
            title=(o.get("title") or "").strip(), url=o.get("careers_url", ""), apply_url=o.get("careers_apply_url", ""),
            location=o.get("location") or "", countries=[o["country_code"]] if o.get("country_code") else [],
            department=o.get("department") or "", employment_type=_emp(o.get("employment_type_code")),
            posted_at=o.get("published_at") or o.get("created_at"),
            description=html_to_text((o.get("description") or "") + " " + (o.get("requirements") or ""), DESC_LIMIT),
            remote="remote" if o.get("remote") else "hybrid" if o.get("hybrid") else "",
            salary=structured_salary(s.get("min"), s.get("max"), s.get("currency"), s.get("period"), source="recruitee"),
        )
        job.extra["level_hint"] = o.get("experience_code") or ""
        out.append(job)
    return out


# ---------------------------------------------------------------- workday

def workday(http: Http, slug: str, company: str, max_pages: int = 15) -> list[Job]:
    """slug = 'tenant|wdN|site'. Lists India postings (via the country facet) or a 'India' text search."""
    tenant, wd, site = slug.split("|")
    host = f"{tenant}.{wd}.myworkdayjobs.com"
    api = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    hdr = {"Content-Type": "application/json", "Accept": "application/json"}
    first = http.post_json(api, json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}, headers=hdr)
    applied, search = {}, "India"
    for f in first.get("facets") or []:
        param = f.get("facetParameter") or ""
        stack = list(f.get("values") or [])
        while stack:
            v = stack.pop()
            stack.extend(v.get("values") or [])
            if "country" in param.lower() and (v.get("descriptor") or "").strip().lower() == "india":
                applied, search = {param: [v.get("id")]}, ""
    out = []
    for page in range(max_pages):
        data = http.post_json(api, json={"appliedFacets": applied, "limit": 20, "offset": page * 20, "searchText": search}, headers=hdr)
        posts = data.get("jobPostings") or []
        for p in posts:
            path = p.get("externalPath") or ""
            out.append(_job(
                source="workday", source_id=path.rsplit("_", 1)[-1] or path, company=company,
                title=(p.get("title") or "").strip(), url=f"https://{host}/{site}{path}",
                location=p.get("locationsText") or "", posted_at=p.get("postedOn"),
                countries=["IN"] if applied else [],
            ))
        if len(posts) < 20:
            break
    return out


def _emp(value) -> str:
    v = (value or "").lower().replace("_", " ")
    if "intern" in v:
        return "intern"
    if "contract" in v or "temporary" in v or "freelance" in v:
        return "contract"
    if "part" in v:
        return "part-time"
    if "full" in v or "permanent" in v:
        return "full-time"
    return ""


ADAPTERS = {
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
    "workable": workable,
    "smartrecruiters": smartrecruiters,
    "recruitee": recruitee,
    "workday": workday,
}


# ---------------------------------------------------------------- detection

_PATTERNS = [
    ("greenhouse", r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([A-Za-z0-9_-]+)"),
    ("greenhouse", r"boards-api\.greenhouse\.io/v1/boards/([A-Za-z0-9_-]+)"),
    ("lever", r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_.-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)"),
    ("workable", r"apply\.workable\.com/([A-Za-z0-9_-]+)"),
    ("smartrecruiters", r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)"),
    ("recruitee", r"([A-Za-z0-9-]+)\.recruitee\.com"),
    ("workday", r"([A-Za-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)"),
]
_BAD_SLUGS = {"embed", "js", "api", "v1", "jobs", "careers", "job_board", "assets", "static", "widget", "www", "app",
              "apply", "j", "job", "search", "en", "en-us", "login", "wday"}


def scan_for_ats(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for ats, pat in _PATTERNS:
        for m in re.finditer(pat, text or ""):
            if ats == "workday":
                if m.group(3).lower() in _BAD_SLUGS:
                    continue
                slug = f"{m.group(1)}|{m.group(2)}|{m.group(3)}"
            else:
                slug = m.group(1).strip(".")
                if slug.lower() in _BAD_SLUGS:
                    continue
            if (ats, slug) not in found:
                found.append((ats, slug))
    return found


def guess_slugs(name: str, domain: str) -> list[str]:
    base = (domain or "").split(".")[0].lower()
    n = re.sub(r"\(.*?\)", "", name or "").strip().lower()
    cands = [base, re.sub(r"[^a-z0-9]", "", n), re.sub(r"[^a-z0-9]+", "-", n).strip("-"), base + "hq", base + "india"]
    out = []
    for c in cands:
        if c and c not in out:
            out.append(c)
    return out


def detect(http: Http, name: str, domain: str) -> dict:
    """Find a company's job board. Returns {ats, slug, method, careers_url, jobs} or {}."""
    pages = [f"https://{domain}/careers", f"https://careers.{domain}", f"https://{domain}/jobs",
             f"https://jobs.{domain}", f"https://{domain}"]
    for url in pages:
        try:
            resp = http.get(url, timeout=(6, 20), retries=0)
        except Exception:
            continue
        if resp.status_code >= 400:
            continue
        hits = scan_for_ats(resp.url + " " + resp.text[:3_000_000])
        for ats, slug in hits:
            try:
                jobs = ADAPTERS[ats](http, slug, name)
            except Exception as exc:  # noqa: BLE001
                log.debug("verify %s/%s failed: %s", ats, slug, exc)
                continue
            if jobs or ats != "smartrecruiters":
                return {"ats": ats, "slug": slug, "method": "careers-page", "careers_url": resp.url, "jobs": jobs}
    for slug in guess_slugs(name, domain):
        for ats in ("greenhouse", "lever", "ashby", "workable"):
            try:
                jobs = ADAPTERS[ats](http, slug, name)
            except Exception:
                continue
            return {"ats": ats, "slug": slug, "method": "guess", "careers_url": "", "jobs": jobs}
    return {}


# ------------------------------------------------- adapters contributed by other modules
# ats_more: more applicant-tracking systems; bigtech: Workday early-career search. A missing or broken module only
# means fewer systems, never a crash.
import importlib  # noqa: E402

for _mod in ("ats_more", "bigtech"):
    try:
        _m = importlib.import_module(f"radar.{_mod}")
    except ModuleNotFoundError as _exc:
        if _exc.name != f"radar.{_mod}":
            log.warning("ats: module %s needs %s", _mod, _exc.name)
        continue
    except Exception as _exc:  # noqa: BLE001
        log.warning("ats: module %s failed to import: %s", _mod, _exc)
        continue
    ADAPTERS.update(getattr(_m, "ADAPTERS", {}) or {})
    _PATTERNS.extend(getattr(_m, "PATTERNS", []) or [])
