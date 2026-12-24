"""Offline checks for near-real-time board watching: ETag round trip, daily full read, and who gets looked at when."""
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from radar import boards  # noqa: E402
from radar.http import HttpError  # noqa: E402
from radar.util import iso, now_utc  # noqa: E402


class Resp:
    def __init__(self, status, body=None, etag=None):
        self.status_code, self._body, self.headers, self.text = status, body, ({"ETag": etag} if etag else {}), ""

    def json(self):
        return self._body


class FakeHttp:
    """Answers like Greenhouse: 304 when If-None-Match equals the current ETag, else 200 with the jobs."""

    def __init__(self, titles, etag):
        self.titles, self.etag, self.sent = titles, etag, []

    def get(self, url, **kw):
        tag = (kw.get("headers") or {}).get("If-None-Match")
        self.sent.append(tag)
        if tag and tag == self.etag:
            return Resp(304)
        jobs = [{"id": i, "title": t, "absolute_url": f"https://x.co/{i}", "location": {"name": "Bengaluru, India"},
                 "content": "Fresh graduates welcome. 0 years of experience."} for i, t in enumerate(self.titles)]
        return Resp(200, {"jobs": jobs}, self.etag)


def ago(hours):
    return iso(now_utc() - timedelta(hours=hours))


def board(slug="acme", ats="greenhouse", src="crawl", hours=1.0, **kw):
    b = {"ats": ats, "slug": slug, "src": src, "status": "live", "name": slug.title(), "company_key": slug, "jobs": 5,
         "fresher": 0, "last_try": ago(hours), "last_ok": ago(hours)}
    b.update(kw)
    return b


def test_etag_round_trip():
    b = board()
    http = FakeHttp(["Software Engineer Intern", "Account Executive"], 'W/"v1"')
    res = boards._fetch_boards(http, [b], lambda j: True, seconds=30, workers=1)
    assert http.sent == [None], http.sent  # nothing stored yet: a plain read
    assert (b["jobs"], b["tech"], b["fresher"]) == (2, 1, 1), b
    assert b["etag"].endswith('W/"v1"') and b["last_body"], b
    before = {k: b[k] for k in ("jobs", "tech", "fresher", "etag", "last_body")}
    res = boards._fetch_boards(http, [b], lambda j: True, seconds=30, workers=1)
    assert http.sent[-1] == 'W/"v1"' and res["counts"]["same"] == 1 and res["counts"]["ok"] == 0, res["counts"]
    assert not res["jobs"] and not res["fetched"] and not res["per_company"], res  # no evidence to close anything on
    assert {k: b[k] for k in before} == before and res["touched"] == [b] and b["fails"] == 0
    http.titles, http.etag = http.titles + ["Machine Learning Engineer, New Grad"], 'W/"v2"'  # a new opening appears
    res = boards._fetch_boards(http, [b], lambda j: True, seconds=30, workers=1)
    assert res["counts"]["ok"] == 1 and len(res["jobs"]) == 2 and b["tech"] == 2 and b["etag"].endswith('W/"v2"')
    print("ok   test_etag_round_trip")


def test_full_read_daily_and_after_rule_change():
    good = f'{boards.RULES} W/"v1"'
    assert boards._usable_etag(board(etag=good, last_body=ago(2))) == 'W/"v1"'
    assert boards._usable_etag(board(etag=good, last_body=ago(31))) == ""        # at least one full read a day or so
    assert boards._usable_etag(board(etag='0000 W/"v1"', last_body=ago(2))) == ""  # the rules changed since
    assert boards._usable_etag(board()) == ""
    print("ok   test_full_read_daily_and_after_rule_change")


def test_errors_still_classified():
    class Gone(FakeHttp):
        def get(self, url, **kw):
            return Resp(self.etag)  # status code smuggled in

    b = board(etag=f"{boards.RULES} x", last_body=ago(1))
    assert boards._fetch_one(Gone([], 404), b, lambda j: True)[2] == "dead"
    assert boards._fetch_one(Gone([], 500), b, lambda j: True)[2] == "http 500"
    try:
        boards._Conditional(Gone([], 500), "").get_json("https://x.co/a?key=1")
    except HttpError as exc:
        assert exc.status == 500 and "key=1" not in str(exc)
    print("ok   test_errors_still_classified")


def test_who_is_looked_at_when():
    reg = {b["slug"]: b for b in [
        board("hot", fresher=2, tech=3, hours=0.1), board("tech-old", tech=4, hours=9), board("tech-new", tech=4, hours=1),
        board("tech-justnow", tech=4, hours=0.1), board("yc-quiet", src="yc", hours=2), board("sales-only", tech=0, hours=2),
        board("sales-old", tech=0, hours=11), board("uncounted", hours=0.5),
        board("wd-hot-recent", "workday-early", "bigtech", fresher=1, hours=0.3),
        board("wd-hot", "workday-early", "bigtech", fresher=1, hours=1), board("wd-big", "workday-early", "bigtech", hours=6),
        board("wd-big-recent", "workday-early", "bigtech", hours=3), board("bamboo", "bamboohr", hours=12),
        board("bamboo-old", "bamboohr", hours=27)]}
    fast = [b["slug"] for b in boards.select_due(reg, "fast", 100)]
    assert fast[:2] == ["hot", "wd-hot"] or fast[:2] == ["wd-hot", "hot"], fast
    assert fast[2:] == ["tech-old", "yc-quiet", "tech-new"], fast  # longest unseen first; nothing twice in 15 min
    os.environ["RADAR_WATCH_BOARDS"] = "1"
    try:
        assert [b["slug"] for b in boards.select_due(reg, "fast", 100)][2:] == ["tech-old"]
    finally:
        del os.environ["RADAR_WATCH_BOARDS"]
    full = {b["slug"] for b in boards.select_due(reg, "full", 100)}
    assert full == set(fast) | {"sales-old", "uncounted", "wd-big", "bamboo-old"}, full ^ set(fast)
    print("ok   test_who_is_looked_at_when")


def test_refresh_ages_are_spread():
    ages = {round(boards._refresh_age(board(f"c{i}", tech=0)), 1) for i in range(300)}
    assert min(ages) >= 6 and max(ages) <= 10 and len(ages) > 20, (min(ages), max(ages), len(ages))
    print("ok   test_refresh_ages_are_spread")


def test_shard_keeps_watch_fields():
    b = board("acme", tech=0)
    http = FakeHttp(["Data Engineer"], 'W/"s1"')
    p = boards.run_shard(http, {"greenhouse:acme": dict(b, last_try=ago(12))}, 0, 1, lambda j: True, 10, seconds=30, workers=1)
    assert p["stats"]["ok"] == 1 and p["stats"]["same"] == 0, p["stats"]
    main = {"greenhouse:acme": dict(b)}
    boards._merge_board(main, "greenhouse:acme", p["boards"]["greenhouse:acme"])
    assert main["greenhouse:acme"]["tech"] == 1 and main["greenhouse:acme"]["etag"].endswith('W/"s1"')
    print("ok   test_shard_keeps_watch_fields")


def test_outage_is_not_a_closed_board():
    class Lever:
        def __init__(self, us, eu):
            self.codes = {"api.lever.co": us, "api.eu.lever.co": eu}

        def get(self, url, **kw):
            code = self.codes[url.split("/")[2]]
            return Resp(code, [] if code == 200 else None)

    got = lambda us, eu: boards._fetch_one(Lever(us, eu), board("acme", "lever"), lambda j: True)[2]
    assert [got(503, 404), got(429, 404), got(404, 500)] == ["http 503", "http 429", "http 500"]
    assert got(404, 404) == "dead" and got(404, 200) is None and got(200, 404) is None
    print("ok   test_outage_is_not_a_closed_board")


def test_dead_boards_get_another_chance():
    def dead(tried_h, ok_h):
        b = board("gone", hours=tried_h, status="dead", jobs=0)
        b["last_ok"] = ago(ok_h) if ok_h else None
        return bool(boards.select_due({"x": b}, "full", 10))

    assert not dead(20, 21) and dead(25, 26)            # was live yesterday: ask again after a day
    assert not dead(100, 24 * 40) and dead(250, 24 * 40)  # gone for weeks: about every tenth of a month
    assert not dead(24 * 20, None) and dead(24 * 31, None)  # never live: monthly
    print("ok   test_dead_boards_get_another_chance")


test_etag_round_trip()
test_outage_is_not_a_closed_board()
test_dead_boards_get_another_chance()
test_full_read_daily_and_after_rule_change()
test_errors_still_classified()
test_who_is_looked_at_when()
test_refresh_ages_are_spread()
test_shard_keeps_watch_fields()
