"""Offline checks for radar/bigtech.py + radar/bigtech_more.py helpers and the comp bands they rely on.
Run: python tests/test_bigtech.py   (no network)"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from radar import bigtech as bt  # noqa: E402
from radar import bigtech_more as bm  # noqa: E402
from radar import comp  # noqa: E402
from radar.util import company_key  # noqa: E402

FX = {"USD": 1.0, "INR": 88.0}


def test_wd_country_facet_nested():
    facets = [
        {"facetParameter": "jobFamilyGroup", "values": [{"id": "x", "descriptor": "Engineering", "count": 9}]},
        {"facetParameter": "locationMainGroup", "values": [
            {"facetParameter": "locationCountry", "values": [
                {"id": "bc33aa3152ec42d4995f4791a106ed09", "descriptor": "United States", "count": 400},
                {"id": bt.WD_INDIA, "descriptor": "India", "count": 37},
            ]},
        ]},
    ]
    assert bt.wd_country_facet(facets) == ("locationCountry", 37)
    assert bt.wd_india_facet(facets) == ("locationCountry", [bt.WD_INDIA], 37)
    assert bt.wd_country_facet([]) is None and bt.wd_country_facet(None) is None


def test_wd_india_facet_location_sites():
    facets = [{"facetParameter": "locations", "values": [
        {"id": "a1", "descriptor": "India, Bangalore", "count": 80},
        {"id": "a2", "descriptor": "Virtual India", "count": 5},
        {"id": "a3", "descriptor": "US, California, Santa Clara", "count": 300},
    ]}]
    param, ids, n = bt.wd_india_facet(facets)
    assert param == "locations" and ids == ["a1", "a2"] and n == 85
    assert bt.wd_india_facet([{"facetParameter": "timeType", "values": [{"id": "t", "descriptor": "India"}]}]) is None


class FakeWorkday:
    """Stands in for Http: one tenant with an India country facet, an intern posting and a plain-title posting."""

    def __init__(self):
        self.posts = 0
        self.details = 0

    def post_json(self, url, json=None, headers=None):
        self.posts += 1
        if json["limit"] == 1:
            return {"facets": [{"facetParameter": "locationCountry",
                                "values": [{"id": bt.WD_INDIA, "descriptor": "India", "count": 2}]}]}
        if json["appliedFacets"] and json["searchText"] in ("", "intern") and json["offset"] == 0:
            return {"jobPostings": [{"title": "Software Engineer Intern", "externalPath": "/job/Bangalore/Intern_R1"},
                                    {"title": "Software Engineer", "externalPath": "/job/Bangalore/SWE_R2"},
                                    {"title": "Data Engineer", "externalPath": "/job/Pune/DE_R3"}]}
        return {"jobPostings": []}

    def get_json(self, url, headers=None):
        self.details += 1
        req = url.rsplit("_", 1)[-1]
        desc = {"R1": "Pursuing a BTech in CS.", "R2": "2+ years of experience in Java.",
                "R3": "BTech in CS. Freshers welcome, no prior experience needed."}[req]
        return {"jobPostingInfo": {"jobDescription": f"<p>{desc}</p>", "location": "Bangalore, India", "jobReqId": req,
                                   "country": {"descriptor": "India"}, "externalUrl": f"https://x.test/{req}"}}


def test_workday_early_india_scope_and_budget():
    http = FakeWorkday()
    jobs = bt.workday_early(http, "acme|wd1|External", "Acme")
    titles = sorted(j.title for j in jobs)
    assert titles == ["Data Engineer", "Software Engineer Intern"], titles  # R2 asks for 2+ years: dropped
    assert http.details == 3 and http.posts == 1 + 1 + len(bt.EARLY_KW)  # small India scope: one list page
    http = FakeWorkday()
    jobs = bt.workday_early(http, "acme|wd1|External", "Acme", india_list_max=1)  # large scope: keyword searches
    assert sorted(j.title for j in jobs) == ["Data Engineer", "Software Engineer Intern"]
    assert http.posts == 1 + 2 * len(bt.EARLY_KW)
    http = FakeWorkday()
    assert bt.workday_early(http, "acme|wd1|External", "Acme", budget=0) == []
    assert http.posts == 1 and http.details == 0  # only the facet-discovery request, nothing after the budget


def test_tech_candidate():
    assert bt.tech_candidate("Software Engineer")
    assert bt.tech_candidate("Machine Learning Engineer")
    assert not bt.tech_candidate("Platform Software Engineer 2")
    assert not bt.tech_candidate("Senior Software Engineer")
    assert not bt.tech_candidate("ASIC DFT Engineer - 4 to 8 yrs")
    assert not bt.tech_candidate("Accounts Payable Specialist")
    assert not bt.tech_candidate("")


def test_level_hint_and_early_title():
    assert bt._level_hint("Software Engineering Intern") == "internship"
    assert bt._early_title("Associate Member of Technical Staff")
    assert bt._early_title("2027 Campus Hire_Engineer_SW")
    assert not bt._early_title("Staff Software Engineer")


def test_google_rows():
    row = ["123", "Software Engineer, Early Career", None, [None, "<p>Build things</p>"], [None, "<p>BS in CS</p>"],
           None, None, "Google", None, [["Bengaluru, Karnataka, India", [], "Bengaluru", None, "KA", "IN"]]]
    blob = json.dumps([[row], None, 1, 20])
    html = f"<script>AF_initDataCallback({{key: 'ds:1', hash: '2', data:{blob}, sideChannel: {{}}}});</script>"
    rows = bm._g_rows(html)
    assert len(rows) == 1 and rows[0][1] == "Software Engineer, Early Career"
    assert bm._g_html(rows[0], 3) == "<p>Build things</p>" and bm._g_html(rows[0], 99) == ""
    assert bm._g_rows("<html>nothing</html>") == []
    assert bm._slug("Software Engineer, Early Career") == "software-engineer-early-career"
    assert bm._epoch_iso(0).startswith("1970-01-01") and bm._epoch_iso("x") is None


def test_atlassian_location():
    assert bm._atl_loc("Bengaluru - India -   Bengaluru,  560071 India") == "Bengaluru, India"
    assert bm._atl_loc("Remote - India - Remote") == "Remote - India"
    assert bm._atl_loc("Remote") == "Remote" and bm._atl_loc("") == ""


def test_priority_boards_shape():
    seen = set()
    for b in bm.PRIORITY_BOARDS:
        assert {"name", "ats", "slug", "domain", "cat"} <= set(b), b
        assert b["ats"] in {"greenhouse", "lever", "ashby", "smartrecruiters"}, b
        assert b["cat"] in comp.CATEGORY_TIER, b
        assert (b["ats"], b["slug"].lower()) not in seen, b
        seen.add((b["ats"], b["slug"].lower()))
        assert comp.tier_for(company_key(b["name"]), b["cat"]), b


def test_workday_boards_shape():
    slugs = set()
    for b in bt.WORKDAY_BOARDS:
        tenant, wd, site = b["slug"].split("|")
        assert tenant and wd.startswith("wd") and site, b
        assert b["slug"] not in slugs, b
        slugs.add(b["slug"])
        assert comp.tier_for(company_key(b["name"]), b.get("cat", "")), b


def test_sources_unique_and_full():
    names = [s.name for s in bt.SOURCES] + [s.name for s in bm.SOURCES]
    assert len(names) == len(set(names)), names
    for s in bm.SOURCES:
        assert s.mode == "full" and callable(s.fn), s.name


def test_comp_bands_rank_top_payers():
    for key, (lo, hi) in comp.BANDS.items():
        assert 0 < lo < hi, key
    est = {k: comp.estimate(k, "bigtech", "Software Engineer", FX) for k in ("uber", "google", "ibm", "janestreet")}
    assert est["uber"]["source"] == "company band (estimate)" and est["uber"]["tier"] == "S"
    assert est["google"]["lpa_low"] > est["ibm"]["lpa_high"]
    assert est["ibm"]["tier"] == "D"
    assert est["janestreet"]["tier"] == "S" and est["janestreet"]["source"] == "company tier (estimate)"
    intern = comp.estimate("amazon", "bigtech", "SDE Intern", FX, intern=True)
    assert "note" in intern and intern["tier"] == "A"
    # TCS tracks still win over any band/tier
    assert comp.estimate("tcs", "mass-recruiter", "TCS Prime", FX)["source"].startswith("TCS track")
    assert company_key("Walmart Global Tech") in comp.BANDS


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except AssertionError as exc:
                fails += 1
                print("FAIL", name, exc)
    sys.exit(1 if fails else 0)
