"""Who to email at a company: the recruiter / hiring poster, a senior engineer, and a founder.

What is collected automatically and for free:
  * emails printed in the job posting itself (often the hiring manager or recruiter)
  * founders listed by Y Combinator for YC companies (name + title)
  * LinkedIn people-search links that open the right list in one click (you pick the person)
  * LinkedIn "posts from the past 24 hours" search for '<company> hiring' (the Reddit method)
Optional (free tier, your own key): Hunter.io domain search, used only for new small funded startups
and capped per month. Hunter results are personal data, so they go into your private alert email only,
never onto the public website.
"""
from __future__ import annotations

import logging
from urllib.parse import quote, quote_plus

from .config import secret
from .http import Http

log = logging.getLogger("radar.contacts")


def li_people(company: str, words: str) -> str:
    return f"https://www.linkedin.com/search/results/people/?keywords={quote(f'{company} {words}')}&origin=GLOBAL_SEARCH_HEADER"


def li_posts_24h(company: str) -> str:
    kw = f'"{company}" hiring'
    return f"https://www.linkedin.com/search/results/content/?keywords={quote(kw)}&datePosted=%22past-24h%22&sortBy=%22date_posted%22"


def job_links(company: str, title: str = "") -> list[dict]:
    """Deep links to the same search on the big boards (we link, we don't scrape them)."""
    q = f"{company} {title}".strip()
    return [
        {"label": "LinkedIn (24h)", "url": f"https://www.linkedin.com/jobs/search/?keywords={quote(q)}&f_TPR=r86400"},
        {"label": "Wellfound", "url": f"https://wellfound.com/search?query={quote(company)}"},
        {"label": "Naukri", "url": f"https://www.naukri.com/{quote_plus(company.lower()).replace('+', '-')}-jobs"},
        {"label": "Indeed", "url": f"https://in.indeed.com/jobs?q={quote_plus(q)}&fromage=3"},
        {"label": "Glassdoor", "url": f"https://www.glassdoor.co.in/Search/results.htm?keyword={quote_plus(company)}"},
        {"label": "AmbitionBox", "url": f"https://www.ambitionbox.com/search?CompanyName={quote_plus(company)}"},
    ]


def people(company: str, domain: str = "", founders: list[dict] | None = None, posting_emails: list[str] | None = None) -> list[dict]:
    """Three slots: recruiter/poster, senior engineer, founder."""
    posting_emails = posting_emails or []
    founders = founders or []
    recruiter = {"role": "Recruiter / hiring post author", "search": li_people(company, "recruiter OR talent acquisition OR hiring"),
                 "posts_24h": li_posts_24h(company)}
    if posting_emails:
        recruiter["email"] = posting_emails[0]
        recruiter["email_source"] = "printed in the job posting"
    engineer = {"role": "Senior engineer", "search": li_people(company, "senior software engineer OR engineering manager")}
    founder = {"role": "Founder / CTO", "search": li_people(company, "founder OR co-founder OR CTO")}
    if founders:
        f = founders[0]
        founder["name"] = f.get("name", "")
        founder["title"] = f.get("title", "")
        founder["search"] = li_people(company, f.get("name", ""))
    if domain:
        founder["email_patterns"] = ["first@" + domain, "first.last@" + domain]
        recruiter.setdefault("generic", [f"careers@{domain}", f"jobs@{domain}", f"hr@{domain}"])
    return [recruiter, engineer, founder]


def hunter_domain(http: Http, domain: str, limit: int = 10) -> list[dict]:
    key = secret("HUNTER_API_KEY")
    if not (key and domain):
        return []
    try:
        data = http.get_json(f"https://api.hunter.io/v2/domain-search?domain={quote(domain)}&limit={limit}&api_key={quote(key)}")
    except Exception as exc:  # noqa: BLE001
        log.warning("hunter: %s", exc)
        return []
    out = []
    for e in (data.get("data") or {}).get("emails") or []:
        pos = (e.get("position") or "").lower()
        dept = (e.get("department") or "").lower()
        role = ("founder" if any(w in pos for w in ("founder", "ceo", "cto")) else
                "recruiter" if dept == "hr" or any(w in pos for w in ("recruit", "talent", "people")) else
                "engineer" if dept in ("engineering", "it") or "engineer" in pos else "")
        if not role:
            continue
        out.append({"role": role, "name": f"{e.get('first_name') or ''} {e.get('last_name') or ''}".strip(),
                    "title": e.get("position") or "", "email": e.get("value"), "confidence": e.get("confidence"),
                    "source": "hunter"})
    # best per role
    best = {}
    for c in sorted(out, key=lambda c: -(c.get("confidence") or 0)):
        best.setdefault(c["role"], c)
    return list(best.values())


def cold_email(company: str, role_title: str = "", news: str = "") -> dict:
    """A short draft you can edit; nothing is sent automatically."""
    opener = f"Congrats on {news.rstrip('.')}." if news else f"I've been following {company}'s work."
    role = f" the {role_title} role" if role_title else " an engineering role (intern / new grad)"
    subject = f"CS grad interested in{role} at {company}"
    body = (f"Hi {{name}},\n\n{opener} I'm a recent B.Tech CS graduate focused on AI/ML and software engineering, "
            f"and I'd love to be considered for{role}.\n\n"
            "Recent work: {{one line on your best project, with a link}}.\n"
            "Resume: {{link}} | GitHub: {{link}}\n\n"
            "Would you be open to a 15-minute chat, or could you point me to the right person?\n\nThanks,\n{{your name}}")
    return {"subject": subject, "body": body}
