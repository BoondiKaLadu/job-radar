"""Early-career (intern / new-grad / graduate / entry-level / trainee) roles at the highest-paying employers.

These employers run their own career APIs or Workday tenants, all public and unauthenticated:

  Amazon          https://www.amazon.jobs/en/search.json
  Eightfold       https://{host}/api/pcsx/search            Microsoft, Qualcomm, NVIDIA, PayPal, Micron, Morgan Stanley, Citi
                  https://{host}/api/apply/v2/jobs          Netflix
  IBM             POST https://www-api.ibm.com/search/api/v2
  Oracle HCM      https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions    Oracle, JPMorgan Chase
  Workday         POST https://{tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs   (WORKDAY_BOARDS + ADAPTERS)

Every fetcher queries early-career keywords server-side and keeps only postings with positive early-career evidence
(title, source level label, or a description that does not ask for 1+ years). The pipeline still classifies and gates
afterwards; this module only fetches and normalises. Sources that are blocked by a bot challenge are NOT bypassed.

Searches are scoped to India (location filters / country facets) wherever the API allows: a fresher in India can
only apply to a foreign posting that offers a visa, which global keyword searches almost never surface, while the
India early-career postings were being crowded out of the first result pages by foreign ones (2026-12 audit: 620
Amazon results, 26 in India, 2 kept; Microsoft/NVIDIA/PayPal/Micron/Citi/Netflix all 0 kept).
"""
from __future__ import annotations

import logging
import re
import time

from .classify import TECH_FAMILIES, detect_countries, experience_years, is_india_text, may_be_tech, remote_info, role_family
from .http import Http, HttpError
from .models import Job, Partial
from .util import html_to_text, iso, parse_time

log = logging.getLogger("radar.bigtech")

DESC_LIMIT = 5000
JSON_HDR = {"Content-Type": "application/json", "Accept": "application/json"}

# server-side early-career search terms
EARLY_KW = ["intern", "graduate", "new grad", "entry level", "early career", "university", "campus", "fresher",
            "apprentice", "trainee"]

# a TITLE that signals early-career eligibility (used to filter noisy full-text keyword results)
_EARLY_TITLE_RX = re.compile(
    r"\b(intern|interns|internship|internships|co-?op|apprentice(ship)?s?|trainee|working student|werkstudent|stagiaire|"
    r"graduates?|new[- ]?grads?|college|university|campus|early[- ]careers?|entry[- ]level|freshers?|junior|jr\.?|"
    r"student|rotation(al)?|residen(t|cy)|fellow(ship)?|analyst program(me)?|summer analyst|class of 20\d\d|"
    r"20(2[5-9]) (start|graduate|analyst|associate|engineer|software|program|summer|intern)|"
    r"(software|data|ml|ai|research|systems|hardware|firmware|test|design)\s+engineer\s*(-|,)?\s*(i|1)|"
    r"engineer\s+(i|1)|sde\s*(i|1)|associate (software|engineer|developer|data|ml|ai|consultant)|"
    r"associate member of (the )?technical staff|amts)\b",
    re.I,
)
_INTERN_TITLE_RX = re.compile(
    r"\b(intern|interns|internship|internships|co-?op|working student|werkstudent|stagiaire|summer analyst|apprentice(ship)?s?|trainee)\b",
    re.I,
)
_STRONG_TITLE_RX = re.compile(
    r"\b(graduates?|new[- ]?grads?|college|university|campus|early[- ]careers?|entry[- ]level|freshers?|class of 20\d\d)\b", re.I)
_SENIOR_TITLE_RX = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|manager|director|head of|vp|vice president|architect|distinguished|ii|iii|iv)\b",
    re.I,
)
# explicit "N+ years ... experience" (either order); N >= 1 means the posting is not for a fresher
_EXP_A = re.compile(r"(\d{1,2})\s*(?:\+|plus)?\s*(?:-|–|to)?\s*(?:\d{1,2}\s*)?\+?\s*(?:years?|yrs?)\b[^.\n]{0,70}?\bexperience", re.I)
_EXP_B = re.compile(r"\bexperience[^.\n]{0,40}?(?:of|for)?\s*(?:at least|minimum of)?\s*(\d{1,2})\s*\+?\s*(?:years?|yrs?)", re.I)

_ISO3 = {"IND": "IN", "USA": "US", "GBR": "GB", "DEU": "DE", "FRA": "FR", "CAN": "CA", "AUS": "AU", "SGP": "SG",
         "IRL": "IE", "NLD": "NL", "ISR": "IL", "JPN": "JP", "CHN": "CN", "BRA": "BR", "MEX": "MX", "ARE": "AE",
         "POL": "PL", "ESP": "ES", "ITA": "IT", "SWE": "SE", "CHE": "CH", "ROU": "RO", "CRI": "CR", "ZAF": "ZA",
         "SAU": "SA", "EGY": "EG", "KOR": "KR", "TWN": "TW", "HKG": "HK", "MYS": "MY", "PHL": "PH", "THA": "TH",
         "VNM": "VN", "IDN": "ID", "NZL": "NZ", "AUT": "AT", "BEL": "BE", "DNK": "DK", "FIN": "FI", "NOR": "NO",
         "PRT": "PT", "CZE": "CZ", "HUN": "HU", "LUX": "LU", "COL": "CO", "ARG": "AR", "CHL": "CL", "PER": "PE"}


def min_years_required(text: str) -> int | None:
    """Smallest 'N years experience' figure that is >= 1 anywhere in the text is the binding one; None if none stated."""
    found: list[int] = []
    for rx in (_EXP_A, _EXP_B):
        for m in rx.finditer(text or ""):
            try:
                found.append(int(m.group(1)))
            except ValueError:
                pass
    positives = [n for n in found if n >= 1]
    if positives:
        return min(positives)
    return 0 if found else None


def _early_title(title: str) -> bool:
    return bool(_EARLY_TITLE_RX.search(title or ""))


def _too_senior(title: str) -> bool:
    return bool(_SENIOR_TITLE_RX.search(title or "")) and not _INTERN_TITLE_RX.search(title or "")


def tech_candidate(title: str, department: str = "") -> bool:
    """A non-senior tech title with no years demanded in the title itself ('ASIC DFT Engineer - 4 to 8 yrs'): worth
    one detail request to read the description, because only the description can show it is open to a fresher."""
    if not title or _too_senior(title) or _LEVEL_UP_TITLE_RX.search(title):
        return False
    texp = experience_years(title, title=True)
    if texp and texp[0] >= 1:
        return False
    return may_be_tech(title, department)


def _level_hint(title: str, default: str = "") -> str:
    if _INTERN_TITLE_RX.search(title or ""):
        return "internship"
    if _STRONG_TITLE_RX.search(title or ""):
        return "entry_level"
    return default


def _emp(title: str, raw: str = "") -> str:
    t = f"{title} {raw}".lower()
    if _INTERN_TITLE_RX.search(title or "") or "intern" in (raw or "").lower():
        return "intern"
    if "part" in t and "time" in t:
        return "part-time"
    if "contract" in t or "temporary" in t or "fixed term" in t or "fixed-term" in t:
        return "contract"
    if "full" in t and "time" in t:
        return "full-time"
    return ""


def _job(source: str, sid, company: str, title: str, url: str, location: str = "", *, domain: str = "",
         posted=None, description: str = "", employment_type: str = "", department: str = "", level_hint: str = "",
         iso_hints: list[str] | None = None, locations: list[str] | None = None, remote_flag: bool | None = None,
         extra: dict | None = None) -> Job:
    locs = [l for l in (locations or []) if l]
    countries = detect_countries(locs or [location], [h for h in (iso_hints or []) if h])
    remote, scope = remote_info(location, {"remote": True} if remote_flag else None)
    job = Job(source=source, source_id=str(sid), company=company, title=(title or "").strip(), url=url,
              company_domain=domain, location=location, locations=locs, countries=countries, remote=remote,
              remote_scope=scope, department=department, employment_type=employment_type or _emp(title),
              posted_at=iso(parse_time(posted)) if posted not in (None, "") else None,
              description=html_to_text(description, DESC_LIMIT) if description else "")
    hint = level_hint or _level_hint(title)
    if hint:
        job.extra["level_hint"] = hint
    if extra:
        job.extra.update(extra)
    return job


# ======================================================================= Amazon

_AMZ = "https://www.amazon.jobs/en/search.json"


_AMZ_EARLY_QUAL = re.compile(r"university|graduat|recent|entry[- ]level|early career|new college|final (semester|year)|currently (enrolled|pursuing)", re.I)
# engineering / science job categories (amazon.jobs `category[]` slugs); India alone lists ~600 of these
AMZ_TECH_CATEGORIES = ["software-development", "machine-learning-science", "data-science", "research-science",
                       "applied-science", "business-intelligence", "systems-quality-security-engineering",
                       "database-administration", "solutions-architect"]
# level numerals above the entry rung ("SDE II", "Applied Scientist III", "Data Engineer 2")
_LEVEL_UP_TITLE_RX = re.compile(r"\b(ii|iii|iv|[2-5])\b", re.I)


def amazon(http: Http, per_page: int = 100, max_req: int = 14) -> list[Job]:
    """amazon.jobs search: every India engineering/science posting (normalized_country_code[]=IND + tech categories),
    India and global intern classes, and two global early-career queries; <= max_req requests.

    Amazon's 'basic qualifications' are the hard minimum. A non-senior posting below level II whose basic
    qualifications state no years of experience is open to a new graduate (Amazon titles its entry rung plainly
    'Software Development Engineer' / 'Business Intelligence Engineer'), so it ships with an entry-level hint."""
    seen: dict[str, dict] = {}
    n_req = 0

    def fetch(plan: dict, offset: int = 0) -> list[dict]:
        nonlocal n_req
        n_req += 1
        params = {"base_query": "", "result_limit": per_page, "offset": offset, "sort": "recent"}
        params.update(plan)
        try:
            return http.get_json(_AMZ, params=params).get("jobs") or []
        except Exception as exc:  # noqa: BLE001
            log.warning("amazon %s: %s", {k: v for k, v in plan.items() if k != "category[]"}, exc)
            return []

    def page_all(plan: dict, max_pages: int) -> None:
        for page in range(max_pages):
            if n_req >= max_req:
                return
            jobs = fetch(plan, page * per_page)
            for j in jobs:
                seen.setdefault(str(j.get("id_icims") or j.get("id")), j)
            if len(jobs) < per_page:
                return

    page_all({"normalized_country_code[]": "IND", "category[]": AMZ_TECH_CATEGORIES}, 8)
    page_all({"normalized_country_code[]": "IND", "employee_class[]": "Intern"}, 1)
    page_all({"employee_class[]": "Intern"}, 3)  # foreign internships: kept only when the posting offers a visa
    for q in ("graduate", "university"):
        page_all({"base_query": q}, 1)
    out: list[Job] = []
    for sid, j in seen.items():
        try:
            title = j.get("title") or ""
            quals = html_to_text(j.get("basic_qualifications") or "")
            is_intern = bool(_INTERN_TITLE_RX.search(title))
            hint = "internship" if is_intern else _level_hint(title)
            if not is_intern:
                years = min_years_required(quals)
                if _too_senior(title) or (years or 0) >= 1:
                    continue
                if not (_early_title(title) or _AMZ_EARLY_QUAL.search(quals)):
                    # basic qualifications present, no years asked, entry rung: positive evidence for a fresher
                    if not quals.strip() or years is not None or _LEVEL_UP_TITLE_RX.search(title) \
                            or role_family(title, j.get("job_category") or "", "") not in TECH_FAMILIES:
                        continue
                    hint = "entry_level"
            loc = j.get("normalized_location") or j.get("location") or ""
            cc = _ISO3.get(str(j.get("country_code") or "").upper(), "")
            desc = "\n".join(x for x in (j.get("description"), "Basic qualifications: " + quals if quals else "",
                                         "Preferred qualifications: " + html_to_text(j.get("preferred_qualifications") or "")) if x)
            out.append(_job("amazon", sid, "Amazon", title, "https://www.amazon.jobs" + (j.get("job_path") or ""), loc,
                            domain="amazon.com", posted=j.get("posted_date") or j.get("updated_time"), description=desc,
                            employment_type=_emp(title, j.get("job_schedule_type") or ""), department=j.get("job_category") or "",
                            level_hint=hint, iso_hints=[cc], locations=[loc]))
        except Exception as exc:  # noqa: BLE001
            log.debug("amazon item skipped: %s", exc)
    return out


# ================================================================ Eightfold (pcsx / apply v2)

def _ef_job(source: str, company: str, domain: str, host: str, p: dict, hint: str = "", description: str = "") -> Job:
    locs = p.get("standardizedLocations") or p.get("locations") or []
    loc = "; ".join(p.get("locations") or [])[:200] or (locs[0] if locs else "")
    path = p.get("positionUrl") or f"/careers/job/{p.get('id')}"
    wlo = (p.get("workLocationOption") or "").lower()
    job = _job(source, p.get("displayJobId") or p.get("id"), company, p.get("name") or "", f"https://{host}{path}", loc,
               domain=domain, posted=p.get("postedTs") or p.get("creationTs"), description=description,
               department=p.get("department") or "", level_hint=hint or "", locations=p.get("locations") or [],
               remote_flag=("remote" in wlo and "on" not in wlo.replace("remote", "")) or None)
    if wlo in ("hybrid", "onsite", "remote"):
        job.remote = wlo
    return job


EF_QUERIES = ("intern", "graduate", "university", "new grad", "campus", "fresher", "apprentice", "trainee",
              "entry level", "early career")


def eightfold_pcsx(http: Http, host: str, domain: str, company: str, brand_domain: str, source: str,
                   level_filter: bool = False, detail_cap: int = 12, level_pages: int = 3,
                   regions: tuple = ("India",), max_req: int = 34) -> list[Job]:
    """Eightfold 'pcsx' career API (robots allow /api/pcsx), scoped to `regions` (location filter).

    1. level_filter boards: the Intern and Entry seniority lists for each region (Entry is loose: verified below);
    2. early-career keyword queries per region, keeping early-career titles;
    3. position details for Entry-tagged and plain non-senior tech titles (description decides; any '1+ years' drops)."""
    api = f"https://{host}/api/pcsx/search"
    det = f"https://{host}/api/pcsx/position_details"
    found: dict[str, tuple[dict, str]] = {}
    verify: dict[str, tuple[dict, str]] = {}  # id -> (position, hint) needing the description
    n_req = 0

    def search(**params) -> dict:
        nonlocal n_req
        n_req += 1
        p = {"domain": domain, "query": "", "start": 0}
        p.update(params)
        return http.get_json(api, params=p).get("data") or {}

    def take(p: dict, hint: str = "", entry_tag: bool = False) -> None:
        pid, name = str(p.get("id")), p.get("name") or ""
        if pid in found or _too_senior(name):
            return
        if hint == "internship" or _early_title(name):
            found[pid] = (p, hint or _level_hint(name))
            verify.pop(pid, None)
        elif tech_candidate(name, p.get("department") or ""):
            verify.setdefault(pid, (p, "entry_level" if entry_tag else ""))

    for loc in regions:
        if level_filter:
            for sen in ("Intern", "Entry"):
                for start in range(0, level_pages * 10, 10):
                    try:
                        d = search(start=start, location=loc, filter_seniority=sen)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("%s %s %s list: %s", company, loc, sen, exc)
                        break
                    for p in d.get("positions") or []:
                        take(p, "internship" if sen == "Intern" else "", entry_tag=sen == "Entry")
                    if start + 10 >= (d.get("count") or 0):
                        break
        for q in EF_QUERIES:
            if n_req >= max_req:
                break
            try:
                d = search(query=q, location=loc)
            except Exception as exc:  # noqa: BLE001
                log.warning("%s %s query %s: %s", company, loc, q, exc)
                continue
            for p in d.get("positions") or []:
                if _early_title(p.get("name") or ""):
                    take(p)
    out: list[Job] = []
    for pid, (p, hint) in found.items():
        try:
            out.append(_ef_job(source, company, brand_domain, host, p, hint))
        except Exception as exc:  # noqa: BLE001
            log.debug("%s item skipped: %s", company, exc)
    for pid, (p, hint) in list(verify.items())[:detail_cap]:
        try:
            dd = (http.get_json(det, params={"position_id": p["id"], "domain": domain, "hl": "en"}).get("data") or {})
            text = html_to_text(dd.get("jobDescription") or "", DESC_LIMIT)
            if not text or (min_years_required(text) or 0) >= 1:
                continue
            out.append(_ef_job(source, company, brand_domain, host, p, hint, text))
        except Exception as exc:  # noqa: BLE001
            log.debug("%s detail skipped: %s", company, exc)
    return out


def netflix(http: Http) -> list[Job]:
    host, api = "explore.jobs.netflix.net", "https://explore.jobs.netflix.net/api/apply/v2/jobs"
    found: dict[str, dict] = {}
    for q in ("intern", "new grad", "university", "early career", "entry level", "graduate"):
        try:
            d = http.get_json(api, params={"domain": "netflix.com", "query": q, "start": 0, "num": 20})
        except Exception as exc:  # noqa: BLE001
            log.warning("netflix %s: %s", q, exc)
            continue
        for p in d.get("positions") or []:
            if _early_title(p.get("name") or "") and not _too_senior(p.get("name") or ""):
                found.setdefault(str(p["id"]), p)
    out = []
    for pid, p in found.items():
        try:
            locs = p.get("locations") or [p.get("location") or ""]
            out.append(_job("netflix", p.get("display_job_id") or pid, "Netflix", p.get("name") or "",
                            p.get("canonicalPositionUrl") or f"https://{host}/careers/job/{pid}", "; ".join(locs)[:200],
                            domain="netflix.com", posted=p.get("t_create") or p.get("t_update"),
                            department=p.get("department") or "", locations=locs))
        except Exception as exc:  # noqa: BLE001
            log.debug("netflix item skipped: %s", exc)
    return out


# ====================================================================== IBM

def ibm(http: Http) -> list[Job]:
    """IBM Careers search (Entry Level + Internship professional levels), 100 per request."""
    api = "https://www-api.ibm.com/search/api/v2"
    out: list[Job] = []
    for level, hint in (("Internship", "internship"), ("Entry Level", "entry_level")):
        for page in range(3):
            body = {"appId": "careers", "scopes": ["careers2"], "lang": "zz", "size": 100, "from": page * 100,
                    "query": {"bool": {"must": [{"term": {"field_keyword_18": level}}]}}, "sort": [{"dcdate": "desc"}],
                    "_source": ["title", "url", "dcdate", "description", "field_keyword_05", "field_keyword_18", "field_keyword_19"]}
            try:
                data = http.post_json(api, json=body, headers=JSON_HDR)
            except Exception as exc:  # noqa: BLE001
                log.warning("ibm %s: %s", level, exc)
                break
            hits = (data.get("hits") or {}).get("hits") or []
            for h in hits:
                try:
                    s = h.get("_source") or {}
                    if _too_senior(s.get("title") or ""):
                        continue
                    country, city = s.get("field_keyword_05") or "", s.get("field_keyword_19") or ""
                    loc = ", ".join(x for x in (city.title() if city.isupper() else city, country) if x)
                    out.append(_job("ibm", h.get("_id"), "IBM", s.get("title") or "", s.get("url") or "", loc,
                                    domain="ibm.com", posted=s.get("dcdate"), description=s.get("description") or "",
                                    level_hint=hint, iso_hints=[country], locations=[loc]))
                except Exception as exc:  # noqa: BLE001
                    log.debug("ibm item skipped: %s", exc)
            if len(hits) < 100:
                break
    return out


# ============================================================== Oracle HCM (candidate experience)

OHCM_KEYWORDS = ("intern", "graduate", "trainee", "campus", "university", "fresher", "entry level", "early career",
                 "analyst", "associate")


def oracle_hcm(http: Http, host: str, site: str, company: str, domain: str, source: str, job_url: str,
               location: str = "India", max_pages: int = 4, detail_cap: int = 12,
               keywords: tuple = OHCM_KEYWORDS) -> list[Job]:
    """Oracle Recruiting Cloud (candidate experience REST API), scoped to `location` (free-text geography filter):
    the newest requisitions there (<= max_pages x 50), then early-career keyword searches there. Early-career titles
    ship as they are; plain non-senior tech titles ship only when their full description asks for no experience."""
    api = f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    det = f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
    found: dict[str, dict] = {}
    verify: dict[str, dict] = {}
    loc_q = f',location="{location}"' if location else ""

    def fetch(finder: str) -> list[dict]:
        data = http.get_json(api, params={"onlyData": "true", "expand": "requisitionList.secondaryLocations", "finder": finder})
        return [r for item in data.get("items") or [] for r in item.get("requisitionList") or []]

    def take(r: dict) -> None:
        rid, t = str(r.get("Id")), r.get("Title") or ""
        if rid in found or _too_senior(t):
            return
        if _early_title(t):
            found[rid] = r
            verify.pop(rid, None)
        elif tech_candidate(t, r.get("JobFamily") or ""):
            verify.setdefault(rid, r)

    for page in range(max_pages):
        try:
            reqs = fetch(f"findReqs;siteNumber={site},limit=50,offset={page * 50}{loc_q},sortBy=POSTING_DATES_DESC")
        except Exception as exc:  # noqa: BLE001
            log.warning("%s %s page %d: %s", company, location, page, exc)
            break
        for r in reqs:
            take(r)
        if len(reqs) < 50:
            break
    for kw in keywords:
        try:
            reqs = fetch(f'findReqs;siteNumber={site},limit=50,offset=0,keyword="{kw}"{loc_q}')
        except Exception as exc:  # noqa: BLE001
            log.warning("%s %s: %s", company, kw, exc)
            continue
        for r in reqs:
            if _early_title(r.get("Title") or ""):
                take(r)

    def build(rid: str, r: dict, description: str) -> Job:
        loc = r.get("PrimaryLocation") or ""
        locs = [loc] + [s.get("Name") for s in (r.get("secondaryLocations") or []) if s.get("Name")]
        wt = (r.get("WorkplaceType") or "").lower()
        return _job(source, rid, company, r.get("Title") or "", job_url.format(host=host, site=site, id=rid), loc,
                    domain=domain, posted=r.get("PostedDate"), description=description,
                    department=r.get("JobFamily") or "", iso_hints=[r.get("PrimaryLocationCountry") or ""],
                    locations=locs[:6], remote_flag=True if "remote" in wt else None)

    out = []
    for rid, r in found.items():
        try:
            out.append(build(rid, r, r.get("ShortDescriptionStr") or ""))
        except Exception as exc:  # noqa: BLE001
            log.debug("%s item skipped: %s", company, exc)
    for rid, r in list(verify.items())[:detail_cap]:
        try:
            data = http.get_json(det, params={"expand": "all", "onlyData": "true", "finder": f'ById;Id="{rid}",siteNumber={site}'})
            d = (data.get("items") or [{}])[0]
            text = html_to_text(" ".join(str(d.get(k) or "") for k in ("ExternalDescriptionStr", "ExternalQualificationsStr",
                                                                         "ExternalResponsibilitiesStr")), DESC_LIMIT)
            if not text or (min_years_required(text) or 0) >= 1:
                continue
            out.append(build(rid, r, text))
        except Exception as exc:  # noqa: BLE001
            log.debug("%s detail skipped: %s", company, exc)
    return out


# ====================================================================== Workday

# Workday tenants verified live on 2026-12-06: POST .../wday/cxs/{tenant}/{site}/jobs {"searchText": "intern"} returned
# HTTP 200 with jobPostings. Wire them via ADAPTERS["workday-early"] (slug format: tenant|wdN|site).
WORKDAY_BOARDS: list[dict] = [
    {"name": 'Salesforce', "slug": 'salesforce|wd12|External_Career_Site', "domain": 'salesforce.com', "cat": "bigtech"},
    {"name": 'Salesforce (new grad)', "slug": 'salesforce|wd12|Futureforce_NewGradRoles', "domain": 'salesforce.com', "cat": "bigtech"},
    {"name": 'Salesforce (internships)', "slug": 'salesforce|wd12|Futureforce_Internships', "domain": 'salesforce.com', "cat": "bigtech"},
    {"name": 'Visa (early careers)', "slug": 'visa|wd5|Visa_Early_Careers', "domain": 'visa.com', "cat": "bigtech"},
    {"name": 'Capital One', "slug": 'capitalone|wd12|Capital_One', "domain": 'capitalone.com', "cat": "bigtech"},
    {"name": 'Wells Fargo', "slug": 'wf|wd1|WellsFargoJobs', "domain": 'wellsfargo.com', "cat": "bigtech"},
    {"name": 'Hewlett Packard Enterprise', "slug": 'hpe|wd5|Jobsathpe', "domain": 'hpe.com', "cat": "bigtech"},
    {"name": 'Broadcom', "slug": 'broadcom|wd1|External_Career', "domain": 'broadcom.com', "cat": "bigtech"},
    {"name": 'Samsung Electronics', "slug": 'sec|wd3|Samsung_Careers', "domain": 'samsung.com', "cat": "bigtech"},
    {"name": 'CrowdStrike', "slug": 'crowdstrike|wd5|crowdstrikecareers', "domain": 'crowdstrike.com', "cat": "bigtech"},
    {"name": 'Expedia Group', "slug": 'expedia|wd108|search', "domain": 'expediagroup.com', "cat": "bigtech"},
    {"name": 'FICO', "slug": 'fico|wd1|External', "domain": 'fico.com', "cat": "bigtech"},
    {"name": 'Equifax', "slug": 'equifax|wd5|External', "domain": 'equifax.com', "cat": "bigtech"},
    {"name": 'Philips', "slug": 'philips|wd3|jobs-and-careers', "domain": 'philips.com', "cat": "bigtech"},
    {"name": 'Airbus', "slug": 'ag|wd3|Airbus', "domain": 'airbus.com', "cat": "bigtech"},
    {"name": 'Boeing', "slug": 'boeing|wd1|EXTERNAL_CAREERS', "domain": 'boeing.com', "cat": "bigtech"},
    {"name": 'Cadence Design Systems', "slug": 'cadence|wd1|external_careers', "domain": 'cadence.com', "cat": "bigtech"},
    {"name": 'Ciena', "slug": 'ciena|wd5|careers', "domain": 'ciena.com', "cat": "bigtech"},
    {"name": 'Silicon Labs', "slug": 'silabs|wd1|SiliconLabsCareers', "domain": 'silabs.com', "cat": "bigtech"},
    {"name": 'CACI', "slug": 'caci|wd1|external', "domain": 'caci.com', "cat": "bigtech"},
    {"name": 'DXC Technology', "slug": 'dxctechnology|wd1|DXCJobs', "domain": 'dxc.com', "cat": "bigtech"},
    {"name": 'Genpact', "slug": 'genpact|wd108|External_Careers', "domain": 'genpact.com', "cat": "bigtech"},
    {"name": 'IQVIA', "slug": 'iqvia|wd1|IQVIA', "domain": 'iqvia.com', "cat": "bigtech"},
    {"name": 'NTT', "slug": 'nttlimited|wd3|NTT_Careers', "domain": 'global.ntt', "cat": "bigtech"},
    {"name": 'SS&C Technologies', "slug": 'ssctech|wd1|SSCTechnologies', "domain": 'ssctech.com', "cat": "bigtech"},
    {"name": 'Workiva', "slug": 'workiva|wd503|careers', "domain": 'workiva.com', "cat": "bigtech"},
    {"name": 'Zebra Technologies', "slug": 'zebra|wd501|Zebra_careers', "domain": 'zebra.com', "cat": "bigtech"},
    {"name": 'Bose', "slug": 'boseallaboutme|wd503|Bose_Careers', "domain": 'bose.com', "cat": "bigtech"},
    {"name": 'Ancestry', "slug": 'ancestry|wd501|careers', "domain": 'ancestry.com', "cat": "bigtech"},
    {"name": 'Walmart Global Tech', "slug": 'walmart|wd504|WalmartExternal', "domain": 'walmart.com', "cat": "bigtech"},
    {"name": 'General Motors', "slug": 'generalmotors|wd5|Careers_GM', "domain": 'gm.com', "cat": "bigtech"},
    {"name": 'Valeo', "slug": 'valeo|wd3|valeo_jobs', "domain": 'valeo.com', "cat": "bigtech"},
    {"name": 'Procter & Gamble', "slug": 'pg|wd5|1000', "domain": 'pg.com', "cat": "bigtech"},
    {"name": 'Chevron (university)', "slug": 'chevron|wd5|University', "domain": 'chevron.com', "cat": "bigtech"},
    {"name": 'FactSet', "slug": 'factset|wd108|FactSetCareers', "domain": 'factset.com', "cat": "bigtech"},
    {"name": 'LSEG', "slug": 'lseg|wd3|Careers', "domain": 'lseg.com', "cat": "bigtech"},
    {"name": 'LSEG (graduates)', "slug": 'lseg|wd3|Graduate_Careers', "domain": 'lseg.com', "cat": "bigtech"},
    {"name": 'Northern Trust', "slug": 'ntrs|wd1|northerntrust', "domain": 'northerntrust.com', "cat": "bigtech"},
    {"name": 'Mizuho', "slug": 'mizuhogroup|wd102|External', "domain": 'mizuhogroup.com', "cat": "bigtech"},
    {"name": 'JioStar', "slug": 'jiostar|wd102|JioStar', "domain": 'jiostar.com', "cat": "bigtech"},
    {"name": 'Bain Capital', "slug": 'baincapital|wd1|external_public', "domain": 'baincapital.com', "cat": "bigtech"},
    {"name": 'Blackstone (campus)', "slug": 'blackstone|wd1|Blackstone_Campus_Careers', "domain": 'blackstone.com', "cat": "bigtech"},
    {"name": 'Guggenheim Partners (campus)', "slug": 'guggenheim|wd1|Guggenheim_Careers_Campus', "domain": 'guggenheimpartners.com', "cat": "bigtech"},
    {"name": 'Houlihan Lokey (campus)', "slug": 'hl|wd1|Campus', "domain": 'hl.com', "cat": "bigtech"},
    {"name": 'Piper Sandler', "slug": 'pipersandler|wd501|Piper_Sandler_Careers', "domain": 'pipersandler.com', "cat": "bigtech"},
    {"name": 'Crowe', "slug": 'crowe|wd12|external_careers', "domain": 'crowe.com', "cat": "bigtech"},
    {"name": 'Texas Capital Bank', "slug": 'texascapitalbank|wd12|Careers', "domain": 'texascapital.com', "cat": "bigtech"},
    # verified live 2026-12-07 (HTTP 200, postings + an India location facet); earlier Cloudflare challenges had cleared
    {"name": 'Intel', "slug": 'intel|wd1|External', "domain": 'intel.com', "cat": "semis"},
    {"name": 'Applied Materials', "slug": 'amat|wd1|External', "domain": 'appliedmaterials.com', "cat": "semis"},
    {"name": 'Analog Devices', "slug": 'analogdevices|wd1|External', "domain": 'analog.com', "cat": "semis"},
    {"name": 'KLA', "slug": 'kla|wd1|search', "domain": 'kla.com', "cat": "semis"},
    {"name": 'GlobalFoundries', "slug": 'globalfoundries|wd1|External', "domain": 'gf.com', "cat": "semis"},
    {"name": 'Visa', "slug": 'visa|wd5|Visa', "domain": 'visa.com', "cat": "bigtech"},
    {"name": 'Mastercard', "slug": 'mastercard|wd1|CorporateCareers', "domain": 'mastercard.com', "cat": "bigtech"},
    {"name": 'Motorola Solutions', "slug": 'motorolasolutions|wd5|Careers', "domain": 'motorolasolutions.com', "cat": "bigtech"},
    {"name": 'Sprinklr', "slug": 'sprinklr|wd1|careers', "domain": 'sprinklr.com', "cat": "india-saas"},
    {"name": 'Vanguard', "slug": 'vanguard|wd5|vanguard_external', "domain": 'vanguard.com', "cat": "finance-mnc"},
    {"name": 'Warner Bros. Discovery', "slug": 'warnerbros|wd5|global', "domain": 'wbd.com', "cat": "bigtech"},
]

# Real public tenants/sites (seen in search-engine results) that answered with a Cloudflare bot challenge (HTTP 429,
# cf-mitigated) from the build machine, so they could NOT be verified and are NOT in WORKDAY_BOARDS. (2026-12-07: the
# challenge had cleared for most; the verified ones moved up. Adobe and State Street are covered by their Phenom
# sites in bigtech_more, NVIDIA by its Eightfold site; Kyndryl's early-careers site had 0 postings.) They may work from
# another network; the adapter returns [] (never bypasses) when challenged.
WORKDAY_BOARDS_UNVERIFIED: list[dict] = [
    {"name": 'Adobe', "slug": 'adobe|wd5|external_experienced', "domain": 'adobe.com', "cat": "bigtech"},
    {"name": 'Workday', "slug": 'workday|wd5|Workday', "domain": 'workday.com', "cat": "bigtech"},
    {"name": 'NVIDIA', "slug": 'nvidia|wd5|NVIDIAExternalCareerSite', "domain": 'nvidia.com', "cat": "bigtech"},
    {"name": 'Kyndryl (early careers)', "slug": 'kyndryl|wd5|KyndrylEarlyCareers', "domain": 'kyndryl.com', "cat": "bigtech"},
    {"name": 'Raymond James (early careers)', "slug": 'raymondjames|wd1|RaymondJamesEarlyCareers', "domain": 'raymondjames.com', "cat": "bigtech"},
    {"name": 'T-Mobile', "slug": 'tmobile|wd1|external', "domain": 't-mobile.com', "cat": "bigtech"},
]


# Workday's global reference id for the country India: the same in every tenant, whatever the facet is called
# ("locationCountry", "Location_Country", custom "CF_..._Country..." facets; sometimes nested in a location group)
WD_INDIA = "c4f78be1a8f14da0ab49ce1162348a5e"


def _wd_facet_lists(facets: list | None):
    """Every (facetParameter, values) list, nested facet groups (e.g. locationMainGroup -> locations) included."""
    for f in facets or []:
        if not isinstance(f, dict):
            continue
        vals = [v for v in f.get("values") or [] if isinstance(v, dict)]
        yield f.get("facetParameter") or "", [v for v in vals if "facetParameter" not in v]
        yield from _wd_facet_lists([v for v in vals if "facetParameter" in v])


def wd_country_facet(facets: list | None, ref: str = WD_INDIA) -> tuple[str, int] | None:
    """(facetParameter, count) of the facet value whose id is `ref`, searching nested facet groups too."""
    for param, vals in _wd_facet_lists(facets):
        for v in vals:
            if v.get("id") == ref:
                return param, int(v.get("count") or 0)
    return None


def wd_india_facet(facets: list | None) -> tuple[str, list[str], int] | None:
    """How to restrict a tenant's search to India: (facetParameter, value ids, postings). The country facet when the
    tenant has one, else the India sites of its location facet ('India, Bangalore', 'IN KA BANGALORE Home Office')."""
    hit = wd_country_facet(facets)
    if hit and hit[0] and hit[1] > 0:
        return hit[0], [WD_INDIA], hit[1]
    for param, vals in _wd_facet_lists(facets):
        if "location" not in param.lower():
            continue
        sites = [v for v in vals if v.get("id") and is_india_text(v.get("descriptor") or "")]
        if sites:
            return param, [v["id"] for v in sites], sum(int(v.get("count") or 0) for v in sites)
    return None


def workday_early(http: Http, slug: str, company: str, max_pages: int = 3, detail_cap: int = 12,
                  budget: float = 80.0, india_list_max: int = 100) -> list[Job]:
    """slug = 'tenant|wdN|site'. Runs early-career keyword searches (<= max_pages x 20 each), dedupes by
    externalPath, keeps postings with early-career title evidence and fetches their detail JSON (description,
    timeType, startDate, country) for up to `detail_cap` postings.

    One facet-discovery request (empty search, 1 row) tells whether the tenant has India postings. If so, every
    keyword is searched inside India first (India early-career postings are otherwise buried under foreign ones:
    Walmart's '(IND) Grad Intern - No Work Experience' never made the global first page), the global pass shrinks to
    one page per keyword, and India postings get the detail slots. When the tenant has <= `india_list_max` India
    postings, its whole India list is read instead (<= 5 pages, fewer requests than 10 keyword searches, and it also
    sees plain-titled India postings). A 404/410 on discovery propagates so the board registry marks the board dead
    instead of re-trying every keyword each run.

    Workday answers in 1-4 s per request and throttles bursts, so the tenant gets a wall-clock `budget`: searches stop
    at 60% of it (most productive keywords run first) and detail fetches stop at the full budget. When a search was cut
    short or failed the result is a Partial list; when every one failed the error is raised."""
    start = time.monotonic()
    search_until, detail_until = start + budget * 0.6, start + budget
    tenant, wd, site = slug.split("|")
    host = f"{tenant}.{wd}.myworkdayjobs.com"
    api = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    found: dict[str, dict] = {}
    india: dict[str, dict] = {}
    verify: dict[str, dict] = {}  # India postings with plain tech titles: shipped only if the description allows
    cut: list = []  # why searches were cut short: an exception, or None for the time budget
    answered = 0

    def post(kw: str, facets: dict, offset: int = 0, limit: int = 20) -> dict:
        return http.post_json(api, json={"appliedFacets": facets, "limit": limit, "offset": offset, "searchText": kw},
                              headers=JSON_HDR)

    def run(kw: str, pages: int, facets: dict, into: dict, scan_all: bool = False) -> bool:
        """False when the host blocks us (429/403): stop all further requests."""
        nonlocal answered
        for page in range(pages):
            if time.monotonic() > search_until:
                cut.append(None)
                log.info("workday-early %s: search budget used, skipping '%s' and later keywords", company, kw)
                return False
            try:
                data = post(kw, facets, page * 20)
            except Exception as exc:  # noqa: BLE001
                log.warning("workday-early %s '%s': %s", company, kw, exc)
                cut.append(exc)
                return not ("429" in str(exc) or "403" in str(exc))
            answered += 1
            posts = data.get("jobPostings") or []
            good = 0
            for p in posts:
                path = p.get("externalPath") or ""
                title = p.get("title") or ""
                if path and _early_title(title) and not _too_senior(title):
                    into.setdefault(path, p)
                    good += 1
                elif path and into is india and tech_candidate(title):
                    verify.setdefault(path, p)
            if len(posts) < 20 or (good == 0 and not scan_all):
                break
        return True

    try:
        scope = wd_india_facet(post("", {}, limit=1).get("facets"))
    except HttpError as exc:
        if exc.status in (404, 410):
            raise  # tenant/site gone
        log.warning("workday-early %s facets: %s", company, exc)
        if exc.status in (403, 429):
            raise  # blocked, not empty: the board scanner retries it later with backoff
        scope = None
    except Exception as exc:  # noqa: BLE001
        log.warning("workday-early %s facets: %s", company, exc)
        scope = None
    ok = True
    if scope and 0 < scope[2] <= india_list_max:
        ok = run("", -(-scope[2] // 20), {scope[0]: scope[1]}, india, scan_all=True)
    elif scope and scope[2] > 0:
        for kw in EARLY_KW:
            ok = ok and run(kw, max_pages, {scope[0]: scope[1]}, india)
    for kw in EARLY_KW:
        ok = ok and run(kw, 1 if scope and scope[2] > 0 else max_pages, {}, found)
    merged = dict(india)
    for path, p in verify.items():
        merged.setdefault(path, p)
    for path, p in found.items():
        merged.setdefault(path, p)
    if not answered and any(cut):
        raise next(e for e in cut if e)  # e.g. a site that moved: HTTP 422 on every search
    jobs = _wd_jobs(http, host, tenant, site, company, merged, detail_cap, set(verify) - set(india), detail_until)
    return Partial(jobs) if cut or isinstance(jobs, Partial) else jobs


def _wd_jobs(http: Http, host: str, tenant: str, site: str, company: str, found: dict[str, dict], detail_cap: int,
             verify: set[str] | frozenset = frozenset(), deadline: float | None = None) -> list[Job]:
    """Build jobs, fetching detail JSON for the first `detail_cap` (none after `deadline`, a time.monotonic() value).
    Paths in `verify` (no early-career title) ship only when their description was fetched and asks for no experience."""
    out: list[Job] = []
    unread = False  # a posting left out only because its details could not be fetched: no evidence that it closed
    for i, (path, p) in enumerate(found.items()):
        try:
            title = (p.get("title") or "").strip()
            info: dict = {}
            if i < detail_cap and (deadline is None or time.monotonic() < deadline):
                try:
                    info = (http.get_json(f"https://{host}/wday/cxs/{tenant}/{site}{path}", headers={"Accept": "application/json"}) or {}).get("jobPostingInfo") or {}
                except Exception:  # noqa: BLE001
                    info = {}
            desc = html_to_text(info.get("jobDescription") or "", DESC_LIMIT)
            if path in verify and not desc:
                unread = True
                continue  # plain title and no description to prove it is open to a fresher
            if desc and (min_years_required(desc) or 0) >= 1 and not _INTERN_TITLE_RX.search(title):
                continue  # posting itself asks for experience
            loc = info.get("location") or p.get("locationsText") or ""
            locs = [loc] + [x for x in (info.get("additionalLocations") or []) if isinstance(x, str)]
            country = ((info.get("country") or {}).get("descriptor") or "") if isinstance(info.get("country"), dict) else ""
            remote_type = (info.get("remoteType") or "").lower()
            job = _job("workday-early", (info.get("jobReqId") or path.rsplit("_", 1)[-1] or path), company, title,
                       info.get("externalUrl") or f"https://{host}/{site}{path}", loc, domain="",
                       posted=info.get("startDate") or p.get("postedOn"), description=desc,
                       employment_type=_emp(title, info.get("timeType") or ""), iso_hints=[country], locations=locs[:6],
                       remote_flag=True if "remote" in remote_type else None,
                       extra={k: v for k, v in (("time_type", info.get("timeType")), ("start_date", info.get("startDate"))) if v})
            out.append(job)
        except Exception as exc:  # noqa: BLE001
            log.debug("workday-early item skipped: %s", exc)
    return Partial(out) if unread else out


ADAPTERS = {"workday-early": workday_early}


# ================================================================ REGISTRY
from .registry import Source  # noqa: E402  (bottom import: registry never imports this module at load time)


def _eightfold(http: Http, host: str, domain: str, company: str, brand_domain: str, source: str, level_filter: bool = False):
    return eightfold_pcsx(http, host, domain, company, brand_domain, source, level_filter)


SOURCES = [
    Source("bigtech", "Amazon jobs (early career)", "jobs", amazon, mode="full"),
    Source("bigtech", "Microsoft careers (early career)", "jobs", _eightfold, mode="full",
           args=("apply.careers.microsoft.com", "microsoft.com", "Microsoft", "microsoft.com", "microsoft", True)),
    Source("bigtech", "Qualcomm careers (early career)", "jobs", _eightfold, mode="full",
           args=("careers.qualcomm.com", "qualcomm.com", "Qualcomm", "qualcomm.com", "qualcomm", True)),
    Source("bigtech", "NVIDIA careers (early career)", "jobs", _eightfold, mode="full",
           args=("jobs.nvidia.com", "nvidia.com", "NVIDIA", "nvidia.com", "nvidia", True)),
    Source("bigtech", "PayPal careers (early career)", "jobs", _eightfold, mode="full",
           args=("paypal.eightfold.ai", "paypal.com", "PayPal", "paypal.com", "paypal")),
    Source("bigtech", "Micron careers (early career)", "jobs", _eightfold, mode="full",
           args=("micron.eightfold.ai", "micron.com", "Micron", "micron.com", "micron")),
    Source("bigtech", "Morgan Stanley careers (early career)", "jobs", _eightfold, mode="full",
           args=("morganstanley.eightfold.ai", "morganstanley.com", "Morgan Stanley", "morganstanley.com", "morganstanley")),
    Source("bigtech", "Citi careers (early career)", "jobs", _eightfold, mode="full",
           args=("citi.eightfold.ai", "citi.com", "Citi", "citi.com", "citi")),
    Source("bigtech", "Netflix careers (early career)", "jobs", netflix, mode="full"),
    Source("bigtech", "IBM careers (entry level + intern)", "jobs", ibm, mode="full"),
    Source("bigtech", "Oracle careers (early career)", "jobs", oracle_hcm, mode="full",
           args=("eeho.fa.us2.oraclecloud.com", "CX_45001", "Oracle", "oracle.com", "oracle",
                 "https://careers.oracle.com/jobs/#en/sites/jobsearch/job/{id}")),
    Source("bigtech", "JPMorgan Chase careers (early career)", "jobs", oracle_hcm, mode="full",
           args=("jpmc.fa.oraclecloud.com", "CX_1001", "JPMorgan Chase", "jpmorganchase.com", "jpmorgan",
                 "https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{id}")),
]
