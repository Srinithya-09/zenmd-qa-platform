"""DEMO MODE runner: simulates a test cycle so the platform can be explored before ZenMD access and an
API key are configured. Every result it writes is labelled DEMO. Real runs use agent.runner instead.

    python -m webapp.demo_runner [--seed-history N] [--priority P0 ...]
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import random
import sys
import time

from agent.paths import RESULTS_DIR
from agent.report import write_reports
from agent.runner import load_checklist, load_config

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
FAIL_REASONS = {
    "ui": ["[DEMO] Expected element not found after 3 attempts.", "[DEMO] Page showed an error banner after submitting.",
           "[DEMO] Layout overlaps the send button on this viewport."],
    "clinical": ["[DEMO] Score 5/10 (min 7). Omitted a key rubric point.", "[DEMO] Score 3/10. Red flag: dose outside safe range."],
    "http": ["[DEMO] status 503, expected [200]", "[DEMO] took 4210 ms (limit 3000 ms)"],
}


def simulate(cases, day_seed: int, fail_bias: float):
    out = []
    for c in cases:
        h = int(hashlib.md5(f"{c['id']}-{day_seed}".encode()).hexdigest(), 16) % 1000 / 1000
        weak = int(hashlib.md5(c["id"].encode()).hexdigest(), 16) % 9 == 0      # some cases are chronically weak
        p_fail = (0.35 if weak else 0.03) + fail_bias
        status = "blocked" if h > 0.985 else ("fail" if h < p_fail else "pass")
        r = {"id": c["id"], "title": c["title"], "category": c["category"], "priority": c["priority"],
             "kind": c["kind"], "source": c.get("_source"), "status": status,
             "duration_s": round(random.Random(h).uniform(2, 40), 1)}
        rng = random.Random(h * 7)
        if status == "pass":
            r["reason"] = "[DEMO] All success criteria met."
        elif status == "blocked":
            r["reason"] = "[DEMO] Could not execute: login session expired."
        else:
            r["reason"] = rng.choice(FAIL_REASONS[c["kind"]])
        if c["kind"] == "clinical" and status != "blocked":
            score = rng.choice([8, 9, 9, 10]) if status == "pass" else rng.choice([3, 5, 6])
            crit = [{"criterion": x, "met": status == "pass" or i > 0, "note": "" if status == "pass" or i > 0 else "[DEMO] not mentioned"}
                    for i, x in enumerate(c.get("rubric", []))]
            r["grade"] = {"score": score, "criteria": crit, "red_flags_hit": [], "summary": "[DEMO] simulated grade",
                          "min_score": 7, "passed": status == "pass"}
            r["answer"] = "[DEMO] Simulated ZenMD answer. Real answers are captured verbatim from the app."
            r["latency_s"] = round(rng.uniform(4, 28), 1)
        out.append(r)
    return out


def run_once(run_id: str, cases, day_seed: int, fail_bias: float, delay: float, cfg):
    out_dir = RESULTS_DIR / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"TOTAL {len(cases)}", flush=True)
    print("Login: [DEMO] simulated sign-in", flush=True)
    results = simulate(cases, day_seed, fail_bias)
    with open(out_dir / "progress.jsonl", "a") as prog:
        for r in results:
            if delay:
                time.sleep(delay)
            print(f"  [{r['status'].upper():7}] {r['id']} {r['title']}  ({r['duration_s']}s)", flush=True)
            prog.write(json.dumps({k: r.get(k) for k in ("id", "title", "category", "priority", "kind", "status", "reason", "duration_s")}) + "\n")
            prog.flush()
    run = {"run_id": run_id, "target": cfg["target"]["base_url"] + " (DEMO)", "environment": "demo",
           "login": "[DEMO] simulated", "duration_min": round(len(cases) * 0.35, 1), "results": results, "demo": True}
    (out_dir / "results.json").write_text(json.dumps(run, indent=2))
    s = write_reports(run, out_dir, cfg)
    print("\n" + s["headline"], flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed-history", type=int, default=0)
    ap.add_argument("--priority", nargs="*")
    ap.add_argument("--category", nargs="*")
    ap.add_argument("--only", nargs="*")
    a = ap.parse_args()
    cfg = load_config()
    cases = [c for c in load_checklist() if not c.get("disabled") and not c.get("review")
             and (not a.priority or c["priority"] in a.priority) and (not a.category or c["category"] in a.category)
             and (not a.only or c["id"] in a.only)]
    if a.seed_history:
        today = dt.datetime.now(IST).replace(hour=7, minute=0, second=0, microsecond=0)
        for d in range(a.seed_history, 0, -1):
            day = today - dt.timedelta(days=d)
            run_once(day.strftime("%Y-%m-%d_%H%M%S"), cases, day.toordinal(), max(0, 0.08 - (a.seed_history - d) * 0.006), 0, cfg)
        return
    run_id = os.getenv("ZENMD_RUN_ID") or dt.datetime.now(IST).strftime("%Y-%m-%d_%H%M%S")
    run_once(run_id, cases, int(time.time()) // 3600, 0.0, float(os.getenv("DEMO_DELAY", "0.4")), cfg)


if __name__ == "__main__":
    sys.exit(main())
