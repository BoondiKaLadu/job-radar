"""Compensation: normalise posted salaries and estimate pay when a posting doesn't say.

Order of evidence:
  1. salary posted in the job (ATS field or text)        -> source "posted"
  2. company pay tier (curated, approximate fresher CTC)  -> source "company tier (estimate)"
  3. category / startup default                           -> source "category default (estimate)"

Tier bands are first-year fresher CTC in India, INR lakhs per annum (LPA). They are rough public
figures (levels.fyi, AmbitionBox, campus-offer reports) and are always labelled as estimates.
"""
from __future__ import annotations

TIERS = {  # tier: (low, high) LPA
    "S": (45, 100),
    "A": (25, 45),
    "B": (15, 25),
    "C": (8, 15),
    "D": (3.5, 8),
}
CATEGORY_TIER = {
    "quant": "S", "bigtech": "A", "global-product": "A", "ai-lab": "A", "ai-startup": "B", "remote-global": "B",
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
    if usd_hi < 1000 or usd_lo > 2_000_000:  # junk
        return None
    return {
        "usd_low": round(usd_lo), "usd_high": round(usd_hi),
        "lpa_low": round(usd_lo * inr_rate / 1e5, 1), "lpa_high": round(usd_hi * inr_rate / 1e5, 1),
        "currency": cur, "period": sal.get("period", "year"), "text": sal.get("text", ""), "source": "posted",
        "is_stipend": sal.get("period") == "month" and usd_hi * inr_rate / 12 < 150_000,
    }


def estimate(company_key: str, cat: str, title: str, fx: dict, intern: bool = False, stage: str = "") -> dict:
    inr_rate = fx.get("INR", 88.0)
    import re

    for co, rx, (lo, hi) in TRACKS:
        if company_key.startswith(co) and re.search(rx, title or "", re.I):
            return _band(lo, hi, inr_rate, f"{co.upper()} track (published, approx.)")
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
