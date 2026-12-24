"""More (and earlier) funding signals: extra news/wire feeds, extra Google News queries, SEC EDGAR Form D filings.

Reuses the headline parser and event shape from radar.sources so events merge with funding_news output.
"""
from __future__ import annotations

import logging
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus

import feedparser

from .classify import detect_countries, region_of
from .http import Http
from .models import FundingEvent
from .registry import Source
from .sources import (_GN, _INDIAN_OUTLETS, SECTORS, TECH_RX, parse_funding_headline)
from .util import company_key, html_to_text, iso, parse_time, stable_id

log = logging.getLogger("radar.sources_funding")

# feeds verified live 2026-12-06 that are NOT already in sources.FUNDING_FEEDS
EXTRA_FEEDS = [
    ("Entrackr", "https://entrackr.com/rss", "india"),
    ("YourStory Funding", "https://yourstory.com/category/funding/feed", "india"),
    ("Inc42 Buzz", "https://inc42.com/buzz/feed/", "india"),
    ("Inc42 Startups", "https://inc42.com/startups/feed/", "india"),
    ("Mint Companies", "https://www.livemint.com/rss/companies", "india"),
    ("BusinessLine Companies", "https://www.thehindubusinessline.com/companies/feeder/default.rss", "india"),
    ("Analytics India Mag", "https://analyticsindiamag.com/feed/", "india"),
    ("Crunchbase News", "https://news.crunchbase.com/feed/", "global"),
    ("Sifted", "https://sifted.eu/feed", "europe"),
    ("e27", "https://e27.co/feed/", "apac"),
    ("PR Newswire VC", "https://www.prnewswire.com/rss/financial-services-latest-news/venture-capital-list.rss", "global"),
    ("TechCrunch AI", "https://techcrunch.com/category/artificial-intelligence/feed/", "global"),
    ("TechCrunch (all)", "https://techcrunch.com/feed/", "global"),
]

EXTRA_GN = [
    ("AI startup raises seed round when:2d", "en-US", "US", "en"),
    ("SaaS startup raises Series A when:2d", "en-US", "US", "en"),
    ("developer tools startup raises funding when:3d", "en-US", "US", "en"),
    ('AI startup "pre-seed" raises when:3d', "en-US", "US", "en"),
    ('startup "in talks to raise" AI when:7d', "en-US", "US", "en"),
    ('startup "plans to raise" OR "looking to raise" seed when:7d', "en-US", "US", "en"),
    ("AI startup raises seed when:2d", "en-GB", "GB", "en"),
    ('UK startup "Series A" raises when:3d', "en-GB", "GB", "en"),
    ('startup "in talks to raise" when:7d', "en-GB", "GB", "en"),
    ('AI startup "in talks to raise" OR "set to raise" Europe when:7d', "en-GB", "GB", "en"),
    ("European AI startup raises seed OR \"Series A\" when:3d", "en-GB", "GB", "en"),
    ("SaaS startup raises seed OR pre-seed India when:3d", "en-IN", "IN", "en"),
    ("Indian AI startup raises Series A when:3d", "en-IN", "IN", "en"),
    ('Indian startup "pre-seed" OR "seed round" when:2d', "en-IN", "IN", "en"),
]

_BAD_COMPANY = {"has", "have", "had", "he", "she", "who", "now", "it", "its", "this", "that", "how", "new", "old"}
_PROMO_RX = re.compile(r"\b(webinar|podcast|newsletter|sponsored|week in review|top \d+|roundup|this week|weekly|funding (report|tracker|recap)|"
                       r"term loan|loans?|bonds?|ncds?|debentures?|microfinance|nbfc|working capital|credit facility|debt financing|"
                       r"mutual fund|stake sale|buyout|secondary sale)\b", re.I)


def _feed_events(http: Http, fx: dict, feeds: list[tuple[str, str, str]]) -> tuple[list[FundingEvent], dict]:
    events: list[FundingEvent] = []
    health: dict = {}
    blocked = 0  # Google News refusals in a row
    for name, url, hint0 in feeds:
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
            gn = "news.google.com" in url
            n = 0
            for e in parsed.entries:
                try:
                    title = html_to_text(e.get("title", ""))
                    src = name
                    if gn and " - " in title:
                        title, src = title.rsplit(" - ", 1)
                    if _PROMO_RX.search(title):
                        continue
                    summary = "" if gn else html_to_text(e.get("summary", ""), 600)
                    info = parse_funding_headline(title, summary, fx)
                    if not info or info["company"].lower() in _BAD_COMPANY or re.search(
                            r"\b(mining|gold|copper|lithium|oil|refiner\w*|pharma|lifesciences|steel|cement|bank)\b", info["company"], re.I):
                        continue
                    countries = detect_countries([title + " " + summary])
                    hint = hint0
                    if gn:
                        hint = "india" if (_INDIAN_OUTLETS.search(src) or hint0 == "india") else "global"
                    if re.search(r"\bindia|bharat|bengaluru|bangalore", title, re.I):
                        hint = "india"
                    region = region_of(countries) or (hint if hint != "global" else "")
                    if hint == "india" and not countries:
                        region = "india"
                    ev = FundingEvent(
                        company=info["company"], headline=title, url=e.get("link", ""), source=src,
                        published_at=iso(parse_time(e.get("published") or e.get("updated"))),
                        status=info["status"], round=info["round"], amount_text=info["amount_text"],
                        amount_usd=info["amount_usd"], investors=info["investors"],
                        country=countries[0] if countries else ("IN" if region == "india" else ""),
                        region=region or "global", summary=summary, sectors=info["sectors"], is_tech=info["is_tech"],
                        headcount=info["headcount"], headcount_source="news" if info["headcount"] else "")
                    ev.company_key = company_key(ev.company)
                    ev.id = stable_id("funding", ev.company_key, ev.round or ev.amount_text or ev.status)
                    events.append(ev)
                    n += 1
                except Exception:  # noqa: BLE001
                    continue
            health[name] = f"ok ({n} rounds / {len(parsed.entries)} items)"
        except Exception as exc:  # noqa: BLE001
            health[name] = f"error: {str(exc)[:120]}"
    return events, health


def funding_feeds_more(http: Http, fx: dict):
    feeds = list(EXTRA_FEEDS)
    for q, hl, gl, lang in EXTRA_GN:
        feeds.append((f"Google News+ ({gl}): {q.split(' when:')[0][:60]}", _GN.format(q=quote_plus(q), hl=hl, gl=gl, lang=lang),
                      {"US": "global", "GB": "uk", "IN": "india"}[gl]))
    events, health = _feed_events(http, fx, feeds)
    seen: set[str] = set()
    uniq = []
    for e in events:  # same round covered by several outlets: keep the first
        if e.id not in seen:
            seen.add(e.id)
            uniq.append(e)
    return uniq, health


# ================================================================ SEC EDGAR Form D

_SEC_UA = {"User-Agent": os.environ.get("SEC_USER_AGENT") or "JobRadar/1.0 personal research tool"}
_MAX_FILINGS = 80
_DAYS = 4
_US_STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK "
                 "OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())
# industry groups worth keeping (technology / health-tech); "Other" kept only when the name looks like a tech company
_KEEP_INDUSTRY = re.compile(r"^(computers|other technology|telecommunications|biotechnology|other health ?care|"
                            r"health ?insurance|pharmaceuticals|other)$", re.I)
_SKIP_NAME = re.compile(
    r"\b(fund|funds|fund [ivx]+|lp\b|l\.p\.|partners|partnership|trust|reit|realty|real estate|properties|property|holdings? (i|ii|iii)\b|"
    r"capital (i|ii|iii|iv|v)\b|investors?|investments?|opportunit\w*|spv|feeder|master|mortgage|lending|credit|income|equity|"
    r"acquisition|bancorp|bank|insurance|energy|oil|gas|petroleum|resources|mining|gold|royalt\w+|farms?|land|apartments?|"
    r"housing|residential|hotel|storage|series [a-z0-9]+ (llc|lp)|a series of|portfolio|growth fund|venture(s)? (fund|partners)|"
    r"series \d+|co-?invest\w*|offshore|onshore|private equity|etf|bitcoin|crypto mining)\b", re.I)
_PERSON_REL = re.compile(r"executive officer|director|promoter", re.I)
_SKIP_PERSON_NAME = re.compile(r"\b(llc|inc|lp|ltd|capital|partners|trust|holdings|management|fund)\b", re.I)
_TECH_NAME = re.compile(r"\b(ai|labs?|tech\w*|soft\w*|systems?|data|cloud|cyber\w*|robot\w*|networks?|digital|analytics|bio\w*|"
                        r"therapeutics|health|medical|genomics|semiconductor|quantum|app|apps|io|dev\w*|platform|intelligence|"
                        r"compute|automation|security|pay|fintech|saas|ml|neural|vision|sensor\w*)\b", re.I)


def _money(v: float | None) -> str:
    if v is None:
        return "?"
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if v >= div:
            s = f"{v / div:.1f}".rstrip("0").rstrip(".")
            return f"${s}{suf}"
    return f"${v:,.0f}"


def _num(txt: str | None) -> float | None:
    try:
        return float((txt or "").replace(",", "").strip())
    except ValueError:
        return None


def _t(node, path: str) -> str:
    x = node.find(path) if node is not None else None
    return (x.text or "").strip() if x is not None and x.text else ""


def _quarter_dir(d: datetime) -> str:
    return f"{d.year}/QTR{(d.month - 1) // 3 + 1}"


def _daily_index(http: Http, day: datetime) -> list[tuple[str, str, str, str]]:
    """Return [(issuer, cik, accession, day)] for Form D (not D/A) filings of one day."""
    url = f"https://www.sec.gov/Archives/edgar/daily-index/{_quarter_dir(day)}/form.{day:%Y%m%d}.idx"
    resp = http.get(url, headers=_SEC_UA, retries=1, timeout=(8, 30))
    if resp.status_code in (401, 403, 429):
        raise RuntimeError(f"SEC HTTP {resp.status_code} (check SEC_USER_AGENT)")
    if resp.status_code != 200:
        return []  # no index for this day (holiday, or not published yet)
    out = []
    for line in resp.text.splitlines():
        if not line.startswith("D "):
            continue
        m = re.match(r"^D\s+(.+?)\s{2,}(\d+)\s+(\d{8})\s+(edgar/data/\d+/([\d-]+)\.txt)", line)
        if m:
            out.append((m.group(1).strip(), m.group(2), m.group(5), m.group(3)))
    return out


def _parse_form_d(xml_text: str, cik: str, acc: str, filed: str, fx: dict) -> FundingEvent | None:
    root = ET.fromstring(xml_text)
    issuer = root.find("primaryIssuer")
    name = _t(issuer, "entityName")
    offering = root.find("offeringData")
    if not name or offering is None:
        return None
    industry = _t(offering, "industryGroup/industryGroupType")
    ind_head = industry.split(":")[0].strip()
    if not _KEEP_INDUSTRY.match(ind_head):
        return None
    if _t(offering, "investmentFundInfo/investmentFundType") or any(
            i.text and i.text.startswith("3C") for i in offering.findall("federalExemptionsExclusions/item")):
        return None  # pooled investment vehicle (Investment Company Act 3(c) exclusion)
    if ind_head.lower() == "other" and not _TECH_NAME.search(name):
        return None
    sold = _num(_t(offering, "offeringSalesAmounts/totalAmountSold"))
    offered = _num(_t(offering, "offeringSalesAmounts/totalOfferingAmount"))
    amount = sold if sold else offered
    state = _t(issuer, "issuerAddress/stateOrCountry")
    desc = _t(issuer, "issuerAddress/stateOrCountryDescription")
    if state in _US_STATES:
        country, region = "US", "us"
    else:
        cs = detect_countries([desc])
        country = cs[0] if cs else ""
        region = region_of(cs) or "global"
    founders = []
    for p in root.findall("relatedPersonsList/relatedPersonInfo"):
        rels = [r.text or "" for r in p.findall("relatedPersonRelationshipList/relationship")]
        if not any(_PERSON_REL.search(r) for r in rels):
            continue
        pn = p.find("relatedPersonName")
        full = " ".join(x for x in (_t(pn, "firstName"), _t(pn, "lastName")) if x)
        if not full or _SKIP_PERSON_NAME.search(full):
            continue
        title = _t(p, "relationshipClarification") or ", ".join(rels)
        founders.append({"name": full, "title": title[:60], "source": "SEC Form D"})
    sold_txt = f"{_money(sold)} sold of {_money(offered)} offered" if offered else f"{_money(sold)} sold"
    headline = f"{name} filed Form D: {sold_txt}"
    blob = f"{name} {industry}"
    sectors = [n for n, rx in SECTORS if rx.search(blob)]
    if ind_head.lower() in ("biotechnology", "pharmaceuticals", "other health care", "health insurance") and "health" not in sectors:
        sectors.append("health")
    ev = FundingEvent(
        company=re.sub(r",?\s+(inc\.?|corp\.?|corporation|ltd\.?|limited|llc|l\.l\.c\.|pbc)$", "", name, flags=re.I).strip() or name,
        headline=headline,
        url=f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{acc}-index.htm",
        source="SEC Form D", published_at=iso(parse_time(f"{filed[:4]}-{filed[4:6]}-{filed[6:]}")),
        status="filing", round="", amount_text=_money(amount) if amount else "", amount_usd=amount or None,
        country=country, region=region, summary=f"{industry}; {desc.title()}".strip("; "), sectors=sectors,
        is_tech=bool(ind_head.lower() in ("computers", "other technology", "telecommunications", "biotechnology")
                     or TECH_RX.search(blob) or re.search(r"\b(ai|labs?|tech\w*|soft\w*|data|cloud|cyber\w*|robot\w*|quantum|bio\w*)\b", name, re.I)),
        founders=founders[:8])
    ev.extra = {"accession": acc, "industry": industry, "year_of_inc": _t(issuer, "yearOfInc/value"),
                "total_offered_usd": offered, "total_sold_usd": sold}
    ev.company_key = company_key(ev.company)
    ev.id = stable_id("funding", ev.company_key, "filing")
    return ev


def sec_form_d(http: Http, fx: dict):
    now = datetime.now(timezone.utc)
    cands: list[tuple[str, str, str, str]] = []
    health: dict = {}
    for back in range(0, _DAYS + 1):
        day = now - timedelta(days=back)
        if day.weekday() >= 5:
            continue
        try:
            cands += _daily_index(http, day)
        except Exception as exc:  # noqa: BLE001
            health[f"index {day:%Y-%m-%d}"] = f"error: {str(exc)[:80]}"
    total = len(cands)
    cands = [c for c in cands if not _SKIP_NAME.search(c[0])]
    # prefer corporate-looking names (Inc / Corp / Ltd / tech words) so the 80-filing cap is spent on startups
    cands.sort(key=lambda c: (0 if re.search(r"\b(inc|corp|corporation|ltd|limited|pbc)\b\.?", c[0], re.I) else 1,
                              0 if _TECH_NAME.search(c[0]) else 1))
    cands = cands[:_MAX_FILINGS]
    events: list[FundingEvent] = []
    blocked = 0
    for issuer, cik, acc, filed in cands:
        try:
            url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/primary_doc.xml"
            resp = http.get(url, headers=_SEC_UA, retries=1, timeout=(8, 25))
            if resp.status_code in (403, 429):
                blocked += 1
                if blocked >= 3:
                    health["primary_doc"] = f"HTTP {resp.status_code} (blocked; set SEC_USER_AGENT)"
                    break
                continue
            if resp.status_code != 200:
                continue
            ev = _parse_form_d(resp.text, cik, acc, filed, fx)
            if ev:
                events.append(ev)
        except Exception:  # noqa: BLE001
            continue
    best: dict[str, FundingEvent] = {}
    for ev in events:  # several Form Ds for one issuer: keep the largest
        cur = best.get(ev.id)
        if cur is None or (ev.amount_usd or 0) > (cur.amount_usd or 0):
            best[ev.id] = ev
    events = list(best.values())
    health["SEC Form D"] = f"ok ({len(events)} kept / {len(cands)} fetched / {total} D filings in {_DAYS}d)"
    return events, health


SOURCES = [
    Source(key="funding", name="Funding feeds (more)", kind="funding", fn=funding_feeds_more),
    # sec.gov answers 403 unless the User-Agent names a contact address, so this one runs only when you provide one
    Source(key="sec_form_d", name="SEC Form D", kind="funding", fn=sec_form_d, optional_env=("SEC_USER_AGENT",)),
]
