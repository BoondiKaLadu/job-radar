"""AI + finance companies, anywhere in the world: the one group whose beginner jobs are listed even when the posting says
nothing about visas ("asymmetric bets").

A company belongs when one of these says so:
  1. data/aifin_companies.json   researched by hand, each with what it does and its job board where one was verified
  2. the YC dataset              finance industry or tag, and AI
  3. its own posting             one sentence about itself that names both sides ("the AI platform for lenders")
So a new company shows up without anybody adding it.
"""
from __future__ import annotations

import os
import re
from functools import lru_cache

from .util import company_key, domain_of, load_json

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
LIST_PATH, YC_PATH = os.path.join(DATA, "aifin_companies.json"), os.path.join(DATA, "yc_cache.json")

_AI = (r"(?:\bA\.?I\.?\b|\bartificial intelligence\b|\bmachine[- ]learning\b|\bdeep learning\b|\bML\b|\bLLMs?\b|\blarge language models?\b|\bagentic\b|\bgenerative\b|"
       r"\breinforcement learning\b)")
_FIN = (r"(?:\bfinance\b|\bfinancial (?:services|institutions?|markets?|advis\w+|crime|operations|data|analysts?|products?|infrastructure|technology|planning|workflows?|industry|close)\b|"
        r"\bfintech\b|\bbank(?:s|ing)\b|\bneobank\b|\blend(?:ing|ers?)\b|\bunderwriting\b|\bcredit (?:risk|scor\w+|decision\w*|unions?|funds?)\b|\bmortgages?\b|\binsur(?:ance|ers?|tech)\b|"
        r"\baccounting\b|\baccountants?\b|\bbookkeep\w+|\baudit(?:s|ors?|ing)?\b|\binvestment (?:manage\w+|firms?|research|bank\w*|teams?)\b|\binvestors\b|\bhedge funds?\b|\bprivate equity\b|"
        r"\basset manage\w+|\bwealth(?: manage\w+|tech)?\b|\bquant(?:itative)? (?:trading|research|hedge|investment|fund)\b|\b(?:algorithmic|systematic|proprietary|electronic) trading\b|\btrading firm\b|"
        r"\bmarket mak\w+|\bcapital markets\b|\bpayments?\b|\banti-money laundering\b|\bAML\b|\bfraud\b|\btreasury\b|\bCFOs?\b|\baccounts payable\b|\bspend management\b|\btax (?:prep\w+|filing|firms?|complian\w+)\b)")
_AI_RX, _FIN_RX = re.compile(_AI), re.compile(_FIN, re.I)
_AI_WORDS_RX = re.compile(_AI, re.I)
# the sentence has to be about the company, not about the job, its perks or its customers in passing
_SELF_RX = re.compile(r"\b(?:we(?:'|’)?re|we are|we build|we use|we help|we(?:'|’)?ve built|we develop|we combine|we apply|our (?:mission|platform|product|company|firm|ai|technology)|is (?:an?|the|building|on a mission|redefining|"
                      r"transforming|reinventing|revolutionizing|automating)|are (?:building|on a mission)|company|firm|start-?up|platform (?:for|that)|is building|founded)\b", re.I)
_NOT_SELF_RX = re.compile(r"\b(?:looking for someone|this role|work on|crm|hr|benefits?|insurance (?:plan|coverage|premium)|(?:health|medical|dental|life|vision|disability) insurance|401|equal opportunity|qualifications?|you (?:will|have|are|may|might|can)|you['’]ll|years of|degree in|"
                          r"payment of|pay transparency|recruit\w*|applicants?|scam|clients? (?:include|such as)|backed by|investors (?:include|like|such)|raised|series [a-e]\b|industries)\b", re.I)
_CUSTOMERS_RX = re.compile(r"\b(?:including|such as|working with|partners? with|trusted by|customers? like|used by|has committed)\b", re.I)  # names of others follow
_SPLIT_RX = re.compile(r"(?<=[.!?])\s+(?=[A-Z])|\n+")


def text_says(text: str) -> str:
    """The sentence in which a posting describes its own company as both AI and finance, "" when there is none."""
    for s in _SPLIT_RX.split((text or "")[:6000]):
        s = _CUSTOMERS_RX.split(s)[0]
        if 25 <= len(s) <= 600 and _FIN_RX.search(s) and _AI_WORDS_RX.search(s) and _SELF_RX.search(s) and not _NOT_SELF_RX.search(s):
            # "AI" alone has to be written as a word of its own (never the "ai" inside a name)
            if _AI_RX.search(s) or re.search(r"machine[- ]learning|artificial intelligence|agentic|generative", s, re.I):
                return s.strip()[:300]
    return ""


@lru_cache(maxsize=1)
def companies() -> dict[str, dict]:
    """company key -> {name, domain, country, segment, what, careers_url, ats, slug, src}."""
    out: dict[str, dict] = {}
    for c in load_json(LIST_PATH, []) or []:
        out[company_key(c["name"])] = {**c, "src": "list"}
    for c in load_json(YC_PATH, []) or []:
        labels = " ".join((c.get("industries") or []) + (c.get("tags") or []))
        fin = re.search(r"fintech|insurance|banking|credit|lending|asset management|consumer finance|accounting|finance|payments|trading|invest", labels, re.I)
        if fin and (c.get("ai") or re.search(r"\bAI\b|machine learning", labels + " " + (c.get("one_liner") or ""))):
            out.setdefault(c["key"], {"name": c["name"], "domain": domain_of(c.get("website") or ""), "country": "", "segment": "YC startup",
                                      "what": (c.get("one_liner") or "")[:140], "careers_url": c.get("website") or "", "ats": "", "slug": "", "src": "yc", "place": c.get("locations") or ""})
    return out


def member(key: str, domain: str = "") -> dict | None:
    c = companies().get(key or "")
    if c and domain and c.get("domain") and c["src"] == "yc" and domain_of(domain) not in ("", c["domain"]):
        return None  # another company of the same name
    return c


def is_aifin(key: str, text: str = "", domain: str = "") -> bool:
    return bool(member(key, domain)) or bool(text_says(text))


def boards() -> list[dict]:
    """Verified boards of listed companies, for the board registry."""
    return [{"name": c["name"], "ats": c["ats"], "slug": c["slug"], "domain": c.get("domain", ""), "cat": ""} for c in companies().values() if c.get("ats") and c.get("slug")]
