"""Command line.

  python -m radar run [--mode fast|full] [--no-notify]   one radar pass (what GitHub Actions runs)
  python -m radar serve [--port 8000]                     open the website locally
  python -m radar notify-test                             send a test alert to every configured channel
  python -m radar probe                                   re-detect company career boards (slow, monthly)
  python -m radar boards-shard --shard I --of N --out DIR scan one 1/N slice of the due company job boards into
                                                          DIR/shard-I.json (a full run merges them: RADAR_SHARDS_DIR)
"""
from __future__ import annotations

import argparse
import functools
import http.server
import json
import logging
import os
import subprocess
import sys

from . import boards, config, notify, pipeline
from .http import Http


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


def boards_shard(args) -> int:
    """Scan one shard of the board registry (read only) and write DIR/shard-I.json. Returns how many in-flight fetches
    were abandoned at the time limit (their threads may still be running)."""
    cfg = config.load(args.config)
    reg = boards.prepare(args.boards)
    new_budget = args.new_budget if args.new_budget is not None else _env_int("RADAR_NEW_BOARDS", 4500)
    seconds = args.seconds or _env_int("RADAR_BOARD_SECONDS", 1500)
    if cfg["sources"].get("ats", True):
        payload = boards.run_shard(boards.make_http(), reg, args.shard, args.of, pipeline.fresher_keep(cfg), new_budget,
                                   seconds=seconds, workers=args.workers or _env_int("RADAR_BOARD_WORKERS", 24))
    else:  # company boards switched off in config: an empty shard keeps the merge step simple
        payload = boards.run_shard(boards.make_http(), {}, args.shard, args.of, lambda j: False, 0, seconds=1)
    path = boards.write_shard(args.out, payload)
    print(json.dumps({"file": path, "registry": len(reg), **payload["stats"]}, indent=1))
    return int(payload["stats"].get("abandoned") or 0)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="radar")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--mode", choices=["fast", "full"], default="full")
    r.add_argument("--no-notify", action="store_true")
    r.add_argument("--config")
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8000)
    t = sub.add_parser("notify-test")
    t.add_argument("--config")
    sub.add_parser("probe")
    bs = sub.add_parser("boards-shard", help="scan one 1/N slice of the due company job boards (parallel CI runners)")
    bs.add_argument("--shard", type=int, required=True, help="this runner's index, 0..N-1")
    bs.add_argument("--of", type=int, required=True, help="number of shards N")
    bs.add_argument("--out", required=True, help="directory for shard-I.json")
    bs.add_argument("--new-budget", type=int, help="never-probed boards to try in this shard (default env RADAR_NEW_BOARDS or 4500)")
    bs.add_argument("--seconds", type=int, help="time budget (default env RADAR_BOARD_SECONDS or 1500)")
    bs.add_argument("--workers", type=int, help="parallel fetches (default env RADAR_BOARD_WORKERS or 24)")
    bs.add_argument("--boards", help="board registry file to read (default data/boards.json; never written)")
    bs.add_argument("--config")
    args = ap.parse_args(argv)
    if args.cmd == "boards-shard" and not (args.of >= 1 and 0 <= args.shard < args.of):
        ap.error("boards-shard needs --of >= 1 and 0 <= --shard < --of")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

    if args.cmd == "run":
        cfg = config.load(args.config)
        site_url = os.environ.get("SITE_URL", "")
        res = pipeline.run(cfg, mode=args.mode, notify_enabled=not args.no_notify, site_url=site_url)
        print(json.dumps(res, indent=1, default=str))
    elif args.cmd == "serve":
        root = os.path.join(config.ROOT, "site")
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=root)
        print(f"Job Radar at http://localhost:{args.port}  (Ctrl+C to stop)")
        http.server.ThreadingHTTPServer(("127.0.0.1", args.port), handler).serve_forever()
    elif args.cmd == "notify-test":
        cfg = config.load(args.config)
        sample = [{"_kind": "job", "id": "test", "company": "Test Company", "title": "Software Engineer (New Grad)",
                   "url": "https://example.com/job", "location": "Bengaluru, India",
                   "comp": {"lpa_low": 20, "lpa_high": 30, "source": "posted"}, "posted_at": "2026-12-03",
                   "extra": {"deadline": "2026-12-20"}}]
        print(json.dumps(notify.send_all(cfg, Http(), "Job Radar test alert", sample, os.environ.get("SITE_URL", "")), indent=1))
    elif args.cmd == "probe":
        subprocess.run([sys.executable, os.path.join(config.ROOT, "tools", "ats_probe.py")], check=False)
    elif args.cmd == "boards-shard":
        if boards_shard(args):
            # the shard file is written; don't wait at interpreter exit for fetches stuck on a hung host
            sys.stdout.flush()
            sys.stderr.flush()
            logging.shutdown()
            os._exit(0)


if __name__ == "__main__":
    main()
