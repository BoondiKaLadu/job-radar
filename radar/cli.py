"""Command line.

  python -m radar run [--mode fast|full] [--no-notify]   one radar pass (what GitHub Actions runs)
  python -m radar serve [--port 8000]                     open the website locally
  python -m radar notify-test                             send a test alert to every configured channel
  python -m radar probe                                   re-detect company career boards (slow, monthly)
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

from . import config, notify, pipeline
from .http import Http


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
    args = ap.parse_args(argv)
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


if __name__ == "__main__":
    main()
