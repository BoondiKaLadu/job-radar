"""What does the company itself ask for?

Lists and aggregators label roles "entry level" by guesswork. Of the best-ranked rows that rested only on such a label,
many turned out to ask for 1-5 years once the company's own posting was read. The link check (liveness.py) opens every
posting anyway; this module takes the description out of that same answer and lets the company's words decide:

  ok        the posting admits someone with no experience, or its own title says intern / graduate / junior
  no        it asks for experience (or a Master's/PhD): the job is dropped, and lists cannot bring it back
  unstated  read, and it says nothing about experience
  unread    nothing readable (bot wall, script-only page): a bare label then stays unconfirmed and ranks lower
"""
from __future__ import annotations

import json
import re
from html import unescape
from urllib.parse import urlsplit

from .classify import seniority_detail
from .util import html_to_text

# sources that relay other companies' postings: their "entry level" is an opinion, not a fact
RELAYS = {"gullyhire", "devsunite", "vansh", "zapply", "lampzi", "tivrin", "speedyapply", "simplify", "dreamwork", "fresherflow",
          "himalayas", "jobicy", "weworkremotely", "remotive", "remoteok", "workingnomads", "jobspresso", "nodesk",
          "realworkfromanywhere", "jobscollider", "arbeitnow", "adzuna", "jooble"}
PENALTY = {"unread": -10.0, "unstated": -4.0}  # score points for a role whose level only a relay vouches for
MIN_TEXT = 200

_LD_RX = re.compile(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", re.S | re.I)
_DROP_RX = re.compile(r"<(script|style|noscript|template|svg)\b.*?(</\1\s*>|\Z)", re.I | re.S)
# where the requirements start on a page without structured data, and where the page moves on to other jobs
_HEAD_RX = re.compile(r"(minimum|basic|required|key|desired|preferred)?\s*(qualifications?|requirements?)\b|what (you'?ll need|you need|you bring|we'?re looking for|"
                      r"we are looking for|we look for)|who you are|eligibility( criteria)?|experience required|skills required|must[- ]haves?", re.I)
_TAIL_RX = re.compile(r"\b(similar|related|recommended|more|other|latest|recent) (jobs|openings|positions|roles|opportunities|vacancies)\b|you (may|might) also like|"
                      r"people also viewed|jobs (like this|you might like|for you)", re.I)
# relay pages that retell the posting: their text can expose a wrong label but never proves a right one
_RETOLD = {"tivrin.com": ("full description", "still on the employer"), "devsunite.com": ("job description role overview", "apply for this")}
# relay pages that link the company's own posting openly (DevsUnite's robots.txt rules out following its apply links)
_LINKS_OUT = ("tivrin.com",)
_OUT_RX = re.compile(r'href="(https?://[^"\s<>]+)"', re.I)
_NOT_OUT_RX = re.compile(r"//(?:[\w-]+\.)*(tivrin\.com|apps\.apple\.com|play\.google\.com|google\.com(?!/about/careers)|linkedin\.com|facebook\.com|instagram\.com|"
                         r"twitter\.com|x\.com|youtube\.com|t\.me|whatsapp\.com|wa\.me|github\.com|schema\.org|gstatic\.com|googletagmanager\.com)\b", re.I)
# "We are seeking a highly skilled and experienced Linux engineer": no number, same message
_EXPERIENCED_RX = re.compile(
    r"\b(?:seeking|looking for|hiring|need|require|ideal candidate is|you are|join us as|for)\s+(?:an?|our next|the)?\s*"
    r"(?:(?:highly|very|skilled|talented|qualified|motivated|passionate|dynamic|proactive|dedicated|technically|strong|hands[- ]on|and|&)[\s,]+){0,6}"
    r"(?:experienced|seasoned|senior|veteran)\b", re.I)
_LEARNER_RX = re.compile(r"\b(freshers?|new grads?|recent graduates?|entry[- ]level|early[- ]career|0\s*(?:-|–|to)\s*\d+ years?|no (prior )?experience)\b", re.I)


def is_label_only(job: dict) -> bool:
    """The only sign that a beginner may apply is a relay's own label."""
    return job.get("source") in RELAYS and str(job.get("fresher_why") or "").startswith("source lists it")


# ------------------------------------------------------------- getting the text

def _join(*parts) -> str:
    return "\n".join(html_to_text(unescape(str(p)), 20000) for p in parts if p)


def api_text(url: str, data) -> str:
    """The description inside one posting's API answer (the hosts liveness.py asks)."""
    if not isinstance(data, dict):
        return ""
    if "boards-api.greenhouse.io" in url:
        return _join(data.get("content"))
    if "lever.co" in url:
        lists = " ".join(f"{li.get('text', '')}: {li.get('content', '')}" for li in data.get("lists") or [] if isinstance(li, dict))
        return _join(data.get("descriptionPlain") or data.get("description"), lists, data.get("additionalPlain"))
    if "ashbyhq.com" in url:
        return _join(((data.get("data") or {}).get("jobPosting") or {}).get("descriptionHtml"))
    if "myworkdayjobs.com" in url:
        return _join((data.get("jobPostingInfo") or {}).get("jobDescription"))
    if "smartrecruiters.com" in url:
        sec = (data.get("jobAd") or {}).get("sections") or {}
        return _join(*[(sec.get(k) or {}).get("text") for k in ("qualifications", "jobDescription", "additionalInformation")])
    if "workable.com" in url:
        return _join(data.get("requirements"), data.get("description"))
    if "dover.io" in url:
        return _join(data.get("user_provided_description"))
    if "oraclecloud.com" in url:
        it = (data.get("items") or [{}])[0]
        return _join(*[it.get(k) for k in ("ExternalQualificationsStr", "ExternalDescriptionStr", "ExternalResponsibilitiesStr")])
    if "amazon.jobs" in url:
        return _join("Basic qualifications: " + str(data.get("basic_qualifications") or ""), data.get("description"))
    if "/api/pcsx/" in url:
        return _join((data.get("data") or {}).get("jobDescription"))
    return ""


def _ld_posting(html: str) -> dict:
    for m in _LD_RX.finditer(html):
        raw = m.group(1).strip()
        for cand in (raw, unescape(raw)):
            try:
                d = json.loads(cand, strict=False)
            except ValueError:
                continue
            nodes = d if isinstance(d, list) else (d.get("@graph") or [d]) if isinstance(d, dict) else []
            for x in nodes:
                if isinstance(x, dict) and "JobPosting" in str(x.get("@type")):
                    return x
            break
    return {}


def page_text(host: str, html: str) -> tuple[str, bool]:
    """(requirements text, retold) of a posting page: its schema.org JobPosting, else the part that lists requirements."""
    ld = _ld_posting(html)
    if ld:
        exp = ld.get("experienceRequirements")
        months = exp.get("monthsOfExperience") if isinstance(exp, dict) else None
        try:
            stated = f"Experience required: {int(float(months)) // 12} years of experience." if months not in (None, "") else ""
        except (TypeError, ValueError):
            stated = ""
        if isinstance(exp, str):
            stated = f"Experience required: {exp}"
        return _join(stated, ld.get("qualifications") if isinstance(ld.get("qualifications"), str) else "", ld.get("description")), False
    text = html_to_text(_DROP_RX.sub(" ", html), 80000)
    low = text.lower()
    for site, (start, end) in _RETOLD.items():
        if host == site or host.endswith("." + site):
            a = low.find(start)
            b = low.find(end, a + 1) if a >= 0 else -1
            return (text[a:b if b > 0 else a + 5000] if a >= 0 else ""), True
    tail = _TAIL_RX.search(text, 1500)
    text = text[:tail.start()] if tail else text
    head = _HEAD_RX.search(text, min(400, len(text)))
    return (text[max(0, head.start() - 100): head.start() + 4000] if head else ""), False


def official_link(host: str, html: str) -> str:
    """The company's own posting that a relay page points to, "" when it does not say."""
    if not any(host == h or host.endswith("." + h) for h in _LINKS_OUT):
        return ""
    for m in _OUT_RX.finditer(html):
        u = unescape(m.group(1))
        if not _NOT_OUT_RX.search(u) and len(urlsplit(u).path) > 4:
            return u
    return ""


# ------------------------------------------------------------------- deciding

def judge(job: dict, text: str, retold: bool = False) -> dict:
    """The verdict on one job from its posting text. The aggregator's label plays no part in it."""
    text = (text or "").strip()
    if len(text) < MIN_TEXT:
        return {"status": "unread", "why": ""}
    sen, fit, exp, why = seniority_detail(job.get("title") or "", text, job.get("employment_type") or "", "")
    if fit >= 0.8:
        if retold and not re.search(r"title|intern", why):
            return {"status": "unread", "why": ""}
        return {"status": "ok", "why": why}
    if why == "Masters/PhD only":
        return {"status": "no", "why": why}
    if exp and exp[0] >= 1:
        return {"status": "no", "why": f"company asks for {exp[0]}+ year{'s' * (exp[0] > 1)}"}
    if sen in ("mid", "senior"):
        return {"status": "no", "why": "not an entry-level title"}
    if _EXPERIENCED_RX.search(text) and not _LEARNER_RX.search(text):
        return {"status": "no", "why": "company asks for an experienced hire"}
    return {"status": "unread" if retold else "unstated", "why": ""}


def apply_score(job: dict) -> None:
    """Rank a role whose level nobody but a relay vouches for below the confirmed ones. Safe to call repeatedly."""
    parts = dict(job.get("score_parts") or {})
    parts.pop("evidence", None)
    if is_label_only(job):
        pen = PENALTY.get((job.get("req") or {}).get("status") or "unread")
        if pen:
            parts["evidence"] = pen
    if parts:
        job["score_parts"], job["score"] = parts, round(sum(parts.values()), 1)
