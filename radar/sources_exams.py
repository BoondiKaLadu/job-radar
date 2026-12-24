"""Hiring exams, hiring challenges and fresher programmes (events only).

Two Sources, both free and keyless:
  exam_news  Google News RSS over entity-specific queries; keeps only headlines announcing an OPEN / UPCOMING exam,
             drive, challenge or programme for freshers (registration open, notification, last date, schedule).
  contests   Public contest / challenge APIs: CodeChef, AtCoder, HackerEarth, Devfolio, Unstop competitions.
             (LeetCode GraphQL and HackerRank /rest are disallowed by those sites' robots.txt, so they are not used.)

Every fetcher is defensive: one malformed record never aborts a source.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus

import feedparser

from .http import Http
from .models import Event
from .util import html_to_text, iso, parse_time, stable_id, to_int

log = logging.getLogger("radar.sources_exams")

_GN = "https://news.google.com/rss/search?q={q}&hl={hl}&gl={gl}&ceid={gl}:{lang}"

# ===================================================================== A. exam / drive announcement monitor
# (query, edition) -- quoted phrases keep Google News on topic; "when:60d" bounds age.
# {y} = the recruitment year (both years in Nov-Dec, when next year's notifications start), {b} = the batch being hired,
# {g} = the next GATE; filled in by news_queries() so the monitor never needs a yearly edit.
_NEWS_TEMPLATES: list[tuple[str, str]] = [
    ('"off campus drive" {b} batch freshers apply', "IN"),
    ('"off campus" {y} batch freshers registration open', "IN"),
    ("TCS NQT {b} registration", "IN"),
    ("TCS CodeVita season {b}", "IN"),
    ("Wipro Elite NTH {b}", "IN"),
    ("Infosys HackWithInfy {b}", "IN"),
    ("Infosys off campus {b} batch", "IN"),
    ("Cognizant GenC {b}", "IN"),
    ("Accenture off campus {b} freshers", "IN"),
    ("Capgemini exceller {b} freshers", "IN"),
    ("HCLTech OR LTIMindtree OR \"Tech Mahindra\" freshers {b} hiring drive apply", "IN"),
    ("Zoho OR Deloitte OR IBM freshers {b} hiring apply", "IN"),
    ("recruitment through GATE {g} PSU executive trainee", "IN"),
    ("NTPC OR ONGC OR IOCL OR \"Power Grid\" OR BHEL engineer trainee recruitment {y} GATE", "IN"),
    ("DRDO OR ISRO OR BARC OR HAL OR BEL engineer recruitment {y} apply online", "IN"),
    ("DRDO CEPTAM {y} notification", "IN"),
    ("ISRO recruitment {y} scientist engineer notification", "IN"),
    ("BARC OCES DGFS {y} apply", "IN"),
    ("IBPS SO IT officer {y} notification", "IN"),
    ("SBI OR RBI OR SEBI OR NABARD specialist IT officer recruitment {y} apply", "IN"),
    ("UPSC ESE OR \"CDAC\" OR NIELIT recruitment {y} apply", "IN"),
    ("Flipkart GRiD {y} registration", "IN"),
    ("Amazon ML Challenge {y} registration", "IN"),
    ("Google university graduate software engineer {b} India", "IN"),
    ("Amazon ML Summer School registration", "IN"),
    ("Microsoft Explore internship {b} applications", "US"),
    ("\"new grad\" OR \"university graduate\" hiring challenge {b} registration open", "US"),
    ("campus hiring challenge registration open students", "IN"),
]


def news_queries(now: datetime | None = None) -> list[tuple[str, str]]:
    now = now or datetime.now(timezone.utc)
    y = f"{now.year} OR {now.year + 1}" if now.month >= 11 else str(now.year)
    b = now.year + (1 if now.month >= 7 else 0)  # campus season for next summer's graduates starts in July
    g = now.year + (1 if now.month >= 9 else 0)  # GATE is held in February; its registration opens in August-September
    return [(q.format(y=y, b=b, g=g), gl) for q, gl in _NEWS_TEMPLATES]


# entity regex -> (organizer, organizer_type, region, priority, reason)
_ENTITIES: list[tuple[re.Pattern, tuple[str, str, str, str, str]]] = [(re.compile(p, re.I), v) for p, v in [
    (r"\bTCS\b|\bNQT\b|CodeVita", ("TCS", "mass-recruiter", "india", "P1", "Direct fresher hiring route at a mass recruiter")),
    (r"\bInfosys\b|HackWithInfy", ("Infosys", "mass-recruiter", "india", "P1", "Direct fresher hiring route at a mass recruiter")),
    (r"\bWipro\b", ("Wipro", "mass-recruiter", "india", "P1", "Direct fresher hiring route at a mass recruiter")),
    (r"\bCognizant\b|\bGenC\b", ("Cognizant", "mass-recruiter", "india", "P1", "Direct fresher hiring route at a mass recruiter")),
    (r"\bAccenture\b", ("Accenture", "mass-recruiter", "india", "P1", "Direct fresher hiring route at a mass recruiter")),
    (r"\bCapgemini\b", ("Capgemini", "mass-recruiter", "india", "P1", "Direct fresher hiring route at a mass recruiter")),
    (r"\bHCL ?Tech|\bHCL\b", ("HCLTech", "mass-recruiter", "india", "P1", "Direct fresher hiring route at a mass recruiter")),
    (r"LTIMindtree|Tech Mahindra|\bZoho\b|\bDeloitte\b|\bIBM\b|\bMphasis\b|\bHexaware\b|\bPersistent\b",
     ("", "mass-recruiter", "india", "P1", "Direct fresher hiring route at a large IT employer")),
    (r"Flipkart|\bAmazon\b|\bMyntra\b|\bMeesho\b|\bWalmart\b|\bAdobe\b|\bUber\b|\bSwiggy\b|\bZomato\b|\bPhonePe\b|\bRazorpay\b",
     ("", "indian-unicorn", "india", "P1", "Engineering challenge / hiring route at a large product company")),
    (r"\bGoogle\b|\bMicrosoft\b|\bMeta\b|\bApple\b|\bNVIDIA\b|\bIntel\b", ("", "big-tech", "global", "P1", "Big-tech student programme or challenge")),
    (r"OpenAI|Anthropic|DeepMind", ("", "ai-lab", "global", "P1", "AI-lab programme for early-career researchers/engineers")),
    (r"Jane Street|Optiver|\bIMC\b|Citadel|D\.? ?E\.? Shaw|Two Sigma|Hudson River|\bSIG\b|Jump Trading", ("", "quant", "global", "P1", "Quant firm recruiting contest")),
    (r"\bNTPC\b|\bONGC\b|\bIOCL\b|\bGAIL\b|\bBHEL\b|Power ?Grid|\bPGCIL\b|\bNPCIL\b|\bSAIL\b|Coal India|\bNHPC\b|\bBEL\b|\bHAL\b|\bECIL\b|\bBPCL\b|\bHPCL\b|Oil India|\bNMDC\b|\bNALCO\b|\bNFL\b|\bAAI\b|\bRINL\b|\bIREL\b|\bNLC\b|\bSJVN\b|\bTHDC\b|\bMECL\b|\bKRIBHCO\b",
     ("", "gov", "india", "P2", "PSU engineer-trainee recruitment (graduate engineers, no experience needed)")),
    (r"\bDRDO\b|\bISRO\b|\bBARC\b|\bCSIR\b|\bNIC\b|\bNIELIT\b|C-?DAC", ("", "gov", "india", "P2", "Defence / space / government tech recruitment")),
    (r"\bUPSC\b|\bESE\b", ("UPSC", "gov", "india", "P2", "Central government engineering services")),
    (r"\bRBI\b|\bSEBI\b|\bNABARD\b", ("", "bank", "india", "P2", "Regulator specialist / Grade-A hiring")),
    (r"\bGATE\b", ("GATE", "gov", "india", "P2", "GATE score feeds PSU, IIT and IISc routes")),
    (r"\bIBPS\b", ("IBPS", "bank", "india", "P3", "IBPS specialist-officer (IT) recruitment: no experience needed for Scale I")),
]]

_ORG_NAMES = ("Flipkart", "Amazon", "Myntra", "Meesho", "Walmart", "Adobe", "Uber", "Swiggy", "Zomato", "PhonePe", "Razorpay", "Google", "Microsoft",
              "Meta", "Apple", "NVIDIA", "Intel", "OpenAI", "Anthropic", "DeepMind", "Jane Street", "Optiver", "IMC", "Citadel", "Two Sigma",
              "Zoho", "Deloitte", "IBM", "Mphasis", "Hexaware", "Persistent", "LTIMindtree", "Tech Mahindra", "NTPC", "ONGC", "IOCL", "GAIL",
              "BHEL", "NPCIL", "SAIL", "NHPC", "BEL", "HAL", "ECIL", "BPCL", "HPCL", "DRDO", "ISRO", "BARC", "CSIR", "NIELIT", "RBI", "SEBI",
              "NABARD", "IBPS", "SBI", "UPSC", "C-DAC", "CDAC", "Power Grid", "Coal India", "Oil India", "Bank of Baroda", "Bank of India", "Union Bank",
              "Indian Bank", "Canara Bank", "Punjab and Sind Bank", "HCLTech", "Accenture", "Capgemini", "Cognizant", "Infosys", "Wipro", "TCS")

# a headline must announce something that can still be acted on
_OPEN_RX = re.compile(
    r"\b(apply|applications?|apply online|registrations?|register|registered|notification|notified|invit\w+|last date|opens?|opened|begins?|"
    r"started|starts|launch\w*|announce\w*|schedule|calendar|vacanc\w+|recruitment|hiring|drive|programme|program|challenge|"
    r"internship|trainee|ends today|extended|window)\b", re.I)
# results, admit cards, gossip, evergreen explainers
_DROP_RX = re.compile(
    r"\b(result|results|admit card|hall ticket|call letter|cut-?\s?off|answer key|response sheet|scorecard|score card|merit list|reserve list|"
    r"provisional allotment|allotment|selection list|shortlist\w*|final list|salary|salaries|interview experience|interview questions|"
    r"syllabus|research intern\w*|first-year|sophomore|freshman|previous year|pyq|mock test|how to|guide|tips|resume|top \d+|best|trends|outlook|safe score|marks|rank list|"
    r"correction window|skill test|trade test|city intimation|exam city|revised|re-?exam|postponed|cancel\w*|scam|fake|layoffs?|"
    r"stock|share price|shares|market|revenue|earnings|profit|lawsuit|fined|probe|cutoff|explainer|top companies|companies hiring|jobs at|times-\d|phd|ph\.d|chief|general manager|deputy|senior|experienced|horticulture|agricultur\w+|law officer|hr officer|rajbhasha|fire|sbi|state bank|bank of|union bank|indian bank|canara|punjab and sind|bank so|psb|uco bank|central bank)\b", re.I)
# jobs a fresh engineering graduate cannot / will not use
_NON_GRAD_RX = re.compile(r"\b(technician|constable|clerk|driver|iti|10th|12th|matric|class (?:10|12)|steno\w*|peon|havildar|tradesman|"
                          r"nurse|teacher|medical officer|pharmacist|agniveer|cds|nda|capf|civil services|sub[- ]inspector|loco|railway|rrb|mba|neet|clat|jee|wbjee|"
                          r"cutoff|admission|b-schools?|cat )\b", re.I)
_YEAR_RX = re.compile(r"\b(20[1-9]\d)(?:-(\d\d))?\b")  # "2026" or "2026-27"; 2000-2009 are vacancy counts
_FRESHER_RX = re.compile(r"exam|posts|vacanc\w+|recruitment|hiring|internship|competition|challenge|fresher|graduate|trainee|entry[- ]level|batch|campus|intern|student|apprentice|engineer|scientist|officer|executive|"
                         r"developer|analyst|associate|NQT|GenC|CodeVita|HackWithInfy|GRiD|ML Challenge|Summer School|STEP|Explore|GATE|NTH|exceller", re.I)
_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"
_LASTDATE_RX = re.compile(
    rf"(?:last date(?: to apply| for application)?|till|until|by|ends?(?: on)?|closes?(?: on)?|deadline(?: is)?|extended (?:till|to|until))[:\s-]*"
    rf"(?:is |on )?(?P<d>(?:\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTHS})[a-z]*\.?(?:,?\s+20\d\d)?)|(?:(?:{_MONTHS})[a-z]*\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+20\d\d)?))",
    re.I)
_OPENNOW_RX = re.compile(r"apply online|apply now|apply (?:by|from|before|till)|registrations? (?:open|begin|start|are open|is open|now open)|applications? (?:open|invited|begin|start)|"
                         r"notification (?:out|released)|\bout\b.*\bapply|last date|ends today|opens? (?:for|applications)|now open|are open|invited", re.I)


def _clean_title(title: str) -> tuple[str, str]:
    title = html_to_text(title)
    pub = ""
    if " - " in title:
        title, pub = title.rsplit(" - ", 1)
    title = re.sub(r"\s+", " ", title).strip(" -|:")
    return title, pub.strip()


def _entity(title: str) -> tuple[str, str, str, str, str] | None:
    for rx, (org, otype, region, prio, why) in _ENTITIES:
        m = rx.search(title)
        if m:
            if org == "GATE":
                m2 = re.match(r"^([A-Z][\w&.\-]+(?: [A-Z][\w&.\-]+)?)\s+(?:Executive|Engineer|Trainee|Recruitment|Notification|Probationary|AEE|Junior)", title)
                if m2 and m2.group(1).upper() != "GATE":
                    org = m2.group(1)
            if not org:
                named = next((n for n in _ORG_NAMES if re.search(rf"\b{re.escape(n)}\b", title, re.I)), "")
                org = named or m.group(0).strip()
            return org, otype, region, prio, why
    return None


def _parse_last_date(text: str, pub: datetime | None) -> str | None:
    rel = re.search(r"(?:ends|closes|last date|deadline)(?: is| for)?\s+(today|tomorrow)|(today|tomorrow) is the last", text, re.I)
    if rel and pub:
        word = (rel.group(1) or rel.group(2)).lower()
        return iso(pub.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1 if word == "tomorrow" else 0))
    m = _LASTDATE_RX.search(text)
    if not m:
        return None
    raw = re.sub(r"(\d)(st|nd|rd|th)", r"\1", m.group("d"), flags=re.I).replace("Sept", "Sep").replace(",", " ").replace(".", " ")
    raw = re.sub(r"\s+", " ", raw).strip()
    ref = pub or datetime.now(timezone.utc)
    if not re.search(r"20\d\d", raw):
        raw += f" {ref.year}"
    dt = None
    for fmt in ("%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y"):
        try:
            dt = datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
            break
        except ValueError:
            continue
    if dt is None:
        return None
    if dt < ref - timedelta(days=45):  # no year given and already long past -> it meant next year
        dt = dt.replace(year=dt.year + 1)
    return iso(dt)


def _outdated(title: str, now: datetime) -> bool:
    """Every year named in the headline is past. Until March last year's recruitment cycle still counts as current."""
    years = [max(int(m.group(1)), 2000 + int(m.group(2)) if m.group(2) else 0) for m in _YEAR_RX.finditer(title)]
    return bool(years) and max(years) < now.year - (1 if now.month <= 3 else 0)


def classify_headline(title: str, query: str = "", now: datetime | None = None) -> dict | None:
    """Return Event fields for a headline announcing an open/upcoming fresher exam, drive or programme; else None."""
    if not title or len(title) < 15:
        return None
    if _DROP_RX.search(title):
        # salary pages for an open notification are still announcements
        if not (re.search(r"\b(salary|salaries)\b", title, re.I) and re.search(r"notification|apply online|recruitment", title, re.I)
                and not re.search(r"\b(result|admit card|cut-?\s?off|interview|expected)\b", title, re.I)
                and len(_DROP_RX.findall(title)) == 1):
            return None
    if _NON_GRAD_RX.search(title) and not re.search(r"\bgraduates?\b", title, re.I):
        return None
    if _outdated(title, now or datetime.now(timezone.utc)):
        return None  # old-year item
    if not _OPEN_RX.search(title):
        return None
    ent = _entity(title)
    generic = False
    if ent is None:
        # generic drive headlines ("XYZ off-campus drive 2027 for freshers") need an explicit fresher / drive signal
        if not (re.search(r"off[- ]campus|walk-?in|hiring drive|hiring challenge|campus hiring", title, re.I)
                and re.search(r"fresher|graduate|batch|20\d\d|trainee|engineer", title, re.I)):
            return None
        generic = True
        m = re.match(r"^([A-Z][\w&.\-]+(?: [A-Z][\w&.\-]+){0,2}) (?:off[- ]campus|hiring|recruitment|campus|walk)", title)
        ent = (m.group(1) if m else "", "mass-recruiter", "india", "P2", "Off-campus fresher drive")
    if not _FRESHER_RX.search(title) and not generic:
        return None
    org, otype, region, prio, why = ent
    # US-edition global programmes: keep the programme-style items only
    if otype in ("big-tech", "ai-lab", "quant") and not re.search(
            r"intern|step|explore|new grad|graduate|fellow|resident|scholar|student|challenge|summer|apprentice|early[- ]career|apply|applications|program", title, re.I):
        return None
    if otype in ("big-tech", "ai-lab", "quant"):
        prio = "P2"  # internships often need current enrolment: lower than direct fresher exams
    status = "open" if _OPENNOW_RX.search(title) else "announced"
    return {"organizer": org, "organizer_type": otype, "region": region, "priority": prio, "priority_reason": why,
            "status": status, "generic": generic}


def _jaccard(a: set, b: set) -> float:
    return len(a & b) / max(1, len(a | b))


_STOP = {"the", "for", "and", "out", "at", "of", "to", "in", "on", "a", "an", "check", "apply", "online", "posts", "post", "is", "are", "with"}


def _tokens(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if w not in _STOP and len(w) > 1}


def exam_news(http: Http, per_query: int = 25, return_dropped: bool = False):
    """Headlines -> Events for open/upcoming fresher exams, drives, challenges and programmes."""
    kept: list[tuple[Event, set]] = []
    dropped: list[str] = []
    seen_links: set[str] = set()
    now = datetime.now(timezone.utc)
    blocked = 0
    for query, gl in news_queries(now):
        hl, lang = ("en-IN", "en") if gl == "IN" else ("en-US", "en")
        url = _GN.format(q=quote_plus(query + " when:60d"), hl=hl, gl=gl, lang=lang)
        try:
            resp = http.get(url, timeout=(8, 30), retries=1)
            blocked = blocked + 1 if resp.status_code in (429, 503) else 0
            if resp.status_code != 200:
                log.warning("exam_news %s: HTTP %s", query, resp.status_code)
                if blocked >= 2:
                    log.warning("Google News is blocking this runner: skipping the remaining queries")
                    break
                continue
            entries = feedparser.parse(resp.content).entries[:per_query]
        except Exception as exc:  # noqa: BLE001
            log.warning("exam_news %s failed: %s", query, exc)
            continue
        for e in entries:
            try:
                title, publisher = _clean_title(e.get("title", ""))
                link = e.get("link", "")
                if not link or link in seen_links:
                    continue
                seen_links.add(link)
                info = classify_headline(title, query)
                if not info:
                    dropped.append(title)
                    continue
                pub = parse_time(e.get("published"))
                if pub and (now - pub).days > 75:
                    dropped.append(title + "  [stale]")
                    continue
                if pub and (now - pub).days > 40 and not _parse_last_date(title, pub):
                    dropped.append(title + "  [stale: old and no deadline]")
                    continue
                toks = _tokens(title)
                nums = {w for w in toks if w.isdigit() and not w.startswith("20")}
                if any(info["organizer"] == o.organizer and (_jaccard(toks, t) >= 0.4 or (nums and nums & {w for w in t if w.isdigit() and not w.startswith("20")}))
                       for o, t in kept):
                    continue  # same story from another outlet
                close = _parse_last_date(title, pub)
                if info["status"] == "open" and not close and pub and (now - pub).days > 21:
                    dropped.append(title + "  [stale: open item older than 3 weeks, no deadline]")
                    continue
                if close and close < iso(now - timedelta(days=1)):
                    dropped.append(title + "  [closed]")
                    continue
                ev = Event(kind="exam", name=title, url=link, source="news", id=stable_id("news", info["organizer"], title),
                           organizer=info["organizer"], organizer_type=info["organizer_type"], category="general",
                           mode="online", region=info["region"], status=info["status"],
                           registration_close=close, priority=info["priority"],
                           priority_reason=info["priority_reason"] + " (from a news headline: verify on the official site)",
                           graduate_ok="depends", first_seen=iso(pub) or "")
                if re.search(r"\b(PPI|pre-placement|job offer|direct hiring|offer letter)\b", title, re.I):
                    ev.job_outcome = "job-offer-or-PPI"
                elif info["organizer_type"] in ("mass-recruiter", "indian-unicorn", "bank", "gov"):
                    ev.job_outcome = "job-offer" if re.search(r"recruitment|hiring|trainee|vacanc", title, re.I) else ""
                ev.extra.update({"publisher": publisher, "published": iso(pub), "news_query": query})
                kept.append((ev, toks))
            except Exception:  # noqa: BLE001
                log.debug("exam_news: bad entry", exc_info=True)
    events = [ev for ev, _ in kept]
    return (events, dropped) if return_dropped else events


# ===================================================================== B. contests / challenges
_HIRING_RX = re.compile(r"\b(hiring|PPO|PPI|pre-?placement|internship|intern|job offer|jobs?|recruit\w*|placement|fast-?track|interview|"
                        r"career opportunit\w+|talent)\b", re.I)
_TECH_RX = re.compile(r"\b(coding|code|codeathon|programming|hackathon|developer|software|AI|ML|machine learning|data|dsa|algorithm|"
                      r"cyber|cloud|engineering|tech|app|web|robot\w*|quant|trading|kaggle|CTF|competitive)\b", re.I)
_BIG_RX = re.compile(r"\b(?:google|microsoft|amazon|meta|apple|nvidia|adobe|flipkart|walmart|goldman|j\.?p\.? ?morgan|morgan stanley|"
                     r"d\.? ?e\.? shaw|jane street|citadel|uber|intuit|paypal|visa|mastercard|barclays|american express|oracle|sap|"
                     r"cisco|intel|qualcomm|samsung|tcs|infosys|wipro|cognizant|accenture|capgemini|zomato|swiggy|phonepe|razorpay|"
                     r"atlassian|salesforce|servicenow|bosch|siemens|ibm|deloitte|pwc|ey|kpmg|mckinsey|bcg|dentsu|cepheid)\b", re.I)


def _prio(ev: Event, blob: str) -> None:
    hiring = bool(_HIRING_RX.search(blob))
    big = bool(_BIG_RX.search(blob))
    if hiring and big:
        ev.priority, ev.priority_reason, ev.job_outcome = "P1", "hiring-linked challenge run by a well-known employer", "interview-fast-track"
    elif hiring:
        ev.priority, ev.priority_reason, ev.job_outcome = "P2", "page mentions jobs / internships / PPOs for participants or winners", "recruiter-visibility"
    elif big:
        ev.priority, ev.priority_reason = "P2", "run or sponsored by a major company"
    elif ev.mode == "online":
        ev.priority, ev.priority_reason = "P3", "open online event"


def _epoch_iso(v) -> str | None:
    try:
        return iso(parse_time(int(v)))
    except Exception:  # noqa: BLE001
        return None


def _codechef(http: Http) -> list[Event]:
    d = http.get_json("https://www.codechef.com/api/list/contests/all?sort_by=START&sorting_order=asc&offset=0&mode=all")
    out = []
    for bucket, status in (("present_contests", "ongoing"), ("future_contests", "upcoming")):
        for c in d.get(bucket) or []:
            try:
                code = c.get("contest_code")
                ev = Event(kind="contest", name=c.get("contest_name", code), url=f"https://www.codechef.com/{code}", source="codechef",
                           organizer="CodeChef", organizer_type="platform", category="dev", mode="online", region="global",
                           start=iso(parse_time(c.get("contest_start_date_iso"))), end=iso(parse_time(c.get("contest_end_date_iso"))),
                           status=status, graduate_ok="yes", priority="P3",
                           priority_reason="rated contest: ratings are used by Indian product companies and startups to shortlist",
                           id=stable_id("codechef", c.get("contest_id") or code))
                out.append(ev)
            except Exception:  # noqa: BLE001
                continue
    return out


def _atcoder(http: Http) -> list[Event]:
    """Upcoming contests from atcoder.jp/contests (public page, allowed by robots.txt); kenkoooo's JSON lags and lists none ahead."""
    page = http.get_text("https://atcoder.jp/contests/?lang=en")
    i = page.find('id="contest-table-upcoming"')
    if i < 0:
        return []
    j = page.find('id="contest-table-recent"', i)
    seg = page[i:j if j > 0 else i + 20000]
    out = []
    for row in re.findall(r"<tr>(.*?)</tr>", seg, re.S):
        try:
            when = re.search(r"<time[^>]*>([^<]+)</time>", row)
            link = re.search(r'<a href="/contests/([\w\-]+)">([^<]+)</a>', row)
            dur = re.search(r'<td class="text-center">(\d{1,3}):(\d{2})</td>', row)
            if not (when and link):
                continue
            start = parse_time(when.group(1).replace(" ", "T", 1).replace("+0900", "+09:00"))
            end = start + timedelta(hours=int(dur.group(1)), minutes=int(dur.group(2))) if (start and dur) else None
            title = html_to_text(link.group(2))
            sponsored = not re.match(r"AtCoder (Beginner|Regular|Grand|Weekday|Weekly)", title)
            ev = Event(kind="contest", name=title, url=f"https://atcoder.jp/contests/{link.group(1)}", source="atcoder", organizer="AtCoder",
                       organizer_type="platform", category="dev", mode="online", region="global", start=iso(start), end=iso(end),
                       status="upcoming", graduate_ok="yes", priority="P3",
                       priority_reason="rated algorithm contest: strong ranks are visible to global quant / tech recruiters",
                       id=stable_id("atcoder", link.group(1)))
            if sponsored:
                ev.priority_reason = "sponsored / company contest: sponsors recruit from top finishers"
                ev.job_outcome = "recruiter-visibility"
            out.append(ev)
        except Exception:  # noqa: BLE001
            continue
    return out


def _hackerearth(http: Http) -> list[Event]:
    d = http.get_json("https://www.hackerearth.com/chrome-extension/events/")
    out = []
    for h in d.get("response") or []:
        try:
            status = (h.get("status") or "").upper()
            if status not in ("ONGOING", "UPCOMING"):
                continue
            title = h.get("title", "")
            blob = f"{title} {html_to_text(h.get('description'), 1200)}"
            ev = Event(kind="hackathon" if "hackathon" in (h.get("url") or "") else "contest", name=title, url=h.get("url", ""),
                       source="hackerearth", organizer="HackerEarth", organizer_type="platform", mode="online", region="global",
                       category="ai-ml" if re.search(r"\bAI\b|\bML\b|machine learning|agent", blob, re.I) else "dev",
                       start=iso(parse_time(h.get("start_utc_tz"))), end=iso(parse_time(h.get("end_utc_tz"))),
                       registration_close=iso(parse_time(h.get("end_utc_tz"))), status="open" if status == "ONGOING" else "upcoming",
                       graduate_ok="yes", id=stable_id("hackerearth", h.get("url") or title))
            ev.extra["challenge_type"] = h.get("challenge_type")
            _prio(ev, blob)
            if re.search(r"hiring|intern|recruit|\bjob", title, re.I):
                ev.kind = "exam"
                ev.job_outcome = ev.job_outcome or "interview-fast-track"
                ev.priority, ev.priority_reason = "P1", "hiring challenge: performance feeds the company's recruiting funnel"
            out.append(ev)
        except Exception:  # noqa: BLE001
            continue
    return out


def _devfolio(http: Http) -> list[Event]:
    d = http.post_json("https://api.devfolio.co/api/search/hackathons", json={"type": "application_open", "from": 0, "size": 40})
    out = []
    for hit in ((d.get("hits") or {}).get("hits") or []):
        try:
            s = hit.get("_source") or {}
            if s.get("private"):
                continue
            slug = s.get("slug")
            name = s.get("name") or slug
            sponsors = [sp.get("name") for tier in (s.get("sponsor_tiers") or []) for sp in (tier.get("sponsors") or []) if isinstance(sp, dict)]
            blob = " ".join([name or "", s.get("desc") or "", " ".join(x for x in sponsors if x)])
            online = bool(s.get("is_online"))
            ev = Event(kind="hackathon", name=name, url=f"https://{slug}.devfolio.co/", source="devfolio", organizer=s.get("hosted_by") or "Devfolio",
                       organizer_type="community", category="ai-ml" if re.search(r"\bAI\b|\bML\b|GenAI|LLM", blob) else "dev",
                       mode="online" if online else "offline", region="india" if s.get("country") == "India" else "global",
                       location=", ".join(x for x in (s.get("city"), s.get("state"), s.get("country")) if x) or ("Online" if online else ""),
                       start=iso(parse_time(s.get("starts_at"))), end=iso(parse_time(s.get("ends_at"))),
                       registration_close=iso(parse_time((s.get("hackathon_setting") or {}).get("reg_ends_at"))),
                       status="open", graduate_ok="unknown", participants=None, id=stable_id("devfolio", s.get("uuid") or slug))
            _prio(ev, blob)
            out.append(ev)
        except Exception:  # noqa: BLE001
            continue
    return out


_UNSTOP_GRAD_OK = {"fresher", "freshers", "experienced professionals", "everyone", "all"}  # exact Unstop eligibility names


def _unstop_competitions(http: Http, pages: int = 6) -> list[Event]:
    """Unstop 'competitions' (public API, allowed by robots.txt). Only technical or hiring-linked ones are kept:
    the feed is dominated by B-school and college-fest events a CS graduate has no use for."""
    out = []
    for page in range(1, pages + 1):
        data = http.get_json(f"https://unstop.com/api/public/opportunity/search-result?opportunity=competitions&per_page=50&page={page}&oppstatus=open")
        items = (data.get("data") or {}).get("data") or []
        for o in items:
            try:
                org = (o.get("organisation") or {}).get("name", "")
                details = html_to_text(o.get("details"), 3000)
                title = o.get("title", "")
                blob = " ".join([title, org, details])
                hiring = bool(re.search(r"\b(PPO|PPI|pre-?placement|hiring|job offer|internship (?:opportunit|offer)|recruit\w*|placement opportunit\w*|"
                                        r"interview (?:opportunit|call)s?|fast-?track)\b", details, re.I))
                # technical title (not the whole details blob, which is boilerplate-heavy)
                tag_txt = " ".join(str(t) for t in o.get("tags") or [] if isinstance(t, (str, int)))
                technical = bool(re.search(r"cod(e|ing)|hack|programming|\bAI\b|\bML\b|machine learning|\bdata\b|dsa|algorithm|cyber|\btech\b|"
                                           r"software|developer|\bapp\b|\bweb\b|quant|robot|cloud|engineer|CTF|kaggle", f"{title} {tag_txt}", re.I))
                if re.search(r"marketing|finance|management|case stud|essay|debate|quiz|english|speaking", title, re.I):
                    continue
                if not technical or not (hiring or _BIG_RX.search(title + ' ' + org)):
                    continue  # college-fest noise: keep technical events with a hiring signal or a well-known sponsor
                if o.get("type") == "quizzes" and not hiring:
                    continue
                rr = o.get("regnRequirements") or {}
                elig = [f.get("name") for f in o.get("filters") or [] if f.get("type") == "eligible"]
                ev = Event(kind="contest", name=title, url=o.get("seo_url") or f"https://unstop.com/{o.get('public_url', '')}", source="unstop",
                           organizer=org, organizer_type="platform", mode="online" if o.get("region") == "online" else "offline", region="india",
                           start=rr.get("start_regn_dt"), end=o.get("end_date"), registration_close=rr.get("end_regn_dt"), status="open",
                           participants=to_int(o.get("registerCount")), eligibility={"eligible": elig},
                           graduate_ok=("yes" if any((x or "").strip().lower() in _UNSTOP_GRAD_OK for x in elig)
                                        else "no" if any((x or "").strip() for x in elig) else "unknown"),
                           category="ai-ml" if re.search(r"\bAI\b|\bML\b|machine learning", blob) else "dev",
                           id=stable_id("unstop", o.get("id")))
                ev.extra["subtype"] = o.get("subtype")
                _prio(ev, blob if hiring else title + " " + org)
                if hiring and not ev.job_outcome:
                    ev.job_outcome = "recruiter-visibility"
                out.append(ev)
            except Exception:  # noqa: BLE001
                continue
        if len(items) < 50:
            break
    return out


def contests(http: Http) -> list[Event]:
    out: list[Event] = []
    for name, fn in (("codechef", _codechef), ("atcoder", _atcoder), ("hackerearth", _hackerearth),
                     ("devfolio", _devfolio), ("unstop", _unstop_competitions)):
        try:
            out.extend(fn(http))
        except Exception as exc:  # noqa: BLE001
            log.warning("contests/%s failed: %s", name, exc)
    return out


# ================================================================ REGISTRY
from .registry import Source  # noqa: E402  (bottom import: registry never imports this module at load time)

SOURCES = [
    Source("exam_news", "Exam & drive announcements (news)", "events", exam_news, mode="fast"),
    Source("contests", "Contests & hiring challenges", "events", contests, mode="fast"),
]
