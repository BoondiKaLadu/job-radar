"""Offline checks for radar/sources_more.py parsers and the season-repo fallback in sources_fresher.
Run: python tests/test_sources_more.py   (no network)"""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from radar import sources_fresher as sf  # noqa: E402
from radar import sources_more as sm  # noqa: E402
from radar.classify import classify_job  # noqa: E402
from radar.config import DEFAULTS  # noqa: E402
from radar.pipeline import fresher_keep  # noqa: E402

KEEP = fresher_keep(DEFAULTS)

GULLY = """# Internships and Fresher Jobs in India
## Internships

| Company | Role | Location | Sector | Apply | Posted |
| --- | --- | --- | --- | --- | --- |
| **[Acme AI](https://gullyhire.in/company/acme?utm_source=github)** 🌍 | 🆕 Machine Learning Intern | Bengaluru | AI | [Apply](https://jobs.lever.co/acme/123) · [Details](https://gullyhire.in/job/acme-ml?utm_source=github) | today |
| **[Beta](https://gullyhire.in/company/beta)** | 🆕 Business Development Internship | * · Remote |  | [Apply](https://internshala.com/internship/detail/bd-1) · [Details](https://gullyhire.in/company/beta) | 3d |
## Fresher jobs (0–1 years)

| Company | Role | Location | Sector | Apply | Posted |
| --- | --- | --- | --- | --- | --- |
| **[Gamma](https://gullyhire.in/company/gamma)** | Backend Engineer \\| Python | Pune, Hyderabad | Fintech | [Apply](https://gamma.keka.com/careers/jobdetails/9) · [Details](https://gullyhire.in/job/gamma-be) | 2w |
| **[Delta](https://gullyhire.in/company/delta)** | Senior Data Engineer | Pune | Fintech | [Apply](https://delta.keka.com/careers/jobdetails/1) · [Details](https://gullyhire.in/job/delta) | 1d |
## How this list is made
| **[Nope](x)** | Not a row | Pune | x | [Apply](https://nope.example/1) | today |
"""

ZAPPLY = """<details>
<summary><h3>💻 <strong>Software Engineering</strong></h3></summary>

| Company | Role | Location | Posted | Visa | **Apply** |
|---------|------|----------|--------|------|----------|
| **ByteDance** | Software Engineer - Graduate \\[2027 Start\\] | San Jose, California | 2d | ✅ Sponsor | [<img src="images/apply.png" width="100" alt="Apply">](https://zapply.jobs/l/d/bytedance-77?s=gh-new-grad-jobs-2027) |
| **Leidos** | Junior Software Engineer | 3325 Fort Meade MD | 3d |  | [<img src="images/apply.png" alt="Apply">](https://zapply.jobs/l/d/workday-leidos-R-1?s=gh) |
</details>
"""

ZAPPLY_VISA = """| Company | Role | Location | Posted | **Apply** |
|---------|------|----------|--------|----------|
| **Twitch** | Software Engineer I, Ads | San Francisco, CA | 8h | [<img src="images/apply.png" alt="Apply">](https://zapply.jobs/l/d/greenhouse-twitch-89?s=gh-visa) |
"""

DEVSUNITE = """## Fresher and 0-1 years
| Company | Role | Location | Experience | Posted | Apply |
| --- | --- | --- | --- | --- | --- |
| **Stripe** | Software Engineer, New Grad <sup>NEW</sup> | Bengaluru, India | 0-1 years | Dec 7 | <a href="https://devsunite.com/jobs/stripe-swe?utm_source=github&amp;utm_medium=job_list"><img src="x"></a> |
| **Foo** | Backend Developer | Pune, India | 1-3 years | Dec 6 | <a href="https://devsunite.com/jobs/foo-be?utm_source=github"><img src="x"></a> |
"""

LAMPZI = """## ⌨️ Software Engineering

| Company | Role | Location | Pay | Posted | Links |
|---|---|---|---|:---:|:---:|
| 🔥 **PhonePe** | Software Engineer - iOS | Bengaluru | ₹18-24 LPA | 3d | **[Apply](https://jobs.smartrecruiters.com/PHONEPE/1-ios)**&nbsp;·&nbsp;[Save](https://lampzi.com/jobs/phonepe/ios?utm_source=github) |
"""

TIVRIN = {"categories": [{"title": "Software Engineering & AI", "jobs": [
    {"job_id": 1, "employer": "Shell", "title": "Associate Software Engineer", "location": "Bengaluru", "work_mode": "On-site",
     "job_type": "Full-time", "experience": "Junior level", "posted_on": "2026-12-07", "url": "https://tivrin.com/jobs/1"},
    {"job_id": 2, "employer": "Yash", "title": "Associate Consultant - SAP MDG", "location": "Hyderabad", "work_mode": "On-site",
     "job_type": "Full-time", "experience": "Junior level", "posted_on": "2026-12-07", "url": "https://tivrin.com/jobs/2"},
    {"job_id": 3, "employer": "Acme", "title": "Data Engineer", "location": "Remote", "work_mode": "Remote",
     "job_type": "Full-time", "experience": "1–3 yrs", "posted_on": "2026-12-07", "url": "https://tivrin.com/jobs/3"}]}]}

WORKABLE = {"jobs": [
    {"id": "a", "title": "QA Intern", "state": "published", "url": "https://jobs.workable.com/view/a/qa-intern",
     "locations": ["TELECOMMUTE", "Bengaluru, Karnataka, India"], "location": {"countryName": "India"},
     "created": "2026-12-04T00:00:00Z", "company": {"title": "Blue Machines", "website": "https://www.bluemachines.ai/"},
     "workplace": "remote", "employmentType": "Full-time", "description": "<p>Test our apps.</p>"},
    {"id": "b", "title": "Junior Software Developer", "state": "published", "url": "https://jobs.workable.com/view/b",
     "locations": ["Mumbai, Maharashtra, India"], "location": {"countryName": "India"}, "created": "2026-11-29T00:00:00Z",
     "company": {"title": "SIHAMCO"}, "workplace": "on_site", "employmentType": "",
     "description": "<p>We need approximately 1 year of experience.</p>"}]}


def _passed(jobs):
    out = []
    for j in jobs:
        classify_job(j)
        if KEEP(j):
            out.append(j)
    return out


def test_gullyhire_sections_and_fields():
    jobs = sm.parse_gullyhire(GULLY)
    titles = [j.title for j in jobs]
    assert titles == ["Machine Learning Intern", "Business Development Internship", "Backend Engineer | Python"], titles
    ml, bd, be = jobs
    assert ml.employment_type == "intern" and ml.url == "https://jobs.lever.co/acme/123" and "IN" in ml.countries
    assert ml.links[0]["url"] == "https://gullyhire.in/job/acme-ml" and ml.extra["sector"] == "AI" and not ml.department
    assert bd.remote == "remote" and bd.remote_scope == "india" and bd.extra.get("via") == "internshala"
    assert be.extra["level_hint"] == "entry_level" and be.locations == ["Pune", "Hyderabad"] and be.posted_at
    kept = {j.title for j in _passed(jobs)}
    assert kept == {"Machine Learning Intern", "Backend Engineer | Python"}, kept  # BD internship is not tech


def test_zapply_visa_flag_and_header_columns():
    jobs = sm.parse_zapply(ZAPPLY, "entry_level", "New-Grad-Jobs-2027")
    assert [j.title for j in jobs] == ["Software Engineer - Graduate [2027 Start]", "Junior Software Engineer"]
    bd, le = jobs
    assert bd.visa_sponsorship and bd.url == "https://zapply.jobs/l/d/bytedance-77" and bd.department == "Software Engineering"
    assert not le.visa_sponsorship
    kept = _passed(jobs)
    assert [j.company for j in kept] == ["ByteDance"] and kept[0].eligible_india == "relocation"
    visa = sm.parse_zapply(ZAPPLY_VISA, "", "Visa-Sponsored-Jobs-2027", all_sponsor=True)
    assert len(visa) == 1 and visa[0].visa_sponsorship and visa[0].posted_at


def test_devsunite_drops_experienced_rows():
    jobs = sm.parse_devsunite(DEVSUNITE)
    assert [j.company for j in jobs] == ["Stripe"]
    assert jobs[0].title == "Software Engineer, New Grad" and jobs[0].url == "https://devsunite.com/jobs/stripe-swe"
    assert len(_passed(jobs)) == 1


def test_lampzi_pay_and_apply_link():
    jobs = sm.parse_lampzi(LAMPZI)
    assert len(jobs) == 1 and jobs[0].company == "PhonePe"
    assert jobs[0].url == "https://jobs.smartrecruiters.com/PHONEPE/1-ios" and jobs[0].extra["salary_text"] == "₹18-24 LPA"
    assert _passed(jobs)[0].eligible_india == "yes"


def test_tivrin_section_not_used_as_department():
    jobs = sm.parse_tivrin(TIVRIN)
    assert [j.source_id for j in jobs] == ["1", "2"]  # "1–3 yrs" dropped
    kept = _passed(jobs)
    assert [j.title for j in kept] == ["Associate Software Engineer"]  # SAP consultant is not pulled in by "Software ... & AI"


def test_workable_parse_and_gate():
    jobs = sm.parse_workable(WORKABLE, "entry_level")
    assert len(jobs) == 2 and jobs[0].locations == ["Bengaluru, Karnataka, India"] and jobs[0].remote == "remote"
    assert jobs[0].company_domain == "bluemachines.ai"
    kept = _passed(jobs)
    assert [j.title for j in kept] == ["QA Intern"]  # "approximately 1 year of experience" is not a fresher role


def test_age_posted_formats():
    now = sm.now_utc()
    assert sm._age_posted("Date unknown") is None and sm._age_posted("") is None
    for txt, days in (("today", 0), ("3d", 3), ("2w", 14), ("2mo", 60), ("8h", 0.33)):
        got = datetime.fromisoformat(sm._age_posted(txt).replace("Z", "+00:00"))
        assert abs((now - got).total_seconds() / 86400 - days) < 0.1, (txt, got)
    got = sm._age_posted("Dec 7")
    assert got and got[5:10] == "12-07"


class _FakeResp:
    def __init__(self, code):
        self.status_code = code


class _FakeHttp:
    def __init__(self, existing):
        self.existing, self.calls = existing, []

    def request(self, method, url, **kw):
        self.calls.append(url)
        return _FakeResp(200 if any(f"/{r}/" in url for r in self.existing) else 404)


def test_newest_repos_falls_back_and_skips_missing_next_season():
    sf._REPO_CACHE.clear()
    cyc = sf.hiring_cycle()
    pat = "Org/Summer{y}-Internships"
    http = _FakeHttp({f"Org/Summer{cyc}-Internships", f"Org/Summer{cyc - 1}-Internships"})
    assert sf.newest_repos(http, pat) == [(f"Org/Summer{cyc}-Internships", cyc)]  # next season missing: no error
    sf._REPO_CACHE.clear()
    http = _FakeHttp({f"Org/Summer{cyc - 1}-Internships"})  # current cycle's repo not created yet
    assert sf.newest_repos(http, pat) == [(f"Org/Summer{cyc - 1}-Internships", cyc - 1)]
    sf._REPO_CACHE.clear()
    http = _FakeHttp({f"Org/Summer{cyc + 1}-Internships", f"Org/Summer{cyc}-Internships"})
    assert [y for _, y in sf.newest_repos(http, pat)] == [cyc + 1, cyc]
    assert [y for _, y in sf.newest_repos(http, pat, both=False)] == [cyc + 1]
    sf._REPO_CACHE.clear()


def test_past_term():
    dec = datetime(2026, 12, 7, tzinfo=timezone.utc)
    assert sf._past_term("Summer 2026", dec) and sf._past_term("Fall 2026", dec)
    assert not sf._past_term("Spring 2027", dec) and not sf._past_term("Off Cycle", dec)
    assert not sf._past_term("Summer 2026", datetime(2026, 7, 1, tzinfo=timezone.utc))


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
