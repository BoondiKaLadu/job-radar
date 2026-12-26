"""AI + finance companies are listed wherever they are (freshers only), good things show as tags, bonds need top pay."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from radar import aifin, classify, config, evidence, notify, pipeline, rank  # noqa: E402
from radar.models import Job  # noqa: E402

PAD = " We build things people use every day and care about clean code." * 5
FIN = "We are building the AI platform for lenders and banks."


def classified(title="Software Engineer, New Grad", location="New York, NY", text=FIN, company="Zzqx Labs Test", **kw):
    j = Job(source="ashby", source_id="1", company=company, title=title, url="https://x.com/1", location=location, description=text + PAD, **kw)
    j.company_key = "zzqxtest"
    classify.classify_job(j)
    return j


def test_who_belongs():
    for t in (FIN, "IMC is a research-driven trading firm where quantitative modeling, machine learning, and engineering shape how modern markets are traded.",
              "Enova is a leading financial technology company that provides online financial services through our AI and machine learning-powered platform."):
        assert aifin.text_says(t + PAD), t
    for t in ("We are an AI company. Benefits: health insurance.", "Sierra is the leading platform for AI agents, working with many brands including Rocket Mortgage and SoFi, banks.",
              "We are the AI platform for dentists.", "We are a bank for everyone.", "You will use AI tools to help our finance team.", "You may build AI into our platform for banks and lenders."):
        assert not aifin.text_says(t + PAD), (t, aifin.text_says(t + PAD))
    print("ok   test_who_belongs")


def test_worldwide_but_freshers_only():
    keep = pipeline.fresher_keep(config.DEFAULTS)
    j = classified()
    assert j.eligible_india == "abroad" and keep(j), j.eligible_india
    assert not keep(classified(text="We are the AI platform for dentists."))                      # other firms still need a visa offer
    assert not keep(classified(title="High School Internship, Software Engineering"))
    assert not keep(classified(title="Senior Software Engineer"))                                  # never anything but beginner roles
    assert not keep(classified(title="Software Engineer", text=FIN + " 3+ years of experience."))
    assert not keep(classified(text=FIN + " Must be authorized to work in the United States."))    # closed to an Indian citizen
    assert not keep(classified(text=FIN + " We are unable to sponsor visas."))
    assert classified(text=FIN + " We sponsor visas.").eligible_india == "relocation"
    assert classified(location="Bengaluru, India").eligible_india == "yes"
    d = {**j.to_dict(), "fresher_why": "new-grad / entry-level title"}
    d["req"] = evidence.judge(d, FIN + PAD)
    assert d["req"]["status"] == "ok" and evidence.doubt(d) == evidence.SILENT_ABROAD and evidence.alertable(d) and not evidence.confirmed(d)
    d["req"] = evidence.judge(d, FIN + " We offer visa sponsorship." + PAD)
    assert evidence.confirmed(d) and "🛂 Visa sponsorship" in evidence.perks(d)
    print("ok   test_worldwide_but_freshers_only")


def job(**kw):
    return {"source": "ashby", "company": "Acme", "title": "SDE I", "url": "u", "location": "Pune", "countries": ["IN"], "eligible_india": "yes", "employment_type": "full-time", "extra": {}, **kw}


def test_tags():
    comp = {"source": "posted", "lpa_low": 30, "lpa_high": 40, "usd_low": 32000, "usd_high": 43000}
    full = job(comp=comp, extra={"aifin": "x"}, req={"visa": True, "benefits": ["a", "b", "c", "d"]})
    assert evidence.perks(full) == ["💰 High pay", "🛂 Visa sponsorship", "🏦 AI + Finance", "🎁 4 benefits", "⭐ 3 or more"], evidence.perks(full)
    assert evidence.perks(job(comp={**comp, "source": "company tier (estimate)"})) == ["💰 High pay (est.)"]
    assert evidence.perks(job(comp={**comp, "lpa_low": 8, "lpa_high": 12})) == [] and evidence.perks(job()) == []
    assert evidence.perks(job(source="zapply", visa_sponsorship=True)) == []  # a list's claim is no offer
    assert "Tags: 💰 High pay" in notify.describe({**full, "_kind": "job"})["lines"][0]
    t = "Benefits: health insurance, stock options, unlimited PTO, 401(k), free lunch and a learning budget." + PAD
    assert len(evidence.judge(job(), "Freshers welcome. " + t)["benefits"]) >= 5
    print("ok   test_tags")


def test_bonds():
    for t in ("A 4-year bond applies from confirmation.", "Selected candidates must sign a service bond of 2 years.", "Bond: 18 months", "2 years service agreement is mandatory.", "Employment bond period: 24 months"):
        assert evidence.judge(job(), "Freshers welcome. " + t + PAD).get("bond"), t
    for t in ("Bond: No Bond", "There is no bond.", "No service bond required.", "You will price bonds and work on our bond trading desk.", "Time to bond with your new baby.", "3 years of bond market data."):
        assert not evidence.judge(job(), "Freshers welcome. " + t + PAD).get("bond"), t
    rich = {"source": "posted", "lpa_low": 110, "lpa_high": 150, "usd_low": 118000, "usd_high": 160000}
    req = {"bond": True, "visa": True, "benefits": ["a", "b", "c", "d"]}
    assert evidence.bond_ok(job()) and evidence.bond_ok(job(comp=rich, req=req))
    assert not evidence.bond_ok(job(comp={**rich, "usd_low": 100000}, req=req))               # not above $107,826 a year
    assert not evidence.bond_ok(job(comp={**rich, "source": "company band (estimate)"}, req=req))  # the pay has to be stated
    assert not evidence.bond_ok(job(comp=rich, req={"bond": True}))                             # top pay alone is one good thing, not three
    # the limit counts whether the pay is stated per year or per month
    fx = {"USD": 1.0, "INR": 92.7}
    for pay, ok in (("Salary: $110,000 - $120,000 per year", True), ("Salary: $110,000 - $120,000 per month", True), ("Salary: $110,000 per month", True), ("Salary: ₹1.1 crore per annum", True),
                    ("Salary: ₹1.1 crore per month", True), ("Salary: $90,000 - $100,000 per year", False), ("Salary: ₹50,000 per month", False)):
        j = job(extra={"aifin": "x"}, comp={"source": "unknown"})
        j["req"] = evidence.judge(j, "Freshers welcome. A 2-year bond applies. " + pay + ". Health insurance, stock options, unlimited PTO, 401(k)." + PAD)
        rank.refresh_pay(j, fx)
        assert j["req"].get("bond") and evidence.bond_ok(j) is ok, (pay, j["comp"], evidence.perks(j))
    print("ok   test_bonds")


def test_the_list():
    rows = json.load(open(aifin.LIST_PATH, encoding="utf-8"))
    assert len(rows) >= 250 and all(r["name"] and r["what"] and (r["domain"] or r["careers_url"]) for r in rows)
    keys = [classify.aifin.company_key(r["name"]) for r in rows]
    assert len(keys) == len(set(keys)) and all(keys)
    print("ok   test_the_list")


test_who_belongs()
test_worldwide_but_freshers_only()
test_tags()
test_bonds()
test_the_list()
