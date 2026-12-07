"""Find each seed company's public job board and write data/companies.json.

Usage: python tools/ats_probe.py [--only NAME] [--workers 10]
Re-running keeps previously detected boards unless --refresh is given.
"""
from __future__ import annotations

import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import yaml  # noqa: E402

from radar.ats import detect  # noqa: E402
from radar.classify import classify_job  # noqa: E402
from radar.http import Http  # noqa: E402
from radar.util import atomic_write_json, company_key, load_json  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()

    seed = yaml.safe_load(open(os.path.join(ROOT, "data/companies_seed.yaml")))
    out_path = os.path.join(ROOT, "data/companies.json")
    existing = {c["key"]: c for c in load_json(out_path, [])}
    http = Http(min_interval=0.3)

    todo = [c for c in seed if (not args.only or args.only.lower() in c["name"].lower())]
    if not args.refresh:
        todo = [c for c in todo if not existing.get(company_key(c["name"]), {}).get("ats")] if not args.only else todo

    def work(c):
        res = detect(http, c["name"], c["domain"])
        jobs = res.pop("jobs", []) if res else []
        for j in jobs:
            classify_job(j)
        india = sum(1 for j in jobs if "IN" in j.countries)
        early = sum(1 for j in jobs if j.fresher_fit >= 0.8)
        return c, res, len(jobs), india, early

    done = 0
    with ThreadPoolExecutor(args.workers) as pool:
        futs = [pool.submit(work, c) for c in todo]
        for f in as_completed(futs):
            try:
                c, res, total, india, early = f.result()
            except Exception as exc:  # noqa: BLE001
                print("error", exc)
                continue
            key = company_key(c["name"])
            rec = existing.get(key, {})
            rec.update({"name": c["name"], "key": key, "domain": c["domain"], "cat": c.get("cat", ""),
                        "tags": c.get("tags", [])})
            if res:
                rec.update({"ats": res["ats"], "slug": res["slug"], "ats_method": res["method"],
                            "careers_url": res.get("careers_url", ""), "open_roles": total,
                            "india_roles": india, "early_roles": early})
            existing[key] = rec
            done += 1
            print(f"[{done}/{len(todo)}] {c['name']:<32} {res.get('ats','-') if res else '-':<16} "
                  f"{res.get('slug','') if res else '':<28} jobs={total} india={india} early={early}", flush=True)
    # keep seed order; include seed companies with no board too
    ordered = []
    for c in seed:
        k = company_key(c["name"])
        ordered.append(existing.get(k) or {"name": c["name"], "key": k, "domain": c["domain"],
                                           "cat": c.get("cat", ""), "tags": c.get("tags", [])})
    atomic_write_json(out_path, ordered)
    found = sum(1 for c in ordered if c.get("ats"))
    print(f"\nboards found for {found}/{len(ordered)} companies -> {out_path}")


if __name__ == "__main__":
    main()
