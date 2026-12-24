"""Source registry: every data source is one `Source` record; the pipeline runs whichever are enabled.

A module under radar/ joins the radar by exposing a module-level `SOURCES = [Source(...), ...]` and being
listed in MODULES below. Nothing else needs to change: the pipeline runs it, records its health, counts how many
of its items survive the fresher-only filter, and shows that on the Status tab.

  jobs    fn(http)      -> list[Job]
  events  fn(http)      -> list[Event]
  funding fn(http, fx)  -> list[FundingEvent]  |  (list[FundingEvent], {feed_name: status})
"""
from __future__ import annotations

import copy
import importlib
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable

log = logging.getLogger("radar.registry")

# modules that may define SOURCES; a module that does not exist yet (or fails to import) is skipped, never fatal
MODULES = ["sources", "sources_remote", "sources_fresher", "sources_more", "bigtech", "bigtech_more", "sources_funding",
           "sources_exams"]


@dataclass
class Source:
    key: str                    # flag name in config.yaml `sources:` (on by default); several Sources may share one key
    name: str                   # label shown on the Status tab (unique)
    kind: str                   # "jobs" | "events" | "funding"
    fn: Callable
    mode: str = "fast"          # "fast": every run; "full": only in full runs (slow or low-churn sources)
    args: tuple = ()            # extra positional args after (http) / (http, fx)
    optional_env: tuple = ()    # env vars the source needs (free API keys); skipped quietly when any is missing


def discover() -> list[Source]:
    found: list[Source] = []
    for mod_name in MODULES:
        try:
            mod = importlib.import_module(f"radar.{mod_name}")
        except ModuleNotFoundError as exc:
            if exc.name == f"radar.{mod_name}":
                continue
            log.error("source module %s: missing dependency %s", mod_name, exc.name)
            continue
        except Exception:  # noqa: BLE001
            log.exception("source module %s failed to import", mod_name)
            continue
        found.extend(getattr(mod, "SOURCES", []) or [])
    names = [s.name for s in found]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes:
        log.warning("duplicate source names (health rows will collide): %s", sorted(dupes))
    return found


def enabled(source: Source, cfg: dict, mode: str) -> bool:
    if cfg.get("sources", {}).get(source.key, True) is False:
        return False
    return source.mode == "fast" or mode == "full"


def _counted(http):
    """The same Http (shared session, pacing, locks) with its requests counted for one source. Adapters catch their own
    errors so one bad page never loses the rest; the count tells "nothing posted" from "nothing answered"."""
    if not hasattr(http, "request"):
        return http
    c, real, lock = copy.copy(http), http.request, threading.Lock()
    c.calls, c.failed, c.last_error = 0, 0, ""

    def request(method, url, **kw):
        error = ""
        try:
            resp = real(method, url, **kw)
            if not 200 <= resp.status_code < 300:
                error = f"HTTP {resp.status_code}"
            return resp
        except Exception as exc:  # noqa: BLE001
            error = type(exc).__name__
            raise
        finally:
            with lock:
                c.calls += 1
                if error:
                    c.failed, c.last_error = c.failed + 1, error

    c.request = request
    return c


def _run_one(source: Source, http, fx):
    t = time.time()
    http = _counted(http)
    try:
        res = source.fn(http, fx, *source.args) if source.kind == "funding" else source.fn(http, *source.args)
        feed_health: dict = {}
        if isinstance(res, tuple):
            res, feed_health = res[0], (res[1] if len(res) > 1 else {})
        items = list(res or [])
        calls, failed = getattr(http, "calls", 0), getattr(http, "failed", 0)
        if not items and calls and failed == calls:
            raise RuntimeError(f"all {calls} request(s) failed ({http.last_error})")
        return items, {"status": "ok", "fetched": len(items), "seconds": round(time.time() - t, 1)}, feed_health
    except Exception as exc:  # noqa: BLE001
        log.warning("%s failed: %s", source.name, exc)
        return [], {"status": f"error: {str(exc)[:160]}", "fetched": 0, "seconds": round(time.time() - t, 1)}, {}


def collect(kind: str, http, cfg: dict, mode: str, health: dict, stats: dict, fx: dict | None = None,
            workers: int = 8, sources: list[Source] | None = None) -> tuple[list, dict]:
    """Run every enabled source of `kind` in parallel. Fills health[name] (one line) and stats[name] (dict).

    Returns (items, feed_health). Every item gets `.source` set by its adapter; the pipeline counts by it."""
    todo = []
    for s in (sources if sources is not None else discover()):
        if s.kind != kind or not enabled(s, cfg, mode):
            continue
        missing = [v for v in s.optional_env if not os.environ.get(v)]
        if missing:
            health[s.name] = f"skipped (free key needed: {', '.join(missing)})"
            stats[s.name] = {"kind": kind, "status": "skipped", "fetched": 0, "needs": missing}
            continue
        todo.append(s)
    items: list = []
    feed_health: dict = {}
    with ThreadPoolExecutor(max(1, min(workers, len(todo) or 1))) as pool:
        for s, (got, st, fh) in zip(todo, pool.map(lambda s: _run_one(s, http, fx), todo)):
            st["kind"] = kind
            stats[s.name] = st
            health[s.name] = f"{st['status']} ({st['fetched']}) {st['seconds']:.0f}s" if st["status"] == "ok" else st["status"]
            items.extend(got)
            feed_health.update(fh)
    return items, feed_health
