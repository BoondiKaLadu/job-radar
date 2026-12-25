"""Compensation: normalise posted salaries and estimate pay when a posting doesn't say.

Order of evidence:
  1. salary posted in the job (ATS field or text)        -> source "posted"
  2. published fresher track at a mass recruiter          -> source "<CO> track (published, approx.)"
  3. company band (curated fresher CTC range, BANDS)      -> source "company band (estimate)"
  4. company pay tier (curated, approximate fresher CTC)  -> source "company tier (estimate)"
  5. category / startup default                           -> source "category default (estimate)"

Tier bands are first-year fresher CTC in India, INR lakhs per annum (LPA). They are rough public
figures (levels.fyi, AmbitionBox, campus-offer reports) and are always labelled as estimates.
A job outside India is estimated on its own country's scale instead (US_TIERS, PAY_LEVEL).
"""
from __future__ import annotations

import re

TIERS = {  # tier: (low, high) LPA
    "S": (45, 100),
    "A": (25, 45),
    "B": (15, 25),
    "C": (8, 15),
    "D": (3.5, 8),
}
# First-year pay of a new software graduate in the US, thousand USD. Checked against the salaries that companies post for
# such roles (53 postings, Dec 2026): the middle half is 110-164, the median 140.
US_TIERS = {"S": (200, 350), "A": (140, 190), "B": (110, 150), "C": (90, 120), "D": (70, 95)}
# the same role elsewhere, relative to the US (rough)
PAY_LEVEL = {"US": 1.0, "CH": 0.85, "IL": 0.7, "CA": 0.62, "AU": 0.62, "GB": 0.6, "SG": 0.55, "IE": 0.55, "DK": 0.55, "DE": 0.52, "NL": 0.52,
             "NO": 0.5, "AE": 0.5, "HK": 0.5, "LU": 0.5, "AT": 0.48, "FR": 0.45, "BE": 0.45, "NZ": 0.45, "SE": 0.42, "FI": 0.42, "JP": 0.42,
             "KR": 0.42, "ES": 0.33, "IT": 0.33, "PT": 0.3, "PL": 0.33, "CZ": 0.33, "EE": 0.33, "TW": 0.33, "LT": 0.3, "LV": 0.28, "SK": 0.28,
             "HU": 0.28, "RO": 0.28, "GR": 0.25, "BG": 0.25, "CY": 0.33, "MT": 0.33}
CATEGORY_TIER = {
    "quant": "S", "bigtech": "B", "global-product": "A", "ai-lab": "A", "ai-startup": "B", "remote-global": "B",
    "finance-mnc": "B", "semis": "B", "india-unicorn": "B", "india-saas": "B", "india-ai": "C", "india-startup": "C",
    "india-deeptech": "C", "it-services": "D", "mass-recruiter": "D",
}
# company_key -> tier, where the company differs from its category default
OVERRIDES = {
    "deshawindia": "S", "towerresearchcapital": "S", "gravitonresearchcapital": "S", "quadeye": "S", "alphagrep": "S",
    "nksecuritiesresearch": "S", "arcesium": "A", "futuresfirst": "B", "goldmansachs": "A", "morganstanley": "B",
    "flipkart": "A", "phonepe": "A", "cred": "A", "razorpay": "A", "meesho": "A", "zepto": "A", "groww": "A",
    "postman": "A", "browserstack": "A", "rubrik": "A", "rippling": "A", "uber": "A", "atlassian": "A",
    "databricks": "A", "medianet": "A", "directi": "A", "sprinklr": "B", "zoho": "C", "freshworks": "B",
    "swiggy": "B", "eternalzomato": "B", "eternal": "B", "dreamsports": "A", "games24x7": "B", "zerodha": "B",
    "juspay": "B", "zeta": "B", "myntra": "B", "paytm": "B", "oracle": "B", "cisco": "B", "ibm": "C", "dell": "C",
    "hp": "C", "samsungrdindia": "B", "thoughtworks": "C", "walmartglobaltech": "A", "target": "B",
    "sahaj": "B", "sahajsoftware": "B", "fractalanalytics": "C", "musigma": "D", "latentviewanalytics": "D",
    "tigeranalytics": "C", "tredence": "C", "mercedesbenzrdindia": "C", "bosch": "C", "siemens": "C",
    # quant / HFT (boards in data/companies.json and bigtech_more.PRIORITY_BOARDS)
    "janestreet": "S", "optiver": "S", "imc": "S", "imctrading": "S", "citadel": "S", "citadelsecurities": "S",
    "hudsonrivertrading": "S", "jumptrading": "S", "twosigma": "S", "squarepointcapital": "S", "akunacapital": "S",
    "drw": "S", "deshaw": "S", "flowtraders": "S", "virtufinancial": "A", "worldquant": "A", "mavensecurities": "A",
    "aptportfolio": "A",
    # big tech / product companies reached through radar/bigtech.py + radar/bigtech_more.py
    "walmartglobal": "A", "samsara": "A", "datadog": "A", "gitlab": "A", "roblox": "A", "figma": "A", "palantir": "A",
    "spotify": "A", "plaid": "A", "westerndigital": "B", "infineon": "C", "ericsson": "C",
    "statestreet": "C", "citi": "C", "hsbc": "C", "intel": "B", "appliedmaterials": "B", "analogdevices": "B",
    "kla": "B", "globalfoundries": "B", "motorola": "C", "vanguard": "C", "warnerbrosdiscovery": "B",
    # large employers whose fresher pay in India is not what "big tech" suggests
    "apple": "A", "meta": "A", "linkedin": "A", "netflix": "A", "bytedance": "A", "tiktok": "A", "crowdstrike": "A", "broadcom": "A",
    "genpact": "D", "ntt": "D", "nttdata": "D", "crowe": "D", "equifax": "C", "philips": "C", "airbus": "C", "generalmotors": "C",
    "northerntrust": "C", "zebra": "C", "bose": "C", "caci": "C", "ciena": "B", "lowes": "B", "autodesk": "B", "tesco": "C", "nokia": "C",
    "netapp": "B", "commvault": "B", "junipernetworks": "B", "barclays": "C",
}
# Company-specific first-year fresher CTC bands in India (LPA, incl. joining bonus / first-year stock where usual).
# Rough public figures (campus-placement reports, levels.fyi India new-grad entries), always shown as estimates.
# Checked before OVERRIDES so the top payers are ranked apart from each other, not lumped into one tier.
BANDS = {
    "uber": (45, 60), "atlassian": (45, 60), "microsoft": (40, 52), "rubrik": (40, 55), "google": (32, 45),
    "amazon": (28, 45), "nvidia": (30, 45), "salesforce": (32, 45), "servicenow": (30, 42), "intuit": (30, 40),
    "nutanix": (30, 40), "adobe": (28, 42), "databricks": (35, 50), "visa": (25, 35), "paypal": (25, 35),
    "walmartglobal": (25, 33), "swiggy": (25, 35), "cisco": (20, 30), "goldmansachs": (20, 30), "qualcomm": (18, 26),
    "morganstanley": (18, 25), "oracle": (15, 25), "mastercard": (15, 22), "jpmorganchase": (15, 20),
    "hewlettpackardenterprise": (15, 20), "micron": (15, 20), "westerndigital": (15, 20), "citi": (10, 14),
    "hp": (10, 14), "infineon": (8, 12), "statestreet": (7, 10), "ericsson": (6, 9), "ibm": (4.5, 8),
}
# Specific fresher tracks at mass recruiters (approx. published CTC, LPA)
TRACKS = [
    ("tcs", r"prime", (9, 11.5)), ("tcs", r"digital", (7, 7.5)), ("tcs", r"ninja", (3.4, 4)),
    ("infosys", r"power programmer|specialist programmer", (9.5, 21)), ("infosys", r"digital specialist|dse", (6, 6.5)),
    ("infosys", r"systems engineer", (3.6, 4)), ("wipro", r"turbo", (6, 6.5)), ("wipro", r"elite|nlth", (3.5, 4)),
    ("cognizant", r"genc pro|elevate", (5, 6)), ("cognizant", r"genc next", (6.75, 7)), ("cognizant", r"genc", (4, 4.5)),
    ("accenture", r"advanced|aase", (6.5, 7)), ("accenture", r"associate software engineer|ase", (4.5, 4.6)),
    ("capgemini", r"senior analyst|excellencer", (7, 7.5)), ("capgemini", r"analyst", (4, 4.25)),
]

STAGE_TIER = {"pre-seed": "C", "seed": "C", "series-a": "B", "series-b": "B", "series-c": "A", "series-d": "A"}


def tier_for(company_key: str, cat: str = "") -> str | None:
    return OVERRIDES.get(company_key) or CATEGORY_TIER.get(cat)


def _annual(value: float, period: str) -> float:
    return {"hour": value * 2000, "day": value * 250, "week": value * 50, "month": value * 12}.get(period, value)


def normalise_salary(sal: dict | None, fx: dict) -> dict | None:
    """Posted salary -> annual INR LPA and USD."""
    if not sal:
        return None
    cur = (sal.get("currency") or "USD").upper()
    rate = fx.get(cur)
    inr_rate = fx.get("INR", 88.0)
    if not rate:
        return None
    lo = _annual(float(sal["min"]), sal.get("period", "year"))
    hi = _annual(float(sal["max"]), sal.get("period", "year"))
    usd_lo, usd_hi = lo / rate, hi / rate
    if usd_hi < (100 if sal.get("period") == "month" else 1000) or usd_lo > 2_000_000:  # junk; Rs 5,000 a month is a real stipend
        return None
    return {
        "usd_low": round(usd_lo), "usd_high": round(usd_hi),
        "lpa_low": round(usd_lo * inr_rate / 1e5, 1), "lpa_high": round(usd_hi * inr_rate / 1e5, 1),
        "currency": cur, "period": sal.get("period", "year"), "text": sal.get("text", ""), "source": "posted",
        "is_stipend": sal.get("period") == "month" and usd_hi * inr_rate / 12 < 150_000,
    }


def pay_text(comp: dict | None) -> str:
    """"₹25,000–30,000 a month", "₹20–30 LPA (est.)", "" when the pay is not known."""
    if not comp or not comp.get("lpa_high"):
        return ""
    lo, hi = comp["lpa_low"], comp["lpa_high"]
    if comp.get("is_stipend"):
        a, b = (f"{round(x * 1e5 / 12, -2):,.0f}" for x in (lo, hi))
        return f"₹{a} a month" if a == b else f"₹{a}–{b} a month"
    if comp.get("period") == "hour" and comp.get("usd_low"):  # often part-time: a yearly figure would mislead
        a, b = round(comp["usd_low"] / 2000), round(comp["usd_high"] / 2000)
        return f"${a} an hour" if a == b else f"${a}–{b} an hour"
    return (f"₹{lo:g} LPA" if lo == hi else f"₹{lo:g}–{hi:g} LPA") + ("" if comp.get("source") == "posted" else " (est.)")


def _abroad(company_key: str, cat: str, stage: str, country: str, intern: bool, inr_rate: float) -> dict:
    if intern or country not in PAY_LEVEL:  # a three-month stipend is no yearly salary: not guessed
        return {"source": "unknown", "tier": ""}
    if company_key in BANDS:  # what a company pays in India tells its class, not its pay abroad
        mid = sum(BANDS[company_key]) / 2
        tier = "A" if mid >= 28 else "B" if mid >= 20 else "C"
    else:
        tier = OVERRIDES.get(company_key) or {"quant": "S", "ai-lab": "A"}.get(cat, "B")
    lo, hi = (x * PAY_LEVEL[country] * 1000 * inr_rate / 1e5 for x in US_TIERS[tier])
    res = _band(round(lo), round(hi), inr_rate, f"typical new-graduate pay in {country} (estimate)")
    res["tier"] = tier_of_lpa((lo + hi) / 2)
    return res


def estimate(company_key: str, cat: str, title: str, fx: dict, intern: bool = False, stage: str = "", countries: list[str] | None = None) -> dict:
    inr_rate = fx.get("INR", 88.0)
    if countries and "IN" not in countries:
        return _abroad(company_key, cat, stage, countries[0], intern, inr_rate)
    for co, rx, (lo, hi) in TRACKS:
        if company_key.startswith(co) and re.search(rx, title or "", re.I):
            return _band(lo, hi, inr_rate, f"{co.upper()} track (published, approx.)")
    if company_key in BANDS:
        lo, hi = BANDS[company_key]
        res = _band(lo, hi, inr_rate, "company band (estimate)")
        res["tier"] = tier_of_lpa((lo + hi) / 2)
        if intern:
            res["note"] = "intern stipend is usually ~1/12 of this per month or less"
        return res
    tier = tier_for(company_key, cat) or STAGE_TIER.get(stage)
    if tier:
        lo, hi = TIERS[tier]
        res = _band(lo, hi, inr_rate, "company tier (estimate)" if company_key in OVERRIDES or cat else "funding stage (estimate)")
        res["tier"] = tier
        if intern:
            res["note"] = "intern stipend is usually ~1/12 of this per month or less"
        return res
    return {"source": "unknown", "tier": ""}


def _band(lo: float, hi: float, inr_rate: float, source: str) -> dict:
    return {"lpa_low": lo, "lpa_high": hi, "usd_low": round(lo * 1e5 / inr_rate), "usd_high": round(hi * 1e5 / inr_rate),
            "source": source}


def tier_of_lpa(lpa: float | None) -> str:
    if lpa is None:
        return ""
    for t, (lo, _hi) in TIERS.items():
        if lpa >= lo:
            return t
    return "D"
