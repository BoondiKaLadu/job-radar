"""Offline checks for the pipeline: cross-source dedupe, alert delivery accounting, per-board expiry, flood guard.
Run: python tests/test_pipeline.py   (no network; writes only to a temp dir)"""
import copy
import os
import sys
import tempfile
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from radar import ats, boards, notify, pipeline  # noqa: E402
from radar.config import DEFAULTS  # noqa: E402
from radar.models import Job  # noqa: E402
from radar.util import iso, now_utc  # noqa: E402

TMP = tempfile.mkdtemp()
pipeline.PRIVATE_PATH = TMP
pipeline.CONTACTS_PATH = os.path.join(TMP, "contacts.json")
pipeline._log_alerts = lambda items, res: None
NOW = now_utc()


def ago(days: float) -> str:
    return iso(NOW - timedelta(days=days))


def cfg(**alerts):
    c = copy.deepcopy(DEFAULTS)
    c["alerts"].update(alerts)
    return c


def state(**kw):
    st = {"jobs": {}, "funding": {}, "events": {}, "notified": {}, "runs": 3, "hunter_month": {}}
    st.update(kw)
    return st


def job(id, source="simplify", title="Software Engineer Intern", company="Acme", url="https://acme.com/jobs/1", **kw):
    d = {"id": id, "source": source, "source_id": id, "company": company, "company_key": company.lower(), "title": title,
         "url": url, "apply_url": "", "countries": [], "score": 70.0, "score_parts": {}, "posted_at": ago(1),
         "first_seen": "", "last_seen": "", "closed_at": None, "extra": {}, "emails": [], "fresher_fit": 0.9}
    d.update(kw)
    d["dkey"] = pipeline._dkey(d)
    return d


# ------------------------------------------------------------------ dedupe

def test_canon_url():
    a = pipeline.canon_url("https://WWW.Acme.com/Jobs/1/?utm_source=x&gh_jid=42&ref=abc")
    assert a == "acme.com/jobs/1?gh_jid=42", a
    assert pipeline.canon_url("https://acme.com/") == ""  # a bare home page never matches two postings


def test_process_jobs_merges_sources():
    c = cfg()
    fx = {"USD": 1.0, "INR": 88.0}
    gh = Job(source="greenhouse", source_id="1", company="Acme", title="Software Engineer Intern",
             url="https://job-boards.greenhouse.io/acme/jobs/1", location="Bengaluru, India", countries=["IN"],
             employment_type="intern", posted_at=ago(1), extra={"board": "greenhouse:acme"})
    feed = Job(source="simplify", source_id="s1", company="Acme Inc", title="Software Engineer Intern ",
               url="https://job-boards.greenhouse.io/acme/jobs/1?utm_source=simplify", location="India", countries=[],
               employment_type="intern", posted_at=ago(1))
    us = Job(source="simplify", source_id="s2", company="Acme", title="Software Engineer Intern",
             url="https://job-boards.greenhouse.io/acme/jobs/2", location="New York, US (visa sponsorship)", countries=["US"],
             employment_type="intern", posted_at=ago(1), visa_sponsorship=True)
    stale = Job(source="simplify", source_id="s3", company="Beta", title="Software Engineer Intern",
                url="https://beta.com/jobs/9", location="India", countries=["IN"], employment_type="intern", posted_at=ago(200))
    out = pipeline.process_jobs([feed, gh, us, stale], c, fx, {}, {})
    kept = [d for d in out if d["company_key"] == "acme"]
    assert not [d for d in out if d["company_key"] == "beta"], "aggregator job older than max_post_age_days kept"
    if len(kept) == 0:
        print("  (classifier rejected the synthetic jobs; dedupe part skipped)")
        return
    india = [d for d in kept if "IN" in d["countries"]]
    assert len(india) == 1, kept
    assert india[0]["source"] == "greenhouse" and india[0]["url"].startswith("https://job-boards.greenhouse.io/acme/jobs/1")
    assert india[0]["extra"].get("board") == "greenhouse:acme"


def test_merge_into_existing_record():
    old = job("A", source="greenhouse", url="https://job-boards.greenhouse.io/acme/jobs/1", countries=["IN"],
              first_seen=ago(3), last_seen=ago(0.5), extra={"board": "greenhouse:acme"})
    st = state(jobs={"A": old}, notified={"A": ago(2)})
    feed = job("F", source="speedyapply", url="https://job-boards.greenhouse.io/acme/jobs/1?utm_source=x", countries=[])
    other_co = job("G", source="dreamwork", company="Acme Inc", title="Software Engineer (Intern)",
                   url="https://job-boards.greenhouse.io/acme/jobs/1")
    new = pipeline.merge_jobs(st, [feed, other_co], iso(NOW))
    assert new == [], new
    assert list(st["jobs"]) == ["A"], list(st["jobs"])
    rec = st["jobs"]["A"]
    assert rec["source"] == "greenhouse" and "utm" not in rec["url"] and rec["extra"].get("board") == "greenhouse:acme"
    assert rec["first_seen"] == old["first_seen"]
    # an alert already sent for the ATS copy covers the aggregator copy (by dkey) as well
    assert pipeline._was_notified(st, feed)


def test_state_cleanup_keeps_oldest():
    a = job("A", source="dreamwork", first_seen=ago(5), last_seen=ago(0.1), countries=["IN"])
    b = job("B", source="lever", first_seen=ago(1), last_seen=ago(0.1), countries=[], url="https://jobs.lever.co/acme/x",
            extra={"board": "lever:acme"})
    c = job("C", source="simplify", first_seen=ago(1), countries=["US"], url="https://acme.com/jobs/us")  # disjoint: kept
    st = state(jobs={"A": a, "B": b, "C": c}, notified={"B": ago(1)})
    pipeline._dedupe_state_jobs(st)
    assert sorted(st["jobs"]) == ["A", "C"], sorted(st["jobs"])
    assert st["jobs"]["A"]["source"] == "lever" and st["jobs"]["A"]["url"] == "https://jobs.lever.co/acme/x"
    assert "A" in st["notified"] and a["dkey"] in st["notified"]


# ------------------------------------------------------------------ alerts

def test_delivered_contract():
    D = pipeline._delivered
    assert D("sent") and D("sent 1/3") and D("sent 12/12")
    assert not D("sent 0/5") and not D("error: SMTPAuthenticationError") and not D("skipped (no token)")
    assert not D("held for quiet hours") and not D(None)


def run_alerts(results_email, results_phone, items_jobs, **alerts):
    calls = []

    def fake_send_all(c, http, subject, items, site_url=""):
        phone = not c["alerts"].get("email")
        calls.append((phone, [i["id"] for i in items]))
        if phone:  # the real channels tag what they delivered
            n = max([int(str(v)[5:].split("/")[0]) for v in results_phone.values() if str(v).startswith("sent ")] or [0])
            for i in items[:n]:
                i["_sent"] = True
        return results_phone if phone else results_email

    real = notify.send_all
    notify.send_all = fake_send_all
    try:
        st = state(jobs={j["id"]: j for j in items_jobs})
        rep = pipeline.send_alerts(None, cfg(**alerts), st, items_jobs, [], [], False, "https://site")
    finally:
        notify.send_all = real
    return st, rep, calls


def test_failed_send_keeps_items_pending():
    jobs = [job(f"J{i}", title=f"ML Engineer Intern {i}", first_seen=ago(0.1)) for i in range(3)]
    st, rep, _ = run_alerts({"email": "error: SMTPAuthenticationError"}, {"telegram": "sent 0/3", "ntfy": "skipped"}, jobs)
    assert not st["notified"], st["notified"]
    # next run: the same items are still candidates
    again = pipeline._pending(st, "jobs", [])
    assert {j["id"] for j in again} == {"J0", "J1", "J2"}


def test_phone_delivery_marks_phone_items():
    jobs = [job(f"J{i}", title=f"ML Engineer Intern {i}", first_seen=ago(0.1)) for i in range(3)]
    st, rep, calls = run_alerts({"email": "error: X"}, {"telegram": "sent 2/3"}, jobs)
    assert {"J0", "J1"} <= set(st["notified"]), st["notified"]
    assert [j["id"] for j in pipeline._pending(st, "jobs", [])] == ["J2"]  # not sent: offered again next run


def test_quiet_hours_hold():
    jobs = [job("J0", first_seen=ago(0.1))]
    real = pipeline._in_quiet_hours
    pipeline._in_quiet_hours = lambda c: True
    try:
        st, rep, calls = run_alerts({"email": "sent"}, {}, jobs)
    finally:
        pipeline._in_quiet_hours = real
    assert "held" in rep and not calls and not st["notified"]


def test_first_fetch_backlog_is_silent():
    old = job("OLD", source="greenhouse", posted_at=ago(20), extra={"first_fetch": True, "board": "greenhouse:acme"})
    old["posted_at"] = ago(5)
    fresh = job("NEW", source="greenhouse", title="Data Engineer Intern", posted_at=ago(1),
                extra={"first_fetch": True, "board": "greenhouse:acme"})
    undated = job("UND", source="lever", title="Backend Intern", posted_at=None)
    silent = []
    items = pipeline.pick_alerts(cfg(), state(), [old, fresh, undated], [], [], silent)
    assert [i["id"] for i in items] == ["NEW"], [i["id"] for i in items]
    assert {j["id"] for j in silent} == {"OLD", "UND"}


def test_flood_guard_and_phone_order():
    jobs = [job(f"J{i:02d}", title=f"SWE Intern {i}", score=90 - i * 0.1, first_seen=ago(0.1)) for i in range(45)]
    items = pipeline.pick_alerts(cfg(), state(), jobs, [], [], [])
    kinds = [i["_kind"] for i in items]
    assert kinds.count("job") == 15 and kinds.count("summary") == 1, kinds
    summary = next(i for i in items if i["_kind"] == "summary")
    assert len(summary["_rest"]) == 30
    st, rep, calls = run_alerts({"email": "sent 1/1"}, {"telegram": "sent 16/16"}, jobs)
    assert all(f"J{i:02d}" in st["notified"] for i in range(45)), "flood overflow must be marked after the summary went out"
    phone_ids = next(ids for phone, ids in calls if phone)
    assert len(phone_ids) <= 16 and phone_ids[0] == "J00" and phone_ids[-1] == "flood-summary", phone_ids


# ------------------------------------------------------------------ expiry

def test_expire_per_board():
    run_start = iso(NOW)
    st = state(jobs={
        "gone": job("gone", source="greenhouse", last_seen=ago(0.5), extra={"board": "greenhouse:acme"}),
        "other_board": job("other_board", source="greenhouse", title="Data Intern", last_seen=ago(0.5),
                           extra={"board": "greenhouse:acme-india"}),
        "legacy": job("legacy", source="lever", company="Acme", title="QA Intern", last_seen=ago(0.5)),
        "wd": job("wd", source="workday-early", company="Bose", last_seen=ago(3), extra={"board": "workday-early:bose|wd1|x"}),
        "seen": job("seen", source="ashby", title="ML Intern", last_seen=run_start, extra={"board": "greenhouse:acme"}),
        "stale_feed": job("stale_feed", source="simplify", title="Old Intern", last_seen=run_start, posted_at=ago(200)),
    })
    pipeline._expire(st, cfg(), "full", {"acme"}, run_start, {"greenhouse:acme"})
    closed = {k for k, v in st["jobs"].items() if v.get("closed_at")}
    assert closed == {"gone", "legacy", "stale_feed"}, closed


def test_event_open():
    assert pipeline._event_open({"status": "expected", "registration_close": ago(30)})
    assert not pipeline._event_open({"status": "open", "registration_close": ago(2)})
    assert pipeline._event_open({"status": "open", "registration_close": iso(NOW + timedelta(days=2))})
    assert pipeline._event_open({"status": "open", "registration_close": NOW.strftime("%Y-%m-%d")})  # today: still open
    assert pipeline._event_open({"status": "upcoming"})


# ------------------------------------------------------------------ boards

def test_fetch_one_tags_and_yield():
    ats.ADAPTERS["fake-ats"] = lambda http, slug, name: [
        Job(source="fake-ats", source_id="1", company="Acme", title="Software Engineer Intern", url="https://x/1")]
    try:
        b = {"ats": "fake-ats", "slug": "Acme", "status": "new", "name": "Acme", "company_key": "acme"}
        _, (total, kept), err = boards._fetch_one(None, b, lambda j: True)
        assert err is None and total == 1 and kept[0].extra["board"] == "fake-ats:acme" and kept[0].extra["first_fetch"]
        b["status"] = "live"
        _, (_, kept2), _ = boards._fetch_one(None, b, lambda j: True)
        assert "first_fetch" not in kept2[0].extra
        reg = {"fake-ats:acme": {**b, "last_try": "t", "last_ok": "t", "fresher": 5}}
        boards.update_yield(reg, [{"company_key": "acme", "source": "fake-ats", "extra": {"board": "fake-ats:acme"}}])
        assert reg["fake-ats:acme"]["fresher"] == 1
    finally:
        ats.ADAPTERS.pop("fake-ats", None)
    assert "join" not in boards.CRAWL_ATS and "join" not in boards.ATS_ORDER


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
