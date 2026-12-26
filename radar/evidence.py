"""What does the company itself ask for?

Lists and aggregators label roles "entry level" by guesswork. Of the best-ranked rows that rested only on such a label,
many turned out to ask for 1-5 years once the company's own posting was read. The link check (liveness.py) opens every
posting anyway; this module takes the description out of that same answer and lets the company's words decide:

  ok        the posting admits someone with no experience, or its own title says intern / graduate / junior
  no        it asks for experience, a Master's/PhD, or a work permit you cannot get: dropped, and lists cannot bring it back
  vague     it asks for "professional experience" without naming years: kept, marked and ranked lower
  unstated  read, and it says nothing about experience
  unread    nothing readable (bot wall, script-only page): a bare label then stays unconfirmed and ranks lower

The same text also settles whom the posting is for. `students` / `batch`: people still studying (dropped abroad, marked in
India); `graduates`: it says graduates may apply; `visa`: the company itself offers sponsorship (a refusal drops the job);
`pay`: the salary or stipend it states (unpaid work is dropped). doubt() turns all of it into the one line people see.
"""
from __future__ import annotations

import json
import re
from html import unescape
from urllib.parse import urlsplit

from .classify import _BACHELOR_RX, salary_from_text, seniority_detail, title_geo, visa_stance, work_auth_blocked
from .util import age_days, code_version, html_to_text

# sources that relay other companies' postings: their "entry level" is an opinion, not a fact
RELAYS = {"gullyhire", "devsunite", "vansh", "zapply", "lampzi", "tivrin", "speedyapply", "simplify", "dreamwork", "fresherflow",
          "himalayas", "jobicy", "weworkremotely", "remotive", "remoteok", "workingnomads", "jobspresso", "nodesk",
          "realworkfromanywhere", "jobscollider", "arbeitnow", "adzuna", "jooble"}
DOUBT_POINTS, UNSTATED_POINTS = -10.0, -4.0  # a role that may not be open to you; one whose level only a relay vouches for
AIFIN_POINTS = 6.0  # AI + finance companies come first
ABROAD_POINTS = -25.0  # abroad, and the company itself does not say that it takes graduates or sponsors visas: rarely reachable
NEWEST_BATCH = 2026  # you have graduated: roles kept for a later batch are mostly for people who are still studying
RULES = code_version("evidence.py", "classify.py")  # stored with each verdict: changed rules read every posting again
NOT_IN_INDIA = ("relocation", "maybe", "abroad")  # abroad with a visa; remote, but from where is not said
MIN_TEXT = 200
REFUTED_DAYS = 30  # how long a relay's label for a company + title stays disbelieved after the company's posting refuted it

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
# "Experience in ... consulting, or technical pre-sales solution-selling roles": experience, only without a number
_SOME_EXPERIENCE_RX = re.compile(
    r"\bexperience in patents\b|\bhands[- ]?on experience (?:in|with|using)\b[^.\n]{0,40}\b(?:operations|compliance)\b|"
    r"\b(?:prior|previous|proven|professional|industry|demonstrated|substantial|significant|extensive) (?:[\w/-]+ ){0,3}experience\b|\btrack record\b|"
    r"\bexperience (?:in|as|with|working)\b[^.\n]{0,200}\b(?:roles?|consulting|clients?|stakeholders|lifecycles?|leading|managing|mentoring)\b", re.I)
_LEARNER_RX = re.compile(r"\b(freshers?|new grads?|recent graduates?|entry[- ]level|early[- ]career|0\s*(?:-|–|to)\s*\d+ years?|no (prior )?experience)\b", re.I)


# a PhD or Master's is asked for (not merely mentioned, nor "nice to have") and no bachelor's degree appears anywhere
_PHD_ASK_RX = re.compile(r"\b(?:pursuing|enroll?ed|enroll?ment|completing|completed|obtain\w*|hold(?:ing)?|have|requires?|required|must|ideal for|seeking|"
                         r"qualifications?|education\w*|for|as a|fellow)\b[^.\n]{0,60}?\b(?:ph\.?\s?d\b|doctora(?:l|te)\b)|"
                         r"\b(?:ph\.?\s?d\b\.?|doctora(?:l|te)\b)[^.\n]{0,20}\b(?:students?|candidates?|program(?:me)?|required|degree|level|research intern)\b", re.I)
_SOFT_ASK_RX = re.compile(r"nice to have|preferred|preferably|a plus|bonus|desirable|advantage", re.I)
_ADVANCED_RX = re.compile(r"\b(ph\.?\s?d\.?|doctora(l|te)|master'?s?|m\.?\s?tech|m\.?s\.?c?)\b['’s]*\s*(degree|program(me)?|students?)?\s*(in\b)?", re.I)
_MASTERS_ONLY_RX = re.compile(r"(pursuing|enrolled in|completing|completed|requires?|must (have|hold)|hold(ing)?|have) (an? |your )?(master'?s?|m\.?tech|ms)\b(?![^.\n]{0,60}(preferred|a plus|desirable))",
                              re.I)
_DEGREE_RX = re.compile(r"(college|university|engineering|related|technical|any|computer science|4[- ]year|four[- ]year) (degree|graduates?)|degree in|graduat(e|ion) in|any graduate", re.I)
# levels a title states in a company's own ladder
_BANKS = re.compile(r"goldman|jp ?morgan|morgan stanley|citi\b|citigroup|barclays|\bbny\b|state street|deutsche bank|\bubs\b|bank of america|wells fargo|"
                    r"blackrock|jefferies|nomura|\bhsbc\b|standard chartered|natwest|macquarie|\brbc\b|bnp paribas|societe generale|credit suisse", re.I)
_ASSOCIATE_LEVEL_RX = re.compile(r"(^|[-–|,/(])\s*associate\s*($|[-–|,/)])", re.I)


# the same as a plain requirement: "Master's or PhD in Operations Research", "graduated with a Master's degree", "(Masters) Full-Time position"
_MASTERS_LINE_RX = re.compile(r"(?:^|\n)\W*(?:an? )?(?:mba\b[^.\n]{0,12}|master['’]?s?\b|ms\b|m\.?tech\b)(?: ?(?:degree|or|/|,)? ?(?:ph\.?\s?d\.?|doctorate|degree)?)*,? (?:in|from|degree in)\b[^\n]*|"
                              r"\bwith an? master['’]?s degree\b[^.\n]*|\(master['’]?s\)[^.\n]{0,20}\bposition", re.I)


def _advanced_degree_only(text: str) -> bool:
    if _BACHELOR_RX.search(text) or _DEGREE_RX.search(_ADVANCED_RX.sub(" ", text)):
        return False
    if _MASTERS_ONLY_RX.search(text) or any(not _SOFT_ASK_RX.search(m.group(0)) for m in _MASTERS_LINE_RX.finditer(text)):
        return True
    return any(not _SOFT_ASK_RX.search(text[max(0, m.start() - 60): m.end() + 40]) for m in _PHD_ASK_RX.finditer(text))


# ---------------------------------------------------------------- students or graduates?
_STUDY = (r"(?:degree|bachelor\w*|master'?s?\b|b\.?\s?tech|b\.?\s?e\b|b\.?\s?sc?\b|m\.?\s?sc?\b|m\.?\s?tech|bca\b|mca\b|ph\.?\s?d|universit\w+|college|"
          r"school\b|undergrad\w*|diploma|academic|accredited|studies\b|education\b|course\b)")
_ENROLLED_RX = re.compile(
    rf"\b(?:enroll?ed|pursuing|studying|working toward\w*)\b[^.\n;]{{0,60}}?{_STUDY}|"
    r"\b(?:currently|actively|presently) enroll?ed\b|"
    r"\bcurrent(?:ly)? (?:a |an )?(?:(?:full[- ]time|undergraduate|graduate|college|university|engineering|bachelor'?s?|master'?s?|enrolled) )*(?:students?|undergraduates?)\b|"
    r"\breturn(?:ing)? to (?:school|university|college|your (?:degree|studies|program)|full[- ]time (?:study|education))|"
    r"\b(?:final|penultimate|pre-?final|third|second|[1-4](?:st|nd|rd|th))[- ]year (?:\w+ )?(?:students?|undergrad\w*)", re.I)
# "If you are a current student, see our campus page", "tuition help for employees pursuing a degree": not about applicants
_NOT_APPLICANTS_RX = re.compile(r"\bif you(?:['’]re| are)\b|tuition|reimburs|\bemployees\b|scholarship", re.I)
_NO_DEGREE_TAIL = r"(?! (?:degrees?|programs?|programmes?|students?|school|level|studies|coursework|within|by|in (?:20|the (?:spring|summer|fall)|spring|summer|fall|may|june|december)))"
_GRADUATE_OK_RX = re.compile(
    r"\brecent(?:ly)? (?:(?:college|university|engineering|b\.?\s?tech|cs|stem|computer science) )?graduat|fresh(?:er|ly)? graduat|\bany batch\b|"
    r"\b(?:b\.?\s?tech|b\.?\s?e\.?|engineering|bca|mca|b\.?\s?sc) graduates\b|\bfreshers?\b|new grads?\b|new graduates?\b|recently (?:completed|finished|earned|obtained)|"
    r"(?:pursuing|enrolled)[^.\n;]{0,40}\bor (?:have |has |having |be |are |is |already |recently |just )*(?:complet\w+|graduated|hold\w*|earned|obtained)\b|"
    r"(?:pursuing|enrolled)[^.\n;]{0,40}\bor (?:already )?(?:have|has|having|possess\w*) (?:a|an|your|the)\b|"
    r"\bpursuing or (?:currently )?in possession of\b|\b(?:possess(?:ing)?|hold(?:ing)?|have|having) or +(?:are |is |currently )*(?:pursuing|working toward\w*|enrolled)\b|"
    r"(?<!enrolled )(?<!enrolled in )\bor (?:are |is |be |currently |actively )+(?:pursuing|working toward\w*|enrolled)\b|"
    r"\bcomplet(?:ed|ing) or (?:are |is |currently |actively )*pursuing|\bdegree\b[^.\n;]{0,60}\bor (?:are |is |be |currently |actively )*(?:pursuing|working toward\w*|enrolled)|"
    r"\b(?:have|has|having) (?:recently |already |just )?(?:graduated|(?:completed|obtained|earned|finished) (?:a |an |your |their |the )?(?:[\w.'’/-]+ ){0,3}?"
    r"(?:degree|graduation|bachelor\w*|b\.?\s?tech|master\w*|studies|engineering))\b|"
    r"\bgraduated (?:in|within|from|between|after|since|no earlier)\b|\bdegree holders?\b|"
    rf"(?<!undergraduate )(?<!undergrad )(?<!undergraduates )\bor (?:a |an )?(?:recent |fresh )?graduates?\b{_NO_DEGREE_TAIL}|"
    rf"(?<!undergraduates )(?:\band|/|&) ?(?:recent |fresh )?graduates\b{_NO_DEGREE_TAIL}|"
    r"\b20(?:1\d|2[0-6])(?:\s*(?:/|-|–|,|or|and|&)\s*(?:20)?\d\d)* ?(?:graduates?|grads?|batch|pass[- ]?outs?|passing out)\b|"
    r"\bbatch(?:es)?(?: of)?[ :(-]{0,3}20(?:1\d|2[0-6])\b|\bgraduates (?:can|may|welcome|are (?:also )?(?:welcome|eligible|encouraged))|"
    r"\bopen to (?:students and |all |both )?(?:recent )?graduates\b", re.I)
_YEARS = r"(20\d\d)(?:\s*(?:/|-|–|,|or|and|&)\s*(20\d\d|\d\d\b))?"
_BATCH_RX = re.compile(rf"\b{_YEARS}\s*(?:batch|pass[- ]?outs?|passing out|graduates\b|grads\b|graduating)|\b(?:batch|class)(?:es)?(?: of)?[ :(-]{{0,3}}{_YEARS}|"
                       rf"\b(?:graduation|graduating|(?:must|will|to) graduate)\b[^.\n;]{{0,40}}?\b{_YEARS}", re.I)
_TITLE_BATCH_RX = re.compile(r"^\[(20\d\d)\]|\b(20\d\d)[ -]+(?:(?:start|global|university|campus|college|new|early) )*(?:grad(?:uate)?s?|batch|campus|hires?)\b|"
                             r"\b(?:grad(?:uate)?s?|batch|campus|class|hires?)\b(?: of)?[^\w]{1,4}(20\d\d)\b", re.I)
# "Summer 2027 Intern", "2027 Internship": a term of a student programme
_TERM_RX = re.compile(r"\b(?:summer|spring|fall|autumn|winter)\b|\b20(?:2[7-9]|[3-9]\d)\b", re.I)
_COLLEGE_RX = re.compile(r"\b(?:IITs?|NITs?|IIITs?|IISc|BITS)\b")  # "IIT Delhi - Software Engineering Intern"
# "remote" without a place: the text says whether that means one foreign country or the world
_THERE = (r"(?:the )?(?:contiguous |continental )?(?:48 (?:u\.?s\.? )?states of )?(?:the )?(?:u\.?s\.?a?\b|united states|canada|u\.?k\.?\b|united kingdom|e\.?u\.?\b|european union|"
          r"europe\b|north america|latin america|germany|france|spain|poland|brazil|mexico|australia|israel|philippines)")
_ONLY_THERE_RX = re.compile(
    rf"\b(?:anywhere|remote(?:ly)?|remote work) (?:in|within|across|from|from within|from anywhere (?:in|within)) {_THERE}|"
    rf"\bcandidates? (?:who (?:are|is) |that are |currently )*(?:based|located|residing|living) (?:in|within) {_THERE}|"
    rf"\b(?:must|should|need to|needs to|required to) (?:be |currently |already |physically |permanently )*(?:based|located|reside|live|residing|living)\b[^.\n]{{0,25}}\b(?:in|within) {_THERE}|"
    r"\b(?:u\.?s\.?|united states|canada|uk|europe)[- ](?:based )?(?:(?:candidates|applicants|residents|citizens) )?only\b", re.I)
# sentences about pay or legal notices name a country without limiting the job to it: "our compensation for US based candidates"
_NOTICE_RX = re.compile(r"compensation|salar|pay (?:range|transparency)|base pay|lies between|employee rights|privacy|e-?verify|benefits|\$\s?\d", re.I)
_GLOBAL_RX = re.compile(r"\bglobally remote\b|\bremote (?:globally|worldwide)\b|\banywhere in the world\b", re.I)
_ANYWHERE_RX = re.compile(
    r"\bglobally remote\b|"
    rf"\b(?:work|working|hire|hiring|remote|remotely|live|located|based|join us|candidates|talent|team members)\b[^.\n]{{0,40}}\b(?:worldwide|any country|around the world|across the (?:world|globe)|all over the world|"
    rf"anywhere(?! else| (?:in|within|across) {_THERE}))\b|\b(?:hire|hiring|recruit(?:ing)?|work|working|distributed) globally\b|\bglobally distributed\b|\banywhere in the world\b|\b(?:fully|100%) remote\W{{1,4}}(?:worldwide|global)\b|\bwherever you (?:have work auth|are|live)|"
    r"\blocation[- ](?:agnostic|independent)\b|\b(?:candidates|applicants|based|located|work|working|remote|remotely|hire|hiring) (?:\w+ ){0,3}(?:in|from|within|across) india\b", re.I)
_UNPAID_RX = re.compile(r"\b(?:stipend|salary|pay|compensation|remuneration)\s*(?::|-|is)?\s*(?:unpaid|none|nil|not paid)\b|"
                        r"(?<!not an )(?<!no )\bunpaid (?:internship|position|role|opportunity|traineeship)\b|\bno stipend\b", re.I)
# the applicant would have to pay
_FEE_RX = re.compile(r"\b(?:training|registration|enrol?lment|security|processing|onboarding|internship|certificate|course) (?:fees?|deposit|charges?)\b[^.\n]{0,40}\b(?:payable|to be paid|must be paid|required|applicable|of (?:₹|rs|inr))|"
                     r"\b(?:required|need|have|must) to pay\b[^.\n]{0,40}\b(?:fees?|deposit|₹|rs\.?)|\b(?:fees?|deposit) of (?:₹|rs\.?|inr) ?\d[\d,]* is payable", re.I)
_NO_FEE_RX = re.compile(r"\b(?:no|not|never|n['’]t|without|zero|free)\b", re.I)
# not software work, in the posting's own words
_NOT_TECH_RX = re.compile(r"\bnon-technical,? (?:\w+ ){0,2}role\b|\bexecuting data annotation\b|experience in (?:trading or )?trade support\b", re.I)
_LEVEL_TWO_RX = re.compile(r"\b(?i:as an?|looking for an?|seeking an?|hiring an?) (?:\w+ ){0,3}(?i:scientist|engineer|developer|analyst)[ -](?:II|III|IV|2|3)\b")
_RESEARCH_RX = re.compile(r"research (scientist|engineer|associate)|(applied|machine learning|ai|ml) scientist|quantitative researcher", re.I)


def _only_there(text: str) -> bool:
    for m in _ONLY_THERE_RX.finditer(text):
        a, b = max(0, *(text.rfind(c, 0, m.start()) for c in "\n;")), text.find("\n", m.end())
        if not _NOTICE_RX.search(text[max(a, m.start() - 120): min(b if b > 0 else len(text), m.end() + 90)]):
            return True
    return False


def _asks_fee(text: str) -> bool:
    return any(not _NO_FEE_RX.search(text[max(0, m.start() - 40): m.end()]) for m in _FEE_RX.finditer(text))


def _students_only(text: str) -> bool:
    """The posting is for people who are still studying, and does not also invite graduates."""
    if _GRADUATE_OK_RX.search(text):
        return False
    return any(not _SOFT_ASK_RX.search(text[max(0, m.start() - 60): m.end() + 60]) and not _NOT_APPLICANTS_RX.search(text[max(0, m.start() - 80): m.end() + 40])
               for m in _ENROLLED_RX.finditer(text))


def _later_batch(text: str, rx: re.Pattern = _BATCH_RX) -> int:
    """The batch a posting is kept for when every batch it names is later than yours, else 0."""
    years = [int(g) if len(g) == 4 else 2000 + int(g) for m in rx.finditer(text or "") for g in m.groups() if g]
    return min(years) if years and min(years) > NEWEST_BATCH else 0


def is_label_only(job: dict) -> bool:
    """The only sign that a beginner may apply is a relay's own label."""
    return job.get("source") in RELAYS and str(job.get("fresher_why") or "").startswith("source lists it")


STUDENTS, PERMIT, NO_VISA, UNPAID, THERE, FEE, NOT_TECH = ("only for current students", "needs a citizenship or work permit you do not have",
                                            "the company does not sponsor visas", "unpaid", "remote only inside another country",
                                                           "the applicant has to pay", "not software work")


def refutes_level(req: dict) -> bool:
    """The posting was ruled out for the experience it asks for, which holds for the same title elsewhere in the company. A
    missing visa or an unpaid term says nothing about the opening in India with that title."""
    return req.get("status") == "no" and req.get("why") not in (STUDENTS, PERMIT, NO_VISA, UNPAID, THERE, FEE)


def is_refuted(job: dict, refuted: dict | None) -> bool:
    """A relay's label for a role whose own posting (seen through another list) already asked for experience."""
    at, _, rules = str((refuted or {}).get(job.get("dkey") or "") or "").partition("|")
    return bool(at) and rules in ("", RULES) and is_label_only(job) and (age_days(at) or 0) <= REFUTED_DAYS


SILENT_ABROAD = "abroad, and the posting does not mention visas: ask before you apply"
UNREAD = "beginner level by its title: the company's posting could not be read"


def doubt(job: dict) -> str:
    """Why this role may not be open to you after all, "" when the company's own words (or its title) settle it."""
    req, relay, title = job.get("req") or {}, job.get("source") in RELAYS, job.get("title") or ""
    status, intern = req.get("status") or "unread", job.get("seniority") == "intern"
    if req.get("students"):
        return "asks for current students"
    if not req.get("graduates"):  # the posting does not say that graduates may apply
        batch = req.get("batch") or _later_batch(title, _TITLE_BATCH_RX)
        if batch:
            return f"meant for the {batch} batch: check that earlier graduates can apply"
        if intern and job.get("eligible_india") in ("relocation", "abroad"):
            return "internship abroad: most take current students only"
        if intern and _TERM_RX.search(title) and not _GRADUATE_OK_RX.search(title):
            return "student internship by its title: check that graduates can apply"
    if _COLLEGE_RX.search(title):
        return "only for certain colleges: check that yours is one of them"
    if job.get("eligible_india") == "relocation" and relay and not req.get("visa"):
        return "visa support is claimed by a job list, not by the company"
    if job.get("eligible_india") == "abroad" and not req.get("visa"):
        return SILENT_ABROAD
    if job.get("eligible_india") == "maybe" and not req.get("anywhere"):
        return "remote, but it does not say that you may work from India"
    if status == "vague" and str(job.get("fresher_why") or "").startswith("source lists it"):  # a company's own list infers it too
        return "company asks for some experience, no years named"
    if is_label_only(job):
        if status == "unread":
            return "entry-level according to a job list, not confirmed by the company"
    if relay and status == "unread" and not intern and _RESEARCH_RX.search(title):
        return "research role, often for PhDs: not confirmed by the company"
    if relay and status == "unread" and not intern:
        return UNREAD
    return ""


def explain(job: dict) -> tuple[str, bool]:
    """(why a beginner may apply, or what speaks against it; confirmed) as shown on the site and in alerts."""
    why, req, but = str(job.get("fresher_why") or ""), job.get("req") or {}, doubt(job)
    if but:
        return but, False
    if job.get("source") not in RELAYS:
        if why.startswith("source lists it"):  # no years in the requirements: our reading, not the company's words
            return "company names no experience requirement", True
        return why, True
    if req.get("status") == "ok":
        said = req.get("why") or "open to freshers"
        return f"company's {said}" if said.startswith("posting says") else f"checked with the company: {said}", True
    if is_label_only(job):
        return "company names no experience requirement", True
    return why.split(", 0 yrs")[0], True  # its title says so; the years are the list's guess


def confirmed(job: dict) -> bool:
    return not doubt(job)


def alertable(job: dict) -> bool:
    """Worth an instant alert: confirmed, or a clear junior title on a site that does not let the radar read the posting."""
    return doubt(job) in ("", UNREAD, SILENT_ABROAD)


# ---------------------------------------------------------------- bonds, and what speaks for a job
# a bond that ties an employee down; never the security ("bond trading", "bond markets")
_BOND_RX = re.compile(
    r"\b(?:service|employment|training|internship|job|commitment|company|retention) (?:bond|agreement of|commitment of)\b|\bbond (?:period|duration|agreement|of (?:rs|inr|₹|\d|one|two|three|\w+ years?))|"
    r"\b(?:\d+(?:\.\d)?|one|two|three|four)[- ]?(?:\+ ?)?(?:years?|yrs?|months?)(?:['’]s?)? (?:of )?(?:service |employment |training |mandatory )?(?:bond\b(?! (?:market|trad|portfolio|fund|yield|maturit|futures|issu))|service agreement)|"
    r"\bsign(?:ing)? (?:a|the|an) (?:\w+[- ]){0,3}bond\b|\bbond ?[:=-] ?(?:yes|\d|rs|₹|mandatory|applicable|required)|\b(?:mandatory|minimum) (?:service )?(?:bond|commitment) of \d", re.I)
_NO_BOND_RX = re.compile(r"\b(?:no|without|not|zero|never|n['’]t)\b[^.\n]{0,30}$", re.I)
BOND_MIN_USD = 107_826  # a year (1 crore rupees): a job with a bond has to state at least this, and offer three good things
_BENEFITS = [(n, re.compile(rx, re.I)) for n, rx in (
    ("health insurance", r"\b(?:health|medical)(?:care)?(?:,? (?:dental|vision|and|&|/)[ ,&]*)* ?(?:insurance|cover\w*|plans?|benefits?)\b|\bmediclaim\b"),
    ("equity", r"\b(?:equity|stock options?|esops?|rsus?)\b(?! (?:research|trad|markets?|derivat|fund))"),
    ("paid leave", r"\b(?:unlimited|generous|flexible|paid) (?:pto|time off|leave|vacation|holidays?)\b|\bpaid time off\b"),
    ("bonus", r"\b(?:annual|performance|sign[- ]?on|signing|joining|discretionary) bonus(?:es)?\b"),
    ("retirement plan", r"\b401\(?k\)?|\bpension\b|\bprovident fund\b"),
    ("relocation help", r"\brelocation (?:assistance|support|package|bonus|stipend|allowance)\b|\bhousing (?:stipend|allowance)\b"),
    ("learning budget", r"\b(?:learning|education|training|development|conference)[\w &]{0,25}(?:budget|stipend|allowance)\b|\btuition reimbursement\b"),
    ("free meals", r"\b(?:free|catered|daily|provided|complimentary) (?:\w+ )?(?:meals?|lunch(?:es)?|breakfast|dinner|food|snacks)\b"),
    ("parental leave", r"\b(?:parental|maternity|paternity) leave\b"),
    ("wellness", r"\b(?:wellness|gym|fitness|mental health) (?:\w+ )?(?:stipend|allowance|benefits?|budget|membership|support)\b"),
    ("flexible work", r"\bflexible (?:work\w*|hours|schedule)\b"))]


def _bond(text: str) -> bool:
    return any(not _NO_BOND_RX.search(text[max(0, m.start() - 40): m.start()]) for m in _BOND_RX.finditer(text))


def _high_pay(job: dict) -> str:
    """"High pay": 25+ LPA in India, 75+ abroad, a stipend from Rs 50,000 a month. "" when it is less or not known."""
    c = job.get("comp") or {}
    if not c.get("lpa_high") or (c.get("period") == "hour" and job.get("employment_type") != "full-time"):
        return ""
    need = 6 if c.get("is_stipend") else 75 if "IN" not in (job.get("countries") or ["IN"]) else 25
    return "" if (c["lpa_low"] + c["lpa_high"]) / 2 < need else "💰 High pay" + ("" if c.get("source") == "posted" else " (est.)")


def perks(job: dict) -> list[str]:
    """The good things a job offers, as tags for its card and its alert."""
    req = job.get("req") or {}
    visa = req.get("visa") if job.get("source") in RELAYS else (req.get("visa") or job.get("visa_sponsorship"))
    out = [_high_pay(job), "🛂 Visa sponsorship" if visa else "", "🏦 AI + Finance" if (job.get("extra") or {}).get("aifin") else "",
           f"🎁 {len(req['benefits'])} benefits" if len(req.get("benefits") or []) >= 4 else ""]
    out = [t for t in out if t]
    return out + (["⭐ 3 or more"] if len(out) >= 3 else [])


def bond_ok(job: dict) -> bool:
    """A job that ties a fresher to a bond is listed only when it states top pay and offers three or more good things."""
    if not (job.get("req") or {}).get("bond"):
        return True
    c = job.get("comp") or {}
    return c.get("source") == "posted" and (c.get("usd_low") or 0) > BOND_MIN_USD and "⭐ 3 or more" in perks(job)


def _above_entry(job: dict) -> str:
    """A level above entry that the title states in the company's own terms, "" when it does not."""
    title, company = job.get("title") or "", job.get("company") or ""
    if _BANKS.search(company) and _ASSOCIATE_LEVEL_RX.search(title):
        return "Associate at a bank is the level after 2-3 years"
    if "genpact" in company.lower() and re.search(r"\b[34][A-D]?\s*$", title):
        return "Genpact band 4 and above is for experienced hires"
    return ""


# ------------------------------------------------------------- getting the text

def _join(*parts) -> str:
    return "\n".join(html_to_text(unescape(str(p)), 20000) for p in parts if p)


def _unstop_text(comp: dict) -> str:
    """An Unstop listing: its description, after what its own fields say about pay and who may register."""
    jd, facts = comp.get("job_detail") or {}, []
    if jd.get("paid_unpaid") == "unpaid":  # comp["paid"] is the entry fee, not the pay
        facts.append("Stipend: Unpaid")
    elif jd.get("max_salary") or jd.get("min_salary"):
        lo, hi = jd.get("min_salary") or jd.get("max_salary"), jd.get("max_salary") or jd.get("min_salary")
        facts.append(f"Stipend or salary: ₹{lo} - ₹{hi} per {'year' if jd.get('pay_in') == 'annually' else 'month'}")
    who = {f.get("name") for f in comp.get("filters") or [] if isinstance(f, dict) and f.get("type") == "eligible"}
    if "Fresher" in who:
        facts.append("Freshers can apply")
    elif who and not who & {"All", "Experienced Professionals"}:
        facts.append("Currently enrolled students")
    return _join("\n".join(facts), comp.get("details"))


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
    if "unstop.com/" in url:
        comp = (data.get("data") or {}).get("competition")
        return _unstop_text(comp) if isinstance(comp, dict) else ""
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


_SIGN = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}


def _ld_pay(ld: dict) -> str:
    """schema.org baseSalary as a line of text, "" when there is none."""
    base = ld.get("baseSalary")
    val = base.get("value") if isinstance(base, dict) else None
    val = val if isinstance(val, dict) else {"value": val}
    try:
        lo, hi = float(val.get("minValue") or val.get("value") or 0), float(val.get("maxValue") or val.get("value") or 0)
    except (TypeError, ValueError):
        return ""
    if lo <= 0 or hi <= 0:
        return ""
    cur = str(base.get("currency") or val.get("currency") or "").upper()
    unit = str(val.get("unitText") or "").lower()
    return f"Salary: {_SIGN.get(cur, cur + ' ')}{lo:.0f} - {hi:.0f} per {unit if unit in ('hour', 'day', 'week', 'month') else 'year'}" if cur else ""


_APPLE_RX = re.compile(r'\\*"(minimumQualifications|description|jobSummary)\\*"\s*:\s*\\*"(.*?)(?<!\\)\\?"\s*[,}]', re.S)


def _apple_text(html: str) -> str:
    """jobs.apple.com keeps the posting in a script."""
    at = html.find("__staticRouterHydrationData")
    got = {}
    for k, v in _APPLE_RX.findall(html[at:]) if at >= 0 else ():
        got.setdefault(k, re.sub(r"\\+[nr]", "\n", v))
    return _join(*[("Minimum qualifications:\n" if k == "minimumQualifications" else "") + got[k] for k in ("minimumQualifications", "jobSummary", "description") if got.get(k)])


def page_text(host: str, html: str) -> tuple[str, bool]:
    """(requirements text, retold) of a posting page: its schema.org JobPosting, else the part that lists requirements."""
    retold = any(host == site or host.endswith("." + site) for site in _RETOLD)
    if host == "jobs.apple.com" and _apple_text(html):
        return _apple_text(html), False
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
        return _join(stated, ld.get("qualifications") if isinstance(ld.get("qualifications"), str) else "", ld.get("description"), _ld_pay(ld)), retold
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

_REQUIRED_HEAD_RX = re.compile(r"\b(minimum|basic|required) (qualifications?|requirements?|skills)", re.I)
_PREFERRED_HEAD_RX = re.compile(r"\n\W*(preferred|desired|nice[- ]to[- ]have|additional) (qualifications?|requirements?|skills|experience)\W*(?=\n)", re.I)


def _required_part(text: str) -> str:
    """The text without its "Preferred qualifications" section, when the posting has separate sections for both."""
    m = _PREFERRED_HEAD_RX.search(text)
    return text[:m.start()] if m and _REQUIRED_HEAD_RX.search(text, 0, m.start()) else text


def judge(job: dict, text: str, retold: bool = False) -> dict:
    """The verdict on one job from its posting text: the level it asks for, whom it is for (students, a batch, people who
    need a visa) and what it pays. The aggregator's label plays no part in it."""
    text = (text or "").strip()
    req = _level(job, text, retold)
    if len(text) >= MIN_TEXT and req["status"] != "no":
        abroad = job.get("eligible_india") in NOT_IN_INDIA
        if _students_only(text):
            if abroad:
                return {"status": "no", "why": STUDENTS, "rules": RULES}
            req["students"] = True
        elif not retold and _GRADUATE_OK_RX.search(text):
            req["graduates"] = True
        if not req.get("graduates") and _later_batch(text):
            req["batch"] = _later_batch(text)
        if job.get("eligible_india") == "maybe" or (job.get("remote") == "remote" and "IN" not in (job.get("countries") or [])):
            named = title_geo(job.get("title") or "")[0]
            if (named and "IN" not in named and job.get("eligible_india") != "abroad") or (not _GLOBAL_RX.search(text) and _only_there(text)):  # also when a list called it worldwide
                return {"status": "no", "why": THERE, "rules": RULES}
            if _ANYWHERE_RX.search(text):
                req["anywhere"] = True
        stance = visa_stance(text) if abroad else ""
        if stance == "no":
            return {"status": "no", "why": NO_VISA, "rules": RULES}
        if stance == "yes" and not retold:
            req["visa"] = True
        if _asks_fee(text):
            return {"status": "no", "why": FEE, "rules": RULES}
        if _bond(text):
            req["bond"] = True  # whether that is acceptable depends on the pay and the rest: bond_ok()
        good = [name for name, rx in _BENEFITS if rx.search(text)]
        if good and not retold:
            req["benefits"] = good
        if _NOT_TECH_RX.search(text):
            return {"status": "no", "why": NOT_TECH, "rules": RULES}
        if not retold:
            if _UNPAID_RX.search(text):
                return {"status": "no", "why": UNPAID, "rules": RULES}
            pay = _pay(text, job.get("seniority") == "intern" or job.get("employment_type") == "intern")
            if pay:
                req["pay"] = pay
    req["rules"] = RULES
    return req


def _pay(text: str, intern: bool) -> dict | None:
    """What the posting says it pays. An internship's stipend goes before the salary it promises for afterwards."""
    for m in re.finditer(r"\bstipend\b.{0,60}", text, re.I | re.S) if intern else ():
        pay = salary_from_text(re.split(r"[.](?=\s+[A-Z])", m.group(0))[0])  # not the salary in the next sentence
        if pay:
            return pay
    return salary_from_text(text)


def _level(job: dict, text: str, retold: bool) -> dict:
    level = _above_entry(job)
    if len(text) < MIN_TEXT:
        return {"status": "no", "why": level} if level else {"status": "unread", "why": ""}
    sen, fit, exp, why = seniority_detail(job.get("title") or "", text, job.get("employment_type") or "", "")
    if fit < 0.8 and exp and exp[0] >= 1:  # years asked for only under "Preferred qualifications" are no bar
        sen, fit, exp, why = seniority_detail(job.get("title") or "", _required_part(text), job.get("employment_type") or "", "")
    if _advanced_degree_only(text):
        return {"status": "no", "why": "Masters/PhD only"}
    if job.get("eligible_india") in NOT_IN_INDIA and work_auth_blocked(text):
        return {"status": "no", "why": PERMIT}
    if not level and not retold and sen != "intern" and _LEVEL_TWO_RX.search(text):
        level = "the posting describes a level II role"
    if fit >= 0.8 and not level:
        if retold and not re.search(r"title|intern", why):
            return {"status": "unread", "why": ""}
        return {"status": "ok", "why": why}
    if why == "Masters/PhD only":
        return {"status": "no", "why": why}
    if exp and exp[0] >= 1:
        return {"status": "no", "why": f"company asks for {exp[0]}+ year{'s' * (exp[0] > 1)}"}
    if level:
        return {"status": "no", "why": level}
    if sen in ("mid", "senior"):
        return {"status": "no", "why": "not an entry-level title"}
    if _EXPERIENCED_RX.search(text) and not _LEARNER_RX.search(text):
        return {"status": "no", "why": "company asks for an experienced hire"}
    if retold:
        return {"status": "unread", "why": ""}
    return {"status": "vague" if _SOME_EXPERIENCE_RX.search(_required_part(text)) else "unstated", "why": ""}


def apply_score(job: dict) -> None:
    """Rank roles that may not be open to you below the confirmed ones. Safe to call repeatedly."""
    parts = dict(job.get("score_parts") or {})
    parts.pop("evidence", None)
    if (job.get("extra") or {}).get("aifin"):
        parts["aifin"] = AIFIN_POINTS
    if doubt(job) == UNREAD:
        parts["evidence"] = UNSTATED_POINTS
    elif doubt(job):
        parts["evidence"] = ABROAD_POINTS if job.get("eligible_india") in ("relocation", "abroad") and doubt(job) != SILENT_ABROAD else DOUBT_POINTS
    elif is_label_only(job) and (job.get("req") or {}).get("status") == "unstated":
        parts["evidence"] = UNSTATED_POINTS
    if parts:
        job["score_parts"], job["score"] = parts, round(sum(parts.values()), 1)
