"""Classify job postings: seniority / fresher fit, role family, countries, remote scope,
eligibility for a candidate based in India, visa sponsorship and posted salary.

Everything here is deterministic regex work so it is fast, testable and explainable.
"""
from __future__ import annotations

import re

from . import aifin

# --------------------------------------------------------------- geography

INDIA_PLACES = [
    "india", "bharat", "bengaluru", "bangalore", "hyderabad", "secunderabad", "pune", "mumbai",
    "navi mumbai", "thane", "delhi", "new delhi", "delhi ncr", "ncr", "gurgaon", "gurugram", "noida",
    "greater noida", "faridabad", "ghaziabad", "chennai", "kolkata", "ahmedabad", "gandhinagar",
    "jaipur", "kochi", "cochin", "trivandrum", "thiruvananthapuram", "indore", "chandigarh", "mohali",
    "panchkula", "coimbatore", "bhubaneswar", "mysore", "mysuru", "goa", "vadodara", "nagpur",
    "lucknow", "visakhapatnam", "vizag", "surat", "mangalore", "mangaluru", "nashik", "bhopal",
    "patna", "ranchi", "guwahati", "dehradun", "kanpur", "madurai", "tiruchirappalli", "trichy",
    "vijayawada", "warangal", "hubli", "hubballi", "belgaum", "belagavi", "manipal", "kozhikode",
    "calicut", "raipur", "jodhpur", "udaipur", "amritsar", "ludhiana", "jamshedpur", "varanasi",
    "prayagraj", "meerut", "rajkot", "aurangabad", "tirupati", "puducherry", "pondicherry",
    "karnataka", "maharashtra", "telangana", "tamil nadu", "kerala", "haryana", "uttar pradesh",
    "west bengal", "gujarat", "rajasthan", "andhra pradesh", "odisha", "madhya pradesh", "punjab",
]
_INDIA_RX = re.compile(r"\b(" + "|".join(re.escape(p) for p in INDIA_PLACES) + r")\b", re.I)

# country -> (ISO2, aliases incl. major tech cities)
COUNTRIES: dict[str, list[str]] = {
    "US": ["united states", "usa", "u.s.a", "u.s.", "america", "san francisco", "sf bay area", "bay area",
           "new york", "nyc", "seattle", "austin", "boston", "chicago", "los angeles", "palo alto",
           "mountain view", "menlo park", "sunnyvale", "san jose", "san mateo", "redwood city",
           "santa clara", "cupertino", "denver", "boulder", "atlanta", "miami", "washington, dc",
           "washington dc", "pittsburgh", "philadelphia", "san diego", "portland", "salt lake city",
           "raleigh", "dallas", "houston", "minneapolis", "detroit", "nashville", "brooklyn"],
    "GB": ["united kingdom", "uk", "u.k.", "england", "scotland", "wales", "london", "manchester",
           "edinburgh", "bristol", "birmingham, uk", "leeds", "glasgow", "oxford", "cambridge, uk"],
    "CA": ["canada", "toronto", "vancouver", "montreal", "montréal", "waterloo", "ottawa", "calgary", "ontario", "quebec",
           "québec", "british columbia", "alberta"],
    "DE": ["germany", "deutschland", "berlin", "munich", "münchen", "hamburg", "frankfurt", "cologne",
           "köln", "stuttgart", "düsseldorf"],
    "FR": ["france", "paris", "lyon", "toulouse"],
    "NL": ["netherlands", "the netherlands", "holland", "amsterdam", "rotterdam", "utrecht", "eindhoven"],
    "IE": ["ireland", "dublin", "cork"],
    "ES": ["spain", "madrid", "barcelona", "valencia"],
    "PT": ["portugal", "lisbon", "porto"],
    "IT": ["italy", "milan", "rome"],
    "CH": ["switzerland", "zurich", "zürich", "geneva", "lausanne"],
    "AT": ["austria", "vienna"],
    "BE": ["belgium", "brussels"],
    "SE": ["sweden", "stockholm"],
    "DK": ["denmark", "copenhagen"],
    "NO": ["norway", "oslo"],
    "FI": ["finland", "helsinki"],
    "PL": ["poland", "warsaw", "kraków", "krakow", "wroclaw", "wrocław"],
    "CZ": ["czech republic", "czechia", "prague"],
    "RO": ["romania", "bucharest", "cluj"],
    "EE": ["estonia", "tallinn"],
    "LT": ["lithuania", "vilnius"],
    "GR": ["greece", "athens"],
    "IL": ["israel", "tel aviv", "tel-aviv", "herzliya", "haifa", "jerusalem"],
    "AE": ["united arab emirates", "uae", "dubai", "abu dhabi"],
    "SA": ["saudi arabia", "riyadh"],
    "SG": ["singapore"],
    "JP": ["japan", "tokyo", "osaka"],
    "KR": ["south korea", "korea", "seoul"],
    "CN": ["china", "beijing", "shanghai", "shenzhen", "hangzhou"],
    "HK": ["hong kong"],
    "TW": ["taiwan", "taipei"],
    "AU": ["australia", "sydney", "melbourne", "brisbane", "perth"],
    "NZ": ["new zealand", "auckland", "wellington"],
    "BR": ["brazil", "são paulo", "sao paulo", "rio de janeiro"],
    "MX": ["mexico", "méxico", "mexico city", "guadalajara"],
    "AR": ["argentina", "buenos aires"],
    "CO": ["colombia", "bogotá", "bogota", "medellín", "medellin"],
    "CL": ["chile", "santiago"],
    "PH": ["philippines", "manila"],
    "ID": ["indonesia", "jakarta"],
    "VN": ["vietnam", "ho chi minh", "hanoi"],
    "MY": ["malaysia", "kuala lumpur"],
    "TH": ["thailand", "bangkok"],
    "NG": ["nigeria", "lagos"],
    "KE": ["kenya", "nairobi"],
    "ZA": ["south africa", "cape town", "johannesburg"],
    "EG": ["egypt", "cairo"],
    "PK": ["pakistan", "karachi", "lahore", "islamabad"],
    "BD": ["bangladesh", "dhaka"],
    "LK": ["sri lanka", "colombo"],
    "NP": ["nepal", "kathmandu"],
    "TR": ["turkey", "türkiye", "turkiye", "istanbul", "ankara"],
    "BG": ["bulgaria", "sofia"],
    "HU": ["hungary", "budapest"],
    "UA": ["ukraine", "kyiv", "kiev"],
    "RS": ["serbia", "belgrade"],
    "HR": ["croatia", "zagreb"],
    "LV": ["latvia", "riga"],
    "SK": ["slovakia", "bratislava"],
    "SI": ["slovenia", "ljubljana"],
    "LU": ["luxembourg"],
    "CY": ["cyprus", "limassol", "nicosia"],
    "MT": ["malta"],
    "PE": ["peru"],
    "UY": ["uruguay", "montevideo"],
    "CR": ["costa rica"],
    "EC": ["ecuador", "quito"],
    "SV": ["el salvador"],
    "GT": ["guatemala"],
    "PA": ["panama"],
    "DO": ["dominican republic"],
    "BO": ["bolivia"],
    "PY": ["paraguay"],
    "VE": ["venezuela", "caracas"],
    "HN": ["honduras"],
    "JM": ["jamaica"],
    "AM": ["armenia", "yerevan"],
    "MK": ["north macedonia", "skopje"],
    "AL": ["albania", "tirana"],
    "BA": ["bosnia"],
    "MD": ["moldova", "chisinau"],
    "BY": ["belarus", "minsk"],
    "RU": ["russia", "moscow"],
    "KZ": ["kazakhstan", "almaty"],
    "UZ": ["uzbekistan", "tashkent"],
    "AZ": ["azerbaijan", "baku"],
    "IS": ["iceland", "reykjavik"],
    "TN": ["tunisia", "tunis"],
    "DZ": ["algeria", "algiers"],
    "GH": ["ghana", "accra"],
    "ET": ["ethiopia", "addis ababa"],
    "UG": ["uganda", "kampala"],
    "RW": ["rwanda", "kigali"],
    "TZ": ["tanzania", "dar es salaam"],
    "OM": ["oman", "muscat"],
    "BH": ["bahrain", "manama"],
    "KW": ["kuwait"],
    "JO": ["amman"],
    "IR": ["iran", "tehran"],
    "IQ": ["iraq", "baghdad"],
    "MM": ["myanmar", "yangon"],
    "KH": ["cambodia", "phnom penh"],
    "MA": ["morocco", "casablanca"],
    "QA": ["qatar", "doha"],
    "LB": ["lebanon", "beirut"],
}
_COUNTRY_RX = {
    code: re.compile(r"(?<![a-z])(" + "|".join(re.escape(a) for a in aliases) + r")(?![a-z])", re.I)
    for code, aliases in COUNTRIES.items()
}
# "San Francisco, CA" / "Austin, TX" -> US. Case-sensitive two-letter state codes after a comma.
_US_STATE_RX = re.compile(
    r",\s*(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|"
    r"NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b"
)
# spelled out: "Quincy, Massachusetts", "US, Oregon, Hillsboro" (not Georgia, which is a country too)
_US_STATE_NAME_RX = re.compile(
    r"\b(alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|"
    r"louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|"
    r"new mexico|(?:north|south) carolina|(?:north|south) dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|tennessee|texas|utah|vermont|"
    r"(?:west )?virginia|washington state|wisconsin|wyoming)\b", re.I)
# Indian place names that belong to another country when that country is named: "Makati, NCR, Philippines"
_NOT_INDIA = ((re.compile(r"\bNCR\b", re.I), "PH"), (re.compile(r"\b(punjab|hyderabad)\b", re.I), "PK"))
ISO2_ALIASES = {"UK": "GB"}
EU_CODES = {"DE", "FR", "NL", "IE", "ES", "PT", "IT", "AT", "BE", "SE", "DK", "FI", "PL", "CZ", "RO", "EE", "LT", "GR",
            "BG", "HU", "HR", "LV", "SK", "SI", "LU", "CY", "MT"}
EUROPE_CODES = EU_CODES | {"GB", "CH", "NO", "UA", "RS", "MK", "AL", "BA", "MD", "BY", "IS"}
LATAM_CODES = {"BR", "MX", "AR", "CO", "CL", "PE", "UY", "CR", "EC", "SV", "GT", "PA", "DO", "BO", "PY", "VE", "HN", "JM"}
# "Latin America" / "South America" name a region, not the US (the US alias list contains "america")
_NOT_US_AMERICA_RX = re.compile(r"\b(latin|south|central) america\b", re.I)


def is_india_text(text: str) -> bool:
    return bool(_INDIA_RX.search(text or ""))


def detect_countries(texts: list[str] | str, iso_hints: list[str] | None = None) -> list[str]:
    """Return ISO2 country codes mentioned in location strings (plus explicit ISO hints)."""
    if isinstance(texts, str):
        texts = [texts]
    found: list[str] = []
    for hint in iso_hints or []:
        if not hint:
            continue
        code = ISO2_ALIASES.get(str(hint).upper(), str(hint).upper())
        if len(code) == 2 and code.isalpha() and code not in found:
            found.append(code)
        elif len(code) > 2:  # a country name rather than a code
            for c in detect_countries([str(hint)]):
                if c not in found:
                    found.append(c)
    for text in texts:
        if not text:
            continue
        text = _NOT_US_AMERICA_RX.sub(" ", text)
        if _US_STATE_NAME_RX.search(text):
            if "US" not in found:
                found.append("US")
            text = _US_STATE_NAME_RX.sub(" ", text)  # "New Mexico" is not Mexico
        for rx, code in _NOT_INDIA:
            if rx.search(text) and _COUNTRY_RX[code].search(text):
                text = rx.sub(" ", text)
        if _INDIA_RX.search(text):
            if "IN" not in found:
                found.append("IN")
            # an Indian city may still be listed with other countries; keep scanning
        for code, rx in _COUNTRY_RX.items():
            if rx.search(text) and code not in found:
                found.append(code)
        if not _INDIA_RX.search(text) and _US_STATE_RX.search(text) and "US" not in found:
            found.append("US")
    return found


def region_of(countries: list[str]) -> str:
    if not countries:
        return ""
    c = countries[0]
    if c == "IN":
        return "india"
    if c == "US":
        return "us"
    if c == "GB":
        return "uk"
    if c in EUROPE_CODES:
        return "europe"
    if c == "CA":
        return "canada"
    if c == "IL":
        return "israel"
    if c in {"SG", "JP", "KR", "CN", "HK", "TW", "AU", "NZ", "PH", "ID", "VN", "MY", "TH", "BD", "LK", "NP", "PK", "MM", "KH",
             "KZ", "UZ", "AZ", "AM"}:
        return "apac"
    if c in {"AE", "SA", "EG", "TR", "MA", "QA", "LB", "TN", "DZ", "OM", "BH", "KW", "JO", "IR", "IQ"}:
        return "mena"
    if c in {"NG", "KE", "ZA", "GH", "ET", "UG", "RW", "TZ"}:
        return "africa"
    if c in LATAM_CODES:
        return "latam"
    return "global"


# -------------------------------------------------------------------- remote

_REMOTE_RX = re.compile(r"\bremote\b|\bhome[- ]based\b|work from home|\bwfh\b|\banywhere\b|fully[- ]distributed|remote[- ]first", re.I)
_HYBRID_RX = re.compile(r"\bhybrid\b", re.I)
_SCOPE = [
    ("worldwide", re.compile(r"worldwide|all countries|anywhere in the world|\bwork from anywhere\b", re.I)),
    # India only when named: "India", an Indian city, or the ISO code written as "Remote - IN" / "Remote (IN)" (upper-case,
    # so "Remote in USA" is not India; no comma, so "Remote, IN" (Indiana) is not India either)
    ("india", re.compile(r"\bindia\b|\bremote\s*[-–(/|:]\s*(?-i:IN)\b|\b(?-i:IN)\s*[-–]\s*remote\b|" + _INDIA_RX.pattern, re.I)),
    ("apac", re.compile(r"\bapac\b|\bapj\b|asia[- ]?pacific|\basia\b|\bsea\b|south[- ]east asia", re.I)),
    ("europe", re.compile(r"\bemea\b|europe|\beu\b|\buk\b|united kingdom|\bcet\b|\bgmt\b", re.I)),
    ("americas", re.compile(r"\bus\b|\busa\b|united states|u\.s\.|north america|\bamericas\b|canada|\best\b|\bpst\b", re.I)),
    ("latam", re.compile(r"latam|latin america|south america", re.I)),
]
# worldwide only when no country is named in the same string: "US - Remote (Any Location)" is US-only
_WEAK_WORLDWIDE_RX = re.compile(r"\banywhere\b|any location|\bglobal(ly)?\b|\binternational\b", re.I)


def remote_info(location_text: str, flags: dict | None = None) -> tuple[str, str]:
    """Return (remote, scope). remote in {remote, hybrid, onsite, ''}."""
    t = location_text or ""
    flags = flags or {}
    remote = ""
    if flags.get("remote") is True or _REMOTE_RX.search(t):
        remote = "remote"
    elif flags.get("hybrid") is True or _HYBRID_RX.search(t):
        remote = "hybrid"
    elif flags.get("onsite") is True:
        remote = "onsite"
    scope = ""
    # "Anywhere in the Netherlands" means remote within that country, not worldwide
    t = re.sub(r"\banywhere in (?!the world\b|world\b)(the )?", "remote ", t, flags=re.I)
    if remote == "remote":
        scope = "unspecified"
        for name, rx in _SCOPE:
            if rx.search(t):
                scope = name
                break
        if scope == "unspecified" and _WEAK_WORLDWIDE_RX.search(t) and not detect_countries(t):
            scope = "worldwide"
    return remote, scope


# ------------------------------------------------------------ visa / reloc

# Only explicit visa / work-permit wording counts: plain "relocation support" is usually domestic and does not make a
# foreign job reachable for an Indian citizen (see _RELOC_RX, recorded separately). Read sentence by sentence, because
# "visa sponsorship" alone is an offer in a list of benefits and the opposite in "authorised to work without visa sponsorship".
_VISA = r"(?:visas?|h-?1-?bs?|o-?1s?|green cards?|blue cards?|work permits?|employment pass|skilled worker|work authori[sz]ation|immigration)"
_VISA_TOPIC_RX = re.compile(rf"\b(?:{_VISA}|sponsor(?:s|ship|ships|ing)?)\b", re.I)
_SENTENCE_RX = re.compile(r"(?<=[.!?])\s+|[\n;•·]+")
_VISA_YES = re.compile(
    r"\bsponsor(?:s|ing|ship)?\b (?:for |of |your |an? |the |new |us |u\.s\. |uk |eu |employment |work |appropriate |relevant |necessary |required )*"
    r"(?:h-?1-?b|o-?1|visas?|work permits?|work authori[sz]ation|green cards?|blue cards?)|"
    rf"\b{_VISA}(?:,? (?:and|&|/|\+|or) (?:\w+[ -]?){{1,2}})? (?:sponsor(?:ships?|s)?|support|assistance)\b|"
    r"\bevery (?:reasonable )?effort to (?:get|obtain|secure|sponsor)[^.\n;]{0,30}\bvisa|every reasonable effort,? with help from our immigration|"
    r"\b(?:help|assist|support)(?:s|ing)? (?:you )?with (?:your |the |any |all )?(?:work |us |uk |new |relocation and )?(?:visas?|work permits?|immigration)\b|"
    r"\bwe (?:also |do |can |will )*support (?:work |employment )*visas?\b|\bsupport for (?:relocation and |your )?visas\b",
    re.I,
)
# a negation reaches the visa word only inside its own clause: not "You needn't be in the UK yet, we sponsor visas"
_CLAUSE_END = r"\bbut\b|\bhowever\b|:|, (?:and )?(?:we|you)\b|\b(?:required|needed|necessary), "
_NEG = r"(?:\bno\b|\bnot\b|\bnor\b|n[’']t\b|\bcannot\b|\bunable\b|\bwithout\b|\bineligible\b|\bnever\b)"
_VISA_NO = re.compile(
    rf"{_NEG}(?:(?!{_CLAUSE_END})[^.\n;!?]){{0,90}}?\b(?:sponsor(?:s|ship|ships|ing)?|(?:visa|immigration) (?:support|assistance|help|transfers?))\b|"
    r"\b(?:visa (?:sponsorships?|support|assistance|transfers?)|sponsorships?|visas)\b(?:(?!, )[^.\n;!?]){0,45}?(?:(?:\bnot|n[’']t) (?:be |currently |yet |being )*(?:available|offered|provided|possible|supported|included|an option|something|apply)\b|\bunavailable\b)|"
    r"\bsponsorships?\s*:\s*(?:no|none|n/?a)\b|"
    r"must (?:be|have) (?:legally )?(?:authori[sz]ed|eligible|the right) to work|(?:us|u\.s\.) (?:citizens?|persons?) only",
    re.I,
)
# one long sentence: "the Company may not be able to employ candidates ... or support future H-1B sponsorship at this time"
_VISA_HARD_NO = re.compile(r"\bnot be able to\b(?![^.\n;!?]*\bevery\b)[^.\n;!?]{0,260}\b(?:sponsor|support|provide|offer)\b[^.\n;!?]{0,30}\b(?:h-?1-?b|visas?|sponsorship)\b", re.I)
_ABBR_RX = re.compile(r"\bU\.\s?(S|K)\.(?:\s?A\.)?", re.I)  # its dots end no sentence
# "we cannot sponsor every role", "not for citizens of Russia, Belarus or Iran": neither an offer nor a refusal for you
_VISA_PARTLY_RX = re.compile(r"\b(?:for|to|of|in) (?:every|all|each|certain|some)\b|\bguarantee|\brussia|\bbelarus|\biran\b", re.I)
_VISA_ASK_RX = re.compile(rf"\?|\b(?:requir\w*|needs?|needing|seeking)\b(?:(?!, )[^.\n;]){{0,40}}\b(?:{_VISA}|sponsor\w*)\b|\bmay be (?:available|offered|considered|possible)", re.I)
# a heading and its answer on the next line: "Visa sponsorship" / "Not available for this role"
_VISA_HEAD_RX = re.compile(r"^\W*(?:\w+ )?(?:visa|immigration|work permit) (?:sponsorships?|support|assistance)\W*$", re.I)
_NO_ANSWER_RX = re.compile(r"^\W*(?:(?:no|none|n/?a)\W*$|not (?:available|offered|provided|possible|supported|at this)|unavailable|unfortunately|currently not|no sponsorship)", re.I)
_RELOC_RX = re.compile(r"relocation (assistance|support|package|bonus|stipend|allowance)|(offer|provide|cover) relocation|relocat(e|ion) to", re.I)
# the job is legally closed to an Indian citizen, wherever it is done from (citizenship, export control, clearance,
# work authorisation in a named foreign country, "available only in <country>")
_WORK_AUTH_BLOCK = re.compile(
    r"citizenship (is )?required|u\.?s\.? citizenship(?! (is )?not)|must be (a )?(u\.s\.|us|u\.s|united states|uk|british|canadian) (citizen|national|person)|"
    r"\b(u\.s\.|us) (citizens?|persons?|nationals?) only|citizens? (or|and|/) (lawful )?permanent residents?|"
    r"permanent residents? (or|and|/) citizens?|green card holders?|\bitar\b|(?-i:\bEAR\b)|export control|"
    r"security clearance|(secret|ts/sci|top secret|government|federal) clearance|"
    r"(eligible|authori[sz]ed|permitted|right|entitled) to work in (the )?(u\.s\.a?\.?|usa\b|us\b|united states|uk\b|united kingdom|"
    r"canada|australia|new zealand|eu\b|european union|europe\b|germany|ireland|netherlands|france|singapore|japan|israel)"
    r"(?!\s*(time|hours|timezones?|shifts?))|"
    r"must (already |currently )?(have|hold|possess) (valid |existing |current |unrestricted |permanent |full |legal )*(work(ing)? )?(authori[sz]ation|permits?|rights|visa)"
    r"( to work)? (in|for) (the )?(us\b|u\.s\.|united states|uk\b|united kingdom|canada|eu\b|european union|europe|australia|new zealand|singapore|japan|germany|switzerland)|"
    r"maintain [\w. ]{0,20}work authori[sz]ation|available only in (?!india)|only available (to [\w ]{0,20})?in (?!india)",
    re.I,
)

def visa_stance(text: str) -> str:
    """What a posting says about sponsoring a work visa: "yes", "no" (a refusal anywhere wins) or "" when it does not say."""
    t = _ABBR_RX.sub(r"U\1", text or "")
    if _VISA_HARD_NO.search(t):
        return "no"
    if not _VISA_TOPIC_RX.search(t):
        return "no" if _VISA_NO.search(t) else ""
    parts, yes = [x.strip() for x in _SENTENCE_RX.split(t)], False
    parts = [x for x in parts if x]
    for i, s in enumerate(parts):
        no = _VISA_NO.search(s)
        if no and not _VISA_PARTLY_RX.search(s):
            return "no"
        if no or not _VISA_YES.search(s) or _VISA_ASK_RX.search(s):
            continue
        if _VISA_HEAD_RX.search(s) and i + 1 < len(parts) and _NO_ANSWER_RX.search(parts[i + 1]):
            return "no"
        yes = True
    return "yes" if yes else ""


def visa_sponsorship(text: str) -> bool:
    return visa_stance(text) == "yes" and not work_auth_blocked(text)


# every US employer may print this: "...your Form I-9 information to confirm that you are authorized to work in the U.S."
_EVERIFY_RX = re.compile(r"[^.\n]*\b(?:e-?verify|form i-?9)\b(?:[^.\n]|\.(?=\w))*", re.I)


_NO_CLEARANCE_RX = re.compile(r"[^.\n]*\b(?:not require|no|without|don['’]t need)\b[^.\n]{0,40}\bclearance\b[^.\n]*|[^.\n]*\bclearance\b[^.\n]*\b(?:advantage\w*|preferred|a plus|desirable|nice to have|not required)\b", re.I)


def work_auth_blocked(text: str) -> bool:
    """True when the posting is closed to an Indian citizen (US citizenship / ITAR / clearance / foreign work permit)."""
    t = _NO_CLEARANCE_RX.sub(" ", text or "")
    m = _WORK_AUTH_BLOCK.search(t)
    if m and _EVERIFY_RX.search(t):
        m = _WORK_AUTH_BLOCK.search(_EVERIFY_RX.sub(" ", t))
    return bool(m)


def eligible_for_india(countries: list[str], remote: str, scope: str, visa: bool, blocked: bool = False) -> str:
    if "IN" in countries:
        return "yes"
    if blocked:
        return "no"
    if remote == "remote" and (scope in ("worldwide", "india") or (scope == "apac" and not countries)):
        return "yes"
    if visa:
        return "relocation"
    # remote but locked to named non-India countries ("Remote (Brazil)", "Remote in USA") is not reachable from India
    if remote == "remote" and (scope == "apac" or (scope in ("unspecified", "") and not countries)):
        return "maybe"
    return "no"


# ---------------------------------------------------------------- seniority
# The site is for a fresh graduate with NO work experience, so a job only passes when there is positive evidence
# that it is open to one: an internship / trainee / new-grad / entry-level title, an explicit "freshers / 0-1 years /
# no experience required" statement, or a source that says so (level filters, curated new-grad lists). Anything that
# asks for 1+ years of experience, or says nothing either way, scores below the gate (see pipeline.process_jobs).

_INTERN_RX = re.compile(
    r"\b(intern|interns|internship|internships|co-?op|apprentice(ship)?s?|trainee|industrial trainee|"
    r"summer (analyst|associate|engineer|intern|student)|winter intern|student (developer|engineer|researcher|worker|programmer)|"
    r"working student|werkstudent(in)?|stagiaire|praktikum|praktikant(in)?|fellowship|residency|ai resident|research resident)\b",
    re.I,
)
# unambiguous early-career markers in a TITLE
_STRONG_RX = re.compile(
    r"\b(new[- ]?grad(uate)?s?|graduates?|university (grad(uate)?s?|hire|hiring|program(me)?)|campus (hire|hiring|program(me)?)|"
    r"early[- ]career|entry[- ]level|freshers?|fresh[- ]?grad(uate)?s?|recent (college )?grad(uate)?s?|class of 20(2[5-9])|"
    r"20(2[5-9]) (grad(uate)?s?|batch|start|new grads?)|batch (of )?20(2[5-9])|graduate engineer trainee|"
    r"digital specialist engineer|systems engineer trainee|programmer analyst trainee|(?-i:GET))\b",
    re.I,
)
# early-career but frequently still asks for some experience: needs the posting not to contradict it
_WEAK_RX = re.compile(
    r"\b(junior|jr\.?|associate (software|engineer|developer|data|ml|machine learning|ai|sde|swe|technology|systems|programmer)|"
    r"(software|sw|systems|data|ml|ai|backend|frontend|full[- ]?stack|applied|research) (engineer|developer|scientist)[,\s-]*(i|1|l1|level 1|grade 1)|"
    r"sde[- ]?(i|1)|swe[- ]?(i|1)|engineer[,\s-]+(i|1)|developer[,\s-]+(i|1)|software development engineer[,\s-]*(i|1)|"
    r"member of (the )?technical staff[,\s-]*(i|1)|associate member of (the )?technical staff|mts[- ]?(i|1)|analyst[,\s-]+(i|1))\b",
    re.I,
)
_SENIOR_RX = re.compile(
    r"\b(senior|sr\.?|sse|staff|principal|lead|leader|manager|mgr|director|head of|head|vp|vice president|chief|"
    r"architect|distinguished|avp|svp|evp|partner|advisor|cto|ceo|cfo|coo|smts|lmts|pmts)\b|[a-z]Sr\b",
    re.I,
)
# "Member of Technical Staff" is a job title, not the senior "Staff" level
_MTS_RX = re.compile(r"\b(associate )?member of (the )?technical staff\b", re.I)
_FOUNDING_RX = re.compile(r"\bfounding\b", re.I)
# graduate-degree-only roles: a B.Tech graduate cannot apply
_GRAD_DEGREE_RX = re.compile(r"\bph\.?\s?d\b|\bmaster['’]?s\b|\bms\s*/\s*ph\.?d\b|\(ms\)|\bms (intern|student)|doctoral|post[- ]?doc", re.I)
_UG_DEGREE_RX = re.compile(r"bachelor|b\.?tech|undergrad|\bug\b|\bbs\b|\bb\.s\.|\bba\b|\bb\.e\.", re.I)
_LEVEL_UP_RX = re.compile(
    r"\b(ii|iii|iv|l[4-9]|level [2-9]|grade [2-9]|sde[- ]?(ii|iii|2|3)|swe[- ]?(ii|iii|2|3)|mts[- ]?(ii|iii|2|3)|"
    r"(engineer|developer|analyst|scientist)[,\s-]+(2|3|4|5))\b",
    re.I,
)
# explicit statements in the posting that freshers qualify
_EARLY_DESC_RX = re.compile(
    r"new grads?\b|new graduates?|fresh(er)? graduates?|fresh[- ]?grads?\b|freshers?\b|recent(ly)? graduat\w*|graduating (in|by|this)|"
    r"final[- ]year students?|pre-?final[- ]year|\b0\s*(-|–|to)\s*[12]\s*(\+\s*)?(years|yrs)|"
    r"no (prior |previous )?(professional |industry |work |relevant )?experience (is )?(required|needed|necessary)(?!\s+(with|in|of|using|on)\b)|"
    r"(do not|don't|doesn't|does not) (need|require) (any )?(prior |previous )?(work |professional )?experience(?!\s+(with|in|of|using|on)\b)|"
    r"entry[- ]level|early[- ]career|campus hire|batch of 20(2[5-9])|20(2[5-9]) (batch|pass ?outs?|graduates?)|"
    r"currently (pursuing|enrolled)|(pursuing|completing) (a|your) (bachelor|master|b\.?tech|m\.?tech|degree)",
    re.I,
)
# the stricter subset that still admits a ZERO-experience applicant when the posting also mentions "1+ years"
_FRESHER_OK_RX = re.compile(
    r"new grads?\b|new graduates?|fresh(er)? graduates?|fresh[- ]?grads?\b|freshers?\b|recent(ly)? graduat\w*|final[- ]year students?|"
    r"\b0\s*(-|–|to)\s*\d{1,2}\s*(\+\s*)?(years|yrs)|"
    r"no (prior |previous )?(professional |industry |work |relevant )?experience (is )?(required|needed|necessary)(?!\s+(with|in|of|using|on)\b)|"
    r"(do not|don't|doesn't|does not) (need|require) (any )?(prior |previous )?(work |professional )?experience(?!\s+(with|in|of|using|on)\b)|"
    r"batch of 20(2[5-9])|20(2[5-9]) (batch|pass ?outs?|graduates?)",
    re.I,
)
_NOT_ABOUT_APPLICANT = re.compile(r"mentor|manag|supervis|guid|coach|onboard|\blead|partner with|work(ing)? with", re.I)
_N = r"(?<![\d.])(\d{1,2})(?:\.\d+)?"  # "1.5+ years" -> 1, never the 5 after the decimal point
_Y = r"(?:years?|yrs?)\b"
_EXP_PATTERNS = [
    re.compile(_N + r"\s*" + _Y + r"\s*(?:-|–|to)\s*(\d{1,2})(?:\.\d+)?\s*\+?\s*" + _Y, re.I),  # "2.5 years to 4 years"
    re.compile(_N + r"\s*(?:-|–|to)\s*(\d{1,2})(?:\.\d+)?\s*\+?\s*" + _Y, re.I),
    re.compile(_N + r"\s*\+\s*" + _Y, re.I),
    re.compile(r"(?:minimum|min\.?|at least|atleast)\s*(?:of\s*)?" + _N + r"\s*\+?\s*" + _Y, re.I),
    re.compile(_N + r"\s*" + _Y + r"['’]?\s*(?:of\s*)?(?:[\w/&-]+\s+){0,3}?exp(?:eriences?)?\b", re.I),
    # Indian phrasings: "Experience: 2 Years", "Exp - 2-4 yrs", "Experience Required: 1 year", "experience of 2 years"
    re.compile(r"\b(?:experience|exp)\.?\s*(?:required|level)?\s*(?:[:\-–]|of)\s*(?:minimum\s*|min\.?\s*|at least\s*)?" + _N
               + r"(?:\s*(?:-|–|to)\s*(\d{1,2})(?:\.\d+)?)?\s*\+?\s*" + _Y, re.I),
]
_EXP_MONTHS = re.compile(_N + r"(?:\s*(?:-|–|to)\s*(\d{1,2}))?\s*\+?\s*months?\b", re.I)
_NOT_WORK_HISTORY = re.compile(r"degree|bachelor|b\.?tech|course|stud(y|ies)|program(me)?s?\b|duration|graduation|diploma|"
                               r"education|college|\bschool|university|"
                               r"fixed[- ]term|contract|rotation|bond|service agreement", re.I)
_MONTHS_NOT_EXP = re.compile(r"intern|duration|probation|training|stipend|bond|contract|notice|period|program|project|tenure", re.I)
_WORDNUM = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
            "eight": "8", "nine": "9", "ten": "10"}
_WORDNUM_RX = re.compile(r"\b(zero|one|two|three|four|five|six|seven|eight|nine|ten)\b(\s*\(\d{1,2}\))?"
                         r"(?=\s*\+?\s*(?:(?:-|–|to|or)\s*\w+\s*\+?\s*)?(?:years?|yrs?)\b)", re.I)


# "2+ years of analyzing data with Redshift, Oracle, NoSQL etc. experience", "3+ years of programming in Java": years spent
# doing something are work experience even when the word comes late or never. Not: age, company history, money, perks.
_DOING_RX = re.compile(r"\s*(?:of|in|as|working|writing|building|developing|programming|coding|designing|shipping|securing|engineering|managing|operating)\s+(?!(?:the\s+)?(?:age|old|innovation|"
                       r"excellence|histor\w+|runway|funding|revenue|profit\w*|growth|operations?\b(?! (?:support|engineer|experience))|existence|success|"
                       r"trust|heritage|tradition|combined|commitment|warranty|service\b|serving|business\b|a row|maternity|paternity|vesting|"
                       r"partnership|collaboration|leadership\b|experience in delivering)\b)", re.I)
_BOAST_RX = re.compile(r"(?:\b(?:we|our|company|firm|group|over|nearly|celebrat\w+|past|last|next|spanning|backed by|combined|within)\b[^.\n]{0,18})\Z", re.I)


def experience_years(text: str, title: bool = False) -> list[int] | None:
    """First experience requirement in the text as [min, max] (max may equal min).
    title=True: the text is a job title ("SRE - 1 to 4 Years"), so no 'experience' word is needed nearby."""
    if not text:
        return None
    text = _WORDNUM_RX.sub(lambda m: _WORDNUM[m.group(1).lower()], text)  # "at least two years" -> "at least 2 years"
    best: tuple[int, list[int]] | None = None
    for rx in _EXP_PATTERNS:
        for m in rx.finditer(text):
            window = text[max(0, m.start() - 50): m.end() + 70].lower()
            if not title and "experience" not in window and "exp" not in window:
                if not (_DOING_RX.match(text, m.end()) and int(m.group(1)) <= 12
                        and not _BOAST_RX.search(text[max(0, m.start() - 40): m.start()])):
                    continue
            # "4 year degree", "3 years of study": the number describes the course, not the work history
            # (looked for only up to the word "experience": "5+ years experience, Bachelor's degree" is work history)
            years_end = m.start() + re.search(_Y, m.group(0), re.I).end()
            if _NOT_WORK_HISTORY.search(re.split(r"\bexp", text[years_end: m.end() + 28], maxsplit=1, flags=re.I)[0]):
                continue
            if re.match(r"[^.\n]{0,40}\b(substitut|in lieu)", text[m.end(): m.end() + 60], re.I) \
                    or re.search(r"\(or\s*$", text[max(0, m.start() - 6): m.start()], re.I):
                continue  # "5 years of experience may be substituted for a degree", "(or 4 years of experience)"
            nums = [int(g) for g in m.groups() if g is not None]
            if not nums or nums[0] > 25:
                continue
            rng = [nums[0], nums[-1]]
            if best is None or m.start() < best[0]:
                best = (m.start(), rng)
            break
    if best:
        return best[1]
    # "0-6 months of experience" -> [0, 0]; months only count when no year figure was found (notice periods etc.)
    for m in _EXP_MONTHS.finditer(text):
        window = text[max(0, m.start() - 50): m.end() + 70].lower()
        if not title and "experience" not in window and "exp" not in window:
            continue
        if _MONTHS_NOT_EXP.search(text[max(0, m.start() - 40): m.start()]) or _MONTHS_NOT_EXP.search(text[m.end(): m.end() + 30]):
            continue
        nums = [int(g) for g in m.groups() if g is not None]
        if nums and nums[-1] <= 60:
            return [nums[0] // 12, nums[-1] // 12]
    return None


_BACHELOR_RX = re.compile(r"bachelor|undergrad|\bb\.?\s?s\.?c?\b(?!\w)|\bb\.?\s?tech\b|(?-i:\bB\.E\b|\bBE\b)|\bbca\b|\bmca\b", re.I)
_ELSEWHERE_RX = re.compile(r"[^.\n]{0,30}\b(see|visit|check( out)?|refer to|apply (to|via|through)|go to)\b[^.\n]{0,25}\b(campus|university|student|early)", re.I)
_OUR_TEAM_RX = re.compile(r"\bour (team|people|staff|group|company|engineers)\b|consists? of|made up of|comprised|team of", re.I)


def _early_phrase(desc: str, rx: re.Pattern = _EARLY_DESC_RX) -> str:
    """First explicit 'freshers welcome' style phrase that is about the applicant (not about mentoring juniors)."""
    for m in rx.finditer(desc or ""):
        before, after = desc[max(0, m.start() - 45): m.start()], desc[m.end(): m.end() + 60]
        if _NOT_ABOUT_APPLICANT.search(before):
            continue
        wide = desc[max(0, m.start() - 160): m.start()]
        if (re.search(r"\bph\.?\s?d\b[^.\n]{0,25}$", before, re.I) or re.match(r"\W{0,3}(final[- ]year )?ph\.?\s?d", after, re.I)) \
                and not _BACHELOR_RX.search(wide):
            continue  # "PhD with 0-4 years", "early career (final year PhD students)"
        if _ELSEWHERE_RX.match(after):
            continue  # "if you are a recent graduate, please see our Campus postings"
        if re.search(r"\bfrom\s+$", before, re.I) and re.match(r"\s+to\b", after, re.I) and _OUR_TEAM_RX.search(wide):
            continue  # "our team consists of individuals from new graduates to domain experts"
        return m.group(0).strip().lower()[:40]
    return ""


def _hint_kind(hint: str) -> str:
    """Normalise the level a SOURCE reported ('Entry Level', 'internship', 'Mid-level', 'Junior', ...)."""
    h = (hint or "").lower()
    if not h:
        return ""
    if "intern" in h or "student" in h:
        return "intern"
    entry = any(k in h for k in ("entry", "junior", "graduate", "associate_level", "fresher", "trainee", "beginner"))
    up = any(k in h for k in ("mid", "senior", "lead", "director", "executive", "experienced", "manager", "expert", "staff"))
    if entry and up:
        return ""  # multi-level posting: tells us nothing
    return "entry" if entry else ("up" if up else "")


def seniority_detail(title: str, description: str = "", employment_type: str = "", level_hint: str = "") -> tuple[str, float, list[int] | None, str]:
    """(seniority, fresher_fit 0..1, experience [min,max] or None, why). fit >= 0.8 means a fresher may apply."""
    t, d = title or "", description or ""
    emp = (employment_type or "").lower()
    hk = _hint_kind(level_hint)
    exp = experience_years(d)
    texp = experience_years(t, title=True)  # "SRE - 1 to 4 Years", "SDE 1 (0-1 yrs)"
    if texp and (exp is None or texp[0] > exp[0]):
        exp = texp
    is_intern = bool(_INTERN_RX.search(t) or "intern" in emp or hk == "intern")

    deg = re.search(r"\bDegrees:\s*([^.]*)", d)  # Simplify's degree list
    if (_GRAD_DEGREE_RX.search(t) and not _UG_DEGREE_RX.search(t)) or (
            deg and re.search(r"master|ph\.?d|doctor", deg.group(1), re.I)
            and not re.search(r"bachelor|associate|high school|undergrad", deg.group(1), re.I)):
        return ("intern" if is_intern else "unknown"), 0.3, exp, "Masters/PhD only"
    if re.search(r"\bhigh[- ]school\b|\bsecondary school\b", t, re.I):
        return "intern", 0.1, exp, ""  # for school pupils
    if is_intern:
        return "intern", 1.0, exp, "internship / trainee"
    if _SENIOR_RX.search(_MTS_RX.sub(" ", t)) and not re.search(r"\b(team )?lead(ing)? (generation|gen)\b", t, re.I):
        return "senior", 0.0, exp, ""
    if _STRONG_RX.search(t):
        return "new-grad", 1.0, exp, "new-grad / entry-level title"
    if _FOUNDING_RX.search(t):
        return "mid", 0.25, exp, ""  # founding engineers are expected to own a product area from day one
    if _LEVEL_UP_RX.search(t):
        return "mid", 0.15, exp, ""
    # a hard requirement beats boilerplate ("5+ years ... no prior experience with energy markets needed"); the user has
    # ZERO experience, so even "1+ years" excludes unless the posting explicitly also admits freshers / 0 years
    if exp and exp[0] >= 2:
        return ("mid" if exp[0] <= 4 else "senior"), 0.1, exp, ""
    if exp and exp[0] == 1 and not _early_phrase(d, _FRESHER_OK_RX):
        return "mid", 0.25, exp, ""
    early = _early_phrase(d) or _early_phrase(d, _FRESHER_OK_RX)
    weak_title = bool(_WEAK_RX.search(t))
    if weak_title or hk == "entry":
        why = "junior-level title" if weak_title else "source lists it as entry-level"
        if exp and exp[0] <= 0:
            return "entry", 0.95, exp, why + ", 0 yrs experience"
        return "entry", 0.85, exp, why + ("" if exp or early else ", no experience asked")
    if early:
        return "entry", 0.9, exp, f"posting says '{early}'"
    if exp is not None:
        lo = exp[0]
        if lo <= 0:
            return "entry", 0.95, exp, "posting says 0 yrs experience"
        return ("mid" if lo <= 4 else "senior"), (0.25 if lo == 1 else 0.1), exp, ""
    if hk == "up":
        return "mid", 0.1, exp, ""
    return "unknown", 0.5, exp, ""


def seniority(title: str, description: str = "", employment_type: str = "", level_hint: str = "") -> tuple[str, float, list[int] | None]:
    """Return (seniority, fresher_fit 0..1, experience [min,max] or None)."""
    sen, fit, exp, _ = seniority_detail(title, description, employment_type, level_hint)
    return sen, fit, exp


# -------------------------------------------------------------- role family

_AI_RX = re.compile(
    r"\b(machine learning|ml|mlops|ml ops|deep learning|ai|a\.i\.|artificial intelligence|gen ?ai|generative|llms?|"
    r"nlp|natural language|(computer|machine) vision|cv|vision (engineer|scientist|model|language|ai|ml)\w*|data scien(ce|tist)|applied scien(ce|tist)|research (engineer|scientist)|"
    r"research scientist|perception|reinforcement learning|recommend(ation|er)s? (system|engine|engineer|scientist|ml)\w*|ranking|search relevance|"
    r"speech (recognition|processing|synthesis|technolog\w+|scientist|engineer|ai|ml|research\w*)|"
    r"robotics|autonomy|inference|model(s|ing)? (training|serving)|foundation model|ai agents?|agentic|agent (engineer|developer|systems?)|"
    r"prompt engineer(ing)?|promt engineer|genai|aiml|student researcher|mle)\b",
    re.I,
)
_QUANT_RX = re.compile(r"\b(quant(itative)?|algo(rithmic)? trad(ing|er)|trader|trading|hft|market making)\b", re.I)
_DATA_RX = re.compile(r"\b(data (engineer(ing)?|analysts?|analysis|analytics|platform|infrastructure|products?|management|operations|quality|warehous\w+|"
                      r"model(l)?ing|moderni[sz]ation|migration|extraction|scraping|mining|visuali[sz]ation)|analytics engineer(ing)?|"
                      r"business intel(ligence)?|(power )?bi (developer|analyst|engineer|intern)|power bi|etl|(data|digital|product|web|marketing|people|business) (and|&) analytics|"
                      r"(product|web|digital|customer|advanced|marketing) analytics|(data|analytics) (summer )?(intern|internship|trainee|co-?op))\b", re.I)
_SEC_RX = re.compile(r"\b(security|cyber\w*|appsec|infosec|penetration|pentest\w*|soc analyst|siem|devsecops|secops|threat|vulnerabilit\w+|"
                     r"detection engineer|firewall|iam)\b", re.I)
_DEVOPS_RX = re.compile(r"\b(devops|dev ops|dataops|platform ?ops|site reliability|sre|platform engineer|infrastructure|infra|cloud engineer|kubernetes|systems engineer)\b", re.I)
_QA_RX = re.compile(r"\b(qa|quality assurance|sdet|test(ing)? (engineer|automation)|(software|manual|automation|functional|performance) test(er|ing)?)\b", re.I)
# words that make a title software work by themselves. Plain "engineer" / "engineering" does not: civil, site, drainage and
# production engineers carry it too, so those titles are decided by the description (role_family).
_SWE_RX = re.compile(
    r"\b(software|sw|developer|development engineer|dev engineer|sde|swe|backend|back-end|frontend|front-end|full[- ]?stack|"
    r"mobile|android|ios|web|platform|embedded|firmware|programmer|coder|technical staff|mts|compiler|kernel|device drivers?|linux|windows|"
    r"distributed systems|blockchain|web3|smart contracts?|solidity|rust|golang|java|javascript|python|react|node|php|sql|database|dba|"
    r"game (developer|engineer|programmer)|graphics|graduate engineer trainee|systems? (development )?(engineer|engr)|technology analyst|programmer analyst|"
    r"application (development|support)|api|cloud|iot|ui|ui/ux|(shopify|salesforce|servicenow|dialogflow|mainframe|sap) (\w+ )?(engineer|admin\w*)|"
    r"solutions? engineer(ing)?|forward[- ]deploy(ed|ment)?|(implementation|integrations?) engineer(ing)?|network(ing)? (\w+ )?engineer(ing)?|ux engineer|(it|desktop|technical|product|application) support( engineer)?|"
    r"support engineer|service desk|algorithm(s|ic)?|simulator|computer|information technology|"
    r"technology (intern|analyst|trainee)|(technical|it|sap|abap|mainframe) trainee|abap|it (intern|engineer|analyst))\b|\.net\b|c\+\+",
    re.I,
)
# engineers of an unstated kind: the description has to show it is software
_ENGINEER_RX = re.compile(r"\b(engineer|engineers|engineering|engr|eng|r&d|research (intern|internship|co-?op|analyst|associate|fellow))\b|r&d", re.I)
# other engineering branches, trades and offices, whatever category a list files them under
_BRANCH_RX = re.compile(
    r"\b(maintenance|calibration|\w*metrology|lithograph\w*|fab|fabrication|wafers?|thin films?|coatings?|optical|optics|photonics?|"
    r"thermal|cooling|hvac|piping|welding|tooling|mou?lding|casting|machining|assembly|equipment|packaging|"
    r"civil|site (engineer\w*|supervisor)|structur(al|es?)|geotechnical|transportation|transit|rail|railway|road|roadway|roads|bridge|bridges|highways?|"
    r"drainage|sanitation|water|wastewater|environmental|ehs|sustainability|energy|renewable|solar|wind|power (electronics|systems?|plant|integrity)|"
    r"substation|petroleum|reservoir|drilling|mining|oil|gas|refinery|chemical|chemistry|biolog\w*|biotech\w*|bioprocess|biochem\w*|biomed\w*|pharma\w*|clinical|"
    r"medical|oncology|patholog\w*|aero\w*|propulsion|flight|avionics|homologation|body engineering|chassis|automotive|marine|naval|"
    r"electronics?|electromechanical|mechnical|mechancial|instrumentation|industrial|industrialization|"
    r"(design|chip|ip|full-chip|asic|soc|unit level|core) (validation|verification)|verification engineer|characterization|validation/\w+|design evaluation|"
    r"rtl|ic design|pcie|signal integrity|dft|cell (test|engineering)|cad|bim|draftsman|drafting|3d modell?ing|interior|"
    r"supply chain|logistics|procurement|sourcing|claims|regulatory|journalis\w*|composer|sound engineer|box office|retail|"
    r"quality (control|inspector|engineering)|qc|qaqc|qlty|inspection|inspector|planning engineer|project(s)? (site |associate )?engineer\w*|proposals? engineer\w*|"
    r"estimat(or|ion)|commissioning|surveyor|asset engineer|product certification|homologation|body design|technologist trainee|compliance engineer\w*|"
    r"navigation data|aeronautical|production artist|3d artist|speakers? needed|freelancers?|linguist|translator)\b",
    re.I,
)
_BRANCH_SOFT_RX = re.compile(r"software|\bsw\b|firmware|\bswe\b|\bsde\b|machine learning|\bml\b|\bai\b|artificial intelligence|gen ?ai|developer|development engineer|"
                             r"applied scien|trading|security|data (scien|engineer|analy)|analytics|business intel|full[- ]?stack|backend|frontend|\bcloud\b|devops|\bweb\b|algorithm|computer vision|"
                             r"test automation|automation test|\bsdet\b|programm|\bapi\b|embedded", re.I)
_NONTECH_RX = re.compile(
    r"\b(sales|account (executive|manager)|business development|bdr|sdr|marketing|growth marketer|recruit(er|ing)|talent|"
    r"hr|human resources|people (partner|ops)|finance|accountant|legal|counsel|paralegal|customer (success|support|service)|"
    r"support (specialist|associate|representative)|operations (associate|executive|manager)|ops associate|content writer|"
    r"copywriter|social media|community manager|office (manager|admin)|executive assistant|graphic designer|"
    r"video editor|field|warehouse|driver|delivery|nurse|doctor|teacher|tutor|counsellor|telecaller)\b",
    re.I,
)


# not software work even when the title says "AI" or "engineer": crowd-work gigs, language/dialect panels, other engineering branches, sales
_GIG_RX = re.compile(r"\bai trainer\b|\btrainer project\b|data contributor|(language|dialect|native|fluent)[\w\s-]{0,24}(specialist|speaker|annotator|evaluator|expert)|"
                     r"\bdata annotat|\bannotator\b|voice (and speech )?evaluat|\bsubject matter expert\b|\bsales\b|\bmba\b|"
                     r"\b(electrical|mechanical|civil|chemical|structural|hvac|powertrain|manufacturing)\b|"
                     r"[-–:,(/]\s*(spanish|french|german|italian|arabic|portuguese|japanese|korean|chinese|mandarin|dutch|polish|turkish|"
                     r"russian|vietnamese|thai|indonesian|telugu|tamil|hindi|bengali|bangla|marathi|kannada|malayalam|gujarati|punjabi|urdu)\b", re.I)
_SOFT_RX = re.compile(r"software|firmware|embedded|\bswe\b|\bsde\b|machine learning|\bml\b|developer|data scien|full[- ]?stack|backend|frontend", re.I)
# other engineering branches (chips, hardware, plants, vehicles, materials, field/ops engineering): not software work
_HW_RX = re.compile(
    r"metallurg|\bmaterials?\b|process engineer|\bplant\b|quality engineer|customer quality|\bvehicle\b|vehicle controls|"
    r"controls (engineer|intern|co-?op)|\basic\b|\banalog\b|\blayout\b|\bhardware\b|\brf\b|electromagnet|fluid dynamics|\bcfd\b|"
    r"technician|operations engineering|test engineering|applications? engineer|(product|mechanical|hardware|electrical) design|"
    r"design engineering|change management|design verification|physical design|digital design|(pre|post)[- ]silicon|"
    r"silicon (validation|design|engineer|verification)|\bvlsi\b|\bfpga\b|\bpcb\b|semiconductor|durability|\bmro\b|"
    r"service engineer|field service|power architecture",
    re.I,
)
# "Embedded Hardware" is still hardware, so the exemption here is stricter than _SOFT_RX
_SOFT_HW_RX = re.compile(r"software|firmware|\bswe\b|\bsde\b|machine learning|\bml\b|\bai\b|developer|data scien|full[- ]?stack|"
                         r"backend|frontend|\bcloud\b|devops|\bweb\b|test automation|automation test|\bsdet\b|\bqa\b", re.I)
_HW_DEPT_RX = re.compile(r"\bhardware\b|\basic\b|mechanical|electrical|manufactur|assembly|business development|vehicle design|"
                         r"\bquality\b(?! assurance)|silicon|semiconductor", re.I)
# never a software role, whatever tech word the title also carries ("Software Sales Executive", "BPO Agent", "AI Video Creator")
_HARD_NONTECH_RX = re.compile(
    r"\b(sales|business development|bpo|telecaller|tele-?calling|educator|coordinator|co-ordinator|writer|proofread\w*|"
    r"locali[sz]ation|video creator|content (writer|writing|creator|moderat\w+|specialist|strategist|manager|marketing|editor|"
    r"developer|analyst)|strategist|data collection|contributor|operator|artist|animator|illustrator|graphics? design(er)?|"
    r"navigation data|aeronautical|speakers? needed|language freelancers?|videos? at home|video (editing|making)|campus ambassador|"
    r"content (creation|assistant|author)|creative designer|digital creator|screenwriter|outreach|client servicing|event management)\b|"
    r"\bai content\b|content & video|\bseo\b(?!.*engineer)",
    re.I,
)


_GENERIC_WORDS = set("""intern interns internship internships summer winter spring fall autumn college campus graduate graduates grad
grads university student students trainee trainees apprentice apprentices apprenticeship program programme hire hires
hiring batch fresher freshers no work experience engineering engineer technology tech early career careers associate
applied science sciences research and of the for in to role position opportunity off cycle co op coop new
""".split())
_GENERIC_CORE_RX = re.compile(r"\b(intern|internship|trainee|apprentice|apprenticeship|graduate|grad|campus|fresher)\b", re.I)
_DESC_AI_RX = re.compile(r"machine learning|deep learning|artificial intelligence|\bnlp\b|computer vision|\bllms?\b|"
                         r"generative ai|neural network", re.I)
_DESC_DATA_RX = re.compile(r"data scien|data analy|analytics|\bsql\b|data engineer", re.I)
_DESC_SWE = [re.compile(x, re.I) for x in (
    r"software (engineer|develop|design|product|system|application|solution|team|platform)|\bin software\b|software in\b", r"programming|\bcoding\b|write code|codebase|clean code|code review",
    r"computer science", r"\bdevelopers?\b", r"\bpython\b", r"\bjava\b|\bkotlin\b", r"javascript|typescript|\breact\b|angular|node\.?js|\bvue\b", r"\bc\+\+|\bc#|\.net\b|\bgolang\b|\brust\b",
    r"full[- ]?stack|back[- ]?end|front[- ]?end", r"web (app|develop|service)|mobile app|\bandroid\b|\bios\b", r"algorithms?|data structures", r"\bsql\b|postgres|mysql|mongodb|database",
    r"\baws\b|azure|\bgcp\b|google cloud|cloud (native|infra|platform)", r"docker|kubernetes|\bci/cd\b|devops|terraform", r"\bgit\b|github|gitlab", r"\bapis?\b|microservices?|rest(ful)? ", r"\blinux\b|\bunix\b",
    r"distributed systems?|scalable systems?")]
_DESC_OTHER = [re.compile(x, re.I) for x in (
    r"autocad|solidworks|\brevit\b|\bcatia\b|\bansys\b|\bcad\b|staad", r"mechanical|thermodynam|\bhvac\b|piping", r"\bcivil\b|construction|structural|site (visit|work|supervis)",
    r"electrical engineering|circuit|\bpcb\b|analog|power electronics", r"\bvlsi\b|\brtl\b|verilog|semiconductor|wafer|\basic\b", r"manufactur|assembly line|production line|shop floor|\bplant\b",
    r"chemical|chemistry|laborator|biolog|clinical|pharma", r"supply chain|procurement|vendor development|logistics", r"\bgd&t\b|tolerance|drawings?\b|prototyp(e|ing) parts|\bplc\b|scada", r"aerospace|aircraft|automotive|vehicle")]


def is_generic_title(title: str) -> bool:
    """'Intern', 'College Intern', '(IND) Grad Intern - No Work Experience', '2027 Campus Hire': the title names a
    programme, not a role, so the role has to come from the description."""
    t = title or ""
    if not _GENERIC_CORE_RX.search(t):
        return False
    words = [w for w in re.findall(r"[a-z]+", re.sub(r"\([^)]*\)|\b20\d\d\b", " ", t.lower())) if len(w) > 1]
    return bool(words) and all(w in _GENERIC_WORDS for w in words)


def _family_from_description(desc: str) -> str:
    """The kind of work a description is about, for titles that do not say. Counts different signals, not repeats: one
    mention of "software such as AutoCAD" is no evidence, Python + Git + backend is."""
    d = (desc or "")[:5000]
    sw, other = sum(1 for rx in _DESC_SWE if rx.search(d)), sum(1 for rx in _DESC_OTHER if rx.search(d))
    ai, data = len(_DESC_AI_RX.findall(d)), len(_DESC_DATA_RX.findall(d))
    if sw + min(ai, 3) + min(data, 2) < 2 or other > sw + min(ai, 2):
        return "other"
    if ai >= 2 and ai >= sw - 2:
        return "ai-ml"
    if data >= 3 and sw <= 3:
        return "data"
    return "swe" if sw >= 2 else "ai-ml" if ai else "data"


def may_be_tech(title: str, department: str = "") -> bool:
    """Worth reading the description: a tech title, or one that does not say what kind of work it is."""
    if role_family(title, department, "") in TECH_FAMILIES:
        return True
    return role_family(title, department, _ANY_SOFTWARE_TEXT) in TECH_FAMILIES


_ANY_SOFTWARE_TEXT = "Software engineering in Python and Java: backend APIs, databases, Git, Docker, algorithms."


def role_family(title: str, department: str = "", description: str = "") -> str:
    t, dept = (title or "").replace("_", " "), department or ""  # "2027 Campus Hire_Engineer_SW"
    t = re.sub(r"\b(agentic|gen|applied)ai\b", r"\1 ai", t, flags=re.I)  # "AgenticAI RnD Engineer"
    if _GIG_RX.search(t) and not _SOFT_RX.search(t):
        return "other"
    if _HW_RX.search(t) and not _SOFT_HW_RX.search(t) and not re.search(r"\bsoftware\b", dept, re.I):
        return "other"
    if _BRANCH_RX.search(t) and not _BRANCH_SOFT_RX.search(t):
        return "other"
    if _HW_DEPT_RX.search(dept) and not _SOFT_HW_RX.search(t):
        return "other"  # e.g. Simplify category "Hardware", a "US Business Development" team's "Internship (Engineering)"
    if re.search(r"\bml data (operations|associate)|\bai trainer\b|trainer project|data annotat|\bannotator\b", t, re.I):
        return "other"
    if _HARD_NONTECH_RX.search(t):
        return "other"
    if _NONTECH_RX.search(t) and not re.search(r"engineer|developer|scientist|software", t, re.I):
        return "other"
    if re.search(r"\bdesigner\b|\bux\b", t, re.I) and not re.search(r"engineer|developer|programmer|front-?\s?end|software", t, re.I):
        return "design"  # "Product UI/UX Designer", "Web Designer": not software work
    if re.search(r"product manag|\bapm\b", t, re.I):
        return "product"
    if _QUANT_RX.search(t):
        return "quant"
    if _AI_RX.search(t):
        return "ai-ml"
    if _DATA_RX.search(t):
        return "data"
    if _SEC_RX.search(t) and re.search(r"engineer|analyst|developer|research|intern|trainee|co-?op|associate|specialist|fellow", t, re.I) \
            and not re.search(r"security (guard|officer|supervisor|patrol)|physical security|industrial security", t, re.I):
        return "security"
    if _DEVOPS_RX.search(t):
        return "devops"
    if _QA_RX.search(t):
        if re.search(r"\b(officer|executive|credential\w*|kyc|aml|tax|audits?|assistant)\b|/QA/", t, re.I) \
                and not re.search(r"software|automation|engineer|test", t, re.I):
            return "other"  # pharma, banking and call-centre quality desks
        return "qa"
    if _SWE_RX.search(t):
        # a generic "Software Engineer" on an ML team is still ML work
        if _AI_RX.search(department or "") or re.search(r"\b(ml|ai) (team|platform|infrastructure)\b", (description or "")[:600], re.I):
            return "ai-ml"
        return "swe"
    if re.search(r"product manager|program manager|\bapm\b", t, re.I):
        return "product"
    if re.search(r"designer|ux|ui\b", t, re.I):
        return "design"
    # the source's own category counts only when the title does not say what the work is ("Intern", "Research Intern",
    # "Junior Engineer"): lists file supply-chain and drainage interns under "AI/ML/Data" too
    vague = is_generic_title(t) or bool(_ENGINEER_RX.search(t))
    if vague or re.search(r"analyst|associate|fellow|scholar|resident", t, re.I):
        if re.search(r"\bsoftware\b", dept, re.I):
            return "swe"
        if is_generic_title(t) or re.search(r"research|scien|fellow|scholar|resident", t, re.I):
            if re.search(r"\bai\b|\bml\b|machine learning|data scien", dept, re.I):
                return "ai-ml"
        if re.search(r"\bquant", dept, re.I):
            return "quant"
    if vague:
        return _family_from_description(description)
    return "other"


TECH_FAMILIES = {"ai-ml", "swe", "data", "quant", "devops", "security", "qa"}


# ----------------------------------------------------------- employment type

def employment_type(*texts: str) -> str:
    t = " ".join(x for x in texts if x).lower()
    if re.search(r"\bintern(ship)?\b|\bco-?op\b|trainee|apprentice", t):
        return "intern"
    if re.search(r"contract|freelance|consultant \(contract\)|temporary|\btemp\b|fixed[- ]term", t):
        return "contract"
    if re.search(r"part[- ]?time", t):
        return "part-time"
    if re.search(r"full[- ]?time|permanent|regular|fulltime", t):
        return "full-time"
    return ""


# ------------------------------------------------------------------- salary

_NUM = r"(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_INR_SYM = r"(?:₹|\brs\.?|\binr)"
_FX_SYM = r"(\$|usd|us\$|€|eur|£|gbp|cad|c\$|aud|a\$|sgd|s\$|aed|chf)"
_SAL_CONTEXT = re.compile(
    r"salary|compensation|\bpay\b|pay range|\bctc\b|stipend|base|range|per annum|\blpa\b|/yr|per year|per hour|hourly|"
    r"annual|\bote\b|package|remuneration|\bwage|/month|per month|p\.?a\.?|k/year",
    re.I,
)
_NOT_SAL = re.compile(r"raised|funding|seed|series [a-e]|valuation|revenue|\barr\b|backed by|investors?|customers|users|downloads|assets under", re.I)

_INR_RANGE = re.compile(
    _INR_SYM + r"\s*" + _NUM + r"\s*(lpa|lakhs?|lacs?|l\b|cr|crores?|k\b|thousand)?\s*(?:/-)?\s*(?:-|–|—|to)\s*" + _INR_SYM + r"?\s*"
    + _NUM + r"\s*(lpa|lakhs?|lacs?|l\b|cr|crores?|k\b|thousand)?",
    re.I,
)
_INR_RANGE_NOSYM = re.compile(_NUM + r"\s*(?:-|–|—|to)\s*" + _NUM + r"\s*(lpa|lakhs? per annum|lakhs?|lacs?)\b", re.I)
_INR_SINGLE = re.compile(_INR_SYM + r"\s*" + _NUM + r"\s*(lpa|lakhs?|lacs?|l\b|cr|crores?|k\b|thousand)?", re.I)
_LPA_SINGLE = re.compile(_NUM + r"\s*(lpa)\b", re.I)
_FX_RANGE = re.compile(
    _FX_SYM + r"\s*" + _NUM + r"\s*(k|m)?\s*(?:-|–|—|to)\s*" + _FX_SYM + r"?\s*" + _NUM + r"\s*(k|m)?",
    re.I,
)
# one figure, and only right beside the word for pay or its period: "Salary: USD 65,000 per annum"
_FX_SINGLE = re.compile(r"(?:(?:salary|compensation|base pay|pay rate|hourly rate)\W{0,3}(?:is |of |: ?)?)" + _FX_SYM + r"\s*" + _NUM + r"\s*(k)?\b|"
                        + _FX_SYM + r"\s*" + _NUM + r"\s*(k)?(?= ?(?:usd|eur|gbp)? ?(?:per annum|per year|a year|annually|per hour|an hour|/ ?hour|/ ?hr|/ ?yr|per month|a month)\b)", re.I)
_FX_CODE = {"$": "USD", "usd": "USD", "us$": "USD", "€": "EUR", "eur": "EUR", "£": "GBP", "gbp": "GBP", "cad": "CAD",
            "c$": "CAD", "aud": "AUD", "a$": "AUD", "sgd": "SGD", "s$": "SGD", "aed": "AED", "chf": "CHF"}


def _num(s: str) -> float:
    return float(s.replace(",", ""))


def _inr_unit(value: float, unit: str | None) -> float:
    u = (unit or "").lower()
    if u in ("lpa", "lakh", "lakhs", "lac", "lacs", "l"):
        return value * 100_000
    if u in ("cr", "crore", "crores"):
        return value * 10_000_000
    if u in ("k", "thousand"):
        return value * 1_000
    return value


# the unit written right after the amount ("₹2 L–₹3.5 L a year", "$30 an hour") settles it
_PER_RX = re.compile(r"^\s*(?:/-)?\s*\+?\s*(?:per|an?|/)\s*(hour|hr|day|week|month|mo|year|yr|annum)\b", re.I)
_PER = {"hour": "hour", "hr": "hour", "day": "day", "week": "week", "month": "month", "mo": "month", "year": "year", "yr": "year",
        "annum": "year"}
_LAKH_RX = re.compile(r"\d\s*(?:lpa|lakhs?|lacs?|l|cr|crores?)\b", re.I)
_MONTHLY_RX = re.compile(r"per month|/ ?mo(nth)?\b|monthly|(?<!\d)(?<!\d )p\.?m\.?\b|stipend", re.I)  # not "5 pm"


def _period(window: str, amount: float, currency: str, quoted: str = "", after: str = "") -> str:
    m = _PER_RX.search(after)
    if m:
        return _PER[m.group(1).lower()]
    w = window.lower()
    if re.search(r"\d\s*(?:lpa|crores?|cr)\b", quoted, re.I) or (currency != "INR" and amount >= 20_000):
        return "year"  # whatever else the sentence mentions ("Monthly company events // $150,000-190,000")
    if re.search(r"per hour|/ ?hr\b|/ ?hour|hourly|an hour", w):
        return "hour"
    if currency != "INR" and 300 <= amount < 5_000 and re.search(r"per week|a week|/ ?w(ee)?k\b|weekly", w):
        return "week"
    if currency != "INR" and 1_500 <= amount < 20_000:
        return "month"  # "$10,000", next to a yearly benefit: no salary in these currencies is that low
    if _MONTHLY_RX.search(w):
        return "month"
    if re.search(r"per annum|p\.?a\.?\b|annual|per year|/ ?y(ea)?r|\blpa\b|yearly|ctc", w):
        return "year"
    if currency == "INR":
        if _LAKH_RX.search(quoted) and not _MONTHLY_RX.search(w):
            return "year"  # "₹2-3.5 lakhs": pay quoted in lakhs is yearly unless it says otherwise
        return "year" if amount >= 400_000 else "month"
    if amount < 500:
        return "hour"
    if amount < 20_000:
        return "month"
    return "year"


def salary_from_text(text: str) -> dict | None:
    """Best-effort salary extraction. Returns {min, max, currency, period, text} in absolute units."""
    if not text:
        return None
    for rx, kind in ((_INR_RANGE, "inr"), (_FX_RANGE, "fx"), (_INR_RANGE_NOSYM, "lpa"), (_INR_SINGLE, "inr1"), (_LPA_SINGLE, "lpa1"), (_FX_SINGLE, "fx1")):
        for m in rx.finditer(text):
            window = text[max(0, m.start() - 80): m.end() + 60]
            if not _SAL_CONTEXT.search(window) or _NOT_SAL.search(text[max(0, m.start() - 40): m.end() + 30]) \
                    or re.match(r"\s*per (?:patient|customer|user|unit|project)\b", text[m.end(): m.end() + 20], re.I):
                continue
            g = m.groups()
            if kind == "inr":
                lo_unit, hi_unit = g[1] or g[3], g[3] or g[1]
                lo, hi = _inr_unit(_num(g[0]), lo_unit), _inr_unit(_num(g[2]), hi_unit)
                cur = "INR"
            elif kind == "fx":
                cur = _FX_CODE.get(g[0].lower(), "USD")
                mult_lo = {"k": 1e3, "m": 1e6}.get((g[2] or g[5] or "").lower(), 1)
                mult_hi = {"k": 1e3, "m": 1e6}.get((g[5] or g[2] or "").lower(), 1)
                lo, hi = _num(g[1]) * mult_lo, _num(g[4]) * mult_hi
            elif kind == "fx1":
                sym, num, k = g[:3] if g[0] else g[3:]
                cur, lo = _FX_CODE.get(sym.lower(), "USD"), _num(num) * (1e3 if k else 1)
                hi = lo
            elif kind == "lpa":
                lo, hi = _num(g[0]) * 100_000, _num(g[1]) * 100_000
                cur = "INR"
            elif kind == "inr1":
                lo = hi = _inr_unit(_num(g[0]), g[1])
                cur = "INR"
            else:
                lo = hi = _num(g[0]) * 100_000
                cur = "INR"
            if lo <= 0 or hi <= 0:
                continue
            if hi < lo:
                lo, hi = hi, lo
            if hi > lo * 20:  # nonsense range
                continue
            if kind == "fx1" and re.search(r"isk|jpy|krw|budget|allowance|reimburs|learning|wellness|relocation|bonus of", text[max(0, m.start() - 60): m.end() + 40], re.I):
                continue  # "ISK $725,000", a budget or a perk
            period = _period(window, hi, cur, m.group(0), text[m.end(): m.end() + 24])
            if cur != "INR" and ((period in ("month", "year") and hi < 500) or (period == "year" and hi < 8_000)):
                continue  # "$125 a month for your phone", "learning budget of USD 2,000 per year"
            return {"min": lo, "max": hi, "currency": cur, "period": period, "text": m.group(0).strip(), "source": "posting-text"}
    return None


def structured_salary(min_v, max_v, currency: str | None, period: str | None, text: str = "", source: str = "ats") -> dict | None:
    try:
        lo = float(min_v) if min_v not in (None, "") else None
        hi = float(max_v) if max_v not in (None, "") else None
    except (TypeError, ValueError):
        return None
    if lo is None and hi is None:
        return None
    lo = lo if lo is not None else hi
    hi = hi if hi is not None else lo
    p = (period or "").lower()
    if any(k in p for k in ("hour", "hr")):
        per = "hour"
    elif "month" in p:
        per = "month"
    elif "week" in p:
        per = "week"
    elif "day" in p:
        per = "day"
    else:
        per = "year"
    return {"min": lo, "max": hi, "currency": (currency or "USD").upper(), "period": per, "text": text, "source": source}


# ------------------------------------------------------------- one-stop call

_TITLE_SPLIT_RX = re.compile(r"\s[-–—|]\s|[(),/:;]|\s[-–—]|[-–—]\s")
_TITLE_REGIONS = [(name, rx) for name, rx in _SCOPE if name in ("europe", "americas", "latam")]


def title_geo(title: str) -> tuple[list[str], str]:
    """Countries / region a TITLE locks the job to: 'Junior SWE (Brazil/Mexico)', 'Analyst – Latin America', 'Intern (USA)'."""
    countries: list[str] = []
    scope = ""
    for seg in _TITLE_SPLIT_RX.split(title or ""):
        seg = seg.strip()
        if not seg or len(seg) > 60:
            continue
        for c in detect_countries(seg):
            if c not in countries:
                countries.append(c)
        if not scope:
            scope = next((name for name, rx in _TITLE_REGIONS if rx.search(seg)), "")
    return countries, scope


def classify_job(job) -> None:
    """Fill classification fields on a radar.models.Job in place."""
    loc_text = " | ".join([job.location] + list(job.locations or []))
    flags = job.extra.get("remote_flags") if isinstance(job.extra, dict) else None
    remote, scope = remote_info(loc_text + " " + (job.title or ""), flags)
    if job.remote and not remote:
        remote = job.remote
        if remote == "remote" and not scope:
            scope = remote_info(loc_text + " remote")[1]
    job.remote, job.remote_scope = remote, scope or job.remote_scope
    job.countries = detect_countries([loc_text], job.countries)
    tcs, tscope = title_geo(job.title)
    if tcs or tscope:
        job.countries += [c for c in tcs if c not in job.countries]
        # a country / region in the title overrides a "worldwide" location ("Anywhere" + "Junior SWE (Brazil/Mexico)")
        if job.remote == "remote" and "IN" not in tcs and job.remote_scope in ("worldwide", "unspecified", ""):
            job.remote_scope = tscope or "unspecified"
    if job.remote == "remote" and job.remote_scope in ("", "unspecified") and job.countries:
        # "Remote - United States" style strings
        job.remote_scope = "india" if "IN" in job.countries else ("americas" if job.countries[0] in ("US", "CA") else
                                                                    "europe" if job.countries[0] in EUROPE_CODES else job.remote_scope)
    desc = job.description or ""
    job.employment_type = job.employment_type or employment_type(job.title, job.extra.get("commitment", "") if isinstance(job.extra, dict) else "")
    sen, fit, exp, why = seniority_detail(job.title, desc, job.employment_type, job.extra.get("level_hint", "") if isinstance(job.extra, dict) else "")
    job.seniority, job.fresher_fit, job.experience_years = sen, fit, exp
    if why and isinstance(job.extra, dict):
        job.extra["fresher_why"] = why
    if sen == "intern" and not job.employment_type:
        job.employment_type = "intern"
    job.role_family = role_family(job.title, job.department, desc)
    vtext = desc + " " + (job.title or "")
    job.visa_sponsorship = visa_sponsorship(vtext)
    if isinstance(job.extra, dict) and _RELOC_RX.search(desc):
        job.extra["relocation"] = True  # informational only: relocation without a visa does not make a foreign job eligible
    job.eligible_india = eligible_for_india(job.countries, job.remote, job.remote_scope, job.visa_sponsorship,
                                            work_auth_blocked(vtext))
    if isinstance(job.extra, dict):
        listed = aifin.member(job.company_key, job.company_domain)
        says = "" if listed else aifin.text_says(desc)
        if listed or says:
            job.extra["aifin"] = says or listed.get("what") or "AI + finance"
            # these companies are wanted wherever they are: only a posting that rules an Indian citizen out is left aside
            if job.eligible_india == "no" and not work_auth_blocked(vtext) and visa_stance(vtext) != "no":
                job.eligible_india = "abroad"
    if not job.salary:
        job.salary = salary_from_text(desc)
