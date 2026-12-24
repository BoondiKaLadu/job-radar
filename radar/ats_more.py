"""More public, key-less applicant-tracking-system job-board adapters.

  gem        https://api.gem.com/job_board/v0/{slug}/job_posts
  rippling   https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs[/{uuid}]
  breezy     https://{slug}.breezy.hr/json  (+ posting page for the description)
  personio   https://{slug}.jobs.personio.de/xml  (falls back to .com)
  teamtailor https://{slug}.teamtailor.com/jobs.rss
  pinpoint   https://{slug}.pinpointhq.com/postings.json
  bamboohr   https://{slug}.bamboohr.com/careers/list  (+ /careers/{id}/detail)

Contract used by radar.ats: ADAPTERS, PATTERNS, PROBE, BOARD_URL, GUESSABLE, slug_candidates().
Imports only classify/http/models/util (never radar.ats) to avoid an import cycle.
"""
from __future__ import annotations

import html as _html
import logging
import re
import xml.etree.ElementTree as ET

from .classify import structured_salary
from .http import Http, HttpError
from .models import Job
from .util import html_to_text

log = logging.getLogger("radar.ats_more")
DESC_LIMIT = 6000
DETAIL_CAP = 24  # max per-posting detail requests for systems whose list has no description

_SENIOR_T = re.compile(r"\b(senior|sr\.?|staff|principal|director|head of|vp|vice president|manager|lead|architect|chief|president)\b", re.I)
_EARLY_T = re.compile(r"\b(intern|internship|trainee|graduate|new grad|entry|junior|jr\.?|fresher|apprentice|werkstudent|working student|campus|early career|associate|student)\b", re.I)


def _emp(value) -> str:
    v = (value or "").lower().replace("_", " ").replace("-", " ")
    if "intern" in v or "trainee" in v or "working student" in v or "apprentice" in v:
        return "intern"
    if "contract" in v or "temporary" in v or "freelance" in v:
        return "contract"
    if "part" in v:
        return "part-time"
    if "full" in v or "permanent" in v or "salaried ft" in v:
        return "full-time"
    return ""


def _pick_for_detail(items: list, title_of) -> list:
    """Early-career titles first, senior titles dropped, capped at DETAIL_CAP."""
    early = [x for x in items if _EARLY_T.search(title_of(x) or "")]
    rest = [x for x in items if x not in early and not _SENIOR_T.search(title_of(x) or "")]
    return (early + rest)[:DETAIL_CAP]


def _remote_loc(loc: str, remote: bool) -> str:
    loc = (loc or "").strip()
    if remote and "remote" not in loc.lower():
        return f"{loc} (Remote)".strip() if loc else "Remote"
    return loc


# --------------------------------------------------------------------- gem

def gem(http: Http, slug: str, company: str) -> list[Job]:
    data = http.get_json(f"https://api.gem.com/job_board/v0/{slug}/job_posts")
    out = []
    for p in data if isinstance(data, list) else []:
        try:
            lt = (p.get("location_type") or "").lower()
            loc = (p.get("location") or {}).get("name", "")
            locs = [(o.get("location") or {}).get("name", "") for o in p.get("offices") or []]
            depts = [d.get("name", "") for d in p.get("departments") or [] if d.get("name")]
            desc = html_to_text(p.get("content_plain") or p.get("content"), DESC_LIMIT)
            job = Job(
                source="gem", source_id=str(p.get("id")), company=company, title=(p.get("title") or "").strip(),
                url=p.get("absolute_url", ""), location=_remote_loc(loc, lt == "remote"),
                locations=[x for x in locs if x], department=", ".join(depts),
                employment_type=_emp(p.get("employment_type")), posted_at=p.get("first_published_at") or p.get("created_at"),
                description=desc, remote="remote" if lt == "remote" else "hybrid" if lt == "hybrid" else "onsite" if lt == "onsite" else "",
            )
            out.append(job)
        except Exception as exc:  # noqa: BLE001
            log.debug("gem item skipped: %s", exc)
    return out


# ---------------------------------------------------------------- rippling

def rippling(http: Http, slug: str, company: str) -> list[Job]:
    base = f"https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs"
    rows = http.get_json(base)
    by: dict[str, dict] = {}
    for r in rows if isinstance(rows, list) else []:  # one row per location: merge
        u = r.get("uuid")
        if not u:
            continue
        e = by.setdefault(u, {**r, "_locs": []})
        lab = (r.get("workLocation") or {}).get("label")
        if lab and lab not in e["_locs"]:
            e["_locs"].append(lab)
    items = list(by.values())
    chosen = _pick_for_detail(items, lambda x: x.get("name"))
    out = []
    for r in chosen:
        try:
            d = http.get_json(f"{base}/{r['uuid']}")
            dd = d.get("description") or {}
            desc = html_to_text(" ".join([dd.get("role") or "", dd.get("company") or ""]), DESC_LIMIT)
            locs = [x for x in (d.get("workLocations") or r["_locs"]) if x]
            dept = (d.get("department") or {})
            emp = (d.get("employmentType") or {})
            sal = None
            for pr in d.get("payRangeDetails") or []:
                sal = structured_salary(pr.get("rangeStart"), pr.get("rangeEnd"), pr.get("currency"),
                                        (pr.get("frequency") or "").lower() or None, source="rippling")
                if sal:
                    break
            loc_text = "; ".join(locs[:6])
            if any("remote" in str(x).lower() for x in locs):
                loc_text = loc_text or "Remote"
            out.append(Job(
                source="rippling", source_id=r["uuid"], company=company, title=(d.get("name") or r.get("name") or "").strip(),
                url=d.get("url") or r.get("url", ""), location=loc_text, locations=[str(x) for x in locs],
                department=dept.get("name") or (r.get("department") or {}).get("label", ""),
                employment_type=_emp(emp.get("id") or emp.get("label")), posted_at=d.get("createdOn"),
                description=desc, salary=sal,
            ))
        except Exception as exc:  # noqa: BLE001
            log.debug("rippling item skipped: %s", exc)
    return out


# ------------------------------------------------------------------ breezy

_BREEZY_TYPE = {"intern": "internship", "internship": "internship", "full-time": "", "part-time": "", "contract": ""}


def breezy(http: Http, slug: str, company: str) -> list[Job]:
    data = http.get_json(f"https://{slug}.breezy.hr/json")
    items = [p for p in data if isinstance(p, dict)] if isinstance(data, list) else []
    chosen = _pick_for_detail(items, lambda x: x.get("name"))
    out = []
    for p in chosen:
        try:
            loc = p.get("location") or {}
            remote = bool(loc.get("is_remote"))
            ty = (p.get("type") or {})
            desc = ""
            try:
                page = http.get_text(p["url"], retries=0)
                m = re.search(r'<div class="description">(.*?)</div><div class="apply-container"', page, re.S)
                desc = html_to_text(m.group(1) if m else "", DESC_LIMIT)
            except Exception:  # noqa: BLE001
                pass
            sal = None
            s = p.get("salary") or ""
            nums = [float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*\.?\d*", s)]
            cur = "USD" if "$" in s else "EUR" if "€" in s else "GBP" if "£" in s else "INR" if "₹" in s else None
            per = "hour" if "hour" in s.lower() else "month" if "month" in s.lower() else "year" if "year" in s.lower() else None
            if nums and cur:
                sal = structured_salary(min(nums), max(nums), cur, per, text=s, source="breezy")
            job = Job(
                source="breezy", source_id=str(p.get("id")), company=company, title=(p.get("name") or "").strip(),
                url=p.get("url", ""), location=_remote_loc(loc.get("name", ""), remote),
                locations=[x.get("name", "") for x in p.get("locations") or [] if x.get("name")],
                countries=[(loc.get("country") or {}).get("id")] if (loc.get("country") or {}).get("id") else [],
                department=p.get("department") or "", employment_type=_emp(ty.get("name") or ty.get("id")),
                posted_at=p.get("published_date"), description=desc, salary=sal,
                remote="remote" if remote else "",
            )
            if _BREEZY_TYPE.get((ty.get("id") or "").lower()):
                job.extra["level_hint"] = "internship"
            out.append(job)
        except Exception as exc:  # noqa: BLE001
            log.debug("breezy item skipped: %s", exc)
    return out


# ---------------------------------------------------------------- personio

_PERSONIO_LEVEL = {"student": "internship", "entry-level": "entry_level", "entry_level": "entry_level",
                   "experienced": "mid_senior_level", "executive": "senior"}


def _t(el, tag: str) -> str:
    x = el.find(tag)
    return (x.text or "").strip() if x is not None and x.text else ""


def personio(http: Http, slug: str, company: str) -> list[Job]:
    xml = None
    for tld in ("de", "com"):
        resp = http.get(f"https://{slug}.jobs.personio.{tld}/xml", retries=0)
        if resp.status_code == 200 and "<workzag-jobs" in resp.text[:500]:
            xml, host = resp.content, f"{slug}.jobs.personio.{tld}"
            break
    if xml is None:
        raise RuntimeError(f"personio board {slug} not found")
    root = ET.fromstring(xml)
    out = []
    for pos in root.iter("position"):
        try:
            offices = [x for x in [_t(pos, "office")] + [(o.text or "").strip() for o in pos.findall("additionalOffices/office")] if x]
            parts = []
            for jd in pos.findall("jobDescriptions/jobDescription"):
                parts.append(_t(jd, "name") + ": " + html_to_text(_t(jd, "value")))
            desc = html_to_text("\n".join(parts), DESC_LIMIT)
            yoe = _t(pos, "yearsOfExperience")
            if yoe:
                desc = (f"Years of experience required: {yoe.replace('lt-1', 'less than 1').replace('-', ' to ')}\n" + desc)[:DESC_LIMIT]
            sen = _t(pos, "seniority").lower()
            et = _t(pos, "employmentType").lower()
            sched = _t(pos, "schedule").lower()
            emp = _emp(et) if et in ("intern", "trainee", "working_student", "freelance") else _emp(sched) or _emp(et)
            pid = _t(pos, "id")
            sal = None
            si = pos.find("salaryInformation")
            if si is not None:
                sal = structured_salary(_t(si, "min"), _t(si, "max"), _t(si, "currency") or None,
                                        (_t(si, "period") or "").lower() or None, source="personio")
            job = Job(
                source="personio", source_id=pid, company=_t(pos, "subcompany") or company, title=_t(pos, "name"),
                url=_t(pos, "applyUrl") or f"https://{host}/job/{pid}", location=", ".join(offices), locations=offices,
                department=_t(pos, "department"), employment_type=emp, posted_at=_t(pos, "createdAt") or None,
                description=desc, salary=sal,
            )
            if _t(pos, "recruitingCategory") and not job.department:
                job.department = _t(pos, "recruitingCategory")
            lv = _PERSONIO_LEVEL.get(sen)
            if lv:
                job.extra["level_hint"] = lv
            if et in ("intern", "working_student"):
                job.extra["level_hint"] = "internship"
            if yoe:
                job.extra["years_of_experience"] = yoe
            out.append(job)
        except Exception as exc:  # noqa: BLE001
            log.debug("personio item skipped: %s", exc)
    return out


# -------------------------------------------------------------- teamtailor

_TT = "{https://teamtailor.com/locations}"


def teamtailor(http: Http, slug: str, company: str) -> list[Job]:
    xml = http.get_text(f"https://{slug}.teamtailor.com/jobs.rss")
    root = ET.fromstring(xml.encode("utf-8"))
    title = root.findtext("channel/title") or company
    out = []
    for it in root.iter("item"):
        try:
            locs = []
            for lc in it.findall(f"{_TT}locations/{_TT}location"):
                c = ", ".join(x for x in [(lc.findtext(f"{_TT}city") or "").strip(), (lc.findtext(f"{_TT}country") or "").strip()] if x)
                if c and c not in locs:
                    locs.append(c)
            rs = (it.findtext("remoteStatus") or "").lower()
            remote = rs in ("fully", "full", "remote")
            guid = it.findtext("guid") or it.findtext("link") or ""
            job = Job(
                source="teamtailor", source_id=guid, company=company or title, title=(it.findtext("title") or "").strip(),
                url=(it.findtext("link") or "").strip(), location=_remote_loc(", ".join(locs[:3]), remote), locations=locs,
                department=(it.findtext(f"{_TT}department") or "").strip(), posted_at=it.findtext("pubDate"),
                description=html_to_text(it.findtext("description"), DESC_LIMIT),
                remote="remote" if remote else "hybrid" if rs == "hybrid" else "",
            )
            role = (it.findtext(f"{_TT}role") or "").strip()
            if role:
                job.extra["role"] = role
            out.append(job)
        except Exception as exc:  # noqa: BLE001
            log.debug("teamtailor item skipped: %s", exc)
    return out


# ---------------------------------------------------------------- pinpoint

def pinpoint(http: Http, slug: str, company: str) -> list[Job]:
    data = http.get_json(f"https://{slug}.pinpointhq.com/postings.json").get("data") or []
    out = []
    for p in data:
        try:
            loc = p.get("location") or {}
            parts = [loc.get("city") or loc.get("name"), loc.get("province")]
            wt = (p.get("workplace_type") or "").lower()
            desc = html_to_text(" ".join(str(p.get(k) or "") for k in
                                          ("description", "key_responsibilities", "skills_knowledge_expertise", "benefits")), DESC_LIMIT)
            sal = structured_salary(p.get("compensation_minimum"), p.get("compensation_maximum"), p.get("compensation_currency"),
                                    p.get("compensation_frequency"), text=p.get("compensation") or "", source="pinpoint") \
                if p.get("compensation_visible") else None
            job = Job(
                source="pinpoint", source_id=str(p.get("id")), company=company, title=(p.get("title") or "").strip(),
                url=p.get("url", ""), location=_remote_loc(", ".join(x for x in parts if x), wt == "remote"),
                department=((p.get("job") or {}).get("department") or {}).get("name", ""),
                employment_type=_emp(p.get("employment_type")), description=desc, salary=sal,
                remote="remote" if wt == "remote" else "hybrid" if wt == "hybrid" else "onsite" if wt == "onsite" else "",
            )
            if (p.get("employment_type") or "") in ("internship", "intern", "trainee", "apprenticeship"):
                job.extra["level_hint"] = "internship"
            out.append(job)
        except Exception as exc:  # noqa: BLE001
            log.debug("pinpoint item skipped: %s", exc)
    return out


# ---------------------------------------------------------------- bamboohr

def bamboohr(http: Http, slug: str, company: str) -> list[Job]:
    base = f"https://{slug}.bamboohr.com/careers"
    resp = http.get(f"{base}/list", retries=0)
    if resp.status_code in (403, 429) or resp.status_code >= 500:
        raise HttpError(f"{base}/list", resp.status_code)  # trouble on their side; a closed board answers 401 or an HTML 200
    if resp.status_code != 200 or "json" not in resp.headers.get("content-type", ""):
        raise RuntimeError(f"bamboohr board {slug} not found")  # unknown slugs return an HTML 200
    rows = (resp.json() or {}).get("result") or []
    chosen = _pick_for_detail(rows, lambda x: x.get("jobOpeningName"))
    out = []
    for r in chosen:
        try:
            d = ((http.get_json(f"{base}/{r['id']}/detail", retries=0) or {}).get("result") or {}).get("jobOpening") or {}
            loc = d.get("location") or r.get("location") or {}
            remote = bool(r.get("isRemote") or d.get("isRemote"))
            text = ", ".join(x for x in [(loc.get("city") or "").strip(), (loc.get("state") or "").strip(), (loc.get("addressCountry") or "").strip()] if x)
            sal = None
            comp = d.get("compensation") or ""
            job = Job(
                source="bamboohr", source_id=str(r.get("id")), company=company, title=(r.get("jobOpeningName") or "").strip(),
                url=f"{base}/{r['id']}", location=_remote_loc(text, remote), department=r.get("departmentLabel") or "",
                employment_type=_emp(d.get("employmentStatusLabel") or r.get("employmentStatusLabel")),
                posted_at=d.get("datePosted"), description=html_to_text(d.get("description"), DESC_LIMIT), salary=sal,
                remote="remote" if remote else "",
            )
            me = d.get("minimumExperience")
            if me:
                job.description = (f"Minimum experience: {me}\n" + job.description)[:DESC_LIMIT]
            if comp:
                job.extra["compensation_text"] = str(comp)[:120]
            out.append(job)
        except Exception as exc:  # noqa: BLE001
            log.debug("bamboohr item skipped: %s", exc)
    return out


# ------------------------------------------------------------- the contract

ADAPTERS = {
    "gem": gem,
    "rippling": rippling,
    "breezy": breezy,
    "personio": personio,
    "teamtailor": teamtailor,
    "pinpoint": pinpoint,
    "bamboohr": bamboohr,
}

PATTERNS = [
    ("gem", r"(?:jobs\.gem\.com|api\.gem\.com/job_board/v0)/([A-Za-z0-9_-]+)"),
    ("rippling", r"ats\.rippling\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)"),
    ("rippling", r"api\.rippling\.com/platform/api/ats/v1/board/([A-Za-z0-9_-]+)"),
    ("breezy", r"([A-Za-z0-9-]+)\.breezy\.hr"),
    ("personio", r"([A-Za-z0-9-]+)\.jobs\.personio\.(?:de|com)"),
    ("teamtailor", r"([A-Za-z0-9-]+)\.teamtailor\.com"),
    ("pinpoint", r"([A-Za-z0-9-]+)\.pinpointhq\.com"),
    ("bamboohr", r"([A-Za-z0-9-]+)\.bamboohr\.com/(?:careers|jobs)"),
]

# GET returns 200 only if the board exists (404 otherwise). bamboohr is deliberately absent: unknown
# slugs return an HTML 200 there, so its adapter validates the JSON itself (use it for careers-page hits only).
PROBE = {
    "gem": "https://api.gem.com/job_board/v0/{slug}/job_posts",
    "rippling": "https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs",
    "breezy": "https://{slug}.breezy.hr/json",
    "personio": "https://{slug}.jobs.personio.de/xml",
    "teamtailor": "https://{slug}.teamtailor.com/jobs.rss",
    "pinpoint": "https://{slug}.pinpointhq.com/postings.json",
}

BOARD_URL = {
    "gem": "https://jobs.gem.com/{slug}",
    "rippling": "https://ats.rippling.com/{slug}/jobs",
    "breezy": "https://{slug}.breezy.hr/",
    "personio": "https://{slug}.jobs.personio.de/",
    "teamtailor": "https://{slug}.teamtailor.com/jobs",
    "pinpoint": "https://{slug}.pinpointhq.com/",
    "bamboohr": "https://{slug}.bamboohr.com/careers",
}

GUESSABLE = {"gem", "rippling", "breezy", "personio", "teamtailor", "pinpoint"}

_BAD_SLUGS = {"www", "api", "app", "jobs", "careers", "static", "assets", "embed", "login", "apply", "en", "help", "support", "blog"}


# ----------------------------------------------------------- slug guessing

_SUFFIX_WORDS = re.compile(r"\b(inc|incorporated|llc|ltd|limited|pvt|private|corp|corporation|co|gmbh|ag|plc|technologies|technology|labs|software|systems|solutions)\b\.?", re.I)
_TLDS = ("com", "io", "ai", "co", "in", "org", "net", "app", "dev", "tech", "co.in", "co.uk", "de", "se")


def slug_candidates(name: str, domain: str) -> list[str]:
    """Slug guesses for ATS board names, ordered by likelihood (max 14, lowercase, >= 3 chars, unique)."""
    dom = re.sub(r"^https?://", "", (domain or "").lower()).split("/")[0]
    dom = re.sub(r"^www\.", "", dom)
    stem = dom
    for t in sorted(_TLDS, key=len, reverse=True):
        if stem.endswith("." + t):
            stem = stem[: -(len(t) + 1)]
            break
    stem = stem.split(".")[-1] if "." in stem else stem
    n = re.sub(r"\(.*?\)", " ", name or "").lower()
    core = _SUFFIX_WORDS.sub(" ", n)
    words = [w for w in re.findall(r"[a-z0-9]+", core)]
    all_words = re.findall(r"[a-z0-9]+", n)
    joined, hyph = "".join(words), "-".join(words)
    full_joined, full_hyph = "".join(all_words), "-".join(all_words)
    stem_clean = re.sub(r"[^a-z0-9]", "", stem)
    stem_h = re.sub(r"[^a-z0-9-]", "", stem)
    first = words[0] if words else ""
    cands = [
        joined, stem_clean, hyph, stem_h, full_joined, full_hyph,
        stem_clean + "hq", joined + "hq", stem_clean + "inc", stem_clean + "ai", stem_clean + "labs",
        stem_clean + "careers", stem_clean + "jobs", stem_clean + "io",
        "get" + stem_clean, "join" + stem_clean, "use" + stem_clean, "try" + stem_clean,
        stem_clean + "india", joined + "india", stem_clean + "-india", hyph + "-india", joined + "ai", joined + "labs",
        first if len(words) > 1 else "",
    ]
    out: list[str] = []
    for c in cands:
        c = (c or "").strip("-").lower()
        if len(c) >= 3 and re.fullmatch(r"[a-z0-9][a-z0-9-]*", c) and c not in out and c not in _BAD_SLUGS:
            out.append(c)
        if len(out) >= 14:
            break
    return out
