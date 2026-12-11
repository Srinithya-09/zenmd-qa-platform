"""ZenMD QA Agent Platform — web server.

    uvicorn webapp.server:app --host 0.0.0.0 --port 8000

Environment:
  PLATFORM_PASSWORD   shared password for everyone (required)
  PLATFORM_USERS      optional comma-separated list of allowed usernames (blank = any username)
  SECRET_KEY          session signing key (auto-generated and stored in DATA_DIR if missing)
  DATA_DIR            persistent folder for database, results, checklist edits
  DEMO_MODE=1         simulate runs until ZenMD access + ANTHROPIC_API_KEY are configured
  plus the agent variables: ANTHROPIC_API_KEY, ZENMD_USERNAME, ZENMD_PASSWORD, ZENMD_TEST_OTP, SLACK_WEBHOOK_URL
"""
from __future__ import annotations

import datetime as dt
import glob
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

DATA_DIR = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parent.parent / "data")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
os.environ["DATA_DIR"] = str(DATA_DIR)
os.environ.setdefault("RESULTS_DIR", str(DATA_DIR / "results"))
os.environ.setdefault("CHECKLIST_DIR", str(DATA_DIR / "checklist"))

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = Path(os.environ["RESULTS_DIR"]); RESULTS_DIR.mkdir(parents=True, exist_ok=True)
CHECKLIST_DIR = Path(os.environ["CHECKLIST_DIR"])
if not CHECKLIST_DIR.exists():                       # first boot: copy the shipped checklist to the persistent disk
    shutil.copytree(ROOT / "checklist", CHECKLIST_DIR)

import yaml  # noqa: E402
from fastapi import Depends, FastAPI, HTTPException, Request, Response  # noqa: E402
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from agent.runner import load_checklist, load_config, validate  # noqa: E402

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DEMO = os.getenv("DEMO_MODE", "0") == "1"
PASSWORD = os.getenv("PLATFORM_PASSWORD", "")
ALLOWED_USERS = {u.strip().lower() for u in os.getenv("PLATFORM_USERS", "").split(",") if u.strip()}
_keyfile = DATA_DIR / ".secret_key"
SECRET = os.getenv("SECRET_KEY") or (_keyfile.read_text() if _keyfile.exists() else None)
if not SECRET:
    SECRET = secrets.token_hex(32); _keyfile.write_text(SECRET)
SESSION_HOURS = 12

# ------------------------------------------------------------------ database
DB = DATA_DIR / "platform.db"
_db_lock = threading.Lock()


def db():
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    return con


with db() as c:
    c.executescript("""
    CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, started_at TEXT, finished_at TEXT, status TEXT,
        triggered_by TEXT, scope TEXT, total INT, passed INT, failed INT, blocked INT, pass_rate REAL,
        p0_failed TEXT, regressions TEXT, fixed TEXT, avg_score REAL, headline TEXT, demo INT DEFAULT 0);
    CREATE TABLE IF NOT EXISTS activity(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, user TEXT, action TEXT, detail TEXT);
    CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
    """)

DEFAULT_SETTINGS = {"schedule_enabled": "1", "schedule_time": "07:00", "schedule_scope": "all",
                    "target_base_url": "", "api_base_url": "", "auth_mode": "", "login_path": "",
                    "last_scheduled_date": ""}


def get_settings() -> dict:
    with db() as c:
        s = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM settings")}
    return {**DEFAULT_SETTINGS, **s}


def set_setting(k, v):
    with _db_lock, db() as c:
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v)))


def log_activity(user, action, detail=""):
    with _db_lock, db() as c:
        c.execute("INSERT INTO activity(ts,user,action,detail) VALUES(?,?,?,?)",
                  (dt.datetime.now(IST).isoformat(timespec="seconds"), user, action, detail[:500]))


def now_ist():
    return dt.datetime.now(IST)


def index_run(run_id: str, status: str | None = None):
    """Read a finished run's files into the runs table."""
    d = RESULTS_DIR / run_id
    rj = d / "results.json"
    if not rj.exists():
        return
    run = json.loads(rj.read_text())
    res = run["results"]
    cnt = lambda s: sum(1 for r in res if r["status"] == s)
    executed = [r for r in res if r["status"] in ("pass", "fail", "error")]
    scores = [r["grade"]["score"] for r in res if r.get("grade")]
    trend = {r["id"]: r.get("trend", "") for r in res}
    with _db_lock, db() as c:
        old = c.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        started = old["started_at"] if old else dt.datetime.strptime(run_id, "%Y-%m-%d_%H%M%S").replace(tzinfo=IST).isoformat(timespec="seconds")
        finished = (old["finished_at"] if old and old["finished_at"] else None) or \
            dt.datetime.fromtimestamp(rj.stat().st_mtime, IST).isoformat(timespec="seconds")
        c.execute("""INSERT OR REPLACE INTO runs(id,started_at,finished_at,status,triggered_by,scope,total,passed,failed,blocked,
                     pass_rate,p0_failed,regressions,fixed,avg_score,headline,demo) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (run_id, started, finished, status or (old["status"] if old else "completed"),
                   old["triggered_by"] if old else "scheduler", old["scope"] if old else "all", len(res), cnt("pass"),
                   cnt("fail") + cnt("error"), cnt("blocked"), round(cnt("pass") / len(executed), 4) if executed else 0,
                   json.dumps([r["id"] for r in res if r["priority"] == "P0" and r["status"] in ("fail", "error")]),
                   json.dumps([k for k, v in trend.items() if v == "REGRESSION"]),
                   json.dumps([k for k, v in trend.items() if v == "FIXED"]),
                   round(sum(scores) / len(scores), 1) if scores else None,
                   (d / "summary.md").read_text().splitlines()[0].lstrip("# ") if (d / "summary.md").exists() else "",
                   1 if run.get("demo") else 0))


# ------------------------------------------------------------------ run manager
class RunManager:
    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.run_id: str | None = None
        self.lock = threading.Lock()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, user: str, scope: dict) -> str:
        with self.lock:
            if self.running():
                raise HTTPException(409, "A test run is already in progress.")
            if not DEMO and not os.getenv("ANTHROPIC_API_KEY"):
                raise HTTPException(400, "ANTHROPIC_API_KEY is not configured on the server (or enable DEMO_MODE).")
            run_id = now_ist().strftime("%Y-%m-%d_%H%M%S")
            out = RESULTS_DIR / run_id; out.mkdir(parents=True, exist_ok=True)
            args = []
            for k in ("priority", "category", "only"):
                if scope.get(k):
                    args += [f"--{k}", *scope[k]]
            mod = "webapp.demo_runner" if DEMO else "agent.runner"
            env = {**os.environ, "ZENMD_RUN_ID": run_id, "PYTHONUNBUFFERED": "1"}
            st = get_settings()
            for key, envk in (("target_base_url", "TARGET_BASE_URL"), ("api_base_url", "API_BASE_URL"),
                              ("auth_mode", "AUTH_MODE"), ("login_path", "LOGIN_PATH")):
                if st.get(key):
                    env[envk] = st[key]
            log = open(out / "run.log", "w")
            self.proc = subprocess.Popen([sys.executable, "-m", mod, *args], cwd=ROOT, env=env, stdout=log,
                                         stderr=subprocess.STDOUT, start_new_session=True)
            self.run_id = run_id
            scope_txt = ", ".join(f"{k}: {' '.join(v)}" for k, v in scope.items() if v) or "all"
            with _db_lock, db() as c:
                c.execute("INSERT INTO runs(id,started_at,status,triggered_by,scope,demo) VALUES(?,?,?,?,?,?)",
                          (run_id, now_ist().isoformat(timespec="seconds"), "running", user, scope_txt, int(DEMO)))
            log_activity(user, "started run", f"{run_id} ({scope_txt})")
            threading.Thread(target=self._watch, args=(self.proc, run_id), daemon=True).start()
            return run_id

    def _watch(self, proc, run_id):
        rc = proc.wait()
        status = "stopped" if rc in (-signal.SIGTERM, -signal.SIGKILL) else ("completed" if (RESULTS_DIR / run_id / "results.json").exists() else "crashed")
        with _db_lock, db() as c:
            c.execute("UPDATE runs SET status=?, finished_at=? WHERE id=?", (status, now_ist().isoformat(timespec="seconds"), run_id))
        if status == "completed":
            index_run(run_id, "completed")

    def stop(self, user):
        if not self.running():
            raise HTTPException(409, "No run in progress.")
        os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
        log_activity(user, "stopped run", self.run_id or "")


RUNS = RunManager()


def progress(run_id: str) -> dict:
    d = RESULTS_DIR / run_id
    log = (d / "run.log").read_text(errors="replace") if (d / "run.log").exists() else ""
    m = re.search(r"TOTAL (\d+)", log)
    done = [json.loads(l) for l in open(d / "progress.jsonl")] if (d / "progress.jsonl").exists() else []
    with db() as c:
        row = c.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    return {"run_id": run_id, "status": row["status"] if row else "unknown", "total": int(m.group(1)) if m else None,
            "done": done, "log_tail": "\n".join(log.splitlines()[-60:]), "started_at": row["started_at"] if row else None,
            "triggered_by": row["triggered_by"] if row else None, "scope": row["scope"] if row else None}


# ------------------------------------------------------------------ scheduler
def next_run_time(st=None) -> dt.datetime | None:
    st = st or get_settings()
    if st["schedule_enabled"] != "1":
        return None
    h, m = map(int, st["schedule_time"].split(":"))
    n = now_ist(); t = n.replace(hour=h, minute=m, second=0, microsecond=0)
    if st["last_scheduled_date"] == n.date().isoformat() or n - t > dt.timedelta(hours=2):
        t += dt.timedelta(days=1)          # already ran today, or missed by >2h: next is tomorrow
    return t


def scheduler_loop():
    while True:
        try:
            st = get_settings()
            nxt = next_run_time(st)
            if nxt and now_ist() >= nxt and st["last_scheduled_date"] != now_ist().date().isoformat() and not RUNS.running():
                set_setting("last_scheduled_date", now_ist().date().isoformat())
                scope = {} if st["schedule_scope"] == "all" else {"priority": [st["schedule_scope"]]}
                try:
                    RUNS.start("scheduler", scope)
                except HTTPException as e:
                    log_activity("scheduler", "scheduled run skipped", e.detail)
        except Exception as e:  # never let the scheduler die
            print("scheduler error:", e, flush=True)
        time.sleep(30)


# ------------------------------------------------------------------ auth
_attempts: dict[str, list[float]] = {}


def sign(user: str, exp: int) -> str:
    msg = f"{user}|{exp}"
    return msg + "|" + hmac.new(SECRET.encode(), msg.encode(), hashlib.sha256).hexdigest()


def current_user(request: Request) -> str:
    tok = request.cookies.get("zqa_session", "")
    try:
        user, exp, sig = tok.rsplit("|", 2)
        good = hmac.compare_digest(sign(user, int(exp)), tok) and int(exp) > time.time()
    except Exception:
        good = False
    if not good:
        raise HTTPException(401, "Not signed in")
    return user


app = FastAPI(title="ZenMD QA Agent", docs_url=None, redoc_url=None)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    resp.headers["Referrer-Policy"] = "same-origin"
    return resp


@app.post("/api/login")
async def login(request: Request, response: Response):
    body = await request.json()
    user = str(body.get("username", "")).strip().lower()
    pw = str(body.get("password", ""))
    ip = request.client.host if request.client else "?"
    recent = [t for t in _attempts.get(ip, []) if t > time.time() - 300]
    if len(recent) >= 10:
        raise HTTPException(429, "Too many attempts. Try again in a few minutes.")
    if not PASSWORD:
        raise HTTPException(500, "PLATFORM_PASSWORD is not configured on the server.")
    if not re.fullmatch(r"[a-z0-9._-]{2,40}", user):
        raise HTTPException(400, "Username must be 2-40 characters: letters, numbers, . _ -")
    if not hmac.compare_digest(pw.encode(), PASSWORD.encode()) or (ALLOWED_USERS and user not in ALLOWED_USERS):
        _attempts[ip] = recent + [time.time()]
        raise HTTPException(401, "Invalid username or password.")
    _attempts.pop(ip, None)
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie("zqa_session", sign(user, int(time.time()) + SESSION_HOURS * 3600), httponly=True,
                        samesite="lax", secure=secure, max_age=SESSION_HOURS * 3600)
    log_activity(user, "signed in")
    return {"username": user}


@app.post("/api/logout")
def logout(response: Response, user: str = Depends(current_user)):
    response.delete_cookie("zqa_session")
    return {"ok": True}


@app.get("/api/me")
def me(user: str = Depends(current_user)):
    return {"username": user, "demo": DEMO}


# ------------------------------------------------------------------ dashboard data
def row_run(r):
    d = dict(r)
    for k in ("p0_failed", "regressions", "fixed"):
        d[k] = json.loads(d[k]) if d.get(k) else []
    return d


@app.get("/api/overview")
def overview(user: str = Depends(current_user)):
    with db() as c:
        runs = [row_run(r) for r in c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 30")]
    done = [r for r in runs if r["status"] == "completed"]
    latest = done[0] if done else None
    cats, failures = {}, []
    if latest:
        res = json.loads((RESULTS_DIR / latest["id"] / "results.json").read_text())["results"]
        for r in res:
            k = cats.setdefault(r["category"], {"pass": 0, "fail": 0, "blocked": 0})
            k["fail" if r["status"] == "error" else r["status"] if r["status"] in k else "blocked"] += 1
        failures = [{k: r.get(k) for k in ("id", "title", "priority", "category", "reason", "trend")}
                    for r in res if r["status"] in ("fail", "error")]
        failures.sort(key=lambda r: (r["priority"], r["trend"] != "REGRESSION"))
    cases = load_checklist()
    st = get_settings()
    nxt = next_run_time(st)
    cfg = load_config()
    return {"agent": {"state": "running" if RUNS.running() else "idle", "run_id": RUNS.run_id if RUNS.running() else None,
                      "next_run": nxt.isoformat() if nxt else None, "schedule_time": st["schedule_time"],
                      "schedule_enabled": st["schedule_enabled"] == "1", "scope": st["schedule_scope"],
                      "target": st["target_base_url"] or cfg["target"]["base_url"], "demo": DEMO,
                      "target_confirmed": bool(st["target_base_url"]),
                      "api_key": bool(os.getenv("ANTHROPIC_API_KEY")), "credentials": bool(os.getenv("ZENMD_USERNAME"))},
            "latest": latest, "trend": list(reversed(done[:30])), "categories": cats, "failures": failures[:12],
            "checklist": {"total": len(cases), "active": sum(1 for c in cases if not c.get("disabled") and not c.get("review")),
                          "pending_review": sum(1 for c in cases if c.get("review")),
                          "signed_off": sum(1 for c in cases if c.get("signed_off_by")),
                          "clinical": sum(1 for c in cases if c["kind"] == "clinical" or c["category"] == "safety"),
                          "by_priority": {p: sum(1 for c in cases if c["priority"] == p) for p in ("P0", "P1", "P2")}}}


@app.get("/api/runs")
def list_runs(user: str = Depends(current_user)):
    with db() as c:
        return [row_run(r) for r in c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 200")]


def safe_run_dir(run_id: str) -> Path:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{6}", run_id):
        raise HTTPException(404)
    d = RESULTS_DIR / run_id
    if not d.exists():
        raise HTTPException(404)
    return d


@app.get("/api/runs/live")
def live(user: str = Depends(current_user)):
    rid = RUNS.run_id
    if not rid:
        with db() as c:
            r = c.execute("SELECT id FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        rid = r["id"] if r else None
    return progress(rid) if rid else {"status": "none"}


@app.get("/api/runs/{run_id}")
def run_detail(run_id: str, user: str = Depends(current_user)):
    d = safe_run_dir(run_id)
    with db() as c:
        row = c.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    data = json.loads((d / "results.json").read_text()) if (d / "results.json").exists() else None
    return {"run": row_run(row) if row else {"id": run_id}, "data": data, "progress": None if data else progress(run_id)}


@app.get("/api/runs/{run_id}/file/{name:path}")
def run_file(run_id: str, name: str, user: str = Depends(current_user)):
    d = safe_run_dir(run_id)
    p = (d / name).resolve()
    if not str(p).startswith(str(d.resolve())) or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p)


@app.post("/api/runs")
async def start_run(request: Request, user: str = Depends(current_user)):
    body = await request.json()
    scope = {k: [x for x in body.get(k, []) if re.fullmatch(r"[A-Za-z0-9_-]{1,30}", x)] for k in ("priority", "category", "only")}
    return {"run_id": RUNS.start(user, scope)}


@app.post("/api/runs/stop")
def stop_run(user: str = Depends(current_user)):
    RUNS.stop(user)
    return {"ok": True}


# ------------------------------------------------------------------ checklist
EDITABLE = {"title", "category", "priority", "kind", "goal", "success", "prompt", "rubric", "red_flags", "path", "auth",
            "mobile", "start_path", "max_latency_s", "min_score", "expect_status", "max_ms", "expect_headers", "disabled",
            "notes", "method", "base", "forbid_headers", "expect_text", "expect_https_redirect"}


def _files():
    return {Path(p).name: (yaml.safe_load(open(p)) or {}) for p in sorted(glob.glob(str(CHECKLIST_DIR / "*.yaml")))}


def _save(name, data):
    (CHECKLIST_DIR / name).write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110))


def _find(case_id):
    for name, data in _files().items():
        for i, c in enumerate(data.get("cases") or []):
            if c.get("id") == case_id:
                return name, data, i
    raise HTTPException(404, "Case not found")


@app.get("/api/checklist")
def checklist(user: str = Depends(current_user)):
    cases = load_checklist()
    last = {}
    with db() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM runs WHERE status='completed' ORDER BY id DESC LIMIT 7")]
    for rid in reversed(ids):
        try:
            for r in json.loads((RESULTS_DIR / rid / "results.json").read_text())["results"]:
                last.setdefault(r["id"], []).append(r["status"])
        except Exception:
            pass
    for c in cases:
        c["history"] = last.get(c["id"], [])
    return cases


@app.put("/api/checklist/{case_id}")
async def update_case(case_id: str, request: Request, user: str = Depends(current_user)):
    body = await request.json()
    with _db_lock:
        name, data, i = _find(case_id)
        case = data["cases"][i]
        for k, v in body.items():
            if k in EDITABLE:
                if v in (None, "", []):
                    case.pop(k, None)
                else:
                    case[k] = v
        if body.get("approve"):
            case.pop("review", None); case["approved_by"] = user
        if "signoff" in body:
            if body["signoff"]:
                case["signed_off_by"] = user; case["signed_off_at"] = now_ist().date().isoformat()
            else:
                case.pop("signed_off_by", None); case.pop("signed_off_at", None)
        errs = validate([case])
        if errs:
            raise HTTPException(400, "; ".join(errs))
        _save(name, data)
    what = ("approved" if body.get("approve") else "signed off" if body.get("signoff") else
            "removed sign-off" if body.get("signoff") is False else "disabled" if body.get("disabled") else
            "enabled" if body.get("disabled") is False else "edited")
    log_activity(user, f"{what} test case", case_id)
    return case


@app.post("/api/checklist")
async def add_case(request: Request, user: str = Depends(current_user)):
    body = await request.json()
    case = {k: v for k, v in body.items() if k in EDITABLE and v not in (None, "", [])}
    prefix = {"clinical": "CLN", "safety": "SAF"}.get(case.get("category", ""), "TC")
    existing = {c["id"] for c in load_checklist()}
    n = 1
    while f"{prefix}-U{n:03d}" in existing:
        n += 1
    case = {"id": f"{prefix}-U{n:03d}", **case, "added_by": user, "added": now_ist().date().isoformat()}
    errs = validate([case])
    if errs:
        raise HTTPException(400, "; ".join(errs))
    with _db_lock:
        name = "80_user_added.yaml"
        data = _files().get(name) or {"cases": []}
        data["cases"] = (data.get("cases") or []) + [case]
        _save(name, data)
    log_activity(user, "added test case", f"{case['id']}: {case['title']}")
    return case


@app.delete("/api/checklist/{case_id}")
def delete_case(case_id: str, user: str = Depends(current_user)):
    with _db_lock:
        name, data, i = _find(case_id)
        if name not in ("80_user_added.yaml", "90_manual_gaps.yaml"):
            raise HTTPException(400, "Built-in cases can be disabled but not deleted.")
        data["cases"].pop(i)
        _save(name, data)
    log_activity(user, "deleted test case", case_id)
    return {"ok": True}


@app.post("/api/gaps")
async def add_gap(request: Request, user: str = Depends(current_user)):
    text = str((await request.json()).get("text", "")).strip()
    if len(text) < 10:
        raise HTTPException(400, "Describe the gap in a sentence or two.")
    if not os.getenv("ANTHROPIC_API_KEY"):
        # no AI available: store as a draft case for manual completion
        body = {"title": text[:90], "category": "chat", "priority": "P1", "kind": "ui",
                "goal": f"Reproduce: {text}", "success": "The issue described in the goal does not occur."}
    else:
        from agent.add_gap import draft
        body = await _in_thread(draft, text, load_config(), load_checklist())
    with _db_lock:
        name = "90_manual_gaps.yaml"
        data = _files().get(name) or {"cases": []}
        data["cases"] = data.get("cases") or []
        existing = {c["id"] for c in load_checklist()}
        n = 1
        while f"GAP-{n:03d}" in existing:
            n += 1
        case = {"id": f"GAP-{n:03d}", **{k: v for k, v in body.items() if v not in (None, "", [])},
                "found_manually": text, "reported_by": user, "added": now_ist().date().isoformat(), "review": True}
        errs = validate([case])
        if errs:
            raise HTTPException(400, "Draft invalid: " + "; ".join(errs))
        data["cases"].append(case)
        _save(name, data)
    log_activity(user, "reported manual-testing gap", f"{case['id']}: {text}")
    return case


async def _in_thread(fn, *a):
    import asyncio
    return await asyncio.get_running_loop().run_in_executor(None, fn, *a)


# ------------------------------------------------------------------ settings & activity
@app.get("/api/settings")
def settings(user: str = Depends(current_user)):
    st = get_settings(); cfg = load_config()
    return {**st, "effective_target": st["target_base_url"] or cfg["target"]["base_url"],
            "effective_api": st["api_base_url"] or cfg["target"]["api_base_url"],
            "effective_auth_mode": st["auth_mode"] or cfg["auth"]["mode"],
            "effective_login_path": st["login_path"] or cfg["auth"]["login_path"],
            "models": cfg["models"], "demo": DEMO,
            "secrets": {k: bool(os.getenv(k)) for k in ("ANTHROPIC_API_KEY", "ZENMD_USERNAME", "ZENMD_PASSWORD",
                                                         "ZENMD_TEST_OTP", "SLACK_WEBHOOK_URL")}}


@app.put("/api/settings")
async def save_settings(request: Request, user: str = Depends(current_user)):
    body = await request.json()
    if "schedule_time" in body and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", body["schedule_time"]):
        raise HTTPException(400, "Time must be HH:MM (24h, IST)")
    if body.get("schedule_scope", "all") not in ("all", "P0", "P1", "P2"):
        raise HTTPException(400, "Invalid scope")
    for k in ("target_base_url", "api_base_url"):
        if body.get(k) and not re.fullmatch(r"https?://[^\s]+", body[k]):
            raise HTTPException(400, f"{k} must be a full http(s) URL")
    if body.get("auth_mode") and body["auth_mode"] not in ("password", "otp_bypass", "storage_state"):
        raise HTTPException(400, "Invalid auth mode")
    changed = []
    for k in ("schedule_enabled", "schedule_time", "schedule_scope", "target_base_url", "api_base_url", "auth_mode", "login_path"):
        if k in body:
            set_setting(k, "1" if body[k] is True else "0" if body[k] is False else body[k]); changed.append(k)
    if "schedule_time" in body:
        h, m = map(int, body["schedule_time"].split(":"))
        passed = now_ist() >= now_ist().replace(hour=h, minute=m, second=0, microsecond=0)
        set_setting("last_scheduled_date", now_ist().date().isoformat() if passed else "")
    log_activity(user, "changed settings", ", ".join(changed))
    return settings(user)


@app.get("/api/activity")
def activity(user: str = Depends(current_user)):
    with db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM activity ORDER BY id DESC LIMIT 300")]


@app.get("/healthz")
def health():
    return {"ok": True, "running": RUNS.running()}


# ------------------------------------------------------------------ frontend
STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/", response_class=HTMLResponse)
@app.get("/{path:path}", response_class=HTMLResponse)
def spa(path: str = ""):
    if path.startswith("api/"):
        raise HTTPException(404)
    return HTMLResponse((STATIC / "index.html").read_text(), headers={"Cache-Control": "no-store"})


@app.on_event("startup")
def _startup():
    # pick up runs that exist on disk but not in the DB (e.g. after migration) and mark interrupted runs
    with _db_lock, db() as c:
        c.execute("UPDATE runs SET status='interrupted' WHERE status='running'")
        known = {r["id"] for r in c.execute("SELECT id FROM runs")}
    for p in sorted(glob.glob(str(RESULTS_DIR / "*" / "results.json"))):
        rid = Path(p).parent.name
        if rid not in known:
            index_run(rid, "completed")
    if DEMO:
        with db() as c:
            empty = c.execute("SELECT COUNT(*) n FROM runs").fetchone()["n"] == 0
        if empty:
            subprocess.run([sys.executable, "-m", "webapp.demo_runner", "--seed-history", "14"], cwd=ROOT,
                           env={**os.environ}, stdout=subprocess.DEVNULL)
            for p in sorted(glob.glob(str(RESULTS_DIR / "*" / "results.json"))):
                index_run(Path(p).parent.name, "completed")
            with _db_lock, db() as c:
                c.execute("UPDATE runs SET triggered_by='scheduler (demo)' WHERE demo=1")
    threading.Thread(target=scheduler_loop, daemon=True).start()
