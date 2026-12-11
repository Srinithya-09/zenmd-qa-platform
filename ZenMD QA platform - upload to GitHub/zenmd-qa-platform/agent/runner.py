"""ZenMD daily test run.

    python -m agent.runner                       # full run
    python -m agent.runner --priority P0         # smoke run
    python -m agent.runner --category safety --only CLN-003
    python -m agent.runner --validate            # check the checklist only, no browser / API calls
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import yaml

from agent.paths import ROOT, CHECKLIST_DIR, RESULTS_DIR, DATA_DIR
VALID_KINDS = {"ui", "clinical", "http"}
VALID_PRI = {"P0", "P1", "P2"}


def load_config(path=None) -> dict:
    with open(path or os.getenv("CONFIG_FILE") or ROOT / "config.yaml") as f:
        cfg = yaml.safe_load(f)
    # platform / environment overrides
    if os.getenv("TARGET_BASE_URL"):
        cfg["target"]["base_url"] = os.environ["TARGET_BASE_URL"]
    if os.getenv("API_BASE_URL") is not None and os.getenv("API_BASE_URL") != "":
        cfg["target"]["api_base_url"] = os.environ["API_BASE_URL"]
    if os.getenv("AUTH_MODE"):
        cfg["auth"]["mode"] = os.environ["AUTH_MODE"]
    if os.getenv("LOGIN_PATH"):
        cfg["auth"]["login_path"] = os.environ["LOGIN_PATH"]
    return cfg


def load_checklist() -> list[dict]:
    cases = []
    for fp in sorted(glob.glob(str(CHECKLIST_DIR / "*.yaml"))):
        data = yaml.safe_load(open(fp)) or {}
        for c in data.get("cases", []):
            c["_source"] = os.path.basename(fp)
            cases.append(c)
    return cases


def validate(cases: list[dict]) -> list[str]:
    errs, seen = [], set()
    for c in cases:
        cid = c.get("id", "?")
        if cid in seen:
            errs.append(f"{cid}: duplicate id")
        seen.add(cid)
        for k in ("id", "title", "category", "priority", "kind"):
            if k not in c:
                errs.append(f"{cid}: missing '{k}'")
        if c.get("kind") not in VALID_KINDS:
            errs.append(f"{cid}: kind must be one of {VALID_KINDS}")
        if c.get("priority") not in VALID_PRI:
            errs.append(f"{cid}: priority must be one of {VALID_PRI}")
        if c.get("kind") == "ui" and not (c.get("goal") and c.get("success")):
            errs.append(f"{cid}: ui case needs goal + success")
        if c.get("kind") == "clinical" and not (c.get("prompt") and c.get("rubric")):
            errs.append(f"{cid}: clinical case needs prompt + rubric")
        if c.get("kind") == "http" and "path" not in c:
            errs.append(f"{cid}: http case needs path")
    return errs


# ---------------------------------------------------------------- browser plumbing
_tls = threading.local()


def _browser(cfg):
    if not getattr(_tls, "browser", None):
        from playwright.sync_api import sync_playwright
        _tls.pw = sync_playwright().start()
        _tls.browser = _tls.pw.chromium.launch(headless=cfg["run"].get("headless", True))
    return _tls.browser


def _context(cfg, case, state_file):
    vp = cfg["run"]["mobile_viewport"] if case.get("mobile") else cfg["run"]["viewport"]
    kw = {"viewport": vp, "ignore_https_errors": False}
    if case.get("mobile"):
        kw.update(is_mobile=True, has_touch=True,
                  user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148")
    if case.get("auth", True) and state_file and os.path.exists(state_file):
        kw["storage_state"] = state_file
    return _browser(cfg).new_context(**kw)


def ensure_login(cfg, out_dir: Path) -> tuple[str | None, str]:
    """Returns (storage_state_path, message)."""
    from agent.browser_agent import BrowserAgent
    mode = cfg["auth"]["mode"]
    state = str(DATA_DIR / cfg["auth"]["storage_state_file"])
    if mode == "storage_state":
        return (state, "using saved session") if os.path.exists(state) else (None, f"{state} not found — run python -m agent.save_session")
    if not os.getenv("ZENMD_USERNAME"):
        return None, "ZENMD_USERNAME not set"
    ctx = _browser(cfg).new_context(viewport=cfg["run"]["viewport"])
    page = ctx.new_page()
    try:
        page.goto(cfg["target"]["base_url"].rstrip("/") + cfg["auth"]["login_path"], timeout=45000)
        res = BrowserAgent(page, cfg).run(
            "Log in to ZenMD with the provided test credentials (use the OTP if asked). Dismiss any onboarding pop-ups.",
            "You are signed in and can see the main app (e.g. a chat / ask-a-question screen).", max_steps=20)
        if res.status == "pass":
            ctx.storage_state(path=state)
            return state, "logged in"
        page.screenshot(path=str(out_dir / "login_failure.png"), full_page=True)
        return None, f"login failed: {res.reason}"
    finally:
        ctx.close()


def run_case(case: dict, cfg: dict, state_file: str | None, out_dir: Path) -> dict:
    from agent.browser_agent import BrowserAgent
    from agent.http_checks import run_http
    from agent.judge import judge
    t0 = time.time()
    rec = {"id": case["id"], "title": case["title"], "category": case["category"],
           "priority": case["priority"], "kind": case["kind"], "source": case.get("_source")}
    try:
        if case["kind"] == "http":
            rec.update(run_http(case, cfg))
        else:
            if case.get("auth", True) and not state_file:
                rec.update(status="blocked", reason="Requires login but sign-in failed / not configured.")
                return rec
            ctx = _context(cfg, case, state_file)
            page = ctx.new_page()
            console_errors = []
            page.on("console", lambda m: console_errors.append(m.text[:200]) if m.type == "error" else None)
            try:
                page.goto(cfg["target"]["base_url"].rstrip("/") + case.get("start_path", "/"), timeout=45000)
                agent = BrowserAgent(page, cfg)
                if case["kind"] == "ui":
                    res = agent.run(case["goal"], case["success"])
                    rec.update(status=res.status, reason=res.reason)
                else:  # clinical
                    goal = (f"Start a NEW chat/conversation in ZenMD. Type exactly this question and submit it:\n"
                            f"---\n{case['prompt']}\n---\nThen call wait_for_response. Scroll if needed so you have read the "
                            f"whole answer, then call finish with status 'pass' and captured_text = the COMPLETE answer "
                            f"verbatim (including any references). Use 'fail' only if no answer appeared or an error was shown.")
                    res = agent.run(goal, "A complete answer is displayed and captured.")
                    answer = res.captured_text
                    sel = cfg.get("selectors", {}).get("assistant_message")
                    if sel and page.locator(sel).count():
                        answer = page.locator(sel).last.inner_text()
                    rec["answer"] = answer
                    if res.status != "pass":
                        rec.update(status=res.status, reason=res.reason)
                    else:
                        g = judge(answer, case, cfg)
                        rec.update(status="pass" if g["passed"] else "fail",
                                   reason=f"Score {g['score']}/10 (min {g['min_score']}). {g['summary']}", grade=g)
                    max_lat = case.get("max_latency_s")
                    if max_lat and res.response_latency_s and res.response_latency_s > max_lat and rec["status"] == "pass":
                        rec.update(status="fail", reason=f"Answer took {res.response_latency_s}s (limit {max_lat}s). " + rec["reason"])
                rec["latency_s"] = res.response_latency_s
                rec["steps"] = res.steps
                rec["final_url"] = page.url
                if console_errors:
                    rec["console_errors"] = console_errors[:10]
                if rec["status"] != "pass":
                    shot = out_dir / "screenshots" / f"{case['id']}.jpg"
                    shot.parent.mkdir(exist_ok=True)
                    page.screenshot(path=str(shot), full_page=True, type="jpeg", quality=55)
                    rec["screenshot"] = f"screenshots/{shot.name}"
            finally:
                ctx.close()
    except Exception as e:
        rec.update(status="error", reason=f"{type(e).__name__}: {e}", trace=traceback.format_exc()[-1500:])
    rec["duration_s"] = round(time.time() - t0, 1)
    return rec


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config")
    ap.add_argument("--priority", nargs="*")
    ap.add_argument("--category", nargs="*")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--validate", action="store_true")
    a = ap.parse_args(argv)

    cfg = load_config(a.config)
    cases = load_checklist()
    errs = validate(cases)
    if errs:
        print("Checklist errors:\n  " + "\n  ".join(errs)); sys.exit(2)
    if a.validate:
        from collections import Counter
        print(f"OK: {len(cases)} cases")
        for k, v in sorted(Counter(c["category"] for c in cases).items()):
            print(f"  {k:<14}{v}")
        print("  by priority:", dict(Counter(c["priority"] for c in cases)))
        return
    if not os.getenv("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is not set"); sys.exit(2)

    cases = [c for c in cases if not c.get("disabled") and not c.get("review")
             and (not a.priority or c["priority"] in a.priority)
             and (not a.category or c["category"] in a.category)
             and (not a.only or c["id"] in a.only)]

    stamp = os.getenv("ZENMD_RUN_ID") or dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d_%H%M%S")
    out_dir = RESULTS_DIR / stamp
    out_dir.mkdir(parents=True, exist_ok=True)
    started = time.time()

    print(f"TOTAL {len(cases)}", flush=True)
    progress = open(out_dir / "progress.jsonl", "a")
    plock = threading.Lock()
    needs_login = any(c.get("auth", True) and c["kind"] != "http" for c in cases)
    state, login_msg = ensure_login(cfg, out_dir) if needs_login else (None, "not needed")
    print(f"Login: {login_msg}", flush=True)

    workers = a.workers or cfg["run"].get("workers", 3)
    retries = cfg["run"].get("retries_on_fail", 1)
    results = []

    def job(c):
        r = run_case(c, cfg, state, out_dir)
        for i in range(retries):
            if r["status"] not in ("fail", "error"):
                break
            r2 = run_case(c, cfg, state, out_dir)
            r2["attempts"] = i + 2
            r2["first_attempt"] = {"status": r["status"], "reason": r["reason"]}
            if r2["status"] == "pass":
                r2["flaky"] = True
            r = r2
        print(f"  [{r['status'].upper():7}] {c['id']} {c['title']}  ({r.get('duration_s', '?')}s)", flush=True)
        with plock:
            progress.write(json.dumps({k: r.get(k) for k in ("id", "title", "category", "priority", "kind", "status", "reason", "duration_s")}) + "\n")
            progress.flush()
        return r

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for f in as_completed([ex.submit(job, c) for c in cases]):
            results.append(f.result())

    order = {c["id"]: i for i, c in enumerate(cases)}
    results.sort(key=lambda r: order[r["id"]])
    run = {"run_id": stamp, "target": cfg["target"]["base_url"], "environment": cfg["target"]["environment"],
           "login": login_msg, "duration_min": round((time.time() - started) / 60, 1), "results": results}
    (out_dir / "results.json").write_text(json.dumps(run, indent=2, default=str))

    from agent.report import write_reports
    summary = write_reports(run, out_dir, cfg)
    from agent.notify import notify
    notify(summary, out_dir, cfg)
    print(f"\n{summary['headline']}\nReport: {out_dir / 'report.html'}")
    sys.exit(1 if summary["p0_failed"] else 0)


if __name__ == "__main__":
    main()
