"""Offline checks for "what does the company itself ask for": reading postings, deciding, and what happens to the job."""
import json
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from radar import digest, evidence, liveness, notify  # noqa: E402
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
    assert not retold and evidence.judge(job(), text) == {"status": "no", "why": "company asks for 3+ years"}, text[:200]
    page = f"<h1>Engineer</h1><p>{PAD}</p><h2>Requirements</h2><p>{B}Freshers can apply.</p><h2>Similar jobs</h2><p>10+ years of experience</p>"
    text, _ = evidence.page_text("x.com", page * 1)
    assert "10+ years" not in text or evidence.judge(job(), text)["status"] == "ok"
    assert evidence.page_text("x.com", "<p>Loading...</p>") == ("", False)
    assert evidence.page_text("devsunite.com", f"<html>{ld}</html>")[1]  # a relay's own structured data is still a retelling
    html = '<link href="https://accounts.google.com"><a href="https://apps.apple.com/in/app/id1">App</a><a href="https://www.acme.com/careers/sde-11224">x</a>'
    assert evidence.official_link("tivrin.com", html) == "https://www.acme.com/careers/sde-11224"
    assert evidence.official_link("devsunite.com", html) == ""  # its robots.txt keeps the apply links off limits
    print("ok   test_reading_postings")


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
    for j in list(jobs.values()) * 2:
        evidence.apply_score(j)  # twice: must not add up
    assert [jobs[k]["score"] for k in ("ok", "quiet", "dark")] == [80.0, 76.0, 70.0], [j["score"] for j in jobs.values()]
    assert evidence.explain(jobs["ok"]) == ("company's posting says '0-2 years'", True)
    assert evidence.explain(job(req={"status": "vague"})) == ("company asks for some experience, no years named", False)
    assert evidence.explain(job(req={"status": "ok", "why": "junior-level title"}))[0] == "checked with the company: junior-level title"
    assert evidence.explain(jobs["quiet"])[1] and not evidence.explain(jobs["dark"])[1]
    assert evidence.explain(job(source="greenhouse", why="posting says 'freshers'")) == ("posting says 'freshers'", True)
    assert evidence.explain(job(why="junior-level title, 0 yrs experience")) == ("junior-level title", True)  # the list's guess goes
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
    assert due() == 1 and due(**live(1)) == 2 and due(**live(1, req={"status": "ok"})) is None and due(**live(80, req={"status": "ok"})) == 3
    print("ok   test_order_of_checks")


test_judge()
test_phrases_about_someone_else()
test_reading_postings()
test_amazon_is_asked_not_its_page()
test_what_happens_to_the_job()
test_one_dropped_job_never_blocks_its_company()
test_blocked_host_leaves_jobs_due()
test_order_of_checks()
