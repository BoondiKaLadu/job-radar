"""Low-value Workday boards: fortnightly, last in the queue, and skipped once this machine is being blocked."""
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from radar import ats, boards  # noqa: E402
from radar.http import HttpError  # noqa: E402
from radar.util import iso, now_utc  # noqa: E402


def board(slug, ats_name="greenhouse", src="seed", hours=30, jobs=5, fresher=0):
    return {"ats": ats_name, "slug": slug, "src": src, "status": "live", "jobs": jobs, "fresher": fresher,
            "last_try": iso(now_utc() - timedelta(hours=hours))}


def test_schedule():
    reg = {b["slug"]: b for b in [
        board("gh"), board("wd-crawl-recent", "workday-early", "crawl", hours=48),
        board("wd-crawl-old", "workday-early", "crawl", hours=24 * 15),
        board("wd-crawl-fresher", "workday-early", "crawl", hours=30, fresher=1),
        board("wd-bigtech", "workday-early", "bigtech", hours=30)]}
    due = [b["slug"] for b in boards.select_due(reg, "full", 100)]
    assert "wd-crawl-recent" not in due, due          # bulk Workday board checked 2 days ago: not due
    assert due[-1] == "wd-crawl-old", due              # due again after 14 days, and last in the queue
    assert {"gh", "wd-crawl-fresher", "wd-bigtech"} <= set(due[:-1]), due
    print("ok   test_schedule")


def test_breaker():
    boards.reset_workday_breaker()
    calls = []

    def blocked(http, slug, name):
        calls.append(slug)
        raise HttpError("https://x.wd5.myworkdayjobs.com/", 429, "blocked")

    old = ats.ADAPTERS.get("workday-early")
    ats.ADAPTERS["workday-early"] = blocked
    try:
        res = [boards._fetch_one(None, board(f"t{i}", "workday-early", "crawl"), lambda j: True)
               for i in range(boards.WD_BLOCK_LIMIT + 3)]
        errs = [r[2] for r in res]
        assert errs[:boards.WD_BLOCK_LIMIT] == ["http 429"] * boards.WD_BLOCK_LIMIT, errs  # failed, not "empty"
        assert errs[boards.WD_BLOCK_LIMIT:] == ["deferred"] * 3, errs                     # then skipped untouched
        assert len(calls) == boards.WD_BLOCK_LIMIT
        # a high-value Workday board is still tried
        assert boards._fetch_one(None, board("big", "workday-early", "bigtech"), lambda j: True)[2] == "http 429"
    finally:
        ats.ADAPTERS["workday-early"] = old
        boards.reset_workday_breaker()
    print("ok   test_breaker")


test_schedule()
test_breaker()
