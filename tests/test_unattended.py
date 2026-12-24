"""Offline checks for running alone for months: alert dedupe, dates, year rollover, honest source health, pay periods.
Nothing here may depend on the calendar year: a test that expires would stop the radar (CI runs these before scanning)."""
import copy
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from radar import notify, pipeline, registry, sources_exams  # noqa: E402
from radar.classify import _SENIOR_RX, salary_from_text  # noqa: E402
from radar.config import DEFAULTS  # noqa: E402
from radar.models import Job  # noqa: E402
from radar.util import iso, now_utc, parse_time, to_int  # noqa: E402

UTC = timezone.utc


def ago(**kw):
    return iso(now_utc() - timedelta(**kw))


def test_new_opening_same_title_alerts_again():
    st = {"notified": {}}
    first = {"id": "a", "dkey": "kla|software engineer", "countries": ["IN"]}
    pipeline._mark_notified(st, first, ago(hours=1))
    assert pipeline._was_notified(st, first)
    assert pipeline._was_notified(st, {**first, "id": "b"})                         # the aggregator's copy, same day
    assert pipeline._was_notified(st, {**first, "id": "b", "countries": []})        # country unknown: assume the same
    assert not pipeline._was_notified(st, {**first, "id": "c", "countries": ["US"]})  # another country: another job
    st["notified"]["kla|software engineer"] = ago(days=10)
    assert not pipeline._was_notified(st, {**first, "id": "d"})                     # weeks later: a new opening
    assert pipeline._was_notified(st, first)                                        # this very record: never again
    pipeline._mark_notified(st, {**first, "id": "d", "countries": ["US"]}, ago(hours=1))
    assert st["notified_countries"]["kla|software engineer"] == ["US"]              # old countries do not linger
    # the same requisition number behind a changed link is the same opening, however late it comes back
    st = {"notified": {}}
    a = {"id": "x", "dkey": "ciena|swe new grad", "countries": ["IN"], "url": "https://ciena.wd5.myworkdayjobs.com/job/Swe_R030779"}
    pipeline._mark_notified(st, a, ago(days=20))
    assert pipeline._was_notified(st, {**a, "id": "y", "url": "https://list.example/go/swe-R030779"})
    assert not pipeline._was_notified(st, {**a, "id": "z", "url": "https://ciena.wd5.myworkdayjobs.com/job/Swe_R031200"})
    # a twin held back inside the window stays held back afterwards
    st = {"notified": {}}
    pipeline._mark_notified(st, {"id": "p", "dkey": "acme|sde", "countries": []}, ago(days=2))
    twin = {"id": "q", "dkey": "acme|sde", "countries": []}
    assert pipeline._was_notified(st, twin)
    st["notified"]["acme|sde"] = ago(days=9)
    assert pipeline._was_notified(st, twin)
    print("ok   test_new_opening_same_title_alerts_again")


def test_dates_are_one_format():
    assert parse_time("2026-12-17 18:01:00 GMT+0530") == datetime(2026, 12, 17, 12, 31, tzinfo=UTC)
    assert parse_time("2026-12-17T18:01:00Z") == datetime(2026, 12, 17, 18, 1, tzinfo=UTC)
    ms = int((now_utc() - timedelta(days=2)).timestamp() * 1000)
    jobs = [Job(source="lever", source_id=str(i), company=f"Co{i}", title="Software Engineer Intern", url=f"https://x.co/{i}",
                location="Bengaluru, India", description="Freshers welcome, 0 years of experience.", posted_at=p)
            for i, p in enumerate((ms, ms // 1000, "not a date", ago(days=-40)))]
    rows = {r["company"]: r["posted_at"] for r in pipeline.process_jobs(jobs, copy.deepcopy(DEFAULTS), {"INR": 90.0, "USD": 1.0}, {}, {})}
    assert len(rows) == 4 and all(v is None or isinstance(v, str) for v in rows.values()), rows
    assert parse_time(rows["Co0"]) and parse_time(rows["Co1"]) and rows["Co2"] is None and rows["Co3"] is None, rows
    print("ok   test_dates_are_one_format")


def test_same_link_one_record():
    a = pipeline.canon_url("https://jobs.ashbyhq.com/spruceid/3d18?workplaceType=Remote")
    assert a == pipeline.canon_url("https://jobs.ashbyhq.com/spruceid/3d18") == "jobs.ashbyhq.com/spruceid/3d18"
    print("ok   test_same_link_one_record")


def test_pay_period():
    yearly = ["Pay: ₹2 L–₹3.5 L a year.", "CTC 2-3.5 lakhs", "Salary: ₹3 LPA", "Package ₹4 L - ₹6 L", "Pay: ₹12 lakhs per annum"]
    monthly = ["Stipend ₹25,000 per month", "stipend of ₹1 lakh", "Salary ₹15,000 - ₹25,000", "Compensation ₹50,000/month, for a year",
               "Pay: ₹1.2 lakh per month"]
    for t in yearly:
        assert salary_from_text(t)["period"] == "year", t
    for t in monthly:
        assert salary_from_text(t)["period"] == "month", t
    assert salary_from_text("Pay $30 - $40 an hour")["period"] == "hour"
    print("ok   test_pay_period")


def test_senior_ladder_names():
    for t in ("Software Engineering PMTS", "Software Engineering LMTS", "SMTS, Platform"):
        assert _SENIOR_RX.search(t), t
    for t in ("Software Engineering AMTS", "MTS 1", "CMTS Network Engineer Trainee"):
        assert not _SENIOR_RX.search(t), t
    print("ok   test_senior_ladder_names")


def test_exam_queries_roll_over():
    for year in (2026, 2027, 2030):
        for month in (1, 6, 8, 12):
            qs = [q for q, _ in sources_exams.news_queries(datetime(year, month, 15, tzinfo=UTC))]
            text = " ".join(qs)
            assert "{" not in text and str(year) in text, text
            assert str(year - 1) not in text, (year, month, text)
    ok = lambda title, y, m: sources_exams.classify_headline(title, now=datetime(y, m, 15, tzinfo=UTC)) is not None
    assert ok("DRDO recruitment 2027: apply online for scientist engineer posts", 2027, 5)
    assert ok("DRDO recruitment 2026: apply online for scientist engineer posts", 2027, 2)      # last cycle, still open in winter
    assert not ok("DRDO recruitment 2026: apply online for scientist engineer posts", 2027, 5)  # over
    assert ok("DRDO recruitment 2026-27: apply online for scientist engineer posts", 2027, 5)
    assert ok("DRDO recruitment: apply online for scientist engineer posts", 2031, 5)
    assert ok("ISRO recruitment 2000 posts: apply online for engineer", 2027, 5)                # a count, not a year
    assert not ok("TCS off campus drive 2025 for freshers: apply online", 2027, 5)
    print("ok   test_exam_queries_roll_over")


def test_curated_card_expires():
    with tempfile.TemporaryDirectory() as d:
        old, pipeline.DATA = pipeline.DATA, d
        try:
            with open(os.path.join(d, "events_curated.yaml"), "w", encoding="utf-8") as fh:
                json.dump([{"kind": "exam", "url": "https://x.co", "name": n, **({"until": u[:10]} if u else {})}
                           for n, u in (("Over", ago(days=2)), ("Running", ago(days=-9)), ("Always", ""))], fh)
            assert [e.name for e in pipeline.curated_events()] == ["Running", "Always"]
        finally:
            pipeline.DATA = old
    print("ok   test_curated_card_expires")


class Resp:
    def __init__(self, status):
        self.status_code, self.text = status, ""


class Http:
    """Just enough of radar.http.Http: get/post go through .request, which the source runner wraps."""

    def __init__(self, status=200, raises=None):
        self.status, self.raises, self.sent = status, raises or (lambda url: None), []

    def request(self, method, url, **kw):
        exc = self.raises(url)
        if exc:
            raise exc
        self.sent.append((url, kw))
        return Resp(self.status)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)


def test_broken_source_is_not_ok():
    def swallows(http):
        for i in range(3):
            http.get(f"https://x.co/{i}")
        return []

    run = lambda status, fn=swallows: registry._run_one(registry.Source("k", "n", "jobs", fn), Http(status), None)[1]["status"]
    assert run(302) == "error: all 3 request(s) failed (HTTP 302)", run(302)
    assert run(200) == "ok"                       # answered, nothing listed: fine
    assert run(500, lambda http: []) == "ok"      # made no request at all
    assert run(404, lambda http: [http.get("https://x.co/a")]) == "ok"  # some items despite an error
    print("ok   test_broken_source_is_not_ok")


def test_quiet_source_shows_idle():
    st, now = {}, iso(now_utc())
    h = {"Quiet": "ok (0) 1s", "Busy": "ok (12) 2s", "Broken": "error: x", "Boards": "ok (4/4 shards: 0 boards)"}
    pipeline._mark_idle(st, h, now)
    assert h["Quiet"] == "ok (0) 1s"              # first look: benefit of the doubt
    st["source_last_items"]["Quiet"] = "2020-01-05T00:00:00Z"
    f = {"Feed": "ok (0 rounds / 10 items)", "Dry": "ok (0 rounds / 0 items)"}
    st["source_last_items"]["feed: Dry"] = "2020-01-05T00:00:00Z"
    pipeline._mark_idle(st, h, now)
    pipeline._mark_idle(st, f, now, "feed: ")
    assert h["Quiet"] == "idle: nothing since 2020-01-05" and h["Busy"].startswith("ok (12)") and h["Boards"].startswith("ok (4/4")
    assert f == {"Feed": "ok (0 rounds / 10 items)", "Dry": "idle: nothing since 2020-01-05"}, f
    print("ok   test_quiet_source_shows_idle")


def test_alert_channel_failures():
    items = [{"_kind": "job", "id": str(i), "company": f"Co{i}", "title": "SDE Intern", "url": f"https://x.co/{i}/職"} for i in range(5)]
    os.environ["NTFY_TOPIC"] = "t"
    try:
        http = Http()
        assert notify.send_ntfy(http, items) == "sent 5/5"
        for _, kw in http.sent:
            kw["headers"]["Click"].encode("ascii")  # a non-ASCII link must not break the request
        calls = []
        flaky = Http(raises=lambda url: calls.append(1) or (ConnectionError("https://ntfy.sh/t") if len(calls) == 3 else None))
        assert notify.send_ntfy(flaky, items) == "sent 4/5"          # one lost item, the rest still counted
        down = []
        dead = Http(raises=lambda url: down.append(1) or ConnectionError("x"))
        assert notify.send_ntfy(dead, items) == "sent 0/5" and len(down) == notify.MAX_MISSES  # gives up early, retried next run
        half, n = [{k: v for k, v in i.items() if k != "_sent"} for i in items], []
        drops = Http(raises=lambda url: n.append(1) or (ConnectionError("x") if len(n) > 3 else None))
        assert notify.send_ntfy(drops, half) == "sent 3/5" and [bool(i.get("_sent")) for i in half] == [True] * 3 + [False] * 2
        ch = notify.channels(copy.deepcopy(DEFAULTS))
        assert ch["ntfy"] == "on" and ch["email"] in ("not set up", "on") and "t" not in ch.values(), ch
    finally:
        del os.environ["NTFY_TOPIC"]
    print("ok   test_alert_channel_failures")


def test_numbers_from_apis():
    assert [to_int(v) for v in (12, "1,204", 7.0, "<b>9", None, "", True, "12 teams")] == [12, 1204, 7, None, None, None, None, None]
    print("ok   test_numbers_from_apis")


for name, fn in list(globals().items()):
    if name.startswith("test_") and callable(fn):
        fn()
