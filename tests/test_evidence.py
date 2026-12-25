"""Offline checks for "what does the company itself ask for": reading postings, deciding, and what happens to the job."""
import json
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from radar import comp, digest, evidence, liveness, notify, rank  # noqa: E402
from radar.classify import experience_years, seniority_detail  # noqa: E402
from radar.util import iso, now_utc  # noqa: E402

NOW = now_utc()
PAD = " We build payment systems used by millions of people across India and care about clean, tested code." * 3
B = "Bachelor's degree in Computer Science. "


def job(title="Software Engineer", source="gullyhire", why="source lists it as entry-level, 0 yrs experience", **kw):
    d = {"id": "j1", "source": source, "title": title, "company": "Acme", "company_key": "acme", "dkey": f"acme|{title.lower()}",
         "url": "https://acme.com/jobs/1", "fresher_why": why, "score": 80.0, "score_parts": {"pay": 60.0, "fresh": 20.0},
         "role_family": "swe", "fresher_fit": 0.95, "eligible_india": "yes", "employment_type": ""}
    d.update(kw)
    return d


def test_judge():
    st = lambda text, **kw: evidence.judge(job(**kw), text + PAD)["status"]
    assert st(B + "3+ years of non-internship professional software development experience.") == "no"
    assert st("- 2+ years of analyzing and interpreting data with Redshift, Oracle, NoSQL etc. experience. " + B) == "no"
    assert st(B + "0-2 years of experience.") == "ok"
    assert st(B + "New graduates are welcome.") == "ok"
    assert st(B + "Experience programming in at least one language.") == "unstated"
    assert st(B + "Experience in cloud-native architectures, consulting, or technical pre-sales solution-selling roles.") == "vague"
    assert st(B + "Professional software development experience.") == "vague"
    assert st(B + "New graduates welcome. U.S. citizenship is required.", eligible_india="relocation") == "no"
    assert st(B + "New graduates welcome. U.S. citizenship is required.") == "ok"  # an India job: such lines are boilerplate
    assert st(B + "2+ years of experience", title="Software Engineer Intern") == "ok"       # an internship is an internship
    assert st("We are seeking a highly skilled and experienced Linux engineer to join our team. " + B) == "no"
    assert st("Work alongside experienced engineers. " + B) == "unstated"
    assert st("Currently pursuing a PhD in Computer Science.", title="Research Intern") == "no"
    assert st("Pursuing a Bachelor's, Master's or PhD in Computer Science.", title="Research Intern") == "ok"
    assert st("Nice to have: pursuing a PhD. Be curious.", title="Research Intern") == "ok"
    assert st("We turned down our Stanford PhD offers to build this.", title="Research Intern") == "ok"
    assert st(B, title="GBM-Bengaluru-Associate-Software Engineering", company="Goldman Sachs") == "no"
    assert st(B, title="Associate Software Engineer", company="Barclays") == "ok"
    two = "Minimum Qualifications:\n" + B + "\nPreferred Qualifications:\n{}+ years of experience in a large organization.\n"
    assert st(two.format(1), title="2027 Campus Hire_ System Engineer") != "no"        # only preferred
    assert st("Required Qualifications:\n3+ years of experience.\n" + two.format(1)) == "no"
    for asks in ("2+ years shipping production software", "What We Are Looking For \n4+ years in a technical support role",
                 "7 years' experience as an SE in programs and contracts", "Must have 4 years of directly related experience",
                 "10 years of demonstrated experience", "5+ years engineering large-scale Linux systems"):
        assert st(B + asks + ".") == "no", asks
    assert st("Bachelor's degree (or 4 years of experience).") == "unstated"
    assert evidence.judge(job(), "Apply now")["status"] == "unread"
    assert evidence.judge(job(), B + "Great team." + PAD, retold=True)["status"] == "unread"  # a retelling never confirms
    assert evidence.judge(job(), "Needs 5+ years of experience." + PAD, retold=True)["status"] == "no"  # but it can refute
    print("ok   test_judge")


def test_phrases_about_someone_else():
    ok = lambda text: seniority_detail("Software Engineer", text)[1] >= 0.8
    assert ok("This role is open to recent graduates.") and ok("Exceptional new graduates are encouraged to apply.")
    assert not ok("Our team consists of individuals with varying backgrounds, from new graduates to domain experts.")
    assert not ok("If you are currently a student or recent graduate, please see our Campus postings.")
    assert not ok("Early career (final year PhD students) are encouraged to apply.")
    assert experience_years("ABOUT YOU: 2.5 years to 4 years of experience in survey programming") == [2, 4]
    assert experience_years("You'll be 18 years of age or older") is None
    print("ok   test_phrases_about_someone_else")


def test_reading_postings():
    t = "Requires 3+ years of experience." + PAD
    shapes = {
        "https://boards-api.greenhouse.io/v1/boards/a/jobs/1": {"content": f"&lt;p&gt;{t}&lt;/p&gt;"},
        "https://api.lever.co/v0/postings/a/b": {"descriptionPlain": "About us", "lists": [{"text": "Requirements", "content": f"<li>{t}</li>"}]},
        "https://jobs.ashbyhq.com/api/non-user-graphql": {"data": {"jobPosting": {"descriptionHtml": f"<p>{t}</p>"}}},
        "https://a.wd1.myworkdayjobs.com/wday/cxs/a/b/job/c": {"jobPostingInfo": {"jobDescription": f"<p>{t}</p>"}},
        "https://api.smartrecruiters.com/v1/companies/a/postings/1": {"jobAd": {"sections": {"qualifications": {"text": t}}}},
        "https://apply.workable.com/api/v2/accounts/a/jobs/b": {"requirements": t, "description": "x"},
        "https://app.dover.io/api/v1/inbound/application-portal-job/x": {"user_provided_description": t},
        "https://a.fa.oraclecloud.com/hcmRestApi/x": {"items": [{"ExternalQualificationsStr": t}]},
        "https://www.amazon.jobs/en/search.json": {"basic_qualifications": t},
        "https://careers.qualcomm.com/api/pcsx/position_details": {"data": {"jobDescription": t}},
    }
    for url, data in shapes.items():
        text = evidence.api_text(url, data)
        assert "3+ years" in text and evidence.judge(job(), text)["status"] == "no", url
    ld = '<script type="application/ld+json">' + json.dumps({"@type": "JobPosting", "description": f"<p>{B}{PAD}</p>",
         "experienceRequirements": {"@type": "OccupationalExperienceRequirements", "monthsOfExperience": "36"}}) + "</script>"
    text, retold = evidence.page_text("x.com", f"<html>{ld}<p>Similar jobs: 0-1 years</p></html>")
    assert not retold and evidence.judge(job(), text)["why"] == "company asks for 3+ years", text[:200]
    page = f"<h1>Engineer</h1><p>{PAD}</p><h2>Requirements</h2><p>{B}Freshers can apply.</p><h2>Similar jobs</h2><p>10+ years of experience</p>"
    text, _ = evidence.page_text("x.com", page * 1)
    assert "10+ years" not in text or evidence.judge(job(), text)["status"] == "ok"
    assert evidence.page_text("x.com", "<p>Loading...</p>") == ("", False)
    assert evidence.page_text("devsunite.com", f"<html>{ld}</html>")[1]  # a relay's own structured data is still a retelling
    html = '<link href="https://accounts.google.com"><a href="https://apps.apple.com/in/app/id1">App</a><a href="https://www.acme.com/careers/sde-11224">x</a>'
    assert evidence.official_link("tivrin.com", html) == "https://www.acme.com/careers/sde-11224"
    assert evidence.official_link("devsunite.com", html) == ""  # its robots.txt keeps the apply links off limits
    print("ok   test_reading_postings")


def test_who_it_is_for():
    """Sentences from real postings. You have graduated (2026), live in India and need a visa abroad."""
    read = lambda text, **kw: evidence.judge(job(**{"title": "Software Engineer Intern", "seniority": "intern", **kw}), text + PAD)
    abroad = {"eligible_india": "relocation"}
    for text in ("Currently pursuing a Bachelor's or Master's degree in Computer Science.", "Must be currently enrolled in a bachelor's or master's program.",
                 "Pursuing an undergraduate or graduate degree in Data Analytics.", "A current undergraduate student majoring in Computer Science.",
                 "Return to university the semester following your internship and graduate within 1-year post internship.",
                 "Actively enrolled in a Bachelor's, Master’s or PhD program in Computer Science.", "Undergraduate or graduate students currently enrolled.",
                 "Must be enrolled in or actively pursuing a Bachelor's degree."):
        assert read(text).get("students") and evidence.doubt(job(title="SDE Intern", seniority="intern", req=read(text))) == "asks for current students", text
        assert read(text, **abroad)["why"] == read(text, eligible_india="maybe")["why"] == "only for current students", text
    for text in ("Currently pursuing or recently completed a degree in Computer Science.", "A final-year student or recent graduate in engineering.",
                 "Currently pursuing a B.Tech (Final-year students eligible; 2026 or 2027 graduates).", "Freshers looking for jobs may also apply.",
                 "Candidates pursuing or holding a BTech/BE in Computer Science.", "Bachelor's degree in CS or currently pursuing one.",
                 "Current student or recent graduate with a degree in Computer Science.", "Eligible batches: 2025, 2026, 2027.",
                 "You are pursuing or have a degree in Computer Science.", "You are a recent college graduate.", "Up to 3 years of experience or be actively pursuing a BS or MS.", "B.Tech/B.E. graduates (CS/IT).",
                 "New graduates welcome. Students graduating in 2027 are also encouraged."):
        r = read(text, **abroad)
        assert r.get("graduates") and not r.get("students") and not r.get("batch") and not evidence.doubt(job(seniority="intern", req=r, source="ashby", **abroad)), (text, r)
    for text in ("We are pursuing the highest-impact work at any given time.", "Tuition help for employees pursuing a degree.",
                 "If you are currently a student, please see our Campus postings.", "Pursuing a degree is a plus."):
        assert not read(text).get("students"), text
    assert read("Open to the 2027 batch only.")["batch"] == 2027 and read("Expected graduation: Spring 2028.")["batch"] == 2028
    assert not read("Graduating between December 2026 and June 2027.").get("batch")
    assert read("U.S. citizenship is required.", eligible_india="maybe")["status"] == "no"       # "remote" that turns out to be US only
    assert read("We are unable to sponsor visas.", title="Software Engineer I", seniority="entry", **abroad)["why"] == "the company does not sponsor visas"

    remote = {"eligible_india": "maybe", "remote": "remote", "countries": [], "title": "Software Engineer I", "seniority": "entry"}
    for text in ("This position is fully remote and can be based anywhere in the U.S.", "This can be performed remotely from anywhere in the United States.",
                 "This is a fully remote role open to candidates based in the United States.", "You must be located within the US to apply.",
                 "Employees may work from anywhere within the contiguous 48 states of the United States."):
        assert read(text, **remote)["why"] == evidence.THERE, (text, read(text, **remote))
        assert read(text, **{**remote, "eligible_india": "yes"})["why"] == evidence.THERE   # a list said "worldwide", the company does not
        assert read(text, **{**remote, "eligible_india": "yes", "countries": ["IN", "US"]})["status"] != "no"
    for text in ("We hire globally.", "Work from anywhere in the world.", "Flexibility of working from wherever you have work authorization.", "Open to candidates in India."):
        r = read(text, **remote)
        assert r.get("anywhere") and not evidence.doubt(job(**remote, req=r, source="ashby")), (text, r)
    for text in ("Great team.", "Share something from your personal life, work, school, or anywhere else.",
                 "We are a fully-remote company that has been globally recognized."):
        assert "does not say" in evidence.doubt(job(**remote, req=read(text, **remote), source="ashby")), text

    said = lambda title, **kw: evidence.doubt(job(title=title, **{"why": "new-grad / entry-level title", **kw})).replace(evidence.UNREAD, "")
    assert "2027 batch" in said("Quant Researcher - 2027 Batch") and "2027 batch" in said("Software Engineer - New College Grad 2027")
    assert "2027 batch" in said("2027 Campus Hire_ System Engineer") and not said("Product Engineer (2026 Grads.)", seniority="intern")
    assert not said("Software Engineer - New Grad 2027", req={"status": "ok", "graduates": True})
    assert "student internship" in said("Summer 2027 Intern- Technical Support", seniority="intern") and not said("Software Intern", seniority="intern")
    assert "certain colleges" in said("IIT Delhi - Software Engineering Intern") and not said("Unit Testing Engineer")
    assert "most take current students" in said("SDE Intern", seniority="intern", **abroad)
    assert "claimed by a job list" in said("SDE I", req={"status": "ok"}, **abroad)
    assert not said("SDE I", req={"status": "ok", "visa": True}, **abroad) and not said("SDE I", source="ashby", **abroad)
    far = job(title="SDE I", why="junior-level title", req={"status": "ok"}, **abroad)
    evidence.apply_score(far)
    assert far["score"] == 80.0 + evidence.ABROAD_POINTS and not evidence.confirmed(far)
    print("ok   test_who_it_is_for")


def test_pay_from_the_posting():
    fx = {"INR": 90.0, "USD": 1.0}
    read = lambda text, **kw: evidence.judge(job(**{"seniority": "intern", "employment_type": "intern", **kw}), text + PAD)
    page = "Freshers may apply\nStipend:\nINR₹ 25,000 - 30,000 /month\nSalary after the internship: ₹ 600000 to 1200000 per year\n"
    j = job(employment_type="intern", comp={"source": "unknown", "tier": ""}, req=read(page))
    for _ in range(2):  # twice: must not add up
        rank.refresh_pay(j, fx)
    assert j["comp"]["is_stipend"] and (j["comp"]["lpa_low"], j["comp"]["lpa_high"], j["comp"]["source"]) == (3.0, 3.6, "posted"), j["comp"]
    low = job(employment_type="intern", comp={"source": "unknown"}, req=read("Stipend: INR₹ 4,000 - 5,000 /month"))
    rank.refresh_pay(low, fx)
    assert comp.pay_text(j["comp"]) == "₹25,000–30,000 a month" and "₹25,000–30,000 a month" in str(notify.describe({**j, "_kind": "job"})["lines"])
    assert comp.pay_text({"lpa_low": 20, "lpa_high": 30, "source": "company band (estimate)"}) == "₹20–30 LPA (est.)" and comp.pay_text({"source": "unknown"}) == ""
    assert low["comp"]["lpa_high"] == 0.6 and j["score_parts"]["pay"] > low["score_parts"]["pay"] and low["score"] == round(sum(low["score_parts"].values()), 1)
    assert read("Stipend: Unpaid Deadline: 2027-01-15")["why"] == read("This is an unpaid internship.")["why"] == "unpaid"
    assert read("This is not an unpaid internship.")["status"] != "no"
    assert "pay" not in evidence.judge(job(), "Salary: ₹ 10,00,000 per year" + PAD, retold=True)  # a list's own figure is no evidence
    posted = job(comp={"source": "posted", "lpa_low": 20, "lpa_high": 25}, req={"pay": {"min": 1, "max": 2, "currency": "INR", "period": "month"}})
    rank.refresh_pay(posted, fx)
    assert posted["comp"]["lpa_low"] == 20
    old = job(company_key="genpact", cat="bigtech", comp={"source": "company tier (estimate)", "lpa_low": 25, "lpa_high": 45, "tier": "A"})
    rank.refresh_pay(old, fx)  # a stored job follows today's tables
    assert old["comp"]["tier"] == "D" and old["score"] < 80, old["comp"]
    ld = {"@type": "JobPosting", "description": f"<p>{B}{PAD}</p>", "baseSalary": {"@type": "MonetaryAmount", "currency": "INR",
          "value": {"@type": "QuantitativeValue", "minValue": 1200000, "maxValue": 1800000, "unitText": "YEAR"}}}
    text, _ = evidence.page_text("x.com", f'<script type="application/ld+json">{json.dumps(ld)}</script>')
    assert evidence.judge(job(), text)["pay"]["max"] == 1800000 and evidence.judge(job(), text)["pay"]["period"] == "year", text[-80:]
    unstop = lambda who=(), **jd: evidence.judge(job(seniority="intern", employment_type="intern"), evidence.api_text("https://unstop.com/api/public/competition/1",
        {"data": {"competition": {"paid": 0, "details": f"<p>{B}{PAD}</p>", "job_detail": jd, "filters": [{"type": "eligible", "name": n} for n in who]}}}))
    assert unstop(paid_unpaid="unpaid")["why"] == evidence.UNPAID and unstop(paid_unpaid="paid")["status"] == "ok"  # "paid": 0 is the entry fee
    p = unstop(["Fresher", "Undergraduate"], paid_unpaid="paid", min_salary=10000, max_salary=15000, pay_in="monthly")
    assert p["graduates"] and (p["pay"]["min"], p["pay"]["max"], p["pay"]["period"]) == (10000, 15000, "month"), p
    assert unstop(max_salary=800000, pay_in="annually")["pay"]["period"] == "year"
    assert unstop(["Undergraduate", "Engineering Students"])["students"] and not unstop(["All"]).get("students")
    # a job abroad is estimated on its own country's scale, and an internship abroad not at all
    est = lambda key, cat, c, **kw: comp.estimate(key, cat, "Software Engineer", fx, countries=c, **kw)
    assert est("mastercard", "", ["US"])["usd_low"] >= 80_000 and est("mastercard", "", ["IN"])["lpa_high"] == est("mastercard", "", None)["lpa_high"] == 22
    assert est("janestreet", "quant", ["US"])["lpa_low"] > est("google", "bigtech", ["US"])["lpa_low"] > est("google", "bigtech", ["GB"])["lpa_low"]
    assert est("google", "bigtech", ["US"], intern=True)["source"] == est("google", "bigtech", ["XX"])["source"] == "unknown"
    assert est("genpact", "bigtech", ["IN"])["tier"] == "D"
    print("ok   test_pay_from_the_posting")


def test_what_the_reviewers_found():
    """Mistakes found by comparing the live list with the real postings (25 Dec 2026)."""
    v = lambda text, **kw: evidence.judge(job(**{"source": "ashby", "title": "Software Engineer I", "why": "junior-level title", **kw}), text + PAD)
    # a Master's as a plain requirement
    for t in ("Must have graduated within the past 12 months with a Master's degree in Computer Science", "MBA, master's degree in economics, Statistics, Computer Science Or related fields",
              "Requirements\nMaster's or PhD in Operations Research, Mathematics or a closely related field"):
        assert v(t)["why"] == "Masters/PhD only", (t, v(t))
    for t in ("Bachelor's or Master's degree in Computer Science", "Master's degree in Computer Science preferred", "Mastery in Python"):
        assert v(t)["status"] != "no", (t, v(t))
    # the applicant pays; work that is not software; a level II role under a junior label
    for t in ("A training fee of ₹6,000 is payable by candidates.", "Candidates are required to pay a ₹6,000 training fee."):
        assert v(t)["why"] == evidence.FEE, t
    assert v("We do not charge any registration fee of ₹500.")["status"] != "no" and v("There is no training fee payable.")["status"] != "no"
    assert v("This is a non-technical, operational role that requires adhering to process.")["why"] == evidence.NOT_TECH
    assert v("As an Applied Scientist-II, you'll be a key contributor.", title="Applied Scientist")["status"] == "no"
    assert v("You will work with an Engineer II on the team.")["status"] == "ok"
    # US pay notes do not limit a worldwide role; a title that names other countries does
    far = {"remote": "remote", "countries": [], "eligible_india": "yes"}
    for t in ("This is a Globally remote role.\nOur compensation for US based candidates, lies between 48,000 USD to 70,000 USD", "US Applicants: View Employee Rights",
              "The base salary range is currently for residents of the United States only."):
        assert v(t, **far)["status"] != "no", (t, v(t, **far))
    assert v("Open to US residents only.", **far)["why"] == evidence.THERE
    assert v("We hire globally.", title="SecOps Engineer (New Zealand/Australia/Japan)", **{**far, "eligible_india": "maybe"})["why"] == evidence.THERE
    for t in ("Pursuing or in possession of an undergraduate/graduate degree in computer science", "Possessing or pursuing an undergraduate or graduate degree", "Possess or  pursuing a Bachelor's or Master's degree"):
        assert not v(t, title="SWE Intern", seniority="intern").get("students"), t
    # unread postings say so, rank a little lower and still alert; a bare label does not
    un = job(why="junior-level title", title="Junior SDE")
    evidence.apply_score(un)
    assert not evidence.confirmed(un) and evidence.alertable(un) and un["score"] == 80.0 + evidence.UNSTATED_POINTS and not evidence.alertable(job())
    assert "2027 batch" in evidence.doubt(job(title="[2027] Security Software Engineer, Early Career"))
    apple = '<script>window.__staticRouterHydrationData = JSON.parse("{\\"minimumQualifications\\":\\"1+ years experience in software quality engineering\\",\\"description\\":\\"' + PAD + '\\",\\"x\\":1}");</script>'
    text, _ = evidence.page_text("jobs.apple.com", apple)
    assert evidence.judge(job(title="Junior SDET"), text)["why"] == "company asks for 1+ year", text[:200]
    # a job ruled out under older rules is judged afresh; a closed one stays out
    d = {}
    one = job(id="1", url="https://job-boards.greenhouse.io/canonical/jobs/5150422")
    liveness._bury(one, d, NOW, evidence.RULES)
    assert liveness.is_dead(one, d) and not liveness.is_dead(one, {k: x.replace(evidence.RULES, "older") for k, x in d.items()})
    st = {"dead_jobs": {"url:https://job-boards.greenhouse.io/canonical/jobs/5150422": iso(NOW), "id:1": iso(NOW), "url:https://acme.com/jobs/1": iso(NOW)}}
    assert liveness.forget_rule_tombstones(st) == 2 and list(st["dead_jobs"]) == ["url:https://acme.com/jobs/1"] and liveness.forget_rule_tombstones(st) == 0
    # pay read by the check may change; pay that came with the job may not
    fx, j = {"INR": 90.0, "USD": 1.0}, job(comp={"source": "unknown"}, req={"pay": {"min": 2000000, "max": 2500000, "currency": "INR", "period": "year"}})
    rank.refresh_pay(j, fx)
    j["req"]["pay"] = {"min": 600000, "max": 700000, "currency": "INR", "period": "year"}
    rank.refresh_pay(j, fx)
    assert j["comp"]["lpa_low"] == 6.0
    p = v("Stipend: Rs 25,000 per month. CTC 6-8 LPA after conversion.", seniority="intern")["pay"]
    assert (p["min"], p["period"]) == (25000, "month"), p
    print("ok   test_what_the_reviewers_found")


class Resp:
    def __init__(self, status, data=None, text=""):
        self.status_code, self._d, self.text, self.url, self.history = status, data, text or json.dumps(data or {}), "", []

    def json(self):
        if self._d is None:
            raise ValueError
        return self._d


class Http:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def get(self, url, **kw):
        self.asked.append(url)
        return self.answers(url, kw)

    post = get


def test_amazon_is_asked_not_its_page():
    posting = {"id_icims": "10635089", "basic_qualifications": "- 1+ years of conveyor maintenance experience" + PAD}
    page = "<title>SDE Intern - 2027 - Job ID: 10498161 | AtoZ Amazon</title>"  # a student programme: not in the search

    def answers(url, kw):
        if "search.json" in url:
            return Resp(200, {"jobs": [posting] if (kw.get("params") or {}).get("base_query") == "10635089" else []})
        return Resp(200, None, page if "10498161" in url else "<title>Job Details - Candidate Hub - A to Z</title>")

    http = Http(answers)
    check = lambda n: liveness.check_jobs(http, [job(id="a", url=f"https://www.amazon.jobs/en/jobs/{n}/x")], budget_seconds=5)["a"]
    v = check(10635089)
    assert v["status"] == "open" and v["req"]["status"] == "no" and v["via"] == "api", v
    assert check(99999999)["status"] == "closed"  # its page answers 200 as well, but names no job
    assert check(10498161)["status"] == "open"
    print("ok   test_amazon_is_asked_not_its_page")


def test_what_happens_to_the_job():
    at = iso(NOW)
    v = lambda status, why="": {"status": "open", "why": "", "checked_at": at, "via": "api", "url": "u", "req": {"status": status, "why": why}}
    jobs = {k: job(id=k, title=t, url=f"https://acme.com/jobs/{k}") for k, t in
            (("no", "SDE"), ("ok", "SWE"), ("quiet", "Data Engineer"), ("dark", "ML Engineer"))}
    dead, refuted = {}, {}
    c = liveness.apply_liveness(jobs, {"no": v("no", "company asks for 3+ years"), "ok": v("ok", "posting says '0-2 years'"),
                                       "quiet": v("unstated"), "dark": {**v("unread"), "official": "https://acme.com/careers/9"}},
                                now=NOW, tombstones=dead, refuted=refuted)
    assert c["not_fresher"] == 1 and "no" not in jobs and len(jobs) == 3, c
    again = job(id="other-list", title="SDE", source="tivrin", url="https://tivrin.com/jobs/7")
    assert liveness.is_dead(job(id="no", url="https://acme.com/jobs/no"), dead)      # the same link cannot come back
    assert evidence.is_refuted(again, refuted)                                       # nor the same label through another list
    assert not evidence.is_refuted({**again, "source": "greenhouse", "fresher_why": "posting says '0-1 years'"}, refuted)
    for why in (evidence.NO_VISA, evidence.PERMIT, evidence.STUDENTS, evidence.UNPAID):  # the US opening is out: the one in India is not
        us, seen = {"us": job(id="us", title="Software Engineer I", eligible_india="relocation")}, {}
        liveness.apply_liveness(us, {"us": v("no", why)}, now=NOW, tombstones={}, refuted=seen)
        assert not us and not seen, (why, seen)
    for j in list(jobs.values()) * 2:
        evidence.apply_score(j)  # twice: must not add up
    assert [jobs[k]["score"] for k in ("ok", "quiet", "dark")] == [80.0, 76.0, 70.0], [j["score"] for j in jobs.values()]
    assert evidence.explain(jobs["ok"]) == ("company's posting says '0-2 years'", True)
    assert evidence.explain(job(req={"status": "vague"})) == ("company asks for some experience, no years named", False)
    assert evidence.explain(job(req={"status": "ok", "why": "junior-level title"}))[0] == "checked with the company: junior-level title"
    assert evidence.explain(jobs["quiet"])[1] and not evidence.explain(jobs["dark"])[1]
    assert evidence.explain(job(source="greenhouse", why="posting says 'freshers'")) == ("posting says 'freshers'", True)
    assert evidence.explain(job(why="junior-level title, 0 yrs experience", req={"status": "unstated"})) == ("junior-level title", True)  # the list's guess goes
    assert evidence.explain(job(why="junior-level title, 0 yrs experience")) == (evidence.UNREAD, False)
    assert liveness.links_of(jobs["dark"])[0] == "https://acme.com/careers/9"
    assert notify.describe({**jobs["dark"], "_kind": "job"})["url"] == "https://acme.com/careers/9"
    liveness.apply_liveness(jobs, {"ok": v("unread")}, now=NOW)
    assert jobs["ok"]["req"]["status"] == "ok"  # one unreadable visit does not erase what we know
    picked = [j["id"] for j in digest.build_digest(jobs, NOW)]
    assert set(picked) == {"ok", "quiet"}, picked  # the daily list never holds an unconfirmed role
    print("ok   test_what_happens_to_the_job")


def test_one_dropped_job_never_blocks_its_company():
    dead = {}
    one = job(id="1", url="https://stripe.com/jobs/search?gh_jid=8332467&utm_source=1234567")
    liveness._bury(one, dead, NOW)
    assert liveness.is_dead({"id": "x", "url": "https://stripe.com/jobs/search?gh_jid=8332467"}, dead)
    assert not liveness.is_dead({"id": "2", "url": "https://stripe.com/jobs/search?gh_jid=7000001"}, dead)
    assert not liveness.is_dead({"id": "3", "url": "https://stripe.com/jobs/search?gh_jid=7000002"},
                                {"url:https://stripe.com/jobs/search": iso(NOW)})  # a tombstone the older version left behind
    print("ok   test_one_dropped_job_never_blocks_its_company")


def test_blocked_host_leaves_jobs_due():
    http = Http(lambda url, kw: Resp(429, None, "slow down"))
    jobs = [job(id=str(i), url=f"https://a.wd1.myworkdayjobs.com/en-US/site/job/City/Engineer_R{i}") for i in range(5)]
    res = liveness.check_jobs(http, jobs, budget_seconds=5)
    assert len(res) == 1 and len(http.asked) == 1, (len(res), http.asked)  # one refusal; the other four stay due, not "checked"
    print("ok   test_blocked_host_leaves_jobs_due")


def test_order_of_checks():
    live = lambda h, **kw: {"live": {"status": "open", "checked_at": iso(NOW - timedelta(hours=h))}, **kw}
    due = lambda **kw: liveness.due(job(**kw), NOW)
    known = {"status": "ok", "rules": evidence.RULES}
    assert due() == 1 and due(**live(1)) == 2 and due(**live(1, req=known)) is None and due(**live(80, req=known)) == 3
    assert due(**live(1, req={**known, "rules": "older"})) == 2  # read under other rules: read again
    jobs = {"a": job(id="a", req={"status": "ok", "why": "x", "rules": "older"})}
    liveness.apply_liveness(jobs, {"a": {"status": "open", "checked_at": iso(NOW), "req": {"status": "unread", "why": "", "rules": evidence.RULES}}}, now=NOW)
    assert jobs["a"]["req"]["status"] == "ok" and due(**{k: jobs["a"][k] for k in ("live", "req")}) is None  # unreadable now: no endless retries
    print("ok   test_order_of_checks")


test_judge()
test_phrases_about_someone_else()
test_reading_postings()
test_who_it_is_for()
test_pay_from_the_posting()
test_what_the_reviewers_found()
test_amazon_is_asked_not_its_page()
test_what_happens_to_the_job()
test_one_dropped_job_never_blocks_its_company()
test_blocked_host_leaves_jobs_due()
test_order_of_checks()
