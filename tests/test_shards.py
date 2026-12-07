"""Offline checks for the sharded board scan: stable/complete partitioning, lossless shard files, and the pipeline
merge of shard results. Run: python tests/test_shards.py   (no network; writes only to temp dirs)"""
import copy
import logging
import os
import subprocess
import sys
import tempfile
from datetime import timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from radar import ats, boards, pipeline  # noqa: E402
from radar.config import DEFAULTS  # noqa: E402
from radar.models import Job  # noqa: E402
from radar.util import iso, now_utc  # noqa: E402

logging.getLogger("radar").setLevel(logging.ERROR)  # the stale/corrupt-file warnings below are expected
FAKE = "fake-shard"
CALLS: list = []


def fake_adapter(http, slug, name):
    """A board per slug: 'dead-*' 404s, 'flaky-*' errors, others list one fresher job and one senior job."""
    CALLS.append(slug)
    if slug.startswith("dead"):
        raise RuntimeError("board not found")
    if slug.startswith("flaky"):
        raise RuntimeError("connection reset")
    return [
        Job(source=FAKE, source_id=f"{slug}-1", company=name, title="Software Engineer Intern",
            url=f"https://example.com/{slug}/1", location="Bengaluru, India", locations=["Bengaluru, India"],
            posted_at="2026-12-01T00:00:00Z", description="Final-year students and fresh graduates welcome. 0 years.",
            salary={"min": 1200000, "max": 1800000, "currency": "INR", "period": "year", "text": "12-18 LPA",
                    "source": "posted"},
            links=[{"label": "Apply", "url": f"https://example.com/{slug}/1/apply"}],
            extra={"level_hint": "internship", "nested": {"teams": ["ml", "infra"], "n": 2, "ok": True, "none": None}}),
        Job(source=FAKE, source_id=f"{slug}-2", company=name, title="Senior Staff Software Engineer",
            url=f"https://example.com/{slug}/2", location="Bengaluru, India",
            description="10+ years of experience building distributed systems."),
    ]


def board(slug, status="new", src="crawl", **kw):
    b = {"ats": FAKE, "slug": slug, "src": src, "status": status, "name": slug.title(), "company_key": slug.split("-")[0]}
    b.update(kw)
    return b


def registry(n=40):
    old = iso(now_utc() - timedelta(days=5))
    reg = {}
    for i in range(n):
        slug = (["co", "dead", "flaky"][i % 3]) + f"-{i}"
        st = "live" if i % 4 == 0 else "new"
        extra = {"last_try": old, "last_ok": old, "jobs": 3, "fresher": 1 if i % 8 == 0 else 0} if st == "live" else {}
        reg[f"{FAKE}:{slug}"] = board(slug, st, **extra)
    return reg


def cfg():
    return copy.deepcopy(DEFAULTS)


# -------------------------------------------------------------- partitioning

def test_partition_stable_and_complete():
    # a fixed key always lands in the same shard, in every process (str hash() is salted per process; ours is not)
    assert boards.shard_of("greenhouse:stripe", 8) == boards.shard_of("GREENHOUSE:Stripe", 8)
    keys = ["greenhouse:stripe", "ashby:ramp", "lever:cred", "workday-early:salesforce|wd12|external_career_site"]
    here = [boards.shard_of(k, 8) for k in keys]
    code = "import sys; sys.path.insert(0, sys.argv[1]); from radar import boards; print([boards.shard_of(k, 8) for k in sys.argv[2:]])"
    for seed in ("1", "2"):
        out = subprocess.run([sys.executable, "-c", code, ROOT, *keys], capture_output=True, text=True,
                             env={**os.environ, "PYTHONHASHSEED": seed}, check=True).stdout.strip()
        assert out == str(here), (seed, out, here)
    assert all(boards.shard_of(k, 1) == 0 for k in keys)
    # every board is in exactly one shard; the shards together select exactly what one full run would
    reg = registry(200)
    for of in (1, 3, 8):
        parts = [{boards.board_key(b) for b in boards.select_shard(reg, i, of, 10**6)} for i in range(of)]
        assert sum(len(p) for p in parts) == len(set().union(*parts)), "shards overlap"
        whole = {boards.board_key(b) for b in boards.select_due(reg, "full", 10**6)}
        assert set().union(*parts) == whole, of
        sizes = [sum(1 for k in reg if boards.shard_of(k, of) == i) for i in range(of)]
        assert sum(sizes) == len(reg) and min(sizes) > 0, sizes
    # the new-board budget applies per shard; hot boards are never cut by it
    for i in range(4):
        due = boards.select_shard(reg, i, 4, 3)
        assert sum(1 for b in due if b["status"] == "new") <= 3
        hot = [k for k, b in reg.items() if boards.shard_of(k, 4) == i and b.get("fresher", 0) > 0]
        assert set(hot) <= {boards.board_key(b) for b in due}


# ------------------------------------------------------------- shard file

def test_shard_file_round_trip():
    ats.ADAPTERS[FAKE] = fake_adapter
    made: list = []
    orig = ats.ADAPTERS[FAKE]

    def capture(http, slug, name):
        jobs = orig(http, slug, name)
        made.extend(jobs)
        return jobs

    ats.ADAPTERS[FAKE] = capture
    try:
        reg = registry(24)
        before = {k: b["status"] for k, b in reg.items()}
        keep = pipeline.fresher_keep(cfg())
        payload = boards.run_shard(None, reg, 1, 3, keep, new_budget=100, seconds=60, workers=4)
        tmp = tempfile.mkdtemp()
        path = boards.write_shard(tmp, payload)
        assert os.path.basename(path) == "shard-1.json"
        loaded = boards.load_shards(tmp)
        assert len(loaded) == 1 and loaded[0]["shard"] == 1 and loaded[0]["of"] == 3
        rebuilt = sorted((Job.from_dict(d) for d in loaded[0]["jobs"]), key=lambda j: j.source_id)
        kept = sorted((j for j in made if j.extra.get("board")), key=lambda j: j.source_id)
        assert rebuilt and rebuilt == kept, (len(rebuilt), len(kept))
        for j in rebuilt:
            assert j.extra["nested"] == {"teams": ["ml", "infra"], "n": 2, "ok": True, "none": None}
            assert j.salary["min"] == 1200000 and j.links[0]["label"] == "Apply" and j.extra["board"].startswith(FAKE + ":")
            assert bool(j.extra.get("first_fetch")) == (before[j.extra["board"]] in ("new", "dead")), j.extra
        assert all(boards.shard_of(k, 3) == 1 for k in loaded[0]["due"])
        recs = loaded[0]["boards"]
        for key, rec in recs.items():
            if rec["slug"].startswith("co"):
                assert rec["status"] == "live" and rec["fresher"] == 1 and rec["jobs"] == 2 and rec["last_ok"] == rec["last_try"], rec
                assert key in loaded[0]["fetched"]
            elif rec["slug"].startswith("dead"):
                assert rec["status"] == "dead" and key in loaded[0]["fetched"], rec
            else:
                assert rec["fails"] == 1 and key not in loaded[0]["fetched"], rec
        assert sum(loaded[0]["per_company"].values()) == 2 * loaded[0]["stats"]["ok"]
        # unusable files are skipped, never fatal; a stale shard is ignored
        with open(os.path.join(tmp, "shard-2.json"), "w") as fh:
            fh.write("{not json")
        stale = {**payload, "shard": 0, "created_at": iso(now_utc() - timedelta(hours=30))}
        boards.write_shard(tmp, stale)
        assert [p["shard"] for p in boards.load_shards(tmp)] == [1]
        assert boards.load_shards(os.path.join(tmp, "missing")) == [] and boards.load_shards("") == []
    finally:
        ats.ADAPTERS.pop(FAKE, None)


# --------------------------------------------------------- pipeline merge

def _collect(reg, mode, shards_dir):
    health, stats, calls = {}, {}, []
    real_fetch, real_collect = boards.fetch_due, pipeline.registry.collect
    boards.fetch_due = lambda *a, **k: (calls.append(a[2]), ([], {}, set()))[1]
    pipeline.registry.collect = lambda *a, **k: ([], {})
    old = os.environ.get("RADAR_SHARDS_DIR")
    os.environ["RADAR_SHARDS_DIR"] = shards_dir
    try:
        out = pipeline.collect_jobs(None, cfg(), mode, reg, health, stats)
    finally:
        boards.fetch_due, pipeline.registry.collect = real_fetch, real_collect
        if old is None:
            os.environ.pop("RADAR_SHARDS_DIR", None)
        else:
            os.environ["RADAR_SHARDS_DIR"] = old
    return out, health, stats, calls


def test_pipeline_merges_shards():
    ats.ADAPTERS[FAKE] = fake_adapter
    try:
        base = registry(30)
        keep = pipeline.fresher_keep(cfg())
        tmp = tempfile.mkdtemp()
        payloads = []
        for i in range(2):  # two "runners", each with its own copy of the registry
            p = boards.run_shard(None, copy.deepcopy(base), i, 2, keep, new_budget=100, seconds=60, workers=4)
            boards.write_shard(tmp, p)
            payloads.append(p)
        reg = copy.deepcopy(base)
        reg[f"{FAKE}:co-newyc"] = board("co-newyc", src="yc")  # discovered by this run, after the shards ran
        del CALLS[:]
        (jobs, per_company, fetched), health, stats, calls = _collect(reg, "full", tmp)
        assert not calls, "fetch_due must not run when shards are present"
        assert CALLS == ["co-newyc"], CALLS  # only the board no shard knew about was fetched here
        for p in payloads:
            for key, rec in p["boards"].items():
                for f in boards.FETCH_FIELDS:
                    if f in rec:
                        assert reg[key][f] == rec[f], (key, f)
        assert reg[f"{FAKE}:co-newyc"]["status"] == "live"
        want = {}
        for p in payloads:
            for k, v in p["per_company"].items():
                want[k] = want.get(k, 0) + v
        want["co"] = want.get("co", 0) + 2
        assert per_company == want, (per_company, want)
        assert fetched == set(payloads[0]["fetched"]) | set(payloads[1]["fetched"]) | {f"{FAKE}:co-newyc"}
        assert len(jobs) == sum(len(p["jobs"]) for p in payloads) + 1 and all(isinstance(j, Job) for j in jobs)
        line = health[boards.HEALTH_KEY]
        assert line.startswith("ok (2/2 shards + 1 unsharded: ") and "fresher-eligible jobs" in line, line
        assert stats[boards.HEALTH_KEY]["shards"] == 2 and stats[boards.HEALTH_KEY]["fetched"] == len(jobs)

        # a failed shard: its partition is fetched here instead (within the residual budget)
        os.remove(boards.shard_path(tmp, 1))
        reg = copy.deepcopy(base)
        del CALLS[:]
        (jobs, _, fetched), health, _, calls = _collect(reg, "full", tmp)
        assert not calls
        assert {f"{FAKE}:{s}" for s in CALLS} == set(payloads[1]["due"]), (sorted(CALLS), payloads[1]["due"])
        assert fetched == set(payloads[0]["fetched"]) | set(payloads[1]["fetched"])
        assert health[boards.HEALTH_KEY].startswith(f"ok (1/2 shards + {len(payloads[1]['due'])} unsharded: ")

        # fast runs never use shards; a missing/empty directory behaves exactly as before
        for mode, d in (("fast", tmp), ("full", os.path.join(tmp, "nope")), ("full", tempfile.mkdtemp())):
            _, _, _, calls = _collect(copy.deepcopy(base), mode, d)
            assert calls == [mode], (mode, d, calls)
    finally:
        ats.ADAPTERS.pop(FAKE, None)


def test_fetch_due_unchanged_and_robust():
    """The shared fetch core keeps fetch_due's contract, and a broken board record never ends a scan."""
    ats.ADAPTERS[FAKE] = fake_adapter
    real_one = boards._fetch_one

    def boom(http, b, keep):
        if b["slug"] == "co-3":
            raise KeyError("slug")  # a bug outside the adapter's own try/except
        return real_one(http, b, keep)

    boards._fetch_one = boom
    try:
        reg = registry(12)
        health, stats = {}, {}
        jobs, per_company, fetched = boards.fetch_due(None, reg, "full", pipeline.fresher_keep(cfg()), health, stats,
                                                      new_budget=100, seconds=60, workers=4)
        line = health[boards.HEALTH_KEY]
        assert line.startswith("ok (") and "boards fetched" in line and line.split(") ")[0].endswith("0 deferred"), line
        assert stats[boards.HEALTH_KEY] == {"kind": "jobs", "status": "ok", "fetched": len(jobs),
                                            "seconds": stats[boards.HEALTH_KEY]["seconds"]}
        assert jobs and all(j.extra["board"] in fetched for j in jobs)
        assert reg[f"{FAKE}:co-3"]["fails"] == 1 and f"{FAKE}:co-3" not in fetched
        assert sum(per_company.values()) == 2 * sum(1 for k in fetched if reg[k]["status"] == "live")
    finally:
        boards._fetch_one = real_one
        ats.ADAPTERS.pop(FAKE, None)


def test_hung_fetch_is_abandoned():
    """A shard never waits past budget + grace: a hung board is abandoned (left untouched), the rest are written."""
    import time

    def slow(http, slug, name):
        if slug == "co-0":
            time.sleep(3)
        return fake_adapter(http, slug, name)

    ats.ADAPTERS[FAKE] = slow
    try:
        reg = registry(9)
        stamp = reg[f"{FAKE}:co-0"]["last_try"]
        t0 = time.time()
        payload = boards.run_shard(None, reg, 0, 1, lambda j: True, new_budget=100, seconds=1, workers=3, grace=1)
        assert time.time() - t0 < 3.5, time.time() - t0
        st = payload["stats"]
        assert st["abandoned"] == 1 and st["ok"] + st["dead"] + st["failed"] == st["selected"] - 1, st
        assert f"{FAKE}:co-0" not in payload["boards"] and f"{FAKE}:co-0" in payload["due"]
        assert reg[f"{FAKE}:co-0"]["last_try"] == stamp  # untouched: due again next run
    finally:
        ats.ADAPTERS.pop(FAKE, None)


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
