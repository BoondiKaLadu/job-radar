"""Offline checks for link liveness and the daily apply digest.
Run: python tests/test_liveness.py   (no network: every response comes from a fake client)"""
import json
import os
import sys
from datetime import timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from radar import digest, liveness, notify  # noqa: E402
from radar.util import iso, now_utc  # noqa: E402

NOW = now_utc()


class Resp:
    def __init__(self, status=200, body="", url="", history=0, data=None):
        self.status_code = status
        self.text = body if data is None else json.dumps(data)
        self.url = url
        self.history = [object()] * history
        self._data = data

    def json(self):
        if self._data is None:
            return json.loads(self.text)
        return self._data


class FakeHttp:
    """routes: {url_prefix: Resp | Exception | callable(url, kw) -> Resp}. Longest matching prefix wins."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def _hit(self, method, url, kw):
        self.calls.append((method, url))
        best = max((p for p in self.routes if url.startswith(p)), key=len, default=None)
        if best is None:
            return Resp(404, "no route", url)
        r = self.routes[best]
        if isinstance(r, Exception):
            raise r
        if callable(r):
            r = r(url, kw)
        if not r.url:
            r.url = url
        return r

    def get(self, url, **kw):
        return self._hit("GET", url, kw)

    def post(self, url, **kw):
        return self._hit("POST", url, kw)


def job(id, url, apply_url="", score=70.0, **kw):
    d = {"id": id, "source": "speedyapply", "company": kw.pop("company", "Acme"), "company_key": kw.pop("ck", "acme"),
         "title": kw.pop("title", "Software Engineer Intern"), "url": url, "apply_url": apply_url, "score": score,
         "fresher_fit": 0.9, "role_family": "swe", "eligible_india": "yes", "posted_at": iso(NOW - timedelta(days=2)),
         "first_seen": iso(NOW - timedelta(days=2)), "comp": None, "extra": {}, "closed_at": None}
    d.update(kw)
    return d


def check(http, j):
    return liveness.check_one(liveness._Ctx(http, NOW), j)


# ------------------------------------------------------------------ verdicts

def test_greenhouse_open_closed_and_wrong_board():
    gh = "https://boards-api.greenhouse.io/v1/boards/"
    http = FakeHttp({gh + "acme/jobs/111": Resp(200, data={"id": 111}), gh + "acme/jobs/222": Resp(404, '{"error":"Job not found"}'),
                     gh + "acme": Resp(200, data={"name": "Acme"}), gh + "ghost/jobs/333": Resp(404, "x"), gh + "ghost": Resp(404, "x")})
    assert check(http, job("a", "https://job-boards.greenhouse.io/acme/jobs/111"))["status"] == "open"
    v = check(http, job("b", "https://boards.greenhouse.io/acme/jobs/222"))
    assert v["status"] == "closed" and v["via"] == "api", v
    # a 404 from a board that does not exist proves nothing about the job
    assert check(http, job("c", "https://job-boards.greenhouse.io/ghost/jobs/333"))["status"] == "unknown"
    # custom career domain with gh_jid: board comes from the record
    j = job("d", "https://acme.com/careers?gh_jid=222", extra={"board": "greenhouse:acme"})
    assert check(http, j)["status"] == "closed"


def test_lever_ashby_workable_smartrecruiters():
    uid = "21fbe701-e71b-4f45-b865-a497a62a6482"
    http = FakeHttp({
        f"https://api.lever.co/v0/postings/acme/{uid}": Resp(404, '{"ok":false}'),
        "https://api.lever.co/v0/postings/acme?": Resp(200, data=[]),
        "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting": Resp(200, data={"data": {"jobPosting": None}}),
        "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiOrganization": Resp(200, data={"data": {"organization": {"name": "A"}}}),
        "https://apply.workable.com/api/v2/accounts/acme/jobs/ABC123": Resp(200, data={"shortcode": "ABC123"}),
        "https://api.smartrecruiters.com/v1/companies/Acme/postings/1000000000007751": Resp(404, "x"),
        "https://api.smartrecruiters.com/v1/companies/Acme/postings?": Resp(200, data={"totalFound": 3}),
    })
    assert check(http, job("l", f"https://jobs.lever.co/acme/{uid}/apply"))["status"] == "closed"
    assert check(http, job("a", f"https://jobs.ashbyhq.com/acme/{uid}/application"))["status"] == "closed"
    assert check(http, job("w", "https://apply.workable.com/acme/j/ABC123/"))["status"] == "open"
    assert check(http, job("s", "https://jobs.smartrecruiters.com/Acme/1000000000007751-dev?oga=true"))["status"] == "closed"


def test_workday_unstop_dover():
    wd = "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/job/Pune/Dev_R-1"
    http = FakeHttp({
        wd: Resp(404, '{"errorCode":"S21","message":"not found: Job_Posting"}'),
        "https://unstop.com/api/public/competition/1841753": Resp(200, data={"data": {"competition": {
            "regn_open": 1, "regnRequirements": {"end_regn_dt": iso(NOW + timedelta(days=5))}}}}),
        "https://unstop.com/api/public/competition/1841754": Resp(200, data={"data": {"competition": {"regn_open": 0}}}),
        "https://app.dover.io/api/v1/inbound/application-portal-job/": Resp(200, data={"id": "x", "active": False}),
    })
    assert check(http, job("w", "https://acme.wd5.myworkdayjobs.com/en-US/External/job/Pune/Dev_R-1"))["status"] == "closed"
    assert check(http, job("u1", "https://unstop.com/jobs/software-developer-acme-1841753"))["status"] == "open"
    assert check(http, job("u2", "https://unstop.com/jobs/software-developer-acme-1841754"))["status"] == "closed"
    assert check(http, job("d", "https://app.dover.io/apply/job/b0cb887b-de0b-464d-9916-ffae837a7116/"))["status"] == "closed"


def test_page_markers_redirects_and_soft_failures():
    http = FakeHttp({
        "https://a.com/jobs/1": Resp(200, "<html><body><h1>Dev</h1><p>Apply now</p></body></html>"),
        "https://a.com/jobs/2": Resp(200, "<html><body><div>Sorry, this job is no longer accepting applications.</div></body></html>"),
        "https://a.com/jobs/3": Resp(404, "nope"),
        "https://a.com/jobs/4": Resp(200, "<html>All openings</html>", url="https://a.com/careers", history=1),
        "https://a.com/jobs/5": Resp(429, "slow down"),
        "https://b.com/jobs/6": Resp(503, "down"),
        "https://c.com/jobs/7": TimeoutError("read timed out"),
        "https://d.com/jobs/8": Resp(403, "forbidden"),
        "https://e.com/jobs/9": Resp(200, "<script>var t='this job has expired';</script><p>Great role</p>"),
        "https://f.com/p/10": Resp(200, "<p>x</p>", url="https://f.com/p/10/senior-dev", history=1),
        "https://g.com/jobs/11": Resp(200, "<p>x</p>", url="https://g.com/jobs?error=true", history=1),
    })
    st = lambda u: check(http, job("x", u))["status"]  # noqa: E731
    assert st("https://a.com/jobs/1") == "open"
    assert st("https://a.com/jobs/2") == "closed"
    assert st("https://a.com/jobs/3") == "closed"
    assert st("https://a.com/jobs/4") == "closed"
    assert st("https://b.com/jobs/6") == "unknown"
    assert st("https://c.com/jobs/7") == "unknown"
    assert st("https://d.com/jobs/8") == "unknown"
    assert st("https://e.com/jobs/9") == "open"  # a marker inside a script is not page text
    assert st("https://f.com/p/10") == "open"  # redirect to a longer, more specific path is fine
    assert st("https://g.com/jobs/11") == "closed"
    # a 429 blocks the host for the rest of the check (one request, then no more)
    ctx = liveness._Ctx(http, NOW)
    assert liveness.check_one(ctx, job("y", "https://a.com/jobs/5"))["status"] == "unknown"
    n = len(http.calls)
    assert liveness.check_one(ctx, job("z", "https://a.com/jobs/1"))["status"] == "unknown" and len(http.calls) == n


def test_never_fetches_forbidden_hosts_and_deadline():
    http = FakeHttp({})
    v = check(http, job("x", "https://www.linkedin.com/jobs/view/1/"))
    assert v["status"] == "unknown" and not http.calls
    v = check(http, job("y", "https://www.ycombinator.com/companies/x/jobs"))
    assert v["status"] == "unknown" and not http.calls
    v = check(http, job("z", "https://a.com/jobs/1", extra={"deadline": iso(NOW - timedelta(days=3))}))
    assert v["status"] == "closed" and v.get("certain") and not http.calls


def test_api_beats_aggregator_page():
    # aggregator page says nothing; the ATS apply link is authoritative and checked first
    http = FakeHttp({"https://boards-api.greenhouse.io/v1/boards/acme/jobs/9": Resp(404, "x"),
                     "https://boards-api.greenhouse.io/v1/boards/acme": Resp(200, data={}),
                     "https://agg.com/job/9": Resp(200, "<p>Apply</p>")})
    v = check(http, job("x", "https://agg.com/job/9", apply_url="https://job-boards.greenhouse.io/acme/jobs/9"))
    assert v["status"] == "closed" and v["via"] == "api", v


# ------------------------------------------------------------- driver/state

def test_priority_and_budget():
    known = {"status": "ok", "why": "", "rules": liveness.evidence.RULES}  # what the posting asks for has been read
    jobs = [job("old-open", "https://a.com/jobs/1", score=99, req=known, live={"status": "open", "checked_at": iso(NOW - timedelta(days=1))}),
            job("stale", "https://a.com/jobs/1", score=50, req=known, live={"status": "open", "checked_at": iso(NOW - timedelta(days=4))}),
            job("never", "https://a.com/jobs/1", score=10),
            job("pending", "https://a.com/jobs/2", score=5, live={"status": "closed", "checked_at": iso(NOW - timedelta(hours=7))}),
            job("too-soon", "https://a.com/jobs/2", score=5, live={"status": "closed", "checked_at": iso(NOW - timedelta(hours=1))}),
            job("gone", "https://a.com/jobs/1", closed_at=iso(NOW))]
    assert [liveness.due(j, NOW) for j in jobs] == [None, 3, 1, 0, None, None]
    http = FakeHttp({"https://a.com/jobs/1": Resp(200, "<p>ok</p>"), "https://a.com/jobs/2": Resp(410, "")})
    res = liveness.check_jobs(http, jobs, budget_seconds=30, max_checks=2, now=NOW)
    assert set(res) == {"pending", "never"}, res  # confirmation first, then never-checked; max_checks honoured
    assert res["pending"]["status"] == "closed" and res["never"]["status"] == "open"


def test_closed_twice_rule_and_tombstones():
    store = {"j": job("j", "https://a.com/jobs/2")}
    tomb: dict = {}
    t1 = NOW - timedelta(hours=7)
    r1 = {"j": {"status": "closed", "why": "page says x", "checked_at": iso(t1), "via": "page"}}
    c = liveness.apply_liveness(store, r1, now=t1, tombstones=tomb)
    assert c["closed_once"] == 1 and "j" in store and store["j"]["live"]["closed_checks"] == 1
    # a flaky unknown in between keeps the closed verdict pending
    liveness.apply_liveness(store, {"j": {"status": "unknown", "why": "429", "checked_at": iso(NOW - timedelta(hours=3))}},
                            now=NOW, tombstones=tomb)
    assert store["j"]["live"]["status"] == "closed"
    # second closed verdict < 6h after the first does not drop
    store2 = {"k": job("k", "https://a.com/jobs/3", live={"status": "closed", "checked_at": iso(NOW - timedelta(hours=2)),
                                                          "closed_since": iso(NOW - timedelta(hours=2)), "closed_checks": 1})}
    liveness.apply_liveness(store2, {"k": {"status": "closed", "why": "x", "checked_at": iso(NOW)}}, now=NOW)
    assert "k" in store2 and store2["k"]["live"]["closed_checks"] == 2
    # >= 6h apart: dropped and tombstoned (by id and link), so an aggregator can't bring it back
    c = liveness.apply_liveness(store, {"j": {"status": "closed", "why": "404", "checked_at": iso(NOW)}}, now=NOW, tombstones=tomb)
    assert c["dropped"] == 1 and "j" not in store
    assert liveness.is_dead({"id": "other", "url": "https://a.com/jobs/2/"}, tomb)
    assert not liveness.is_dead({"id": "new", "url": "https://a.com/jobs/77"}, tomb)
    # an open verdict clears a closed one
    store3 = {"m": job("m", "u", live={"status": "closed", "checked_at": iso(NOW - timedelta(hours=8)), "closed_checks": 1})}
    liveness.apply_liveness(store3, {"m": {"status": "open", "why": "api", "checked_at": iso(NOW)}}, now=NOW)
    assert store3["m"]["live"]["status"] == "open" and "closed_checks" not in store3["m"]["live"]
    # a certain closure (deadline passed) drops at once
    store4 = {"n": job("n", "u")}
    liveness.apply_liveness(store4, {"n": {"status": "closed", "why": "deadline", "checked_at": iso(NOW), "certain": True}}, now=NOW)
    assert "n" not in store4


# ------------------------------------------------------------------- digest

def _jobs():
    def lpa(lo, hi, src="posted"):
        return {"lpa_low": lo, "lpa_high": hi, "source": src}
    return {
        "rich": job("rich", "https://a/1", score=70, company="Rich", ck="rich", comp=lpa(40, 60)),
        "poor": job("poor", "https://a/2", score=72, company="Poor", ck="poor", comp=lpa(3, 4)),
        "soon": job("soon", "https://a/3", score=66, company="Soon", ck="soon", comp=lpa(10, 12),
                    extra={"deadline": iso(NOW + timedelta(days=1))}),
        "closed": job("closed", "https://a/4", score=99, company="X", ck="x", live={"status": "closed", "checked_at": iso(NOW)}),
        "senior": job("senior", "https://a/5", score=95, company="Y", ck="y", fresher_fit=0.3),
        "us-only": job("us-only", "https://a/6", score=95, company="Z", ck="z", eligible_india="no"),
        "expired": job("expired", "https://a/7", score=95, company="W", ck="w", extra={"deadline": iso(NOW - timedelta(days=1))}),
        "dup1": job("dup1", "https://a/8", score=60, company="Big", ck="big"),
        "dup2": job("dup2", "https://a/9", score=60, company="Big", ck="big"),
        "dup3": job("dup3", "https://a/10", score=60, company="Big", ck="big"),
    }


def test_digest_ranking_and_filters():
    items = digest.build_digest(_jobs(), NOW, n=15)
    ids = [i["id"] for i in items]
    assert ids[0] == "rich", ids  # pay counts strongly: 40-60 LPA beats a slightly higher base score at 3-4 LPA
    assert ids.index("soon") < ids.index("poor"), ids  # a deadline tomorrow pulls it forward
    assert not {"closed", "senior", "us-only", "expired"} & set(ids)
    assert sum(1 for i in ids if i.startswith("dup")) == 2  # at most 2 per company
    assert all(i["_kind"] == "job" for i in items)
    d = notify.describe(items[0])
    assert d["head"].startswith("💼 Rich") and d["url"] == "https://a/1"
    assert len(digest.build_digest(_jobs(), NOW, n=2)) == 2


def test_digest_no_repeat_within_week():
    st: dict = {}
    first = digest.build_digest(_jobs(), NOW, n=3)
    digest.mark_sent(st, first, NOW)
    again = digest.build_digest(_jobs(), NOW + timedelta(days=1), n=3, history=st["digest"]["sent"])
    assert not {i["id"] for i in first} & {i["id"] for i in again}
    later = digest.build_digest(_jobs(), NOW + timedelta(days=8), n=3, history=st["digest"]["sent"])
    assert {i["id"] for i in first} & {i["id"] for i in later}


def test_digest_once_a_day_ist():
    ist = timezone(timedelta(hours=5, minutes=30))
    day = NOW.astimezone(ist).replace(hour=8, minute=5, second=0, microsecond=0)
    st: dict = {}
    assert digest.should_send_digest(st, day)
    assert not digest.should_send_digest(st, day.replace(hour=7, minute=50))
    assert not digest.should_send_digest(st, day.replace(hour=13))
    assert digest.should_send_digest(st, day.astimezone(timezone.utc))  # a UTC clock is converted, not misread
    digest.mark_sent(st, [], day)
    assert not digest.should_send_digest(st, day.replace(minute=35))  # already sent today
    assert digest.should_send_digest(st, day + timedelta(days=1))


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
            except Exception as exc:  # noqa: BLE001
                fails += 1
                print("ERR ", name, type(exc).__name__, exc)
    sys.exit(1 if fails else 0)
