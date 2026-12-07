"""More top-paying employers' early-career roles, from their own public career APIs (no login, no keys).

  Google          GET  https://www.google.com/about/careers/applications/jobs/results   (embedded JSON, first page
                                                                                       only: robots.txt disallows ?page=)
  Goldman Sachs   POST https://api-higher.gs.com/gateway/api/v1/graphql               (campus + early-career roles)
  Atlassian       GET  https://www.atlassian.com/endpoint/careers/listings            (every listing in one response)
  Phenom          POST https://{host}/widgets  ddoKey refineSearch / jobDetail         Adobe, Cisco, HPE, State Street, Mastercard
  Oracle HCM      radar.bigtech.oracle_hcm                                             Uber
  Eightfold pcsx  radar.bigtech.eightfold_pcsx                                         Infineon, HP, Ericsson

Every adapter is scoped to India where the API allows (a fresher in India can apply abroad only when the posting
offers a visa) and ships a posting only with early-career evidence: an intern / graduate / entry title, the
employer's own level label, or a full description that asks for no experience. The pipeline classifies and gates
afterwards. Nothing here bypasses a bot challenge.

PRIORITY_BOARDS lists verified public ATS boards (Greenhouse / Lever / Ashby / SmartRecruiters) of high payers that the
board scanner only knew as low-priority crawl seeds, or not at all.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone

from .bigtech import (DESC_LIMIT, JSON_HDR, _INTERN_TITLE_RX, _LEVEL_UP_TITLE_RX, _early_title, _job, _level_hint,
                      _too_senior, eightfold_pcsx, min_years_required, oracle_hcm, tech_candidate)
from .http import Http
from .models import Job
from .util import html_to_text

log = logging.getLogger("radar.bigtech_more")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def _epoch_iso(value) -> str | None:
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


# ======================================================================= Google

_G_URL = "https://www.google.com/about/careers/applications/jobs/results"
# (params, level hint). Google's own level filter: INTERN_AND_APPRENTICE, EARLY ("early career"); 20 results each
_G_PLANS = [
    ({"target_level": "INTERN_AND_APPRENTICE"}, "internship"),
    ({"target_level": "EARLY"}, ""),
    ({"target_level": "EARLY", "q": "software engineer"}, ""),
    ({"target_level": "EARLY", "q": "data"}, ""),
]


def _g_rows(html: str) -> list:
    """Job rows of the page's AF_initDataCallback 'ds:1' blob: [[row, ...], None, total, page_size]."""
    i = html.find("AF_initDataCallback({key: 'ds:1'")
    if i < 0:
        return []
    j = html.find("data:", i)
    end = html.find(", sideChannel:", j)
    if j < 0 or end < 0:
        return []
    data = json.loads(html[j + 5:end])
    return (data[0] if data and isinstance(data[0], list) else []) or []


def _g_html(row: list, i: int) -> str:
    v = row[i] if len(row) > i else None
    return v[1] if isinstance(v, list) and len(v) > 1 and isinstance(v[1], str) else ""


def google(http: Http, location: str = "India") -> list[Job]:
    """Google / YouTube / DeepMind early-career + intern roles in `location` (<= 4 requests, ~1.2 MB each).

    An EARLY-level role whose *minimum* qualifications name no years of experience is open to a new graduate
    ('Bachelor's degree or equivalent practical experience.' + skills), so it ships with an entry-level hint."""
    seen: dict[str, tuple[list, str]] = {}
    for params, hint in _G_PLANS:
        try:
            html = http.get_text(_G_URL, params={"location": location, "sort_by": "date", **params})
            for row in _g_rows(html):
                if isinstance(row, list) and row and row[0]:
                    seen.setdefault(str(row[0]), (row, hint))
        except Exception as exc:  # noqa: BLE001
            log.warning("google %s: %s", params, exc)
    out: list[Job] = []
    for jid, (r, hint) in seen.items():
        try:
            title = r[1] or ""
            if _too_senior(title):
                continue
            min_q = html_to_text(_g_html(r, 19))  # minimum qualifications only
            quals = _g_html(r, 4)                 # minimum + preferred qualifications
            if _INTERN_TITLE_RX.search(title):
                hint = "internship"
            elif not hint and not _early_title(title):
                if not min_q or min_years_required(min_q) is not None or _LEVEL_UP_TITLE_RX.search(title):
                    continue
                hint = "entry_level"
            locs = [loc[0] for loc in (r[9] if len(r) > 9 and isinstance(r[9], list) else []) if loc and loc[0]]
            isos = [loc[5] for loc in (r[9] if len(r) > 9 and isinstance(r[9], list) else []) if loc and len(loc) > 5 and loc[5]]
            brand = r[7] if len(r) > 7 and isinstance(r[7], str) else ""
            desc = "\n".join(x for x in (_g_html(r, 10), _g_html(r, 3), quals) if x)
            posted = _epoch_iso(r[12][0]) if len(r) > 12 and isinstance(r[12], list) and r[12] else None
            out.append(_job("google", jid, "Google", title, f"{_G_URL}/{jid}-{_slug(title)}", "; ".join(locs)[:200],
                            domain="google.com", posted=posted, description=desc,
                            department="" if brand in ("", "Google") else brand, level_hint=hint,
                            iso_hints=isos, locations=locs))
        except Exception as exc:  # noqa: BLE001
            log.debug("google item skipped: %s", exc)
    return out


# ================================================================= Goldman Sachs

_GS_API = "https://api-higher.gs.com/gateway/api/v1/graphql"
_GS_QUERY = ("query GetRoles($searchQueryInput: RoleSearchQueryInput!) { roleSearch(searchQueryInput: $searchQueryInput) "
             "{ totalCount items { roleId corporateTitle jobTitle jobFunction division descriptionHtml "
             "locations { primary state country city } } } }")
_GS_INTERN = re.compile(r"summer|seasonal|intern|off[- ]cycle|trainee|apprentice", re.I)


def goldman(http: Http, pages: int = 4, size: int = 50) -> list[Job]:
    """Goldman Sachs campus + early-career roles worldwide (<= `pages` requests). Campus 'Analyst' is the New Analyst
    programme for final-year students; summer / seasonal / trainee roles are internships; post-MBA 'Associate' and
    experienced hires are dropped."""
    items: list[dict] = []
    for page in range(pages):
        var = {"searchQueryInput": {"page": {"pageSize": size, "pageNumber": page},
                                    "sort": {"sortStrategy": "POSTED_DATE", "sortOrder": "DESC"},
                                    "filters": [], "experiences": ["CAMPUS", "EARLY_CAREER"], "searchTerm": ""}}
        try:
            data = http.post_json(_GS_API, json={"operationName": "GetRoles", "variables": var, "query": _GS_QUERY},
                                  headers=JSON_HDR)
        except Exception as exc:  # noqa: BLE001
            log.warning("goldman page %d: %s", page, exc)
            break
        batch = ((data.get("data") or {}).get("roleSearch") or {}).get("items") or []
        items.extend(batch)
        if len(batch) < size:
            break
    out: list[Job] = []
    for it in items:
        try:
            title, rank = it.get("jobTitle") or "", it.get("corporateTitle") or ""
            if _GS_INTERN.search(rank) or _GS_INTERN.search(title):
                hint = "internship"
            elif rank.strip().lower() == "analyst" or "new analyst" in title.lower():
                hint = "entry_level"
            else:
                continue
            locs = [", ".join(x for x in (loc.get("city"), loc.get("country")) if x) for loc in it.get("locations") or []]
            rid = str(it.get("roleId") or "")
            out.append(_job("goldman", rid, "Goldman Sachs", title, f"https://higher.gs.com/roles/{rid.split('_')[0]}",
                            "; ".join(locs)[:200], domain="gs.com", description=it.get("descriptionHtml") or "",
                            department=" / ".join(x for x in (it.get("division"), it.get("jobFunction")) if x),
                            level_hint=hint, locations=locs))
        except Exception as exc:  # noqa: BLE001
            log.debug("goldman item skipped: %s", exc)
    return out


# ===================================================================== Atlassian

_ATL = "https://www.atlassian.com/endpoint/careers/listings"


def _atl_loc(raw: str) -> str:
    """'Bengaluru - India -   Bengaluru,  560071 India' -> 'Bengaluru, India'; 'Remote - India - Remote' -> 'Remote - India'."""
    parts = [p.strip() for p in (raw or "").split(" - ") if p.strip()]
    if not parts:
        return ""
    if parts[0].lower() == "remote":
        rest = [p for p in parts[1:] if p.lower() != "remote"]
        return f"Remote - {rest[0]}" if rest else "Remote"
    return f"{parts[0]}, {parts[1]}" if len(parts) > 1 and parts[1] != parts[0] else parts[0]


def atlassian(http: Http) -> list[Job]:
    """Atlassian's whole listing (one request): the Graduates / Interns categories, early-career titles, and plain
    non-senior tech roles in India or remote-India (the pipeline's classifier decides those from the description)."""
    data = http.get_json(_ATL)
    out: list[Job] = []
    for it in data if isinstance(data, list) else []:
        try:
            title, cat = it.get("title") or "", (it.get("category") or "")
            locs = [_atl_loc(x) for x in it.get("locations") or []]
            concrete = [x for x in locs if x and x != "Remote"]
            locs = concrete or [x for x in locs if x]  # bare 'Remote' next to a city means remote in that country
            india = any("India" in x for x in locs)
            hint = "internship" if cat.lower().startswith("intern") else "entry_level" if cat.lower().startswith("graduate") else ""
            if not (hint or _early_title(title) or (india and tech_candidate(title, cat))):
                continue
            if _too_senior(title):
                continue
            desc = "\n".join(it.get(k) or "" for k in ("overview", "responsibilities", "qualifications"))
            url = (it.get("portalJobPost") or {}).get("portalUrl") or it.get("applyUrl") or ""
            out.append(_job("atlassian", it.get("id"), "Atlassian", title, url, "; ".join(locs)[:200], domain="atlassian.com",
                            posted=(it.get("portalJobPost") or {}).get("updatedDate"), description=desc,
                            department=cat, level_hint=hint or _level_hint(title), locations=locs))
        except Exception as exc:  # noqa: BLE001
            log.debug("atlassian item skipped: %s", exc)
    return out


# ======================================================================= Phenom

_PH_EARLY_LEVEL = re.compile(r"intern|graduate|university|entry|student|campus|early|fresher|apprentice|trainee", re.I)
_PH_UP_LEVEL = re.compile(r"experienced|senior|manager|director|executive|professional", re.I)


def phenom(http: Http, host: str, company: str, domain: str, source: str, job_path: str = "global/en",
           country: str = "India", max_pages: int = 4, detail_cap: int = 10) -> list[Job]:
    """Phenom People career sites (POST /widgets, the endpoint their own search page calls): every posting in
    `country` (100 per request, newest first). Early-career titles and early experience-level labels ship directly;
    plain non-senior tech titles get one jobDetail request and ship only when the description asks for no experience."""
    api = f"https://{host}/widgets"
    found: dict[str, tuple[dict, str]] = {}
    verify: dict[str, dict] = {}

    def body(frm: int) -> dict:
        return {"lang": "en_us", "deviceType": "desktop", "country": "us", "pageName": "search-results",
                "ddoKey": "refineSearch", "sortBy": "Most recent", "subsearch": "", "from": frm, "jobs": True,
                "counts": True, "all_fields": ["country", "experienceLevel"], "size": 100, "clearAll": False,
                "jdsource": "facets", "isSliderEnable": False, "pageId": "page11", "siteType": "external",
                "keywords": "", "global": True, "selected_fields": {"country": [country]} if country else {},
                "locationData": {}}

    for page in range(max_pages):
        try:
            d = http.post_json(api, json=body(page * 100), headers=JSON_HDR).get("refineSearch") or {}
        except Exception as exc:  # noqa: BLE001
            log.warning("%s page %d: %s", company, page, exc)
            break
        jobs = (d.get("data") or {}).get("jobs") or []
        for j in jobs:
            jid, title = str(j.get("jobSeqNo") or j.get("jobId") or ""), j.get("title") or ""
            level = j.get("experienceLevel") or ""
            if not jid or jid in found or _too_senior(title):
                continue
            if _PH_EARLY_LEVEL.search(level):
                found[jid] = (j, "internship" if re.search(r"intern|student", level, re.I) else "entry_level")
            elif _early_title(title):
                found[jid] = (j, _level_hint(title))
            elif not _PH_UP_LEVEL.search(level) and tech_candidate(title, j.get("category") or "") \
                    and (min_years_required(j.get("descriptionTeaser") or "") or 0) < 1:
                verify.setdefault(jid, j)
        if len(jobs) < 100 or (page + 1) * 100 >= (d.get("totalHits") or 0):
            break

    def build(j: dict, hint: str, description: str) -> Job:
        jid = str(j.get("jobId") or j.get("reqId") or j.get("jobSeqNo"))
        locs = [x for x in (j.get("multi_location") or []) if isinstance(x, str)] or [j.get("location") or j.get("cityStateCountry") or ""]
        loc = j.get("cityStateCountry") or j.get("location") or (locs[0] if locs else "")
        remote = "remote" in (f"{j.get('RemoteType') or ''} {loc}").lower()
        return _job(source, jid, company, j.get("title") or "", f"https://{host}/{job_path}/job/{jid}", loc, domain=domain,
                    posted=j.get("postedDate") or j.get("dateCreated"), description=description,
                    department=j.get("category") or j.get("department") or "", level_hint=hint,
                    iso_hints=[], locations=locs[:6], remote_flag=True if remote else None)

    out: list[Job] = []
    for jid, (j, hint) in found.items():
        try:
            out.append(build(j, hint, j.get("descriptionTeaser") or ""))
        except Exception as exc:  # noqa: BLE001
            log.debug("%s item skipped: %s", company, exc)
    for jid, j in list(verify.items())[:detail_cap]:
        try:
            dd = http.post_json(api, json={"lang": "en_us", "deviceType": "desktop", "country": "us", "pageName": "job",
                                           "ddoKey": "jobDetail", "jobSeqNo": jid}, headers=JSON_HDR)
            jd = ((dd.get("jobDetail") or {}).get("data") or {}).get("job") or {}
            text = html_to_text(jd.get("description") or "", DESC_LIMIT)
            if not text or (min_years_required(text) or 0) >= 1:
                continue
            out.append(build(j, "", text))
        except Exception as exc:  # noqa: BLE001
            log.debug("%s detail skipped: %s", company, exc)
    return out


# ============================================================== priority ATS boards

# Verified live on 2026-12-07 (HTTP 200 with postings). Greenhouse/Lever/Ashby/SmartRecruiters boards of high payers;
# the board scanner fetches them with "bigtech" priority once the lead merges them into boards.sync (see bigtech_more
# hook in the integration notes). Also appended to data/board_seeds.json so a plain crawl sync finds them too.
PRIORITY_BOARDS: list[dict] = [
    {"name": "Hudson River Trading", "ats": "greenhouse", "slug": "wehrtyou", "domain": "hudsonrivertrading.com", "cat": "quant"},
    {"name": "Optiver", "ats": "greenhouse", "slug": "optiverus", "domain": "optiver.com", "cat": "quant"},
    {"name": "Virtu Financial", "ats": "greenhouse", "slug": "virtu", "domain": "virtu.com", "cat": "quant"},
    {"name": "Swiggy", "ats": "smartrecruiters", "slug": "Swiggy", "domain": "swiggy.com", "cat": "india-unicorn"},
    {"name": "Western Digital", "ats": "smartrecruiters", "slug": "WesternDigital", "domain": "westerndigital.com", "cat": "semis"},
    {"name": "Samsara", "ats": "greenhouse", "slug": "samsara", "domain": "samsara.com", "cat": "global-product"},
    {"name": "Datadog", "ats": "greenhouse", "slug": "datadog", "domain": "datadoghq.com", "cat": "global-product"},
    {"name": "GitLab", "ats": "greenhouse", "slug": "gitlab", "domain": "gitlab.com", "cat": "global-product"},
    {"name": "Roblox", "ats": "greenhouse", "slug": "roblox", "domain": "roblox.com", "cat": "global-product"},
    {"name": "Figma", "ats": "greenhouse", "slug": "figma", "domain": "figma.com", "cat": "global-product"},
    {"name": "Palantir", "ats": "lever", "slug": "palantir", "domain": "palantir.com", "cat": "global-product"},
    {"name": "Spotify", "ats": "lever", "slug": "spotify", "domain": "spotify.com", "cat": "global-product"},
    {"name": "Plaid", "ats": "ashby", "slug": "plaid", "domain": "plaid.com", "cat": "global-product"},
]


# ================================================================ REGISTRY
from .registry import Source  # noqa: E402  (bottom import: registry never imports this module at load time)

_UBER_URL = "https://{host}/hcmUI/CandidateExperience/en/sites/UberCareers/job/{id}"

SOURCES = [
    Source("bigtech", "Google careers (early career, India)", "jobs", google, mode="full"),
    Source("bigtech", "Goldman Sachs careers (campus)", "jobs", goldman, mode="full"),
    Source("bigtech", "Atlassian careers", "jobs", atlassian, mode="full"),
    Source("bigtech", "Uber careers (India)", "jobs", oracle_hcm, mode="full",
           args=("iaziqy.fa.ocs.oraclecloud.com", "CX_1", "Uber", "uber.com", "uber", _UBER_URL)),
    Source("bigtech", "Adobe careers (India)", "jobs", phenom, mode="full",
           args=("careers.adobe.com", "Adobe", "adobe.com", "adobe", "us/en")),
    Source("bigtech", "Cisco careers (India)", "jobs", phenom, mode="full",
           args=("careers.cisco.com", "Cisco", "cisco.com", "cisco", "global/en")),
    Source("bigtech", "HPE careers (India)", "jobs", phenom, mode="full",
           args=("careers.hpe.com", "Hewlett Packard Enterprise", "hpe.com", "hpe", "us/en")),
    Source("bigtech", "Mastercard careers (India)", "jobs", phenom, mode="full",
           args=("careers.mastercard.com", "Mastercard", "mastercard.com", "mastercard", "us/en")),
    Source("bigtech", "State Street careers (India)", "jobs", phenom, mode="full",
           args=("careers.statestreet.com", "State Street", "statestreet.com", "statestreet", "global/en")),
    Source("bigtech", "Infineon careers (India)", "jobs", eightfold_pcsx, mode="full",
           args=("infineon.eightfold.ai", "infineon.com", "Infineon", "infineon.com", "infineon")),
    Source("bigtech", "HP careers (India)", "jobs", eightfold_pcsx, mode="full",
           args=("hp.eightfold.ai", "hp.com", "HP", "hp.com", "hp")),
    Source("bigtech", "Ericsson careers (India)", "jobs", eightfold_pcsx, mode="full",
           args=("ericsson.eightfold.ai", "ericsson.com", "Ericsson", "ericsson.com", "ericsson")),
]
