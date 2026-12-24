"""Free, keyless data sources: job boards, YC, funding news, hackathons and contests.

Every fetcher returns plain records and never raises for a single bad item; the pipeline
records per-source health so a broken source shows up on the website instead of failing silently.
"""
from __future__ import annotations

import logging
import re
from urllib.parse import quote_plus

import feedparser

from .classify import detect_countries, region_of, structured_salary
from .http import Http
from .models import Event, FundingEvent, Job
from .util import company_key, html_to_text, iso, parse_time, stable_id, to_int

log = logging.getLogger("radar.sources")

# ====================================================================== JOBS


def remotive(http: Http) -> list[Job]:
    out = []
    for cat in ("software-dev", "data", "devops", "qa"):
        data = http.get_json(f"https://remotive.com/api/remote-jobs?category={cat}&limit=300")
        for j in data.get("jobs", []):
            job = Job(source="remotive", source_id=str(j.get("id")), company=j.get("company_name", ""),
                      title=j.get("title", ""), url=j.get("url", ""), location=j.get("candidate_required_location") or "",
                      remote="remote", posted_at=j.get("publication_date"),
                      description=html_to_text(j.get("description"), 4000), employment_type=_emp(j.get("job_type")))
            if j.get("salary"):
                job.extra["salary_text"] = j["salary"]
            out.append(job)
    return out


def remoteok(http: Http) -> list[Job]:
    data = http.get_json("https://remoteok.com/api")
    out = []
    for j in data[1:]:
        loc = j.get("location") or ""
        out.append(Job(source="remoteok", source_id=str(j.get("id")), company=j.get("company", ""),
                       title=j.get("position", ""), url=j.get("url") or j.get("apply_url", ""), location=loc or "Remote",
                       remote="remote", posted_at=j.get("date"), description=html_to_text(j.get("description"), 4000),
                       tags=[t for t in (j.get("tags") or []) if isinstance(t, str)][:8],
                       salary=structured_salary(j.get("salary_min") or None, j.get("salary_max") or None, "USD", "year", source="remoteok")))
    return out


def himalayas(http: Http, max_pages: int = 40) -> list[Job]:
    """Himalayas serves <=20 jobs per request whatever `limit` says, so page until it runs dry."""
    out, offset = [], 0
    for _ in range(max_pages):
        data = http.get_json(f"https://himalayas.app/jobs/api?limit=20&offset={offset}")
        jobs = data.get("jobs") or []
        if not jobs:
            break
        for j in jobs:
            locs = j.get("locationRestrictions") or []
            out.append(Job(source="himalayas", source_id=str(j.get("guid") or j.get("applicationLink")),
                           company=j.get("companyName", ""), title=j.get("title", ""),
                           url=j.get("applicationLink") or j.get("guid", ""),
                           location="Remote" + (f" ({', '.join(locs)})" if locs else " (worldwide)"),
                           remote="remote", posted_at=j.get("pubDate"), description=html_to_text(j.get("description"), 4000),
                           employment_type=_emp(j.get("employmentType")),
                           salary=structured_salary(j.get("minSalary"), j.get("maxSalary"), j.get("currency") or "USD", "year", source="himalayas")))
            if j.get("seniority"):
                out[-1].extra["level_hint"] = " ".join(j["seniority"]) if isinstance(j["seniority"], list) else str(j["seniority"])
        offset += len(jobs)
        if offset >= (data.get("totalCount") or 10**9):
            break
    return out


def jobicy(http: Http) -> list[Job]:
    data = http.get_json("https://jobicy.com/api/v2/remote-jobs?count=100&industry=dev")
    out = []
    for j in data.get("jobs", []):
        out.append(Job(source="jobicy", source_id=str(j.get("id")), company=j.get("companyName", ""),
                       title=html_to_text(j.get("jobTitle", "")), url=j.get("url", ""),
                       location="Remote (" + str(j.get("jobGeo") or "anywhere") + ")", remote="remote",
                       posted_at=j.get("pubDate"), description=html_to_text(j.get("jobExcerpt") or j.get("jobDescription"), 3000),
                       employment_type=_emp(" ".join(j.get("jobType") or []) if isinstance(j.get("jobType"), list) else j.get("jobType")),
                       salary=structured_salary(j.get("annualSalaryMin"), j.get("annualSalaryMax"), j.get("salaryCurrency") or "USD", "year", source="jobicy")))
        out[-1].extra["level_hint"] = (j.get("jobLevel") or "").lower()
    return out


def arbeitnow(http: Http) -> list[Job]:
    data = http.get_json("https://www.arbeitnow.com/api/job-board-api")
    out = []
    for j in data.get("data", []):
        out.append(Job(source="arbeitnow", source_id=j.get("slug", ""), company=j.get("company_name", ""),
                       title=j.get("title", ""), url=j.get("url", ""), location=j.get("location") or "",
                       remote="remote" if j.get("remote") else "", posted_at=j.get("created_at"),
                       description=html_to_text(j.get("description"), 3000)))
        if "visa" in " ".join(j.get("tags") or []).lower():
            out[-1].description += " visa sponsorship available"
    return out


def hn_whos_hiring(http: Http) -> list[Job]:
    """Top-level comments of the latest 'Ask HN: Who is hiring?' thread."""
    hits = http.get_json("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=5")["hits"]
    story = next((h for h in hits if "who is hiring" in (h.get("title") or "").lower()), None)
    if not story:
        return []
    item = http.get_json(f"https://hn.algolia.com/api/v1/items/{story['objectID']}")
    out = []
    for c in item.get("children") or []:
        text = html_to_text(c.get("text") or "")
        if not text or len(text) < 40:
            continue
        first = text.split("\n", 1)[0]
        parts = [p.strip() for p in first.split("|")]
        company = parts[0][:60] if parts else "HN"
        title = next((p for p in parts[1:] if re.search(r"engineer|developer|scientist|intern|ml|ai|sde|swe|grad", p, re.I)), "") or (parts[1] if len(parts) > 1 else "Engineer")
        loc = " | ".join(p for p in parts[1:] if re.search(r"remote|onsite|hybrid|india|bangalore|worldwide|anywhere|,", p, re.I))[:200]
        urls = re.findall(r"https?://[^\s)\]>,]+", c.get("text") or "")
        out.append(Job(source="hn", source_id=str(c.get("id")), company=company, title=title[:120],
                       url=f"https://news.ycombinator.com/item?id={c.get('id')}", location=loc,
                       posted_at=c.get("created_at"), description=text[:5000],
                       links=[{"label": "Company link", "url": urls[0]}] if urls else []))
    return out


def unstop_jobs(http: Http, kind: str = "jobs", pages: int = 4) -> list[Job]:
    """Unstop jobs/internships (India). Has deadlines, salary and eligibility."""
    out = []
    for page in range(1, pages + 1):
        data = http.get_json(f"https://unstop.com/api/public/opportunity/search-result?opportunity={kind}&per_page=50&page={page}&oppstatus=open")
        items = (data.get("data") or {}).get("data") or []
        for o in items:
            jd = o.get("jobDetail") or {}
            locs = [", ".join(x for x in (l.get("city"), l.get("country")) if x) for l in o.get("locations") or []]
            elig = [f.get("name") for f in o.get("filters") or [] if f.get("type") == "eligible"]
            sal = None
            if jd.get("min_salary") or jd.get("max_salary"):
                sal = structured_salary(jd.get("min_salary"), jd.get("max_salary"), "INR",
                                        "month" if kind == "internships" else "year", source="unstop")
            remote = "remote" if (jd.get("type") or "").startswith("work_from") or o.get("region") == "online" and not locs else ""
            job = Job(source="unstop", source_id=str(o.get("id")), company=(o.get("organisation") or {}).get("name", ""),
                      title=o.get("title", ""), url=o.get("seo_url") or f"https://unstop.com/{o.get('public_url','')}",
                      location="; ".join(l for l in locs if l) or ("Remote" if remote else "India"), locations=locs,
                      countries=["IN"], remote=remote, posted_at=o.get("approved_date") or o.get("updated_at"),
                      description=html_to_text(o.get("details"), 3000), salary=sal,
                      employment_type="intern" if kind == "internships" else "full-time")
            job.extra["deadline"] = (o.get("regnRequirements") or {}).get("end_regn_dt") or o.get("end_date")
            job.extra["eligibility"] = elig
            if any("fresher" in (e or "").lower() or "student" in (e or "").lower() for e in elig):
                job.extra["level_hint"] = "entry_level"
            if any("experienced" in (e or "").lower() for e in elig) and not any("fresher" in (e or "").lower() for e in elig):
                job.extra["level_hint"] = "experienced"
            out.append(job)
        if len(items) < 50:
            break
    return out


def _emp(v) -> str:
    v = (v or "").lower().replace("_", " ")
    if "intern" in v:
        return "intern"
    if "contract" in v or "freelance" in v or "temporary" in v:
        return "contract"
    if "part" in v:
        return "part-time"
    if "full" in v:
        return "full-time"
    return ""


# ======================================================================== YC

INDIA_RX = re.compile(r"india|bengaluru|bangalore|mumbai|delhi|gurgaon|gurugram|noida|hyderabad|pune|chennai", re.I)


def yc_companies(http: Http) -> list[dict]:
    """All active YC companies (from the community-maintained yc-oss dataset), with team size and hiring flag."""
    data = http.get_json("https://yc-oss.github.io/api/companies/all.json")
    out = []
    for c in data:
        if (c.get("status") or "").lower() not in ("active", "public"):
            continue
        regions = c.get("regions") or []
        locs = c.get("all_locations") or ""
        india = "India" in regions or bool(INDIA_RX.search(locs))
        industries = c.get("industries") or []
        tags = c.get("tags") or []
        blob = " ".join(industries + tags + [c.get("one_liner") or "", c.get("subindustry") or ""]).lower()
        out.append({
            "name": c.get("name"), "key": company_key(c.get("name") or ""), "slug": c.get("slug"),
            "website": c.get("website") or "", "one_liner": c.get("one_liner") or "",
            "batch": c.get("batch") or "", "team_size": c.get("team_size"), "hiring": bool(c.get("isHiring")),
            "india": india, "regions": regions, "locations": locs, "industries": industries, "tags": tags[:8],
            "ai": bool(re.search(r"\bai\b|artificial intelligence|machine learning|generative|llm|ml\b", blob)),
            "stage": c.get("stage") or "", "launched_at": c.get("launched_at"),
            "url": f"https://www.ycombinator.com/companies/{c.get('slug')}",
            "jobs_url": f"https://www.ycombinator.com/companies/{c.get('slug')}/jobs",
        })
    return out


# =================================================================== FUNDING

FUNDING_FEEDS = [
    # (name, url, region hint)
    ("Inc42", "https://inc42.com/feed/", "india"),
    ("ET Startups", "https://economictimes.indiatimes.com/tech/startups/rssfeeds/78570550.cms", "india"),
    ("ET Funding", "https://economictimes.indiatimes.com/tech/funding/rssfeeds/78570540.cms", "india"),
    ("YourStory", "https://yourstory.com/feed", "india"),
    ("TechCrunch Venture", "https://techcrunch.com/category/venture/feed/", "global"),
    ("TechCrunch Startups", "https://techcrunch.com/category/startups/feed/", "global"),
    ("EU-Startups", "https://www.eu-startups.com/feed/", "europe"),
    ("Tech.eu", "https://tech.eu/feed/", "europe"),
    ("Silicon Canals", "https://siliconcanals.com/feed/", "europe"),
    ("UKTN", "https://www.uktech.news/feed", "uk"),
    ("BetaKit", "https://betakit.com/feed/", "canada"),
    ("The SaaS News", "https://www.thesaasnews.com/rss", "global"),
]
_GN = "https://news.google.com/rss/search?q={q}&hl={hl}&gl={gl}&ceid={gl}:{lang}"
GOOGLE_NEWS_QUERIES = [
    ("startup raises seed round when:1d", "en-US", "US", "en"),
    ("startup raises pre-seed when:1d", "en-US", "US", "en"),
    ('"Series A" startup raises when:1d', "en-US", "US", "en"),
    ("AI startup raises funding when:1d", "en-US", "US", "en"),
    ("startup raises seed funding when:1d", "en-GB", "GB", "en"),
    ("startup raises funding India when:1d", "en-IN", "IN", "en"),
    ("AI startup raises funding India when:1d", "en-IN", "IN", "en"),
    ('startup "in talks to raise" when:7d', "en-IN", "IN", "en"),
]

_VERBS = (r"raises|raised|bags|secures|secured|nets|lands|closes|closed|gets|receives|picks up|mops up|snags|scores|"
          r"grabs|banks|rakes in|announces|completes|attracts|draws|collects|pulls in|lands|wins")
_FUND_RX = re.compile(rf"^(?P<pre>.{{2,140}}?)\s+(?P<verb>{_VERBS})\b(?P<rest>.*)$", re.I)
_TALKS_RX = re.compile(r"in (advanced )?talks to raise|set to raise|looking to raise|eyes (fresh )?(funding|\$)|plans to raise|"
                       r"in talks for|to raise \$|raising \$|to raise rs|term sheet", re.I)
_AMOUNT_RX = re.compile(r"(\$|€|£|₹|rs\.?\s?|inr\s?|usd\s?|eur\s?)\s?(\d+(?:[.,]\d+)?)(?:\s?(?:-|–|to)\s?\d+(?:[.,]\d+)?)?\s?(billion|bn|b|million|mn|mln|m|crore|cr|lakh|k)?\b", re.I)
_ROUND_RX = re.compile(r"\b(pre-?seed|seed|pre-?series [a-e]|series [a-h]\d?|angel(?= (?:round|funding|investors?))|bridge|venture debt|debt|growth|grant)\b", re.I)
_LED_RX = re.compile(r"\bled by ([^,;.]+?)(?:\s+(?:and|with|,|to|for)\b|[,;.]|$)", re.I)
_HEADCOUNT_RX = re.compile(r"(\d{1,4})[- ](?:person|people|member|employee|strong)\b|team of (\d{1,4})|(\d{1,4}) (?:employees|staffers|people)\b", re.I)
_DESCRIPTORS = re.compile(
    r"^(exclusive|breaking|funding|update|report|news|watch)\s*[:|-]\s*|"
    r"\b(\w+[- ]based|\w+[- ]owned|\w+[- ]backed|startup|start-up|firm|platform|maker|provider|developer|unicorn|player|"
    r"ai|genai|fintech|edtech|healthtech|saas|b2b|d2c|deeptech|spacetech|agritech|insurtech|proptech|"
    r"climate ?tech|cleantech|ev|robotics|cybersecurity|quantum|biotech|legal ?tech|hr ?tech|web3|crypto|"
    r"gaming|social|commerce|e-commerce|logistics|mobility|food|delivery|travel|india's|indian|us|uk|european|"
    r"london|paris|berlin|bengaluru|mumbai|delhi|gurugram|new york|san francisco|y combinator-backed|yc-backed|"
    r"backed|stealth|the|a|an)\b",
    re.I,
)

TECH_RX = re.compile(r"\b(ai|a\.i\.|artificial intelligence|machine learning|ml|llm|genai|software|saas|platform|app|cloud|"
                     r"data|developer|devtools|api|cyber|security|fintech|payments|robotic|automation|analytics|"
                     r"infrastructure|chip|semiconductor|quantum|blockchain|web3|edtech|healthtech|agent|agents|"
                     r"tech|technology|digital|computing|compute|model|models|copilot)\b", re.I)
AI_RX = re.compile(r"\b(ai|a\.i\.|artificial intelligence|machine learning|ml|llm|llms|genai|generative|agentic|agents?|"
                   r"computer vision|nlp|foundation model|copilot|deep learning)\b", re.I)
SECTORS = [("ai", AI_RX), ("fintech", re.compile(r"fintech|payments?|lending|bank|insur|wealth|credit|neobank", re.I)),
           ("devtools", re.compile(r"developer|devtools|devops|api|open[- ]source|code|coding", re.I)),
           ("saas", re.compile(r"\bsaas\b|b2b software|enterprise software", re.I)),
           ("health", re.compile(r"health|medical|clinic|pharma|bio", re.I)),
           ("security", re.compile(r"cyber|security", re.I)),
           ("climate", re.compile(r"climate|energy|ev\b|battery|solar|carbon", re.I)),
           ("commerce", re.compile(r"commerce|retail|d2c|marketplace", re.I)),
           ("edtech", re.compile(r"edtech|education|learning platform", re.I))]


def _usd(amount: float, unit: str | None, sym: str, fx: dict) -> float | None:
    u = (unit or "").lower()
    mult = {"billion": 1e9, "bn": 1e9, "b": 1e9, "million": 1e6, "mn": 1e6, "mln": 1e6, "m": 1e6,
            "crore": 1e7, "cr": 1e7, "lakh": 1e5, "k": 1e3}.get(u, 1)
    value = amount * mult
    s = sym.strip().lower().rstrip(".")
    cur = {"$": "USD", "usd": "USD", "€": "EUR", "eur": "EUR", "£": "GBP", "₹": "INR", "rs": "INR", "inr": "INR"}.get(s, "USD")
    if cur == "INR" and mult == 1 and value < 1e5:
        return None
    rate = fx.get(cur)  # units of currency per 1 USD
    return round(value / rate, 0) if rate else None


def _company_from_pre(pre: str) -> str:
    s = re.sub(r"\s+-\s+[^-]+$", "", pre).strip()
    s = s.split(":")[-1].strip()
    s = re.split(r"[’']s\s+", s)[-1]  # "India's Astrobase" -> "Astrobase"
    words = s.split()
    # keep trailing run of words that look like a name (capitalised / digits / dotted)
    name: list[str] = []
    for w in reversed(words):
        clean = w.strip("'\"‘’“”,")
        if not clean:
            break
        if clean in ("AI", "Labs", "Company", "Technologies", "Robotics", "Health", "Security") and not name:
            name.insert(0, clean)
            continue
        if _DESCRIPTORS.fullmatch(clean) or (clean[0].islower() and not re.match(r"^[a-z]+\.(ai|io|so|co|com|app|dev)$", clean)):
            if name:
                break
            continue
        name.insert(0, clean)
        if len(name) >= 4:
            break
    out = " ".join(name).strip(" -'’")
    out = re.sub(r"^(?:'s|’s)\s*", "", out)
    return out


def parse_funding_headline(title: str, summary: str, fx: dict) -> dict | None:
    t = re.sub(r"\s+", " ", title or "").strip()
    talks = bool(_TALKS_RX.search(t))
    m = _FUND_RX.match(t)
    if not m and not talks:
        return None
    blob = f"{t} {summary or ''}"
    if not (_AMOUNT_RX.search(t) or _ROUND_RX.search(t) or re.search(r"funding|round|investment|capital", t, re.I)):
        return None
    if re.search(r"\b(ipo|shares|stock|bond|crore loss|revenue|profit|layoff|acquire|acquires|acquisition|merger|fine|penalty|"
                 r"fund of funds|launches .* fund|closes .* fund|vc fund|fund ii|fund iii|corpus)\b", t, re.I) and not re.search(r"round|seed|series", t, re.I):
        return None
    if "?" in t or re.match(r"^(inside|how|why|what|who|when|here's|these|top|weekly|funding roundup|week)\b", t, re.I):
        return None
    if re.search(r"\b(deal|contract|order|orders|qip|drhp|ipo|ofs|award|grant from govt|bags project|wins bid)\b", t, re.I):
        return None
    # VC firms raising their own funds are not startups to apply to
    if re.search(r"\b((first|second|third|fourth|fifth|new|debut|maiden|latest|early[- ]stage|seed|growth|venture|\w+th|\w+nd|\w+rd|\w+st) funds?\b|fund [ivx]+\b|\bfund\s+\d\b|lps?\b|limited partners)", t, re.I):
        return None
    pre = m.group("pre") if m else re.split(_TALKS_RX, t)[0]
    company = _company_from_pre(pre)
    if (not company or len(company) < 2 or not re.search(r"[A-Za-z]", company) or company[0] in "$€£₹"
            or company.split()[0].lower() in ("ai", "startup", "it", "this", "former", "ex", "the")):
        return None
    if company.split()[-1] in ("AI",) and len(company.split()) == 1:
        return None
    amt = _AMOUNT_RX.search(t) or _AMOUNT_RX.search(summary or "")
    rnd = _ROUND_RX.search(t) or _ROUND_RX.search(summary or "")
    led = _LED_RX.search(blob)
    hc = _HEADCOUNT_RX.search(blob)
    headcount = None
    if hc:
        headcount = int(next(g for g in hc.groups() if g))
        if headcount > 5000:
            headcount = None
    amount_usd = _usd(float(amt.group(2).replace(",", "")), amt.group(3), amt.group(1), fx) if amt else None
    return {
        "company": company, "status": "in-talks" if talks else "raised",
        "amount_text": amt.group(0).strip() if amt else "", "amount_usd": amount_usd,
        "round": (rnd.group(1).lower().replace(" ", "-") if rnd else ""),
        "investors": [led.group(1).strip()[:80]] if led else [], "headcount": headcount,
        "is_tech": bool(TECH_RX.search(blob)), "sectors": [n for n, rx in SECTORS if rx.search(blob)],
    }


_INDIAN_OUTLETS = re.compile(r"business standard|economic times|\bet\b|inc42|yourstory|entrackr|moneycontrol|mint|"
                             r"the hindu|hindustan times|financial express|vccircle|medianama|times of india|ndtv|"
                             r"indian express|deccan|the ken|the morning context|startup ?talky|analytics india", re.I)


def funding_news(http: Http, fx: dict) -> tuple[list[FundingEvent], dict]:
    feeds = [(n, u, r) for n, u, r in FUNDING_FEEDS]
    feeds += [(f"Google News ({gl}): {q.split(' when:')[0]}", _GN.format(q=quote_plus(q), hl=hl, gl=gl, lang=lang),
               {"US": "global", "GB": "uk", "IN": "india"}[gl]) for q, hl, gl, lang in GOOGLE_NEWS_QUERIES]
    events: list[FundingEvent] = []
    health: dict = {}
    blocked = 0  # Google News refusals in a row
    for name, url, region_hint in feeds:
        google = "news.google.com" in url
        if google and blocked >= 2:
            health[name] = "HTTP 503 (skipped: Google News is blocking)"
            continue
        try:
            resp = http.get(url, timeout=(8, 30), retries=1)
            if google:
                blocked = blocked + 1 if resp.status_code in (429, 503) else 0
            if resp.status_code != 200:
                health[name] = f"HTTP {resp.status_code}"
                continue
            parsed = feedparser.parse(resp.content)
            n = 0
            for e in parsed.entries:
                title = html_to_text(e.get("title", ""))
                source_name = name
                if "news.google.com" in url and " - " in title:
                    title, source_name = title.rsplit(" - ", 1)
                summary = html_to_text(e.get("summary", ""), 600)
                if "news.google.com" in url:
                    summary = ""
                info = parse_funding_headline(title, summary, fx)
                if not info:
                    continue
                published = parse_time(e.get("published") or e.get("updated"))
                countries = detect_countries([title + " " + summary])
                hint = region_hint
                if "news.google.com" in url:
                    hint = "india" if (_INDIAN_OUTLETS.search(source_name) or region_hint == "india") else "global"
                if re.search(r"\bindia|bharat|bengaluru|bangalore", title, re.I):
                    hint = "india"
                region = region_of(countries) or (hint if hint != "global" else "")
                region_hint_eff = hint
                if region_hint_eff == "india" and not countries:
                    region = "india"
                ev = FundingEvent(company=info["company"], headline=title, url=e.get("link", ""), source=source_name,
                                  published_at=iso(published), status=info["status"], round=info["round"],
                                  amount_text=info["amount_text"], amount_usd=info["amount_usd"], investors=info["investors"],
                                  country=countries[0] if countries else ("IN" if region == "india" else ""),
                                  region=region or "global", summary=summary, sectors=info["sectors"], is_tech=info["is_tech"],
                                  headcount=info["headcount"], headcount_source="news" if info["headcount"] else "")
                ev.company_key = company_key(ev.company)
                ev.id = stable_id("funding", ev.company_key, ev.round or ev.amount_text or ev.status)
                events.append(ev)
                n += 1
            health[name] = f"ok ({n} rounds / {len(parsed.entries)} items)"
        except Exception as exc:  # noqa: BLE001
            health[name] = f"error: {str(exc)[:120]}"
    return events, health


# ==================================================================== EVENTS

BIG_ORGS = re.compile(r"microsoft|azure|amazon|aws|google|gemini|deepmind|kaggle|openai|anthropic|claude|meta\b|llama|nvidia|"
                      r"ibm|intel|apple|hugging ?face|mistral|cohere|databricks|snowflake|mongodb|vercel|supabase|"
                      r"flipkart|walmart|myntra|jpmorgan|jp morgan|goldman|morgan stanley|uber|atlassian|adobe|"
                      r"salesforce|oracle|samsung|qualcomm|tcs|infosys|wipro|accenture|deloitte|y combinator|a16z", re.I)
JOB_OUTCOME = re.compile(r"\bppis?\b|pre[- ]placement|job offers?|full[- ]time (role|offer|opportunit)|internship (offers?|opportunit)|"
                         r"interview (opportunit|call)|fast[- ]track(ed)? (interview|hiring)|hiring opportunit|placement opportunit|"
                         r"get hired|chance to (work|join)|offer letter", re.I)
AI_DEV = re.compile(r"\bai\b|machine learning|ml\b|llm|genai|generative|agent|data science|deep learning|developer|dev\b|"
                    r"coding|software|cloud|api|open source|web|app", re.I)


def _prioritise(ev: Event, blob: str) -> None:
    if JOB_OUTCOME.search(blob):
        ev.priority, ev.priority_reason = "P1", "mentions jobs/PPIs/interviews for participants or winners"
        ev.job_outcome = ev.job_outcome or "mentioned"
    elif BIG_ORGS.search(blob) and AI_DEV.search(blob):
        ev.priority, ev.priority_reason = "P2", "AI/ML/dev hackathon run or sponsored by a major company"
    elif ev.mode == "online" and (ev.participants or 0) and ev.participants < 600:
        ev.priority, ev.priority_reason = "P3", f"online and small field (~{ev.participants} registered): winnable"
    elif BIG_ORGS.search(blob):
        ev.priority, ev.priority_reason = "P2", "run or sponsored by a major company"
    else:
        ev.priority, ev.priority_reason = "P3" if ev.mode == "online" else "", "open online event" if ev.mode == "online" else ""


def devpost(http: Http, pages: int = 4) -> list[Event]:
    out = []
    for page in range(1, pages + 1):
        data = http.get_json(f"https://devpost.com/api/hackathons?status[]=upcoming&status[]=open&per_page=40&page={page}")
        for h in data.get("hackathons", []):
            themes = [t.get("name") for t in h.get("themes") or []]
            loc = (h.get("displayed_location") or {}).get("location") or ""
            prize = html_to_text(h.get("prize_amount") or "")
            ev = Event(kind="hackathon", name=h.get("title", ""), url=h.get("url", ""), source="devpost",
                       organizer=h.get("organization_name") or "", mode="online" if "online" in loc.lower() else "offline",
                       location=loc, region="global" if "online" in loc.lower() else "", themes=themes,
                       prizes=prize, participants=to_int(h.get("registrations_count")), status=h.get("open_state", ""),
                       category="ai-ml" if any("AI" in (t or "") or "Machine" in (t or "") for t in themes) else "dev")
            ev.extra["dates"] = h.get("submission_period_dates")
            ev.extra["time_left"] = h.get("time_left_to_submission")
            ev.registration_close = _devpost_end(h.get("submission_period_dates"))
            _prioritise(ev, " ".join([ev.name, ev.organizer, " ".join(themes)]))
            ev.id = stable_id("devpost", h.get("id"))
            out.append(ev)
        if len(data.get("hackathons", [])) < 40:
            break
    return out


def _devpost_end(dates: str | None) -> str | None:
    # "Oct 30 - Dec 04, 2026" -> 2026-12-04
    if not dates:
        return None
    m = re.search(r"-\s*([A-Z][a-z]{2})\s+(\d{1,2}),\s*(\d{4})", dates)
    if not m:
        m2 = re.search(r"([A-Z][a-z]{2})\s+(\d{1,2})\s*-\s*(\d{1,2}),\s*(\d{4})", dates)
        if not m2:
            return None
        return iso(parse_time(f"{m2.group(1)} {m2.group(3)}, {m2.group(4)}"))
    return iso(parse_time(f"{m.group(1)} {m.group(2)}, {m.group(3)}"))


def hackclub(http: Http) -> list[Event]:
    out = []
    for h in http.get_json("https://hackathons.hackclub.com/api/events/upcoming"):
        mode = "online" if h.get("virtual") else "hybrid" if h.get("hybrid") else "offline"
        loc = ", ".join(x for x in (h.get("city"), h.get("state"), h.get("country")) if x)
        ev = Event(kind="hackathon", name=h.get("name", ""), url=h.get("website", ""), source="hackclub",
                   mode=mode, location=loc or "Online", start=h.get("start"), end=h.get("end"),
                   region="india" if (h.get("country") or "").lower() == "india" else "global", organizer="Hack Club listing",
                   category="general", status="upcoming")
        ev.extra["note"] = "Mostly student-run (high-school/college) events"
        _prioritise(ev, ev.name)
        ev.id = stable_id("hackclub", h.get("id"))
        out.append(ev)
    return out


_UNSTOP_GRAD_OK = {"fresher", "freshers", "experienced professionals", "everyone", "all"}


def unstop_events(http: Http, kind: str = "hackathons", pages: int = 4) -> list[Event]:
    out = []
    for page in range(1, pages + 1):
        data = http.get_json(f"https://unstop.com/api/public/opportunity/search-result?opportunity={kind}&per_page=50&page={page}&oppstatus=open")
        items = (data.get("data") or {}).get("data") or []
        for o in items:
            org = (o.get("organisation") or {}).get("name", "")
            elig = [f.get("name") for f in o.get("filters") or [] if f.get("type") == "eligible"]
            prizes = o.get("prizes") or []
            prize_txt = ", ".join(str(p.get("cash") or p.get("rank") or "") for p in prizes[:3] if isinstance(p, dict)).strip(", ")
            blob = " ".join([o.get("title") or "", org, html_to_text(o.get("details"), 2000)])
            ev = Event(kind="hackathon" if kind == "hackathons" else "contest", name=o.get("title", ""),
                       url=o.get("seo_url") or f"https://unstop.com/{o.get('public_url','')}", source="unstop", organizer=org,
                       mode="online" if o.get("region") == "online" else "offline", region="india",
                       start=(o.get("regnRequirements") or {}).get("start_regn_dt"), end=o.get("end_date"),
                       registration_close=(o.get("regnRequirements") or {}).get("end_regn_dt"), status="open",
                       prizes=prize_txt, participants=to_int(o.get("registerCount")), eligibility={"eligible": elig},
                       category="ai-ml" if AI_RX.search(blob) else "dev" if AI_DEV.search(blob) else "general")
            # exact Unstop category names: 'Undergraduate' / 'Postgraduate' / 'Engineering Students' mean enrolled students only
            ev.graduate_ok = ("yes" if any((e or "").strip().lower() in _UNSTOP_GRAD_OK for e in elig)
                              else "no" if any((e or "").strip() for e in elig) else "unknown")
            _prioritise(ev, blob)
            ev.id = stable_id("unstop", o.get("id"))
            out.append(ev)
        if len(items) < 50:
            break
    return out


def codeforces(http: Http) -> list[Event]:
    data = http.get_json("https://codeforces.com/api/contest.list?gym=false")
    out = []
    for c in data.get("result", []):
        if c.get("phase") != "BEFORE":
            continue
        start = c.get("startTimeSeconds")
        name = c.get("name", "")
        ev = Event(kind="contest", name=name, url=f"https://codeforces.com/contests/{c.get('id')}", source="codeforces",
                   organizer="Codeforces", mode="online", region="global", start=iso(parse_time(start)),
                   end=iso(parse_time((start or 0) + (c.get("durationSeconds") or 0))), status="upcoming", category="general")
        sponsor = re.search(r"\((?:by|sponsored by)?\s*([^)]+)\)|by ([A-Z][\w ]+)$", name)
        if re.search(r"trading|capital|research|quant|tower|graviton|jane|citadel|optiver|jump|hudson|de shaw|pinely|harbour|deltix", name, re.I):
            ev.priority, ev.priority_reason = "P1", "sponsored by a trading/tech firm that recruits from top finishers"
            ev.job_outcome = "recruiter-visibility"
        else:
            ev.priority, ev.priority_reason = "P3", "rated contest: strong ranks are visible to recruiters"
        if sponsor:
            ev.organizer = (sponsor.group(1) or sponsor.group(2) or "Codeforces").strip()
        ev.id = stable_id("codeforces", c.get("id"))
        out.append(ev)
    return out


def fx_rates(http: Http) -> dict:
    """Currency units per 1 USD. Free, keyless, daily."""
    try:
        data = http.get_json("https://open.er-api.com/v6/latest/USD")
        rates = data.get("rates") or {}
        if rates.get("INR"):
            return rates
    except Exception:  # noqa: BLE001
        pass
    return {"USD": 1.0, "INR": 88.0, "EUR": 0.86, "GBP": 0.75, "CAD": 1.38, "AUD": 1.52, "SGD": 1.29, "AED": 3.67, "CHF": 0.8}


# ================================================================ REGISTRY
from .registry import Source  # noqa: E402  (bottom import: registry never imports this module at load time)

SOURCES = [
    Source("remotive", "Remotive", "jobs", remotive),
    Source("remoteok", "RemoteOK", "jobs", remoteok),
    Source("himalayas", "Himalayas", "jobs", himalayas),
    Source("jobicy", "Jobicy", "jobs", jobicy),
    Source("arbeitnow", "Arbeitnow", "jobs", arbeitnow),
    Source("hn", "HN Who's Hiring", "jobs", hn_whos_hiring),
    Source("unstop", "Unstop jobs", "jobs", unstop_jobs, args=("jobs",)),
    Source("unstop", "Unstop internships", "jobs", unstop_jobs, args=("internships",)),
    Source("devpost", "Devpost", "events", devpost),
    Source("hackclub", "Hack Club", "events", hackclub),
    Source("unstop_events", "Unstop hackathons", "events", unstop_events, args=("hackathons",)),
    Source("codeforces", "Codeforces", "events", codeforces),
    Source("funding", "Funding news", "funding", funding_news),
]
