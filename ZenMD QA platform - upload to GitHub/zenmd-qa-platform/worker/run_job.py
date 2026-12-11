"""Test worker: runs one platform job on GitHub Actions and streams progress/results back to the platform.

    PLATFORM_URL=https://your-app.vercel.app WORKER_TOKEN=... RUN_ID=2026-12-11_070000 python -m worker.run_job

Needs the agent secrets in the environment: ANTHROPIC_API_KEY, ZENMD_USERNAME, ZENMD_PASSWORD (or ZENMD_TEST_OTP).
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import yaml

URL = os.environ["PLATFORM_URL"].rstrip("/")
H = {"x-worker-token": os.environ["WORKER_TOKEN"]}
RUN_ID = os.environ["RUN_ID"]
ROOT = Path(__file__).resolve().parent.parent


def call(method, path, **kw):
    kw = dict(kw)
    for attempt in range(4):
        try:
            headers = {**H, **kw.get("headers", {})}
            kw2 = {k: v for k, v in kw.items() if k != "headers"}
            r = httpx.request(method, URL + path, headers=headers, timeout=60, **kw2)
            if r.status_code < 500:
                return r
        except httpx.HTTPError as e:
            print("platform call failed:", e, flush=True)
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"platform unreachable: {method} {path}")


def main():
    r = call("GET", f"/api/worker/job/{RUN_ID}", params={"gh_run_id": os.getenv("GITHUB_RUN_ID", "local")})
    if r.status_code != 200:
        print("Job not available:", r.status_code, r.text); return 0
    job = r.json()
    work = Path(tempfile.mkdtemp(prefix="zenmd-qa-"))
    (work / "checklist").mkdir()
    (work / "results").mkdir()
    if (ROOT / "auth_state.json").exists():          # saved session for OTP logins (from GitHub secret)
        (work / "auth_state.json").write_bytes((ROOT / "auth_state.json").read_bytes())
    (work / "checklist" / "job.yaml").write_text(yaml.safe_dump({"cases": job["cases"]}, sort_keys=False, allow_unicode=True))
    env = {**os.environ, "CHECKLIST_DIR": str(work / "checklist"), "RESULTS_DIR": str(work / "results"), "DATA_DIR": str(work),
           "ZENMD_RUN_ID": RUN_ID, "PYTHONUNBUFFERED": "1"}
    st = job["settings"]
    for k, e in (("target_base_url", "TARGET_BASE_URL"), ("api_base_url", "API_BASE_URL"), ("auth_mode", "AUTH_MODE"), ("login_path", "LOGIN_PATH")):
        if st.get(k):
            env[e] = st[k]
    missing = [k for k in ("ANTHROPIC_API_KEY", "ZENMD_USERNAME") if not os.getenv(k)]
    if missing:
        call("POST", f"/api/worker/finish/{RUN_ID}", json={"error": f"Worker is missing GitHub secrets: {', '.join(missing)}"})
        return 1

    out_dir = work / "results" / RUN_ID
    proc = subprocess.Popen([sys.executable, "-m", "agent.runner"], cwd=ROOT, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)
    buf, lock, stop = [], threading.Lock(), threading.Event()

    def reader():
        for line in proc.stdout:
            print(line, end="", flush=True)
            with lock:
                buf.append(line)

    threading.Thread(target=reader, daemon=True).start()
    sent = 0

    def push():
        nonlocal sent
        with lock:
            chunk = "".join(buf); buf.clear()
        prog = out_dir / "progress.jsonl"
        rows = [json.loads(l) for l in prog.read_text().splitlines()] if prog.exists() else []
        new = [dict(x, seq=i) for i, x in enumerate(rows)][sent:]
        if chunk or new:
            resp = call("POST", f"/api/worker/progress/{RUN_ID}", json={"log": chunk, "results": new})
            sent += len(new)
            if resp.status_code == 200 and resp.json().get("status") == "stopped":
                proc.terminate()

    while proc.poll() is None:
        time.sleep(4)
        try:
            push()
        except Exception as e:
            print("progress push failed:", e, flush=True)
    time.sleep(1)
    push()

    rj = out_dir / "results.json"
    if not rj.exists():
        call("POST", f"/api/worker/finish/{RUN_ID}", json={"error": f"Agent exited with code {proc.returncode} before producing results. See the GitHub Actions log."})
        return 1
    results = json.loads(rj.read_text())["results"]
    for res in results:
        if res.get("screenshot"):
            p = out_dir / res["screenshot"]
            if p.exists() and p.stat().st_size < 3_000_000:
                call("POST", f"/api/worker/shot/{RUN_ID}", json={"name": res["screenshot"], "data": base64.b64encode(p.read_bytes()).decode()})
        for s in res.get("steps", []):          # keep payload small
            if isinstance(s.get("result"), str):
                s["result"] = s["result"][:200]
    payload = json.dumps({"results": results, "log": f"\nWorker finished (agent exit code {proc.returncode}).\n"})
    call("POST", f"/api/worker/finish/{RUN_ID}", content=payload, headers={**H, "content-type": "application/json"})
    print("Results delivered to platform.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
