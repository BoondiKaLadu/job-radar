"""Data model. Every record is a plain dataclass that round-trips through JSON."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any


class Record:
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)  # type: ignore[arg-type]

    @classmethod
    def from_dict(cls, data: dict[str, Any]):
        names = {f.name for f in fields(cls)}  # type: ignore[arg-type]
        return cls(**{k: v for k, v in data.items() if k in names})


class Partial(list):
    """Jobs of a board that could not be read to the end (throttled, out of time). They may be added; that a stored job is
    not among them says nothing about whether it is still open."""


@dataclass
class Job(Record):
    """One job opening, normalised across every source."""

    source: str  # greenhouse, lever, ashby, workday, yc, hn, remotive, adzuna, jsearch, ...
    source_id: str
    company: str
    title: str
    url: str  # best direct link to the posting / application
    id: str = ""  # stable id, filled by the pipeline
    company_key: str = ""
    company_domain: str = ""
    apply_url: str = ""
    location: str = ""  # human-readable
    locations: list[str] = field(default_factory=list)
    countries: list[str] = field(default_factory=list)  # ISO-3166 alpha-2, e.g. ["IN"]
    remote: str = ""  # remote | hybrid | onsite | ""
    remote_scope: str = ""  # worldwide | india | apac | europe | americas | us | unspecified | ""
    department: str = ""
    employment_type: str = ""  # full-time | intern | contract | part-time | ""
    posted_at: str | None = None
    first_seen: str = ""
    last_seen: str = ""
    closed_at: str | None = None
    description: str = ""  # plain text, truncated; kept out of the public site
    salary: dict | None = None  # {min, max, currency, period, text, source}
    experience_years: list | None = None  # [min, max] parsed from the posting
    seniority: str = ""  # intern | new-grad | entry | mid | senior | unknown
    fresher_fit: float = 0.0  # 0..1, how likely a fresh graduate qualifies
    role_family: str = ""  # ai-ml | swe | data | quant | devops | security | qa | other
    eligible_india: str = ""  # yes | relocation | maybe | no
    visa_sponsorship: bool = False
    tags: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)  # addresses published in the posting itself
    links: list[dict] = field(default_factory=list)  # extra links: [{label, url}]
    comp: dict | None = None  # estimated compensation (see comp.py)
    score: float = 0.0
    score_parts: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)


@dataclass
class FundingEvent(Record):
    """A funding round (announced, in talks, or seen in a government filing)."""

    company: str
    headline: str
    url: str
    source: str
    id: str = ""
    company_key: str = ""
    published_at: str | None = None
    first_seen: str = ""
    status: str = "raised"  # raised | in-talks | filing
    round: str = ""  # pre-seed | seed | series-a | series-b | ... | debt | grant | undisclosed
    amount_text: str = ""
    amount_usd: float | None = None
    investors: list[str] = field(default_factory=list)
    country: str = ""  # ISO2 when known
    region: str = ""  # india | us | uk | europe | canada | israel | apac | mena | africa | latam | global
    summary: str = ""
    sectors: list[str] = field(default_factory=list)  # ai, fintech, devtools, saas, health, ...
    is_tech: bool | None = None
    headcount: int | None = None
    headcount_source: str = ""  # news | yc | enrichment | stage-estimate
    headcount_band: str = ""  # <20 | 20-50 | 50-100 | 100-250 | 250+
    domain: str = ""
    careers: dict | None = None  # {ats, slug, url, open_roles, early_roles, remote_roles, india_roles}
    founders: list[dict] = field(default_factory=list)  # [{name, title, source}]
    sources: list[dict] = field(default_factory=list)  # other outlets covering the same round
    score: float = 0.0
    extra: dict = field(default_factory=dict)


@dataclass
class Company(Record):
    name: str
    key: str = ""
    domain: str = ""
    cat: str = ""
    tags: list[str] = field(default_factory=list)
    country: str = ""
    ats: str = ""
    slug: str = ""
    careers_url: str = ""
    ats_verified: bool = False
    team_size: int | None = None
    team_size_source: str = ""
    yc: dict | None = None  # {batch, slug, url, team_size, hiring, status}
    last_funding: dict | None = None  # {round, amount_usd, date, url}
    comp: dict | None = None  # {tier, india_fresher_ctc_lpa:{low,high,median}, source}
    culture: dict | None = None
    open_roles: int = 0
    early_roles: int = 0
    links: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)


@dataclass
class Event(Record):
    """A hackathon, hiring exam, coding contest or fellowship."""

    kind: str  # hackathon | exam | contest | fellowship
    name: str
    url: str
    id: str = ""
    source: str = ""
    organizer: str = ""
    organizer_type: str = ""  # big-tech | ai-lab | indian-unicorn | quant | bank | gov | platform | community
    category: str = ""  # ai-ml | dev | web3 | quant | general
    mode: str = ""  # online | offline | hybrid
    region: str = ""  # global | india | <country>
    location: str = ""
    registration_url: str = ""
    start: str | None = None
    end: str | None = None
    registration_close: str | None = None
    status: str = ""  # open | upcoming | ongoing | closed | expected | unknown
    prizes: str = ""
    job_outcome: str = ""  # job-offer-or-PPI | interview-fast-track | internship | recruiter-visibility | none-stated
    job_outcome_evidence: dict | None = None
    eligibility: dict = field(default_factory=dict)
    graduate_ok: str = ""  # yes | no | depends | unknown
    package_lpa: str = ""
    participants: int | None = None
    priority: str = ""  # P1 | P2 | P3 | ""
    priority_reason: str = ""
    themes: list[str] = field(default_factory=list)
    first_seen: str = ""
    last_seen: str = ""
    score: float = 0.0
    extra: dict = field(default_factory=dict)


@dataclass
class Contact(Record):
    company_key: str
    role: str  # recruiter | engineer | founder | generic | poster
    name: str = ""
    title: str = ""
    email: str = ""
    confidence: int | None = None  # 0-100 when a provider reports it
    source: str = ""  # job-post | yc | news | hunter | pattern | generic
    verified: str = ""  # valid | accept_all | unknown | invalid | ""
    linkedin: str = ""
    found_at: str = ""
