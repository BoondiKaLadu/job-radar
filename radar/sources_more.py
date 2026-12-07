"""More early-career job sources: India fresher lists, sponsorship-marked new-grad lists, Workable's job search.

All free and keyless:
  * GullyHire India list (github.com/Paulie-Aditya/india-internships-and-fresher-jobs): ~13k internships and
    0-1 year roles in India, scraped daily from company job boards (incl. Indian ATSs we do not crawl: Keka,
    Darwinbox, Zoho Recruit, Freshteam). Apply links go to the company's own careers page.
  * devsunite India fresher SDE list (github.com/devsuniteofficial/india-fresher-sde-jobs): 0-1 year SWE roles.
  * vanshb03 Summer internships / New-Grad lists (SimplifyJobs listings.json format, different curation).
  * zapply lists (github.com/zapplyjobs): new-grad / internship / ML lists with a per-row visa-sponsorship flag.
  * lampzi India fresher list (github.com/lampzi/New-Grad-Jobs-India): direct careers-page links, some with pay.
  * Tivrin India fresher / off-campus list (data/jobs.json in github.com/Tivrin/india-fresher-off-campus-jobs-2026).
  * Workable's public cross-company job search (jobs.workable.com/api/v1/jobs), India entry-level + internships.

Every fetcher drops titles that cannot be a fresher role (`_not_fresher_title`); the pipeline still runs the
authoritative classification and fresher gate.
"""
from __future__ import annotations

import html as _html
import logging
import re
from datetime import timedelta
from urllib.parse import quote

from .http import Http
from .models import Job
from .sources_fresher import RAW, _finish, _not_fresher_title, _simplify_listings, newest_repos
from .util import html_to_text, iso, now_utc, parse_time

log = logging.getLogger("radar.sources_more")

_TAG_RX = re.compile(r"<[^>]+>")
_MD_LINK_RX = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
_EMOJI_RX = re.compile(r"[\U0001F100-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")  # emoji, dingbats, VS16, ZWJ
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def _clean(cell: str) -> str:
    """Markdown/HTML table cell -> plain text (links -> their text, tags and emoji removed)."""
    s = _MD_LINK_RX.sub(r"\1", cell or "")
    s = _TAG_RX.sub(" ", s)
    s = _EMOJI_RX.sub("", _html.unescape(s)).replace("**", "")
    s = re.sub(r"\\([\[\]()*_|#`])", r"\1", s)  # markdown escapes: "\[Summer 2027\]"
    return re.sub(r"\s+", " ", s).strip()


def _split_row(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]  # "\|" is a literal pipe


def _cells(line: str, n: int, title_col: int = 1) -> list[str] | None:
    """Split a markdown table row into exactly `n` cells; extra '|' inside the title cell are merged back."""
    parts = _split_row(line)
    if len(parts) < n:
        return None
    extra = len(parts) - n
    if extra:
        parts = parts[:title_col] + [" | ".join(parts[title_col:title_col + extra + 1])] + parts[title_col + extra + 1:]
    return parts


def _age_posted(text: str) -> str | None:
    """'today', '6m' (minutes), '8h', '3d', '2w', '2mo', 'Dec 7' -> ISO timestamp (None when unknown)."""
    t = (text or "").strip().lower()
    now = now_utc()
    if not t or "unknown" in t:
        return None
    if t in ("today", "just now", "new"):
        return iso(now)
    if t == "yesterday":
        return iso(now - timedelta(days=1))
    m = re.match(r"^(\d+)\s*(mo|m|h|d|w|y)\b", t)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        delta = {"m": timedelta(minutes=n), "h": timedelta(hours=n), "d": timedelta(days=n), "w": timedelta(weeks=n),
                 "mo": timedelta(days=30 * n), "y": timedelta(days=365 * n)}[unit]
        return iso(now - delta)
    m = re.match(r"^([a-z]{3})[a-z]*\.?\s+(\d{1,2})$", t)
    if m and m.group(1) in _MONTHS:
        try:
            dt = now.replace(month=_MONTHS[m.group(1)], day=int(m.group(2)), hour=0, minute=0, second=0, microsecond=0)
        except ValueError:
            return None
        if dt > now + timedelta(days=2):  # "Dec 30" read in January belongs to last year
            dt = dt.replace(year=dt.year - 1)
        return iso(dt)
    try:
        return iso(parse_time(text))
    except Exception:  # noqa: BLE001
        return None


def _strip_query(url: str) -> str:
    return url.split("?", 1)[0] if "utm_" in url or "?s=" in url else url


def _split_locs(loc: str) -> list[str]:
    return [p.strip() for p in re.split(r"\s*[,;/]\s*|\s+·\s+", loc or "") if p.strip()]


# =================================================== 1. GullyHire India list

_GH_REPO = "Paulie-Aditya/india-internships-and-fresher-jobs"
_VIA_RX = re.compile(r"https?://(?:[\w-]+\.)*(internshala|instahyre|unstop|ycombinator|cutshort|hirist)\.", re.I)
_GH_SECTIONS = (("## internships", "internship"), ("## fresher jobs", "entry_level"))


def parse_gullyhire(md: str) -> list[Job]:
    """Rows: | **[Company](gullyhire)** 🌍 | 🆕 Title | Cities | Sector | [Apply](url) · [Details](url) | 9d |"""
    out: list[Job] = []
    level = ""
    for line in md.splitlines():
        low = line.lower()
        if line.startswith("## "):
            level = next((lv for head, lv in _GH_SECTIONS if low.startswith(head)), "")
            continue
        if not level or not line.startswith("| **"):
            continue
        try:
            c = _cells(line, 6)
            if not c:
                continue
            company, title, sector = _clean(c[0]), _clean(c[1]), _clean(c[3])
            loc = re.sub(r"^[*\s·,]+", "", _clean(c[2]))  # "* · Remote" = anywhere in India, remote
            links = dict((lbl.strip().lower(), url) for lbl, url in _MD_LINK_RX.findall(c[4]))
            url = links.get("apply") or links.get("details") or ""
            if not company or not title or not url or _not_fresher_title(title):
                continue
            intern = level == "internship"
            remote = bool(re.search(r"\bremote\b", loc, re.I))
            job = Job(source="gullyhire", source_id=url, company=company, title=title, url=url, apply_url=url,
                      location=loc + ("" if re.search(r"india", loc, re.I) else ", India"),
                      posted_at=_age_posted(c[5]), employment_type="intern" if intern else "full-time",
                      description=("GullyHire India list: internship." if intern else
                                   "GullyHire India list: fresher role, experience asked 0-1 years.")
                                  + (f" Sector: {sector}." if sector else ""))
            if remote:
                job.remote, job.remote_scope = "remote", "india"
            job.extra["level_hint"] = level
            job.extra["list"] = _GH_REPO
            job.extra["sector"] = sector  # the company's industry, not the team: kept out of `department`
            via = _VIA_RX.search(url)
            if via:
                job.extra["via"] = via.group(1).lower()  # job-board-hosted, not the company's own careers page
            if links.get("details"):
                job.links = [{"label": "GullyHire", "url": _strip_query(links["details"])}]
            out.append(_finish(job, _split_locs(loc), ["IN"]))
        except Exception as exc:  # noqa: BLE001
            log.debug("gullyhire row skipped: %s", exc)
    return out


def gullyhire_india(http: Http) -> list[Job]:
    """Internships + 0-1 year roles in Indian cities / remote-India (one ~5 MB README)."""
    out = parse_gullyhire(http.get_text(f"{RAW}/{_GH_REPO}/main/README.md", timeout=(10, 60)))
    if not out:
        raise RuntimeError("GullyHire list parsed to nothing (format changed?)")
    return out


# ============================================== 2. devsunite India SDE list

_DS_REPO = "devsuniteofficial/india-fresher-sde-jobs"
_HREF_RX = re.compile(r'href="([^"]+)"')


def parse_devsunite(md: str) -> list[Job]:
    """Rows: | **Company** | Title <sup>NEW</sup> | Location | 0-1 years | Dec 7 | <a href="...">...</a> |"""
    out: list[Job] = []
    for line in md.splitlines():
        if not line.startswith("| **"):
            continue
        try:
            c = _cells(line, 6)
            if not c:
                continue
            company = _clean(c[0])
            title = _clean(re.sub(r"<sup>.*?</sup>", "", c[1]))
            loc, exp = _clean(c[2]), _clean(c[3])
            href = _HREF_RX.search(c[5]) or _MD_LINK_RX.search(c[5])
            url = _html.unescape(href.group(1) if href and href.re is _HREF_RX else (href.group(2) if href else ""))
            if not company or not title or not url or _not_fresher_title(title):
                continue
            if re.match(r"^\s*([2-9]|1\s*\+|1\s*-\s*[2-9])", exp):
                continue  # the list also carries a few 1-3 / 2+ year roles
            url = _strip_query(url)
            job = Job(source="devsunite", source_id=url, company=company, title=title, url=url,
                      apply_url=url, location=loc, posted_at=_age_posted(c[4]),
                      employment_type="intern" if re.search(r"\bintern", title, re.I) else "full-time",
                      description=f"devsunite India fresher SDE list. Experience: {exp or 'fresher'}.")
            if re.search(r"\bremote\b", loc, re.I):
                job.remote, job.remote_scope = "remote", "india"
            job.extra["level_hint"] = "internship" if job.employment_type == "intern" else "entry_level"
            job.extra["list"] = _DS_REPO
            out.append(_finish(job, _split_locs(loc), ["IN"]))
        except Exception as exc:  # noqa: BLE001
            log.debug("devsunite row skipped: %s", exc)
    return out


def devsunite_india(http: Http) -> list[Job]:
    out = parse_devsunite(http.get_text(f"{RAW}/{_DS_REPO}/main/README.md"))
    if not out:
        raise RuntimeError("devsunite list parsed to nothing (format changed?)")
    return out


# ============================== 3. vanshb03 lists (SimplifyJobs JSON format)

def vansh_lists(http: Http) -> list[Job]:
    """vanshb03/Summer<cycle>-Internships + New-Grad-<cycle>: a separately curated Simplify-format list."""
    out: list[Job] = []
    for kind, pattern, label in (("internship", "vanshb03/Summer{y}-Internships", "vanshb03 Summer {y} internships list"),
                                 ("newgrad", "vanshb03/New-Grad-{y}", "vanshb03 New Grad {y} list")):
        for repo, y in newest_repos(http, pattern):
            try:
                jobs = _simplify_listings(http, repo, kind, label.format(y=y))
            except Exception as exc:  # noqa: BLE001
                log.warning("%s: %s", repo, exc)
                continue
            for j in jobs:
                j.source = "vansh"
            out.extend(jobs)
    if not out:
        raise RuntimeError("no vanshb03 list reachable")
    return out


# ============================================ 4. zapply lists (visa flag)

_ZAPPLY = (("New-Grad-Jobs-{y}", "entry_level", False), ("Internships-{y}", "internship", False),
           ("awesome-ml-internships-{y}", "internship", False), ("Visa-Sponsored-Jobs-{y}", "", True))


def md_tables(md: str):
    """Yield (section, {column: raw cell}) for every row of every markdown table, columns named by the table's header
    (lower-cased). `section` is the latest '## heading' or '<summary><strong>' title above the table."""
    section = ""
    cols: list[str] = []
    for line in md.splitlines():
        m = re.match(r"^#{2,3}\s+(.+)$", line) or re.search(r"<summary>.*?<strong>([^<]+)</strong>", line)
        if m:
            section, cols = _clean(m.group(1)), []
            continue
        if not line.startswith("|"):
            cols = [] if line.strip() else cols
            continue
        if not cols:
            head = [_clean(h).lower() for h in _split_row(line)]
            if "company" in head:
                cols = head
            continue
        if re.match(r"^\|[\s:|-]+\|?\s*$", line):
            continue  # the |---|---| separator
        c = _cells(line, len(cols))
        if c:
            yield section, dict(zip(cols, c))


def _first_link(*cells: str) -> str:
    for cell in cells:
        m = re.search(r"\[\s*\**\s*apply\s*\**\s*\]\((https?://[^)\s]+)\)", cell or "", re.I) \
            or _MD_LINK_RX.search(cell or "") or _HREF_RX.search(cell or "")
        if m:
            return _html.unescape(m.group(m.lastindex or 1))
    return ""


def parse_zapply(md: str, level: str, repo: str, all_sponsor: bool = False) -> list[Job]:
    """Rows: | **Company** | Role | Location | Posted | [Visa] | [<img ...>](https://zapply.jobs/l/d/...) |
    (the visa list has no Visa column: every row sponsors)."""
    out: list[Job] = []
    for section, r in md_tables(md):
        try:
            company, title = _clean(r.get("company", "")), _clean(r.get("role", ""))
            loc = _clean(r.get("location", "")).replace("...", "").strip(" ,")
            url = _strip_query(_first_link(r.get("apply", "")))
            if not company or not title or not url or _not_fresher_title(title):
                continue
            sponsor = all_sponsor or "sponsor" in r.get("visa", "").lower()
            intern = bool(re.search(r"\b(intern|internship|co-?op)\b", title, re.I)) or level == "internship"
            job = Job(source="zapply", source_id=url.rsplit("/", 1)[-1], company=company, title=title, url=url,
                      apply_url=url, location=loc, posted_at=_age_posted(r.get("posted", "")), department=section,
                      employment_type="intern" if intern else "full-time", visa_sponsorship=sponsor,
                      description=f"zapply {repo} list." + (" Visa sponsorship available." if sponsor else ""))
            job.extra["level_hint"] = "internship" if intern else (level or "")
            job.extra["list"] = f"zapplyjobs/{repo}"
            out.append(_finish(job, [loc] if loc else []))
        except Exception as exc:  # noqa: BLE001
            log.debug("zapply row skipped: %s", exc)
    return out


def zapply_lists(http: Http) -> list[Job]:
    out: list[Job] = []
    for tmpl, level, all_sponsor in _ZAPPLY:
        for repo, _y in newest_repos(http, "zapplyjobs/" + tmpl, file="README.md", branch="main", both=False):
            try:
                md = http.get_text(f"{RAW}/{repo}/main/README.md")
                out.extend(parse_zapply(md, level, repo.split("/", 1)[1], all_sponsor))
            except Exception as exc:  # noqa: BLE001
                log.warning("%s: %s", repo, exc)
    if not out:
        raise RuntimeError("no zapply list reachable")
    return out


# =========================================== 5. lampzi India fresher list

_LZ_REPO = "lampzi/New-Grad-Jobs-India"


def parse_lampzi(md: str) -> list[Job]:
    """| **Company** | Role | City | Pay | 2d | **[Apply](careers page)** · [Save](lampzi) |, sections by job family."""
    out: list[Job] = []
    for section, r in md_tables(md):
        try:
            company, title, loc = _clean(r.get("company", "")), _clean(r.get("role", "")), _clean(r.get("location", ""))
            url = _first_link(r.get("links", ""), r.get("apply", ""))
            if not company or not title or not url or _not_fresher_title(title):
                continue
            intern = "intern" in section.lower() or bool(re.search(r"\bintern", title, re.I))
            pay = _clean(r.get("pay", ""))
            job = Job(source="lampzi", source_id=_strip_query(url), company=company, title=title, url=url, apply_url=url,
                      location=loc, posted_at=_age_posted(r.get("posted", "")), department=section,
                      employment_type="intern" if intern else "full-time",
                      description=f"lampzi India fresher list (2026/2027 batch), {section}." + (f" Pay: {pay}." if pay else ""))
            if pay:
                job.extra["salary_text"] = pay
            if re.search(r"\bremote\b", loc, re.I):
                job.remote, job.remote_scope = "remote", "india"
            job.extra["level_hint"] = "internship" if intern else "entry_level"
            job.extra["list"] = _LZ_REPO
            out.append(_finish(job, _split_locs(loc), ["IN"]))
        except Exception as exc:  # noqa: BLE001
            log.debug("lampzi row skipped: %s", exc)
    return out


def lampzi_india(http: Http) -> list[Job]:
    out = parse_lampzi(http.get_text(f"{RAW}/{_LZ_REPO}/main/README.md"))
    if not out:
        raise RuntimeError("lampzi list parsed to nothing (format changed?)")
    return out


# ============================================ 6. Tivrin India fresher list

_TV_PATTERN = "Tivrin/india-fresher-off-campus-jobs-{y}"


def parse_tivrin(data: dict) -> list[Job]:
    """data/jobs.json: {categories: [{title, jobs: [{employer, title, location, work_mode, job_type, experience, ...}]}]}"""
    out: list[Job] = []
    for cat in data.get("categories") or []:
        section = (cat.get("title") or "").strip()
        for x in cat.get("jobs") or []:
            try:
                title, url = (x.get("title") or "").strip(), x.get("url") or ""
                if not title or not url or _not_fresher_title(title):
                    continue
                exp = (x.get("experience") or "").strip()
                rng = re.match(r"^([\d.]+)\s*[–-]\s*(\d+)", exp)
                if rng and float(rng.group(1)) >= 1:
                    continue  # "1–3 yrs"
                intern = "intern" in f"{x.get('job_type')} {exp} {section}".lower() or bool(re.search(r"\bintern", title, re.I))
                loc = (x.get("location") or "").strip()
                mode = (x.get("work_mode") or "").lower()
                job = Job(source="tivrin", source_id=str(x.get("job_id") or url), company=(x.get("employer") or "").strip(),
                          title=title, url=url, apply_url=url, location=loc, posted_at=x.get("posted_on"),
                          employment_type="intern" if intern else "full-time",
                          description=f"Tivrin India fresher / off-campus list. Experience: {exp or 'fresher'}."
                                      + (f" Pay: {x['pay']}." if x.get("pay") else ""))
                if mode == "remote" or loc.lower() == "remote":
                    job.remote, job.remote_scope = "remote", "india"
                elif mode in ("hybrid", "on-site", "onsite"):
                    job.remote = "hybrid" if mode == "hybrid" else "onsite"
                job.extra["level_hint"] = "internship" if intern else "entry_level"
                job.extra["list"] = "Tivrin/india-fresher-off-campus-jobs"
                job.extra["section"] = section  # coarse bucket ("Software Engineering & AI"): would skew role_family
                out.append(_finish(job, [loc] if loc and loc.lower() != "remote" else [], ["IN"]))
            except Exception as exc:  # noqa: BLE001
                log.debug("tivrin item skipped: %s", exc)
    return out


def tivrin_india(http: Http) -> list[Job]:
    found = newest_repos(http, _TV_PATTERN, file="data/jobs.json", branch="main", both=False)
    if not found:
        raise RuntimeError("no Tivrin list repo reachable")
    out = parse_tivrin(http.get_json(f"{RAW}/{found[0][0]}/main/data/jobs.json"))
    if not out:
        raise RuntimeError("Tivrin list parsed to nothing (format changed?)")
    return out


# ================================== 7. Workable cross-company job search

_WK = "https://jobs.workable.com/api/v1/jobs"
_WK_QUERIES = (("location=India&experience=internship", "internship"), ("location=India&experience=entry_level", "entry_level"))


def parse_workable(data: dict, level: str) -> list[Job]:
    out: list[Job] = []
    for x in data.get("jobs") or []:
        try:
            if (x.get("state") or "published") != "published":
                continue
            title = (x.get("title") or "").strip()
            url = x.get("url") or ""
            if not title or not url or _not_fresher_title(title):
                continue
            co = x.get("company") or {}
            locs = [l for l in (x.get("locations") or []) if l and l.upper() != "TELECOMMUTE"]
            country = ((x.get("location") or {}).get("countryName") or "").strip()
            desc = html_to_text(" ".join(str(x.get(k) or "") for k in ("description", "requirementsSection")), 4000)
            emp = (x.get("employmentType") or "").lower()
            job = Job(source="workable_search", source_id=str(x.get("id") or url), company=(co.get("title") or "").strip(),
                      title=title, url=url, apply_url=url, posted_at=x.get("created"), department=x.get("department") or "",
                      description=desc,
                      employment_type="intern" if (level == "internship" or "intern" in emp) else
                      ("part-time" if "part" in emp else ("contract" if "contract" in emp or "temporary" in emp else "full-time")))
            wp = (x.get("workplace") or "").lower()
            if wp in ("remote", "hybrid"):
                job.remote = wp
            elif wp in ("on_site", "onsite"):
                job.remote = "onsite"
            job.extra["level_hint"] = level
            if co.get("website"):
                job.company_domain = re.sub(r"^https?://(www\.)?", "", co["website"]).split("/")[0]
            out.append(_finish(job, locs or ([country] if country else []), ["IN"] if country == "India" else None))
        except Exception as exc:  # noqa: BLE001
            log.debug("workable item skipped: %s", exc)
    return out


def workable_search(http: Http, max_pages: int = 30) -> list[Job]:
    """India internships + entry-level roles across every company on Workable (20 per page, token-paged)."""
    out: list[Job] = []
    seen: set[str] = set()
    errors: list[str] = []
    for query, level in _WK_QUERIES:
        token = ""
        for _ in range(max_pages):
            try:
                data = http.get_json(f"{_WK}?{query}" + (f"&pageToken={quote(token)}" if token else ""))
            except Exception as exc:  # noqa: BLE001
                log.warning("workable search %s: %s", query, exc)
                errors.append(str(exc))
                break
            for j in parse_workable(data, level):
                if j.source_id not in seen:
                    seen.add(j.source_id)
                    out.append(j)
            token = data.get("nextPageToken") or ""
            if not token or not data.get("jobs"):
                break
    if not out and errors:
        raise RuntimeError(errors[0])
    return out


# ================================================================ REGISTRY
from .registry import Source  # noqa: E402

SOURCES = [
    Source("gullyhire", "GullyHire India (interns + 0-1 yr)", "jobs", gullyhire_india),
    Source("devsunite", "devsunite India fresher SDE", "jobs", devsunite_india),
    Source("vansh", "vanshb03 internships + new-grad", "jobs", vansh_lists),
    Source("zapply", "zapply new-grad / intern / visa lists", "jobs", zapply_lists),
    Source("lampzi", "lampzi India fresher list", "jobs", lampzi_india),
    Source("tivrin", "Tivrin India fresher list", "jobs", tivrin_india),
    Source("workable_search", "Workable job search (India entry-level)", "jobs", workable_search, mode="full"),
]
