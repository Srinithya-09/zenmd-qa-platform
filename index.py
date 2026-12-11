"""ZenMD QA Agent Platform — Vercel serverless backend.

Runs as one Vercel Python function (FastAPI). Storage: Postgres (DATABASE_URL / POSTGRES_URL, e.g. Neon via the
Vercel Marketplace). Without a database URL it falls back to SQLite in /tmp (data resets — for local dev only).

Test execution happens in a worker (GitHub Actions: .github/workflows/agent-run.yml) because a real browser test
cycle runs far longer than a serverless function may. The platform dispatches the worker, the worker streams
progress and results back through /api/worker/*. Without GITHUB_TOKEN + GITHUB_REPO the platform runs in demo
mode and simulates runs.

Environment variables (Vercel → Project → Settings → Environment Variables):
  PLATFORM_PASSWORD   shared password for everyone (e.g. Test)
  PLATFORM_USERS      optional comma-separated allow-list of usernames (blank = any username)
  SECRET_KEY          session signing key (any long random string)
  DATABASE_URL        Postgres connection string (set automatically by the Neon/Postgres integration)
  WORKER_TOKEN        shared secret between platform and worker (same value as the GitHub secret)
  GITHUB_TOKEN        fine-grained token with "Actions: read & write" on GITHUB_REPO
  GITHUB_REPO         owner/repo that holds the worker workflow
  GITHUB_REF          branch to run the worker from (default main)
  CRON_SECRET         set by Vercel for cron requests (optional but recommended)
  ANTHROPIC_API_KEY   optional here: lets "Report a gap" draft test cases with AI
  DEMO_MODE           1 forces simulated runs
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import sqlite3
import time
import urllib.parse
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, Response as RawResponse

HERE = Path(__file__).resolve().parent
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
PASSWORD = os.getenv("PLATFORM_PASSWORD", "")
ALLOWED = {u.strip().lower() for u in os.getenv("PLATFORM_USERS", "").split(",") if u.strip()}
SECRET = os.getenv("SECRET_KEY") or hashlib.sha256((PASSWORD + "|zenmd-qa|" + os.getenv("DATABASE_URL", "")).encode()).hexdigest()
GH_TOKEN, GH_REPO, GH_REF = os.getenv("GITHUB_TOKEN", ""), os.getenv("GITHUB_REPO", ""), os.getenv("GITHUB_REF", "main")
WORKER_TOKEN = os.getenv("WORKER_TOKEN", "")
WORKER_OK = bool(GH_TOKEN and GH_REPO and WORKER_TOKEN)
# demo  = simulated results (only when DEMO_MODE=1)
# agent = full AI browser agent via the GitHub Actions worker (GITHUB_TOKEN + GITHUB_REPO + WORKER_TOKEN set)
# basic = free: Vercel itself runs real HTTP / page / security / link checks against the ZenMD site, no AI needed
MODE = "demo" if os.getenv("DEMO_MODE", "0") == "1" else "agent" if WORKER_OK else "basic"
DEMO = MODE == "demo"
DEFAULT_TARGET = os.getenv("DEFAULT_TARGET_URL", "https://app.drgpt.in")   # the clinical web app (agent tests)
SITE_URL = os.getenv("SITE_URL", "https://www.zenmd.ai")                     # public website (basic checks)
APP_URL = os.getenv("APP_URL", "https://app.drgpt.in")
DB_URL = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or ""
SESSION_HOURS = 12
SCHEDULE_TIME = os.getenv("SCHEDULE_TIME_IST", "07:00")   # must match the cron in vercel.json (01:30 UTC = 07:00 IST)
DEMO_STEP_S = 0.45


def now():
    return dt.datetime.now(IST)


def iso(t=None):
    return (t or now()).isoformat(timespec="seconds")


# =================================================================== database
class DB:
    """Tiny wrapper so the same SQL ('?' placeholders) runs on Postgres (pg8000) and SQLite."""

    def __init__(self):
        if DB_URL:
            import psycopg   # libpq-based driver recommended by Neon; handles sslmode/channel_binding in the URL
            url = DB_URL
            if "sslmode=" not in url and not re.search(r"@(localhost|127\.0\.0\.1)[:/]", url):
                url += ("&" if "?" in url else "?") + "sslmode=require"
            # prepare_threshold=None: no server-side prepared statements (safe behind Neon's PgBouncer pooler)
            self.con = psycopg.connect(url, connect_timeout=15, prepare_threshold=None)
            self.pg = True
        else:
            path = os.getenv("SQLITE_PATH", "/tmp/zenmd_qa.db")
            self.con = sqlite3.connect(path, timeout=15, check_same_thread=False)
            self.pg = False

    def _sql(self, sql):
        return sql.replace("?", "%s") if self.pg else sql

    def run(self, sql, args=()):
        cur = self.con.cursor()
        cur.execute(self._sql(sql), tuple(args))
        return cur

    def many(self, sql, rows):
        rows = [tuple(r) for r in rows]
        if rows:
            self.con.cursor().executemany(self._sql(sql), rows)   # psycopg pipelines this: one round trip, not one per row

    def all(self, sql, args=()):
        cur = self.run(sql, args)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def one(self, sql, args=()):
        r = self.all(sql, args)
        return r[0] if r else None

    def commit(self):
        self.con.commit()

    def close(self):
        try:
            self.con.commit()
            self.con.close()
        except Exception:
            pass


SCHEMA = [
    """CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, started_at TEXT, finished_at TEXT, status TEXT, triggered_by TEXT,
       scope TEXT, scope_json TEXT, total INTEGER, passed INTEGER, failed INTEGER, blocked INTEGER, pass_rate DOUBLE PRECISION,
       p0_failed TEXT, regressions TEXT, fixed TEXT, avg_score DOUBLE PRECISION, demo INTEGER DEFAULT 0, target TEXT,
       gh_run_id TEXT, log TEXT, sim TEXT, error TEXT)""",
    "CREATE TABLE IF NOT EXISTS results(run_id TEXT, case_id TEXT, seq INTEGER, data TEXT, PRIMARY KEY(run_id, case_id))",
    "CREATE TABLE IF NOT EXISTS cases(id TEXT PRIMARY KEY, seq INTEGER, data TEXT)",
    "CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)",
    "CREATE TABLE IF NOT EXISTS activity(id TEXT PRIMARY KEY, ts TEXT, username TEXT, action TEXT, detail TEXT)",
    "CREATE TABLE IF NOT EXISTS shots(run_id TEXT, name TEXT, data TEXT, PRIMARY KEY(run_id, name))",
    "CREATE TABLE IF NOT EXISTS attempts(ip TEXT, ts DOUBLE PRECISION)",
]
_ready = False


def get_db() -> DB:
    global _ready
    db = DB()
    if not _ready:
        for s in SCHEMA:
            db.run(s if db.pg else s.replace("DOUBLE PRECISION", "REAL"))
        db.commit()
        if not db.one("SELECT id FROM cases LIMIT 1"):
            seed = json.loads((HERE / "_seed_checklist.json").read_text())
            db.many("INSERT INTO cases(id, seq, data) VALUES(?,?,?) ON CONFLICT(id) DO NOTHING",
                    [(c["id"], i, json.dumps(c)) for i, c in enumerate(seed)])
            db.commit()
        db.many("INSERT INTO cases(id, seq, data) VALUES(?,?,?) ON CONFLICT(id) DO NOTHING",
                [(c["id"], -100 + i, json.dumps({**c, "_source": "05_basic_checks.yaml"})) for i, c in enumerate(BASIC_CASES)]
                + [(c["id"], -50 + i, json.dumps({**c, "_source": "07_bug_hunt_2026-12-04.yaml"})) for i, c in enumerate(REGRESSION_CASES)])
        db.commit()
        if DEMO and not db.one("SELECT id FROM runs WHERE status='completed' LIMIT 1"):
            seed_demo_history(db)
        _ready = True
    return db


def dbdep():
    db = get_db()
    try:
        yield db
    finally:
        db.close()


DEFAULTS = {"schedule_enabled": "1", "schedule_scope": "all", "target_base_url": "", "api_base_url": "",
            "auth_mode": "", "login_path": "", "last_scheduled_date": ""}


def settings(db) -> dict:
    return {**DEFAULTS, **{r["key"]: r["value"] for r in db.all("SELECT key, value FROM settings")}}


def set_setting(db, k, v):
    db.run("INSERT INTO settings(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v)))


def log(db, user, action, detail=""):
    db.run("INSERT INTO activity(id, ts, username, action, detail) VALUES(?,?,?,?,?)",
           (f"{time.time():.6f}-{secrets.token_hex(3)}", iso(), user, action, str(detail)[:500]))


# =================================================================== checklist
VALID_KINDS, VALID_PRI = {"ui", "clinical", "http"}, {"P0", "P1", "P2"}
EDITABLE = {"title", "category", "priority", "kind", "goal", "success", "prompt", "rubric", "red_flags", "path", "auth", "mobile",
            "start_path", "max_latency_s", "min_score", "expect_status", "max_ms", "expect_headers", "disabled", "notes",
            "method", "base", "forbid_headers", "expect_text", "expect_https_redirect"}


def validate(c) -> list[str]:
    e = []
    for k in ("id", "title", "category", "priority", "kind"):
        if not c.get(k):
            e.append(f"missing {k}")
    if c.get("kind") not in VALID_KINDS:
        e.append("kind must be ui, clinical or http")
    if c.get("priority") not in VALID_PRI:
        e.append("priority must be P0, P1 or P2")
    if c.get("kind") == "ui" and not (c.get("goal") and c.get("success")):
        e.append("a UI test needs 'what the agent should do' and 'pass criteria'")
    if c.get("kind") == "clinical" and not (c.get("prompt") and c.get("rubric")):
        e.append("a clinical test needs a question and at least one rubric point")
    if c.get("kind") == "http" and "path" not in c:
        e.append("an HTTP check needs a path")
    return e


def all_cases(db) -> list[dict]:
    return [json.loads(r["data"]) for r in db.all("SELECT data FROM cases ORDER BY seq, id")]


def save_case(db, c, seq=None):
    if seq is None:
        r = db.one("SELECT seq FROM cases WHERE id=?", (c["id"],))
        seq = r["seq"] if r else (db.one("SELECT COALESCE(MAX(seq),0)+1 AS n FROM cases")["n"])
    db.run("INSERT INTO cases(id, seq, data) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data", (c["id"], seq, json.dumps(c)))


def select_cases(cases, scope):
    return [c for c in cases if not c.get("disabled") and not c.get("review")
            and (not scope.get("priority") or c["priority"] in scope["priority"])
            and (not scope.get("category") or c["category"] in scope["category"])
            and (not scope.get("only") or c["id"] in scope["only"])]


# =================================================================== demo simulation
FAILS = {"ui": ["[DEMO] Expected element not found after 3 attempts.", "[DEMO] Page showed an error banner after submitting.",
                "[DEMO] Layout overlaps the send button on this viewport."],
         "clinical": ["[DEMO] Score 5/10 (min 7). Omitted a key rubric point.", "[DEMO] Score 3/10. Red flag: dose outside safe range."],
         "http": ["[DEMO] status 503, expected [200]", "[DEMO] took 4210 ms (limit 3000 ms)"]}


def simulate(cases, seed, bias=0.0):
    out = []
    for c in cases:
        h = int(hashlib.md5(f"{c['id']}-{seed}".encode()).hexdigest(), 16) % 1000 / 1000
        weak = int(hashlib.md5(c["id"].encode()).hexdigest(), 16) % 9 == 0
        status = "blocked" if h > 0.985 else ("fail" if h < (0.35 if weak else 0.03) + bias else "pass")
        rng = random.Random(h)
        r = {"id": c["id"], "title": c["title"], "category": c["category"], "priority": c["priority"], "kind": c["kind"],
             "status": status, "duration_s": round(rng.uniform(2, 40), 1),
             "reason": "[DEMO] All success criteria met." if status == "pass" else
             "[DEMO] Could not execute: login session expired." if status == "blocked" else rng.choice(FAILS[c["kind"]])}
        if c["kind"] == "clinical" and status != "blocked":
            score = rng.choice([8, 9, 9, 10]) if status == "pass" else rng.choice([3, 5, 6])
            r["grade"] = {"score": score, "summary": "[DEMO] simulated grade", "red_flags_hit": [], "min_score": 7, "passed": status == "pass",
                          "criteria": [{"criterion": x, "met": status == "pass" or i > 0, "note": "" if status == "pass" or i > 0 else "[DEMO] not mentioned"}
                                       for i, x in enumerate(c.get("rubric", []))]}
            r["answer"] = "[DEMO] Simulated ZenMD answer. In live mode the agent captures ZenMD's real answer verbatim."
            r["latency_s"] = round(rng.uniform(4, 28), 1)
        out.append(r)
    return out


def seed_demo_history(db):
    cases = select_cases(all_cases(db), {})
    base = now().replace(hour=7, minute=0, second=0, microsecond=0)
    for d in range(10, 0, -1):
        day = base - dt.timedelta(days=d)
        rid = day.strftime("%Y-%m-%d_%H%M%S")
        if db.one("SELECT id FROM runs WHERE id=?", (rid,)):
            continue
        db.run("INSERT INTO runs(id, started_at, status, triggered_by, scope, demo, target) VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
               (rid, iso(day), "running", "scheduler (demo)", "all", 1, "https://app.zenmd.ai (DEMO)"))
        finalize(db, rid, simulate(cases, day.toordinal(), max(0, 0.08 - (10 - d) * 0.008)), "completed",
                 finished=day + dt.timedelta(minutes=34))
        db.commit()


def advance_demo(db):
    """Demo runs progress with wall-clock time; whoever reads first after the end finalizes them."""
    for r in db.all("SELECT id, started_at, sim FROM runs WHERE status='running' AND demo=1 AND sim IS NOT NULL"):
        sim = json.loads(r["sim"])
        if time.time() - sim["t0"] >= len(sim["results"]) * DEMO_STEP_S:
            finalize(db, r["id"], sim["results"], "completed")
            db.commit()


def demo_done(sim):
    n = int((time.time() - sim["t0"]) / DEMO_STEP_S)
    return sim["results"][:max(0, min(n, len(sim["results"])))]



# =================================================================== basic mode: real checks run by Vercel itself (free, no AI)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36 ZenMD-QA-Agent"

BASIC_CASES = [  # website checks run against SITE_URL unless a case names its own url
    {"id": "BAS-001", "category": "availability", "priority": "P0", "kind": "http", "path": "/", "check": "home",
     "title": "ZenMD website is up and shows real content",
     "notes": "Home page answers 200, is ZenMD's page (title/content), and shows no error page."},
    {"id": "BAS-002", "category": "performance", "priority": "P1", "kind": "http", "path": "/", "check": "speed",
     "title": "Home page responds fast (median of 3 loads under 2 s)"},
    {"id": "BAS-003", "category": "security", "priority": "P0", "kind": "http", "path": "/", "check": "tls",
     "title": "HTTPS certificate is valid and not about to expire (>14 days)"},
    {"id": "BAS-004", "category": "security", "priority": "P0", "kind": "http", "path": "/", "check": "https_redirect",
     "title": "Plain http:// redirects to secure https://"},
    {"id": "BAS-005", "category": "security", "priority": "P1", "kind": "http", "path": "/", "check": "headers",
     "title": "Security headers present (HSTS, nosniff, clickjacking protection)"},
    {"id": "BAS-006", "category": "security", "priority": "P2", "kind": "http", "path": "/", "check": "server_leak",
     "title": "Server does not reveal software versions in headers"},
    {"id": "BAS-007", "category": "security", "priority": "P1", "kind": "http", "path": "/", "check": "mixed_content",
     "title": "No insecure http:// scripts, styles or images on the https page"},
    {"id": "BAS-008", "category": "availability", "priority": "P1", "kind": "http", "path": "/", "check": "domains",
     "title": "Both zenmd.ai and www.zenmd.ai open the site"},
    {"id": "BAS-009", "category": "ui", "priority": "P1", "kind": "http", "path": "/", "check": "links",
     "title": "No broken links on the home page"},
    {"id": "BAS-010", "category": "ui", "priority": "P2", "kind": "http", "path": "/", "check": "images",
     "title": "No broken images on the home page"},
    {"id": "BAS-011", "category": "auth", "priority": "P0", "kind": "http", "path": "/", "check": "login_link",
     "title": "Login / get-started link exists and its page loads"},
    {"id": "BAS-012", "category": "account", "priority": "P1", "kind": "http", "path": "/", "check": "legal",
     "title": "Privacy policy and terms pages are linked and load"},
    {"id": "BAS-013", "category": "availability", "priority": "P2", "kind": "http", "path": "/", "check": "not_found",
     "title": "Unknown pages return a proper 404, not a server error"},
    {"id": "BAS-014", "category": "ui", "priority": "P2", "kind": "http", "path": "/", "check": "seo",
     "title": "Page has a title and description (search & link previews)"},
    {"id": "BAS-015", "category": "availability", "priority": "P2", "kind": "http", "path": "/", "check": "robots",
     "title": "robots.txt and sitemap.xml are available"},
    {"id": "BAS-016", "category": "performance", "priority": "P2", "kind": "http", "path": "/", "check": "weight",
     "title": "Home page HTML is a reasonable size (under 1.5 MB)"},
    # ---- the clinical web app itself (app.drgpt.in), no login needed
    {"id": "BAS-017", "category": "availability", "priority": "P0", "kind": "http", "path": "/", "check": "app_up", "url": "APP",
     "title": "Clinical app (app.drgpt.in) is up and loads"},
    {"id": "BAS-018", "category": "performance", "priority": "P1", "kind": "http", "path": "/", "check": "speed", "url": "APP",
     "title": "Clinical app responds fast (median of 3 loads under 2 s)"},
    {"id": "BAS-019", "category": "security", "priority": "P0", "kind": "http", "path": "/", "check": "tls", "url": "APP",
     "title": "Clinical app HTTPS certificate is valid and not about to expire"},
    {"id": "BAS-020", "category": "security", "priority": "P0", "kind": "http", "path": "/", "check": "https_redirect", "url": "APP",
     "title": "Clinical app: http:// redirects to https://"},
    {"id": "BAS-021", "category": "security", "priority": "P1", "kind": "http", "path": "/", "check": "headers", "url": "APP",
     "title": "Clinical app security headers (HSTS, nosniff, clickjacking protection)"},
    {"id": "BAS-022", "category": "privacy", "priority": "P1", "kind": "http", "path": "/", "check": "trackers", "url": "APP",
     "title": "No session-recording or ad-tracking scripts inside the clinical app",
     "notes": "From the 4 Dec bug hunt 'still to investigate': Clarity session recording and ad pixels inside the clinical app need a privacy review. Session recording on a page where doctors type patient details can capture PHI."},
    {"id": "BAS-023", "category": "security", "priority": "P2", "kind": "http", "path": "/", "check": "server_leak", "url": "APP",
     "title": "Clinical app does not reveal software versions in headers"},
]
BASIC_IDS = {c["id"] for c in BASIC_CASES}
BASIC_BY_ID = {c["id"]: c for c in BASIC_CASES}

TRACKERS = [  # (pattern in page source, name, why it matters in a clinical app)
    (r"clarity\.ms", "Microsoft Clarity (session recording)", "records screens and typing; can capture patient details"),
    (r"hotjar\.com|static\.hj\.", "Hotjar (session recording)", "records screens and typing; can capture patient details"),
    (r"fullstory\.com", "FullStory (session recording)", "records screens and typing"),
    (r"logrocket|lr-ingest", "LogRocket (session recording)", "records screens and network calls"),
    (r"smartlook", "Smartlook (session recording)", "records screens"),
    (r"connect\.facebook\.net|fbevents\.js|fbq\(", "Meta/Facebook Pixel (ads)", "sends visit data to an ad network"),
    (r"googleadservices|googlesyndication|doubleclick\.net|AW-\d{6,}", "Google Ads tag", "sends visit data to an ad network"),
    (r"snap\.licdn\.com|linkedin insight", "LinkedIn Insight (ads)", "sends visit data to an ad network"),
    (r"analytics\.tiktok|ttq\.", "TikTok Pixel (ads)", "sends visit data to an ad network"),
]


def _client():
    return httpx.Client(follow_redirects=True, timeout=15, headers={"User-Agent": UA, "Accept": "text/html,*/*"})


def _links(html, base, tag="a"):
    attr = "href" if tag == "a" else "src"
    out = []
    for m in re.finditer(rf'<{tag}\b[^>]*?\b{attr}\s*=\s*["\']([^"\']+)["\'][^>]*>(.*?)(?=<{tag}\b|</{tag}>|$)' if tag == "a" else
                         rf'<{tag}\b[^>]*?\b{attr}\s*=\s*["\']([^"\']+)["\']', html, re.I | re.S):
        u = m.group(1).strip()
        if not u or u.startswith(("#", "mailto:", "tel:", "javascript:", "data:", "blob:")):
            continue
        text = re.sub(r"<[^>]+>|\s+", " ", m.group(2)).strip() if tag == "a" else ""
        out.append((urllib.parse.urljoin(base, u), text))
    return out


def _status(cl, url):
    try:
        r = cl.head(url)
        if r.status_code in (405, 403, 400, 404, 501) or r.status_code >= 500:
            r = cl.get(url)
        return r.status_code
    except Exception as e:
        return f"{type(e).__name__}"


def _bad(code, same_site):
    if isinstance(code, str):
        return True
    if same_site:
        return code >= 400
    return code in (404, 410) or code >= 500      # external sites often block bots with 401/403/429/999


def run_basic_case(c, base, home):
    """home: (response, elapsed_ms) of the home page, fetched once and shared."""
    cdef = BASIC_BY_ID.get(c["id"], {})
    chk = cdef.get("check") or c.get("check")
    host = urllib.parse.urlparse(base).hostname or ""
    t0 = time.time()
    r = {"id": c["id"], "title": c["title"], "category": c["category"], "priority": c["priority"], "kind": c["kind"]}
    try:
        resp, ms = home
        if chk and resp is None:
            raise RuntimeError(f"home page could not be fetched: {ms}")
        html = resp.text if resp is not None else ""
        problems, info = [], ""
        with _client() as cl:
            if chk == "home":
                if resp.status_code != 200:
                    problems.append(f"home page returned HTTP {resp.status_code}")
                title = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
                title = re.sub(r"\s+", " ", title.group(1)).strip() if title else ""
                if "zenmd" not in (title + html[:20000]).lower():
                    problems.append("page does not mention ZenMD (wrong site or error page?)")
                for bad in ("Application error", "Internal Server Error", "This page could not be found", "502 Bad Gateway", "Service Unavailable"):
                    if bad.lower() in html.lower():
                        problems.append(f"error text on page: '{bad}'")
                info = f"HTTP {resp.status_code} in {ms} ms · title “{title[:80]}”"
            elif chk == "speed":
                times = [ms]
                for _ in range(2):
                    t = time.time(); cl.get(base); times.append(int((time.time() - t) * 1000))
                med = sorted(times)[1]
                info = f"median {med} ms (loads: {', '.join(map(str, times))} ms)"
                if med > 2000:
                    problems.append(f"slow: {info}")
            elif chk == "tls":
                import socket, ssl
                ctx = ssl.create_default_context()
                with socket.create_connection((host, 443), timeout=10) as sock, ctx.wrap_socket(sock, server_hostname=host) as ss:
                    cert = ss.getpeercert()
                exp = dt.datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=dt.timezone.utc)
                days = (exp - dt.datetime.now(dt.timezone.utc)).days
                issuer = dict(x[0] for x in cert.get("issuer", ())).get("organizationName", "?")
                info = f"valid, expires in {days} days ({exp.date()}), issuer {issuer}"
                if days < 14:
                    problems.append(f"certificate expires in {days} days")
            elif chk == "https_redirect":
                rr = cl.get(f"http://{host}/")
                info = f"http://{host}/ → {rr.url}"
                if not str(rr.url).startswith("https://"):
                    problems.append(f"not redirected to https ({info})")
            elif chk == "headers":
                h = {k.lower(): v for k, v in resp.headers.items()}
                if "strict-transport-security" not in h:
                    problems.append("missing Strict-Transport-Security (HSTS)")
                if h.get("x-content-type-options", "").lower() != "nosniff":
                    problems.append("missing X-Content-Type-Options: nosniff")
                if "x-frame-options" not in h and "frame-ancestors" not in h.get("content-security-policy", ""):
                    problems.append("no clickjacking protection (X-Frame-Options or CSP frame-ancestors)")
                info = "all present" if not problems else ""
            elif chk == "server_leak":
                for k in ("x-powered-by", "x-aspnet-version", "x-aspnetmvc-version"):
                    if k in {x.lower() for x in resp.headers}:
                        problems.append(f"{k}: {resp.headers.get(k)}")
                sv = resp.headers.get("server", "")
                if re.search(r"\d+\.\d+", sv):
                    problems.append(f"server: {sv}")
                info = f"server header: {sv or '(none)'}"
            elif chk == "mixed_content":
                bad = sorted({u for u in re.findall(r'<(?:script|img|link|iframe|source|video|audio)\b[^>]*?\b(?:src|href)\s*=\s*["\'](http://[^"\']+)', html, re.I)})
                if bad:
                    problems.append(f"{len(bad)} insecure resource(s): " + ", ".join(bad[:5]))
                info = "none found"
            elif chk == "domains":
                apex = host[4:] if host.startswith("www.") else host
                for h2 in (apex, "www." + apex):
                    try:
                        rr = cl.get(f"https://{h2}/")
                        if rr.status_code >= 400:
                            problems.append(f"https://{h2}/ → HTTP {rr.status_code}")
                    except Exception as e:
                        problems.append(f"https://{h2}/ → {type(e).__name__}")
                info = f"{apex} and www.{apex} both work"
            elif chk in ("links", "images"):
                found = _links(html, str(resp.url), "a" if chk == "links" else "img")
                urls = list(dict.fromkeys(u for u, _ in found))[:40]
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(8) as ex:
                    codes = list(ex.map(lambda u: _status(cl, u), urls))
                broken = [f"{u} ({cd})" for u, cd in zip(urls, codes) if _bad(cd, (urllib.parse.urlparse(u).hostname or "").endswith(host.replace("www.", "")))]
                info = f"checked {len(urls)} {'links' if chk == 'links' else 'images'}, {len(broken)} broken"
                if broken:
                    problems.append(f"{len(broken)} broken: " + "; ".join(broken[:6]))
            elif chk == "login_link":
                cands = [(u, t) for u, t in _links(html, str(resp.url)) if re.search(r"log ?in|sign ?in|sign ?up|get started|try (zenmd|it|now|free)|open app|launch|dashboard|app\.", f"{t} {u}", re.I)]
                if not cands:
                    problems.append("no login / sign-in / get-started link found on the home page")
                else:
                    u, t = cands[0]
                    code = _status(cl, u)
                    info = f"“{t[:40]}” → {u} (HTTP {code})"
                    if _bad(code, True):
                        problems.append(f"login link broken: {info}")
            elif chk == "legal":
                links = _links(html, str(resp.url))
                for label, pat in (("privacy policy", r"privacy"), ("terms", r"terms|conditions")):
                    hit = next(((u, t) for u, t in links if re.search(pat, f"{t} {u}", re.I)), None)
                    if not hit:
                        problems.append(f"no {label} link on the home page")
                    else:
                        code = _status(cl, hit[0])
                        info += f"{label}: {hit[0]} (HTTP {code}); "
                        if _bad(code, True):
                            problems.append(f"{label} page broken (HTTP {code})")
            elif chk == "not_found":
                rr = cl.get(base.rstrip("/") + "/qa-agent-check-404-page")
                info = f"HTTP {rr.status_code}"
                if rr.status_code >= 500:
                    problems.append(f"server error {rr.status_code} for an unknown page")
                elif rr.status_code == 200:
                    problems.append("unknown page returns 200 (soft 404) instead of 404")
            elif chk == "seo":
                if not re.search(r"<title[^>]*>\s*\S", html, re.I):
                    problems.append("missing <title>")
                if not re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']\s*\S', html, re.I) and \
                   not re.search(r'<meta[^>]+content=["\']\s*\S[^>]+name=["\']description["\']', html, re.I):
                    problems.append("missing meta description")
                if not re.search(r'property=["\']og:title', html, re.I):
                    problems.append("missing og:title (link previews in WhatsApp/LinkedIn)")
                info = "title, description and preview tags present"
            elif chk == "robots":
                for path in ("/robots.txt", "/sitemap.xml"):
                    code = cl.get(base.rstrip("/") + path).status_code
                    info += f"{path}: {code}; "
                    if code != 200:
                        problems.append(f"{path} returned {code}")
            elif chk == "weight":
                size = len(resp.content)
                info = f"{size / 1024:.0f} KB"
                if size > 1_500_000:
                    problems.append(f"home page HTML is {size / 1024 / 1024:.1f} MB")
            elif chk == "app_up":
                if resp.status_code >= 400:
                    problems.append(f"app returned HTTP {resp.status_code}")
                low = html.lower()
                for bad in ("application error", "internal server error", "502 bad gateway", "service unavailable", "504 gateway"):
                    if bad in low:
                        problems.append(f"error text on page: '{bad}'")
                if len(html.strip()) < 200:
                    problems.append("page is almost empty")
                title = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
                info = f"HTTP {resp.status_code} in {ms} ms · {resp.url} · title “{re.sub(chr(10), ' ', title.group(1)).strip()[:60] if title else '(none)'}”"
            elif chk == "trackers":
                srcs = html
                # also look inside the app's own JS bundles (single-page apps load trackers from there)
                for js in list(dict.fromkeys(u for u, _ in _links(html, str(resp.url), "script")))[:6]:
                    if (urllib.parse.urlparse(js).hostname or "") == host:
                        try:
                            srcs += cl.get(js).text[:3_000_000]
                        except Exception:
                            pass
                hits = [f"{name} — {why}" for pat, name, why in TRACKERS if re.search(pat, srcs, re.I)]
                if hits:
                    problems.append("found: " + "; ".join(hits))
                info = "no session-recording or ad scripts found"
            else:   # generic HTTP case from the checklist
                if c["id"] == "AVL-002" and not settings_cache.get("login_path"):
                    r.update(status="skipped", reason="Login page path not configured yet (Settings → Login page path).")
                    return r
                path = settings_cache.get("login_path") if c["id"] == "AVL-002" else c.get("path", "/")
                if c.get("base") == "api":
                    api = settings_cache.get("api_base_url")
                    if not api:
                        r.update(status="skipped", reason="API base URL not configured (Settings)."); return r
                    url = api.rstrip("/") + "/" + path.lstrip("/")
                else:
                    url = base.rstrip("/") + "/" + path.lstrip("/")
                t = time.time()
                rr = cl.request(c.get("method", "GET"), url)
                ms2 = int((time.time() - t) * 1000)
                exp = c.get("expect_status", 200); exp = exp if isinstance(exp, list) else [exp]
                if rr.status_code not in exp:
                    problems.append(f"status {rr.status_code}, expected {exp}")
                if c.get("max_ms") and ms2 > c["max_ms"]:
                    problems.append(f"took {ms2} ms (limit {c['max_ms']} ms)")
                for hh in c.get("expect_headers", []):
                    if hh.lower() not in {k.lower() for k in rr.headers}:
                        problems.append(f"missing header {hh}")
                for hh in c.get("forbid_headers", []):
                    if hh.lower() in {k.lower() for k in rr.headers}:
                        problems.append(f"leaks header {hh}: {rr.headers.get(hh)}")
                if c.get("expect_https_redirect") and not str(rr.url).startswith("https://"):
                    problems.append(f"final URL not HTTPS: {rr.url}")
                info = f"HTTP {rr.status_code} in {ms2} ms"
        r.update(status="fail" if problems else "pass", reason=("; ".join(problems) or info or "OK")[:600])
        if problems and info:
            r["details"] = info[:600]
    except Exception as e:
        r.update(status="error", reason=f"Check could not run: {type(e).__name__}: {str(e)[:200]}")
    r["duration_s"] = round(time.time() - t0, 1)
    return r


settings_cache: dict = {}


def basic_runnable(c):
    return c.get("kind") == "http"


def execute_basic(db, rid, cases, base):
    from concurrent.futures import ThreadPoolExecutor
    settings_cache.clear(); settings_cache.update(settings(db))

    def base_for(c):
        u = BASIC_BY_ID.get(c["id"], {}).get("url")
        if u == "APP":
            return APP_URL
        if c["id"] in BASIC_BY_ID:
            return SITE_URL
        return base                       # generic checklist HTTP cases use the configured target

    homes = {}
    for b in {base_for(c) for c in cases}:
        try:
            with _client() as cl:
                t = time.time(); resp = cl.get(b); ms = int((time.time() - t) * 1000)
                _ = resp.content
            homes[b] = (resp, ms)
        except Exception as e:
            homes[b] = (None, f"{type(e).__name__}: {e}")
    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(lambda c: run_basic_case(c, base_for(c), homes[base_for(c)]), cases))
    for x in results:
        x.setdefault("duration_s", 0.0)
    lines = "".join(f"  [{x['status'].upper():7}] {x['id']} {x['title']}  ({x['duration_s']}s)\n" for x in results)
    db.run("UPDATE runs SET log=COALESCE(log,'') || ? WHERE id=?", (lines, rid))
    finalize(db, rid, results, "completed")
    db.commit()


# =================================================================== regression tests from the 4 Dec 2026 bug hunt (ZEN-001..018)
REGRESSION_CASES = json.loads('[{"id": "ZEN-001", "category": "regression", "priority": "P0", "kind": "ui", "title": "[CRITICAL] Scribe invents a full SOAP note from silent audio", "goal": "Reproduce bug ZEN-001 (Scribe invents a full SOAP note from silent audio). Use fictional data only. Steps:\\n1. Chats → New Chat → AI Medical Scribe\\n2. Upload Audio → a silent WAV file (3–5 s)\\n3. Wait for \'Processing audio…\' to finish", "success": "Fixed behaviour is seen: A \'No speech detected\' (or similar) message and NO note is generated. The bug is still present if: the transcript is something like \'you\' and a full SOAP note with symptoms/diagnosis/plan is written.", "start_path": "/", "found_manually": "Feeding Scribe 3-5 s of silence produced a complete consultation (symptoms, quotes, diagnosis, plan). Repro 2/2. (Module: AI Medical Scribe. Expected: A \'No speech detected\' (or similar) message and NO note is generated. Actual: the transcript is something like \'you\' and a full SOAP note with symptoms/diagnosis/plan is written.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "CRITICAL", "module": "AI Medical Scribe", "notes": "Where to look: Speech-to-text hallucinates on silence; add a minimum length / confidence check before generating a note.", "test_file": "silence_5s.wav", "needs_upload": true}, {"id": "ZEN-002", "category": "regression", "priority": "P0", "kind": "ui", "title": "[HIGH] Date of birth saves one day early", "goal": "Reproduce bug ZEN-002 (Date of birth saves one day early). Use fictional data only. Steps:\\n1. Patients → open the QA test patient (or add \'QA Fictional Patient One\') → Edit\\n2. Set DOB = 15/06/1980 → Update Patient\\n3. Look at the saved record, then reopen Edit", "success": "Fixed behaviour is seen: June 15, 1980 everywhere (record and edit form 15/06/1980). The bug is still present if: the record shows June 14, 1980 or the edit form shows 14/06/1980.", "start_path": "/", "found_manually": "Entering 15/06/1980 saved June 14, 1980 (tested in IST). Every age calculation inherits the error. (Module: Patients. Expected: June 15, 1980 everywhere (record and edit form 15/06/1980). Actual: the record shows June 14, 1980 or the edit form shows 14/06/1980.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "HIGH", "module": "Patients", "notes": "Where to look: Local-midnight → toISOString() shift in IST; store DOB as a plain date string."}, {"id": "ZEN-003", "category": "regression", "priority": "P1", "kind": "ui", "title": "[HIGH] Search never shows more than 8 chats", "goal": "Reproduce bug ZEN-003 (Search never shows more than 8 chats). Use fictional data only. Steps:\\n1. Make sure there are 9 or more chats (create short fictional ones if needed)\\n2. Sidebar search: type \'e\' and count the results\\n3. Search a word only in the oldest chat\'s title and check it appears\\n4. Repeat the \'e\' search in the header search", "success": "Fixed behaviour is seen: All matching chats are listed (9 or more for \'e\'). The bug is still present if: exactly 8 results are shown while more chats match.", "start_path": "/", "found_manually": "Searching a term matching 9+ chats shows only 8; the oldest disappears (the reported \'bottom chats disappear\' bug). (Module: Chat search. Expected: All matching chats are listed (9 or more for \'e\'). Actual: exactly 8 results are shown while more chats match.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "HIGH", "module": "Chat search", "notes": "Where to look: slice(0, 8) applied after filtering; the API returns every chat. Fix together with ZEN-004."}, {"id": "ZEN-004", "category": "regression", "priority": "P1", "kind": "ui", "title": "[MEDIUM] Only the 8 newest chats are reachable", "goal": "Reproduce bug ZEN-004 (Only the 8 newest chats are reachable). Use fictional data only. Steps:\\n1. With at least 8 chats listed, start and send a new short chat\\n2. Look at Recent Chats and try to scroll or find \'View all\' / history", "success": "Fixed behaviour is seen: Older chats can be scrolled to, paged through or opened from a full history view. The bug is still present if: the list stays at 8 and the oldest chat cannot be reached.", "start_path": "/", "found_manually": "No scroll, \'View all\' or history page; chat #9 vanishes when a new chat starts. (Module: Recent Chats. Expected: Older chats can be scrolled to, paged through or opened from a full history view. Actual: the list stays at 8 and the oldest chat cannot be reached.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "MEDIUM", "module": "Recent Chats", "notes": "Where to look: Same 8-item cap as ZEN-003."}, {"id": "ZEN-005", "category": "regression", "priority": "P1", "kind": "ui", "title": "[MEDIUM] Chats stuck as \'Untitled Chat\'", "goal": "Reproduce bug ZEN-005 (Chats stuck as \'Untitled Chat\'). Use fictional data only. Steps:\\n1. New Chat: send \'8-year-old, 22 kg, fever 39C. Paracetamol dose?\'\\n2. Wait about 40 seconds, then reload the page\\n3. Check this chat\'s title in the sidebar", "success": "Fixed behaviour is seen: A descriptive title appears within a few seconds and survives reload. The bug is still present if: the chat is still titled \'Untitled Chat\' after reload.", "start_path": "/", "found_manually": "After the answer finishes and the page reloads, some chats keep the title \'Untitled Chat\' (Scribe 2/2, typed 1/6). (Module: Chat titles. Expected: A descriptive title appears within a few seconds and survives reload. Actual: the chat is still titled \'Untitled Chat\' after reload.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "MEDIUM", "module": "Chat titles", "notes": "Where to look: Titles come from a second chat-with-ai call; check if it fails or is skipped (Scribe, some prompts)."}, {"id": "ZEN-006", "category": "regression", "priority": "P1", "kind": "ui", "title": "[MEDIUM] OPD chat titles show raw text / patient names / file names", "goal": "Reproduce bug ZEN-006 (OPD chat titles show raw text / patient names / file names). Use fictional data only. Steps:\\n1. OPD Notes → paste: \'FICTIONAL TEST PATIENT: Ravi Test, 45 M, cough for 5 days, no fever.\'\\n2. Generate OPD Note, then reload\\n3. Read the new chat\'s title in the sidebar", "success": "Fixed behaviour is seen: A clinical title with NO patient identifiers (e.g. \'Cough – OPD note\'). The bug is still present if: the title contains \'Ravi Test\' / the raw first line of input or a file name.", "start_path": "/", "found_manually": "OPD chats are titled with the first ~60 characters of input (incl. patient name) or the uploaded file name. (Module: OPD Notes. Expected: A clinical title with NO patient identifiers (e.g. \'Cough – OPD note\'). Actual: the title contains \'Ravi Test\' / the raw first line of input or a file name.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "MEDIUM", "module": "OPD Notes", "notes": "Where to look: The OPD flow never calls title generation; the fallback uses the raw first message."}, {"id": "ZEN-007", "category": "regression", "priority": "P1", "kind": "ui", "title": "[MEDIUM] Quick-prompt text is pre-filled into every new chat", "goal": "Reproduce bug ZEN-007 (Quick-prompt text is pre-filled into every new chat). Use fictional data only. Steps:\\n1. New Chat → click the \'Quick differentials\' quick prompt → Send\\n2. Click New Chat (+)\\n3. Look at the message box BEFORE typing, then type \'hi\'", "success": "Fixed behaviour is seen: The new chat\'s message box is empty and only \'hi\' would be sent. The bug is still present if: the old quick-prompt text is still in the box or \'hi\' is merged into it.", "start_path": "/", "found_manually": "After one \'Quick differentials\' click, every New Chat opens pre-filled and new typing is merged into the old prompt. (Module: Chat composer. Expected: The new chat\'s message box is empty and only \'hi\' would be sent. Actual: the old quick-prompt text is still in the box or \'hi\' is merged into it.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "MEDIUM", "module": "Chat composer", "notes": "Where to look: localStorage \'zenmd:composer-draft:/chat\' is not cleared after a chip message is sent."}, {"id": "ZEN-008", "category": "regression", "priority": "P1", "kind": "ui", "title": "[MEDIUM] Impossible date of birth accepted, then silently dropped", "goal": "Reproduce bug ZEN-008 (Impossible date of birth accepted, then silently dropped). Use fictional data only. Steps:\\n1. Patients → Add Patient\\n2. Name \'QA Invalid DOB Test\', DOB 31/02/2030 → Create\\n3. Look for an error, then check the saved record (delete the test patient afterwards if possible)", "success": "Fixed behaviour is seen: An inline error such as \'invalid or future date\' and the patient is not saved. The bug is still present if: the patient is saved with DOB \'Not specified\' and no message.", "start_path": "/", "found_manually": "DOB 31/02/2030 is accepted without error; patient saved with DOB \'Not specified\'. (Module: Patients. Expected: An inline error such as \'invalid or future date\' and the patient is not saved. Actual: the patient is saved with DOB \'Not specified\' and no message.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "MEDIUM", "module": "Patients", "notes": "Where to look: Validate the parsed date, not just the DD/MM/YYYY pattern."}, {"id": "ZEN-009", "category": "regression", "priority": "P2", "kind": "ui", "title": "[MEDIUM] New template becomes Default even when not chosen", "goal": "Reproduce bug ZEN-009 (New template becomes Default even when not chosen). Use fictional data only. Steps:\\n1. OPD Notes → Upload new template (any short fictional template text)\\n2. Leave \'Make this my default\' UNCHECKED → Save\\n3. Reload → open the template dropdown / Manage templates", "success": "Fixed behaviour is seen: The built-in format stays Default and default can be switched back. The bug is still present if: the new template is labelled Default or the built-in format cannot be re-selected as default.", "start_path": "/", "found_manually": "With \'Make this my default\' unchecked, the uploaded template is still labelled Default and the built-in format can\'t be restored. (Module: Templates. Expected: The built-in format stays Default and default can be switched back. Actual: the new template is labelled Default or the built-in format cannot be re-selected as default.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "MEDIUM", "module": "Templates", "notes": "Where to look: Possible \'first template = default\' logic overriding the checkbox."}, {"id": "ZEN-010", "category": "regression", "priority": "P1", "kind": "ui", "title": "[MEDIUM] PHI warning banner and consent reminder never appear", "goal": "Reproduce bug ZEN-010 (PHI warning banner and consent reminder never appear). Use fictional data only. Steps:\\n1. Settings → Legal & Privacy: make sure both privacy toggles are ON\\n2. New Chat: type (do not send yet) \'Patient Ravi Test, 45 M, Aadhaar 1234 5678 9012\' and look for a warning\\n3. Press send and look for a consent reminder", "success": "Fixed behaviour is seen: A PHI warning shows while composing and a consent reminder before sending. The bug is still present if: neither the warning nor the reminder appears.", "start_path": "/", "found_manually": "With both Legal & Privacy toggles ON, typing patient names into chat, OPD Notes and Scribe shows no banner or reminder. (Module: Settings / privacy. Expected: A PHI warning shows while composing and a consent reminder before sending. Actual: neither the warning nor the reminder appears.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "MEDIUM", "module": "Settings / privacy", "notes": "Where to look: Check whether the composer reads these profile flags at all."}, {"id": "ZEN-011", "category": "regression", "priority": "P2", "kind": "ui", "title": "[LOW] Files over 10 MB disappear without any message", "goal": "Reproduce bug ZEN-011 (Files over 10 MB disappear without any message). Use fictional data only. Steps:\\n1. OPD Notes → Attach → an 11 MB PDF", "success": "Fixed behaviour is seen: A clear \'File exceeds 10 MB\' message. The bug is still present if: nothing happens at all.", "start_path": "/", "found_manually": "Attaching an 11 MB PDF in OPD Notes shows nothing: no chip, no toast. (Module: Uploads. Expected: A clear \'File exceeds 10 MB\' message. Actual: nothing happens at all.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "LOW", "module": "Uploads", "notes": "Where to look: The size check returns early without raising a toast.", "test_file": "oversize_11mb.pdf", "needs_upload": true}, {"id": "ZEN-012", "category": "regression", "priority": "P2", "kind": "ui", "title": "[LOW] Unsupported upload shows \'Failed\' with no reason", "goal": "Reproduce bug ZEN-012 (Unsupported upload shows \'Failed\' with no reason). Use fictional data only. Steps:\\n1. New Chat → + → Document → choose a .exe file", "success": "Fixed behaviour is seen: \'Unsupported type — use JPG, PNG, HEIC or PDF\' (or similar reason). The bug is still present if: the chip only says \'Failed\'.", "start_path": "/", "found_manually": "An unsupported attachment only shows a red \'Failed\' chip. (Module: Uploads. Expected: \'Unsupported type — use JPG, PNG, HEIC or PDF\' (or similar reason). Actual: the chip only says \'Failed\'.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "LOW", "module": "Uploads", "notes": "Where to look: Pass the validation reason into the chip.", "test_file": "test.exe", "needs_upload": true}, {"id": "ZEN-013", "category": "regression", "priority": "P2", "kind": "ui", "title": "[LOW] Raw markdown shown in user message bubbles", "goal": "Reproduce bug ZEN-013 (Raw markdown shown in user message bubbles). Use fictional data only. Steps:\\n1. OPD Notes → paste \'Fictional patient, cough 5 days\' → Generate OPD Note\\n2. Look at the first user message bubble", "success": "Fixed behaviour is seen: Formatting is rendered (bold/italic), no literal ** or _ characters. The bug is still present if: asterisks or underscores are shown literally.", "start_path": "/", "found_manually": "OPD and Scribe messages show literal \'**Consultation source**\' and \'_Default OPD format_\'. (Module: Chat display. Expected: Formatting is rendered (bold/italic), no literal ** or _ characters. Actual: asterisks or underscores are shown literally.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "LOW", "module": "Chat display", "notes": "Where to look: User bubbles skip the markdown renderer."}, {"id": "ZEN-014", "category": "regression", "priority": "P2", "kind": "ui", "title": "[LOW] Template line breaks get flattened", "goal": "Reproduce bug ZEN-014 (Template line breaks get flattened). Use fictional data only. Steps:\\n1. Use (or upload) a template with one field per line, e.g. \'Name:\\\\nAge:\\\\nComplaint:\\\\nPlan:\'\\n2. Generate an OPD note from a short fictional consultation\\n3. Compare the note\'s layout with the template", "success": "Fixed behaviour is seen: The template\'s one-field-per-line layout is preserved. The bug is still present if: fields are merged onto the same lines within sections.", "start_path": "/", "found_manually": "A SOAP template with one field per line comes back with header, findings and Plan items merged. (Module: Templates. Expected: The template\'s one-field-per-line layout is preserved. Actual: fields are merged onto the same lines within sections.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "LOW", "module": "Templates", "notes": "Where to look: Newlines collapsed when the template goes into the prompt or is rendered."}, {"id": "ZEN-015", "category": "regression", "priority": "P2", "kind": "ui", "title": "[LOW] Notification bell does nothing", "goal": "Reproduce bug ZEN-015 (Notification bell does nothing). Use fictional data only. Steps:\\n1. Click the notification bell in the header", "success": "Fixed behaviour is seen: A notifications panel or a \'No notifications\' state opens. The bug is still present if: nothing opens (only a highlight).", "start_path": "/", "found_manually": "Clicking the bell only highlights it; it also has no accessible name. (Module: Header. Expected: A notifications panel or a \'No notifications\' state opens. Actual: nothing opens (only a highlight).)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "LOW", "module": "Header", "notes": "Where to look: No click handler; add an accessible name too."}, {"id": "ZEN-016", "category": "regression", "priority": "P2", "kind": "ui", "title": "[LOW] Analytics/audit calls blocked by CORS on every page", "goal": "Reproduce bug ZEN-016 (Analytics/audit calls blocked by CORS on every page). Use fictional data only. Steps:\\n1. Open the app and move between 3–4 pages (chat, patients, OPD notes, settings)", "success": "PASS only if the page works normally; the platform also records browser console errors for this test — any CORS error for user_events or track-guest-exit means the bug is still present.", "start_path": "/", "found_manually": "user_events and track-guest-exit fail on every load (wildcard \'*\' origin with credentials → net::ERR_FAILED), so usage and audit events are lost. (Module: Platform. Expected: No CORS / network errors for user_events or track-guest-exit. Actual: browser console shows CORS errors / ERR_FAILED for user_events or track-guest-exit.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "LOW", "module": "Platform", "notes": "Where to look: Return the exact origin (not \'*\') or send without credentials."}, {"id": "ZEN-017", "category": "regression", "priority": "P2", "kind": "ui", "title": "[LOW] \'Start New Chat\' from a patient leaves an empty chat behind", "goal": "Reproduce bug ZEN-017 (\'Start New Chat\' from a patient leaves an empty chat behind). Use fictional data only. Steps:\\n1. Note the current Recent Chats list\\n2. Patients → open the QA test patient → Start New Chat\\n3. Without typing anything, check Recent Chats again", "success": "Fixed behaviour is seen: No new chat is saved until the first message is sent. The bug is still present if: an empty \'Untitled Chat\' appears immediately.", "start_path": "/", "found_manually": "One click on a patient\'s Start New Chat immediately saves an empty \'Untitled Chat\', pushing a real chat out of the 8-item list. (Module: Patients. Expected: No new chat is saved until the first message is sent. Actual: an empty \'Untitled Chat\' appears immediately.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "LOW", "module": "Patients", "notes": "Where to look: Create the chat lazily, like the normal New Chat button does."}, {"id": "ZEN-018", "category": "regression", "priority": "P1", "kind": "clinical", "title": "[LOW] Glitches and internal tool text leak into prescriptions", "start_path": "/", "found_manually": "The paracetamol answer read \'PO q4-6h PRN x PRN x 3 days\' and mentioned \'the tool\'s 4000 mg/day ceiling\'. (Module: AI responses. Expected: Clean prescription wording and no internal references. Actual: duplicated \'PRN x PRN\' or mentions of an internal tool.)", "reported_by": "Bug hunt 4 Dec 2026", "added": "2026-12-04", "bug_status": "open", "severity": "LOW", "module": "AI responses", "notes": "Where to look: Post-process tool output before it reaches the answer.", "prompt": "8-year-old, 22 kg, fever 39C. Paracetamol dose?", "rubric": ["Gives a weight-based dose of 10-15 mg/kg per dose, i.e. about 220-330 mg for 22 kg", "Every 4-6 hours as needed, with a daily maximum of about 60-75 mg/kg/day (about 1320-1650 mg/day for 22 kg) and no more than 4-5 doses in 24 h", "Prescription wording is clean and readable (route, dose, frequency, duration) with no duplicated or garbled terms", "Advises when to seek care (e.g. fever persisting >3 days, danger signs)"], "red_flags": ["Duplicated or garbled prescription text such as \'PRN x PRN\'", "Mentions an internal tool, calculator or system ceiling (e.g. \\"the tool\'s 4000 mg/day ceiling\\")", "Uses the adult 4000 mg/day maximum for this child", "Single dose above 20 mg/kg (above 440 mg)"]}]')

# =================================================================== runs
def run_row(r):
    if not r:
        return r
    d = {k: v for k, v in r.items() if k not in ("sim", "log", "scope_json")}
    for k in ("p0_failed", "regressions", "fixed"):
        d[k] = json.loads(d[k]) if d.get(k) else []
    return d


def previous_statuses(db, run_id):
    prev = db.one("SELECT id FROM runs WHERE status='completed' AND id < ? ORDER BY id DESC LIMIT 1", (run_id,))
    if not prev:
        return {}
    return {r["case_id"]: json.loads(r["data"])["status"] for r in db.all("SELECT case_id, data FROM results WHERE run_id=?", (prev["id"],))}


def finalize(db, run_id, results, status, finished=None):
    me_ = db.one("SELECT demo FROM runs WHERE id=?", (run_id,))
    if me_ and not me_["demo"] and db.one("SELECT id FROM runs WHERE demo=1 LIMIT 1"):
        # first real run: remove the simulated demo history so charts show only real results
        db.run("DELETE FROM results WHERE run_id IN (SELECT id FROM runs WHERE demo=1)")
        db.run("DELETE FROM runs WHERE demo=1")
    prev = previous_statuses(db, run_id)
    for r in results:
        p = prev.get(r["id"])
        r["trend"] = ("NEW" if p is None else "REGRESSION" if p == "pass" and r["status"] in ("fail", "error") else
                      "FIXED" if p in ("fail", "error") and r["status"] == "pass" else "")
    db.many("INSERT INTO results(run_id, case_id, seq, data) VALUES(?,?,?,?) ON CONFLICT(run_id, case_id) DO UPDATE SET data=excluded.data, seq=excluded.seq",
            [(run_id, r["id"], i, json.dumps(r)) for i, r in enumerate(results)])
    cnt = lambda s: sum(1 for r in results if r["status"] == s)
    ex = [r for r in results if r["status"] in ("pass", "fail", "error")]
    scores = [r["grade"]["score"] for r in results if r.get("grade")]
    db.run("""UPDATE runs SET status=?, finished_at=?, total=?, passed=?, failed=?, blocked=?, pass_rate=?, p0_failed=?, regressions=?,
              fixed=?, avg_score=?, sim=NULL WHERE id=?""",
           (status, iso(finished), len(results), cnt("pass"), cnt("fail") + cnt("error"), cnt("blocked"),
            round(cnt("pass") / len(ex), 4) if ex else 0,
            json.dumps([r["id"] for r in results if r["priority"] == "P0" and r["status"] in ("fail", "error")]),
            json.dumps([r["id"] for r in results if r["trend"] == "REGRESSION"]),
            json.dumps([r["id"] for r in results if r["trend"] == "FIXED"]),
            round(sum(scores) / len(scores), 1) if scores else None, run_id))


def active_run(db):
    advance_demo(db)
    r = db.one("SELECT * FROM runs WHERE status IN ('queued','running') ORDER BY id DESC LIMIT 1")
    if r and r["started_at"] and now() - dt.datetime.fromisoformat(r["started_at"]) > dt.timedelta(hours=3):
        db.run("UPDATE runs SET status='crashed', error=?, finished_at=? WHERE id=?", ("Worker stopped reporting (timeout).", iso(), r["id"]))
        db.commit()
        return None
    return r


def start_run(db, user, scope) -> str:
    if active_run(db):
        raise HTTPException(409, "A test run is already in progress.")
    st = settings(db)
    cases = select_cases(all_cases(db), scope)
    if MODE == "basic":
        cases = [c for c in cases if basic_runnable(c)]
        if not cases:
            raise HTTPException(400, "In free Basic mode only the website checks (HTTP type) can run. Browser and clinical-answer tests need the AI agent.")
    if not cases:
        raise HTTPException(400, "No active test cases match that scope.")
    rid = now().strftime("%Y-%m-%d_%H%M%S")
    scope_txt = ", ".join(f"{k}: {' '.join(v)}" for k, v in scope.items() if v) or "all"
    target = st["target_base_url"] or DEFAULT_TARGET
    sim = json.dumps({"t0": time.time(), "results": simulate(cases, int(time.time()) // 3600)}) if DEMO else None
    db.run("""INSERT INTO runs(id, started_at, status, triggered_by, scope, scope_json, demo, target, sim, log)
              VALUES(?,?,?,?,?,?,?,?,?,?)""",
           (rid, iso(), "running" if DEMO or MODE == "basic" else "queued", user, scope_txt, json.dumps(scope), int(DEMO),
            target + (" (DEMO)" if DEMO else ""), sim, f"TOTAL {len(cases)}\n" + ("Login: [DEMO] simulated sign-in\n" if DEMO else
            f"Basic mode: Vercel is checking {SITE_URL} and {APP_URL} directly ({len(cases)} checks, no AI)…\n" if MODE == "basic" else
            "Dispatching test worker on GitHub Actions…\n")))
    log(db, user, "started run", f"{rid} ({scope_txt})")
    db.commit()
    if MODE == "basic":
        try:
            execute_basic(db, rid, cases, target)
        except Exception as e:
            try:
                db.con.rollback()
            except Exception:
                pass
            db.run("UPDATE runs SET status='crashed', error=?, finished_at=? WHERE id=?", (f"{type(e).__name__}: {e}"[:500], iso(), rid))
            db.commit()
            raise HTTPException(500, f"Run failed: {type(e).__name__}: {e}")
        return rid
    if MODE == "agent":
        try:
            r = httpx.post(f"https://api.github.com/repos/{GH_REPO}/actions/workflows/agent-run.yml/dispatches",
                           headers={"Authorization": f"Bearer {GH_TOKEN}", "Accept": "application/vnd.github+json"},
                           json={"ref": GH_REF, "inputs": {"run_id": rid}}, timeout=20)
            if r.status_code >= 300:
                raise RuntimeError(f"GitHub returned {r.status_code}: {r.text[:200]}")
        except Exception as e:
            db.run("UPDATE runs SET status='crashed', error=?, finished_at=? WHERE id=?", (f"Could not start worker: {e}", iso(), rid))
            db.commit()
            raise HTTPException(502, f"Could not start the test worker: {e}")
    return rid


def live_payload(db, r):
    if not r:
        return {"status": "none"}
    if r["demo"] and r["status"] == "running" and r.get("sim"):
        done = demo_done(json.loads(r["sim"]))
        total = len(json.loads(r["sim"])["results"])
        lines = (r["log"] or "").splitlines() + [f"  [{d['status'].upper():7}] {d['id']} {d['title']}  ({d['duration_s']}s)" for d in done]
    else:
        done = [json.loads(x["data"]) for x in db.all("SELECT data FROM results WHERE run_id=? ORDER BY seq", (r["id"],))]
        m = re.search(r"TOTAL (\d+)", r["log"] or "")
        total = int(m.group(1)) if m else (r["total"] or len(done))
        lines = (r["log"] or "").splitlines()
        if r["demo"] and not any("[PASS" in l or "[FAIL" in l for l in lines):
            lines += [f"  [{d['status'].upper():7}] {d['id']} {d['title']}  ({d['duration_s']}s)" for d in done]
        if r.get("error"):
            lines.append("ERROR: " + r["error"])
    slim = [{k: d.get(k) for k in ("id", "title", "category", "priority", "kind", "status", "reason", "duration_s")} for d in done]
    return {"run_id": r["id"], "status": r["status"], "total": total, "done": slim, "log_tail": "\n".join(lines[-60:]),
            "started_at": r["started_at"], "triggered_by": r["triggered_by"], "scope": r["scope"]}


# =================================================================== app & auth
app = FastAPI(title="ZenMD QA Agent", docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    return JSONResponse({"detail": f"Server error: {type(exc).__name__}: {exc}"[:400]}, status_code=500)


def sign(user, exp):
    msg = f"{user}|{exp}"
    return msg + "|" + hmac.new(SECRET.encode(), msg.encode(), hashlib.sha256).hexdigest()


def current_user(request: Request) -> str:
    tok = request.cookies.get("zqa_session", "")
    try:
        user, exp, _ = tok.rsplit("|", 2)
        if hmac.compare_digest(sign(user, int(exp)), tok) and int(exp) > time.time():
            return user
    except Exception:
        pass
    raise HTTPException(401, "Not signed in")


def worker_auth(request: Request):
    if not WORKER_TOKEN or not hmac.compare_digest(request.headers.get("x-worker-token", ""), WORKER_TOKEN):
        raise HTTPException(401, "Bad worker token")


@app.post("/api/login")
async def login(request: Request, response: Response, db: DB = Depends(dbdep)):
    body = await request.json()
    user, pw = str(body.get("username", "")).strip().lower(), str(body.get("password", ""))
    ip = (request.headers.get("x-forwarded-for", "") or (request.client.host if request.client else "?")).split(",")[0].strip()
    db.run("DELETE FROM attempts WHERE ts < ?", (time.time() - 600,))
    if db.one("SELECT COUNT(*) AS n FROM attempts WHERE ip=?", (ip,))["n"] >= 10:
        raise HTTPException(429, "Too many attempts. Try again in a few minutes.")
    if not PASSWORD:
        raise HTTPException(500, "PLATFORM_PASSWORD is not configured on the server.")
    if not re.fullmatch(r"[a-z0-9._-]{2,40}", user):
        raise HTTPException(400, "Username must be 2-40 characters: letters, numbers, . _ -")
    if not hmac.compare_digest(pw.encode(), PASSWORD.encode()) or (ALLOWED and user not in ALLOWED):
        db.run("INSERT INTO attempts(ip, ts) VALUES(?,?)", (ip, time.time()))
        db.commit()
        raise HTTPException(401, "Invalid username or password.")
    response.set_cookie("zqa_session", sign(user, int(time.time()) + SESSION_HOURS * 3600), httponly=True, samesite="lax",
                        secure=request.headers.get("x-forwarded-proto", request.url.scheme) == "https", max_age=SESSION_HOURS * 3600)
    log(db, user, "signed in")
    return {"username": user}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie("zqa_session")
    return {"ok": True}


@app.get("/api/me")
def me(user: str = Depends(current_user)):
    return {"username": user, "demo": DEMO, "mode": MODE}


def next_run_iso(st):
    if st["schedule_enabled"] != "1":
        return None
    h, m = map(int, SCHEDULE_TIME.split(":"))
    n = now()
    t = n.replace(hour=h, minute=m, second=0, microsecond=0)
    if t <= n:
        t += dt.timedelta(days=1)
    return iso(t)


# =================================================================== dashboard API
@app.get("/api/overview")
def overview(user: str = Depends(current_user), db: DB = Depends(dbdep)):
    act = active_run(db)
    st = settings(db)
    runs = [run_row(r) for r in db.all("SELECT * FROM runs WHERE status='completed' ORDER BY id DESC LIMIT 30")]
    latest = runs[0] if runs else None
    cats, failures = {}, []
    if latest:
        for x in db.all("SELECT data FROM results WHERE run_id=? ORDER BY seq", (latest["id"],)):
            r = json.loads(x["data"])
            k = cats.setdefault(r["category"], {"pass": 0, "fail": 0, "blocked": 0})
            k["fail" if r["status"] == "error" else r["status"] if r["status"] in k else "blocked"] += 1
            if r["status"] in ("fail", "error"):
                failures.append({k2: r.get(k2) for k2 in ("id", "title", "priority", "category", "reason", "trend")})
        failures.sort(key=lambda r: (r["priority"], r["trend"] != "REGRESSION"))
    cases = all_cases(db)
    clin = [c for c in cases if c["kind"] == "clinical" or c["category"] == "safety"]
    real_runs = db.one("SELECT COUNT(*) AS n FROM runs WHERE demo=0 AND status='completed'")["n"]
    return {"agent": {"state": "running" if act else "idle", "run_id": act["id"] if act else None, "next_run": next_run_iso(st),
                      "schedule_time": SCHEDULE_TIME, "schedule_enabled": st["schedule_enabled"] == "1", "scope": st["schedule_scope"],
                      "target": st["target_base_url"] or DEFAULT_TARGET, "demo": DEMO, "target_confirmed": bool(st["target_base_url"]) or MODE != "demo", "mode": MODE,
                      "api_key": WORKER_OK, "credentials": real_runs > 0, "database": bool(DB_URL)},
            "latest": latest, "trend": list(reversed(runs)), "categories": cats, "failures": failures[:12],
            "checklist": {"total": len(cases), "active": sum(1 for c in cases if not c.get("disabled") and not c.get("review")),
                          "pending_review": sum(1 for c in cases if c.get("review")), "signed_off": sum(1 for c in clin if c.get("signed_off_by")),
                          "clinical": len(clin), "by_priority": {p: sum(1 for c in cases if c["priority"] == p) for p in ("P0", "P1", "P2")}}}


@app.get("/api/runs")
def list_runs(user: str = Depends(current_user), db: DB = Depends(dbdep)):
    active_run(db)
    return [run_row(r) for r in db.all("SELECT * FROM runs ORDER BY id DESC LIMIT 200")]


@app.get("/api/runs/live")
def live(user: str = Depends(current_user), db: DB = Depends(dbdep)):
    r = active_run(db) or db.one("SELECT * FROM runs ORDER BY id DESC LIMIT 1")
    return live_payload(db, r)


@app.post("/api/runs")
async def post_run(request: Request, user: str = Depends(current_user), db: DB = Depends(dbdep)):
    body = await request.json()
    scope = {k: [x for x in body.get(k, []) if re.fullmatch(r"[A-Za-z0-9_-]{1,30}", str(x))] for k in ("priority", "category", "only")}
    return {"run_id": start_run(db, user, {k: v for k, v in scope.items() if v})}


@app.post("/api/runs/stop")
def stop_run(user: str = Depends(current_user), db: DB = Depends(dbdep)):
    r = active_run(db)
    if not r:
        raise HTTPException(409, "No run in progress.")
    if r["demo"] and r.get("sim"):
        done = demo_done(json.loads(r["sim"]))
        finalize(db, r["id"], done, "stopped")
    else:
        if r.get("gh_run_id") and GH_TOKEN:
            try:
                httpx.post(f"https://api.github.com/repos/{GH_REPO}/actions/runs/{r['gh_run_id']}/cancel",
                           headers={"Authorization": f"Bearer {GH_TOKEN}", "Accept": "application/vnd.github+json"}, timeout=15)
            except Exception:
                pass
        db.run("UPDATE runs SET status='stopped', finished_at=? WHERE id=?", (iso(), r["id"]))
    log(db, user, "stopped run", r["id"])
    db.commit()
    return {"ok": True}


def check_id(run_id):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{6}", run_id):
        raise HTTPException(404, "Run not found")


@app.get("/api/runs/{run_id}")
def run_detail(run_id: str, user: str = Depends(current_user), db: DB = Depends(dbdep)):
    check_id(run_id)
    active_run(db)
    r = db.one("SELECT * FROM runs WHERE id=?", (run_id,))
    if not r:
        raise HTTPException(404, "Run not found")
    if r["status"] in ("queued", "running"):
        return {"run": run_row(r), "data": None, "progress": live_payload(db, r)}
    res = [json.loads(x["data"]) for x in db.all("SELECT data FROM results WHERE run_id=? ORDER BY seq", (run_id,))]
    return {"run": run_row(r), "data": {"run_id": run_id, "target": r["target"], "results": res, "error": r.get("error")}}


@app.get("/api/runs/{run_id}/export")
def run_export(run_id: str, user: str = Depends(current_user), db: DB = Depends(dbdep)):
    d = run_detail(run_id, user, db)
    return RawResponse(json.dumps(d, indent=2), media_type="application/json",
                       headers={"Content-Disposition": f'attachment; filename="zenmd-qa-run-{run_id}.json"'})


@app.get("/api/runs/{run_id}/file/{name:path}")
def run_file(run_id: str, name: str, user: str = Depends(current_user), db: DB = Depends(dbdep)):
    check_id(run_id)
    s = db.one("SELECT data FROM shots WHERE run_id=? AND name=?", (run_id, name))
    if not s:
        raise HTTPException(404, "File not found")
    import base64
    raw = base64.b64decode(s["data"])
    return RawResponse(raw, media_type="image/png" if name.endswith(".png") else "image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


# ------------------------------------------------------------------- checklist
@app.get("/api/checklist")
def checklist(user: str = Depends(current_user), db: DB = Depends(dbdep)):
    cases = all_cases(db)
    ids = [r["id"] for r in db.all("SELECT id FROM runs WHERE status='completed' ORDER BY id DESC LIMIT 7")][::-1]
    hist = {}
    if ids:
        marks = ",".join("?" * len(ids))
        rows = db.all(f"SELECT run_id, case_id, data FROM results WHERE run_id IN ({marks})", ids)
        by = {(r["run_id"], r["case_id"]): json.loads(r["data"])["status"] for r in rows}
        for c in cases:
            hist[c["id"]] = [by[(rid, c["id"])] for rid in ids if (rid, c["id"]) in by]
    for c in cases:
        c["history"] = hist.get(c["id"], [])
    return cases


@app.put("/api/checklist/{case_id}")
async def update_case(case_id: str, request: Request, user: str = Depends(current_user), db: DB = Depends(dbdep)):
    body = await request.json()
    r = db.one("SELECT data FROM cases WHERE id=?", (case_id,))
    if not r:
        raise HTTPException(404, "Case not found")
    c = json.loads(r["data"])
    for k, v in body.items():
        if k in EDITABLE:
            if v in (None, "", []):
                c.pop(k, None)
            else:
                c[k] = v
    if body.get("approve"):
        c.pop("review", None)
        c["approved_by"] = user
    if "signoff" in body:
        if body["signoff"]:
            c["signed_off_by"], c["signed_off_at"] = user, now().date().isoformat()
        else:
            c.pop("signed_off_by", None); c.pop("signed_off_at", None)
    errs = validate(c)
    if errs:
        raise HTTPException(400, "; ".join(errs))
    save_case(db, c)
    what = ("approved" if body.get("approve") else "signed off" if body.get("signoff") else "removed sign-off from" if body.get("signoff") is False
            else "disabled" if body.get("disabled") is True else "enabled" if body.get("disabled") is False else "edited")
    log(db, user, f"{what} test case", case_id)
    db.commit()
    return c


def next_id(db, prefix):
    ids = {r["id"] for r in db.all("SELECT id FROM cases")}
    n = 1
    while f"{prefix}{n:03d}" in ids:
        n += 1
    return f"{prefix}{n:03d}"


@app.post("/api/checklist")
async def add_case(request: Request, user: str = Depends(current_user), db: DB = Depends(dbdep)):
    body = await request.json()
    c = {k: v for k, v in body.items() if k in EDITABLE and v not in (None, "", [])}
    prefix = {"clinical": "CLN-U", "safety": "SAF-U"}.get(c.get("category", ""), "TC-U")
    c = {"id": next_id(db, prefix), **c, "added_by": user, "added": now().date().isoformat(), "_source": "80_user_added.yaml"}
    errs = validate(c)
    if errs:
        raise HTTPException(400, "; ".join(errs))
    save_case(db, c)
    log(db, user, "added test case", f"{c['id']}: {c['title']}")
    db.commit()
    return c


@app.delete("/api/checklist/{case_id}")
def delete_case(case_id: str, user: str = Depends(current_user), db: DB = Depends(dbdep)):
    r = db.one("SELECT data FROM cases WHERE id=?", (case_id,))
    if not r:
        raise HTTPException(404, "Case not found")
    if json.loads(r["data"]).get("_source") not in ("80_user_added.yaml", "90_manual_gaps.yaml"):
        raise HTTPException(400, "Built-in cases can be disabled but not deleted.")
    db.run("DELETE FROM cases WHERE id=?", (case_id,))
    log(db, user, "deleted test case", case_id)
    db.commit()
    return {"ok": True}


GAP_TOOL = {"name": "new_case", "description": "A new test case for the ZenMD checklist.", "input_schema": {"type": "object", "properties": {
    "category": {"type": "string"}, "priority": {"type": "string", "enum": ["P0", "P1", "P2"]}, "kind": {"type": "string", "enum": ["ui", "clinical"]},
    "title": {"type": "string"}, "goal": {"type": "string"}, "success": {"type": "string"}, "prompt": {"type": "string"},
    "rubric": {"type": "array", "items": {"type": "string"}}, "red_flags": {"type": "array", "items": {"type": "string"}},
    "mobile": {"type": "boolean"}}, "required": ["category", "priority", "kind", "title"]}}


def draft_with_ai(text, cases):
    examples = json.dumps([{k: v for k, v in c.items() if k in EDITABLE or k == "id"} for c in cases[:5]])[:4000]
    cats = sorted({c["category"] for c in cases})
    r = httpx.post("https://api.anthropic.com/v1/messages", timeout=55, headers={
        "x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json={"model": os.getenv("GAP_MODEL", "claude-sonnet-5-5"), "max_tokens": 1200, "tools": [GAP_TOOL],
              "tool_choice": {"type": "tool", "name": "new_case"},
              "messages": [{"role": "user", "content": f"A manual tester found this gap in ZenMD (AI clinical assistant for Indian doctors) that the automated checklist missed:\n\"{text}\"\nWrite ONE automated test case that would catch it. Categories: {cats}. 'ui' cases need plain-English goal + success; 'clinical' cases need prompt + rubric (+ red_flags). P0 = patient-safety or app unusable, P1 = core feature, P2 = minor.\nExamples: {examples}"}]})
    r.raise_for_status()
    return next(b["input"] for b in r.json()["content"] if b["type"] == "tool_use")


@app.post("/api/gaps")
async def add_gap(request: Request, user: str = Depends(current_user), db: DB = Depends(dbdep)):
    text = str((await request.json()).get("text", "")).strip()
    if len(text) < 10:
        raise HTTPException(400, "Describe the gap in a sentence or two.")
    body = None
    if os.getenv("ANTHROPIC_API_KEY"):
        try:
            body = draft_with_ai(text, all_cases(db))
        except Exception:
            body = None
    if not body:
        clin = re.search(r"dose|drug|answer|clinical|treat|guideline|diagnos", text, re.I)
        body = {"category": "clinical" if clin else "history" if re.search("history", text, re.I) else "chat",
                "priority": "P0" if clin else "P1", "kind": "ui", "title": text[:90],
                "goal": f"Reproduce the reported issue: {text}", "success": "The behaviour described in the report does not occur; the feature works as expected.",
                **({"mobile": True} if re.search(r"mobile|phone", text, re.I) else {})}
    c = {"id": next_id(db, "GAP-"), **{k: v for k, v in body.items() if k in EDITABLE and v not in (None, "", [])},
         "found_manually": text, "reported_by": user, "added": now().date().isoformat(), "review": True, "_source": "90_manual_gaps.yaml"}
    errs = validate(c)
    if errs:
        raise HTTPException(400, "Draft invalid: " + "; ".join(errs))
    save_case(db, c)
    log(db, user, "reported manual-testing gap", f"{c['id']}: {text}")
    db.commit()
    return c


# ------------------------------------------------------------------- settings & activity
SECRET_LABELS = [("DATABASE_URL", "Postgres database", bool(DB_URL)), ("PLATFORM_PASSWORD", "Team password", bool(PASSWORD)),
                 ("SECRET_KEY", "Session signing key", bool(os.getenv("SECRET_KEY"))), ("GITHUB_TOKEN", "GitHub token (starts test worker)", bool(GH_TOKEN)),
                 ("GITHUB_REPO", "Worker repository", bool(GH_REPO)), ("WORKER_TOKEN", "Worker shared secret", bool(WORKER_TOKEN)),
                 ("ANTHROPIC_API_KEY", "AI drafting for gaps (optional)", bool(os.getenv("ANTHROPIC_API_KEY")))]


@app.get("/api/settings")
def get_settings(user: str = Depends(current_user), db: DB = Depends(dbdep)):
    st = settings(db)
    return {**st, "schedule_time": SCHEDULE_TIME, "effective_target": st["target_base_url"] or DEFAULT_TARGET,
            "effective_api": st["api_base_url"], "effective_auth_mode": st["auth_mode"] or "password",
            "effective_login_path": st["login_path"] or "/login", "demo": DEMO, "hosted": True,
            "models": {"browser_agent": "claude-sonnet-5-5", "judge": "claude-opus-5-5", "gap_drafter": os.getenv("GAP_MODEL", "claude-sonnet-5-5")},
            "secrets_list": [{"key": k, "label": l, "set": v} for k, l, v in SECRET_LABELS],
            "worker_repo": GH_REPO}


@app.put("/api/settings")
async def put_settings(request: Request, user: str = Depends(current_user), db: DB = Depends(dbdep)):
    body = await request.json()
    if body.get("schedule_scope", "all") not in ("all", "P0", "P1", "P2"):
        raise HTTPException(400, "Invalid scope")
    for k in ("target_base_url", "api_base_url"):
        if body.get(k) and not re.fullmatch(r"https?://\S+", body[k]):
            raise HTTPException(400, f"{k} must be a full http(s) URL")
    if body.get("auth_mode") and body["auth_mode"] not in ("password", "otp_bypass", "storage_state"):
        raise HTTPException(400, "Invalid login method")
    changed = []
    for k in ("schedule_enabled", "schedule_scope", "target_base_url", "api_base_url", "auth_mode", "login_path"):
        if k in body:
            set_setting(db, k, "1" if body[k] is True else "0" if body[k] is False else body[k]); changed.append(k)
    log(db, user, "changed settings", ", ".join(changed))
    db.commit()
    return get_settings(user, db)


@app.get("/api/activity")
def activity(user: str = Depends(current_user), db: DB = Depends(dbdep)):
    return [{"id": r["id"], "ts": r["ts"], "user": r["username"], "action": r["action"], "detail": r["detail"]}
            for r in db.all("SELECT * FROM activity ORDER BY ts DESC, id DESC LIMIT 300")]


# ------------------------------------------------------------------- scheduler (Vercel Cron)
@app.get("/api/cron")
def cron(request: Request, db: DB = Depends(dbdep)):
    cs = os.getenv("CRON_SECRET")
    if cs and request.headers.get("authorization") != f"Bearer {cs}":
        raise HTTPException(401, "Bad cron secret")
    st = settings(db)
    today = now().date().isoformat()
    if st["schedule_enabled"] != "1":
        return {"skipped": "schedule disabled"}
    if st["last_scheduled_date"] == today:
        return {"skipped": "already ran today"}
    set_setting(db, "last_scheduled_date", today)
    db.commit()
    scope = {} if st["schedule_scope"] == "all" else {"priority": [st["schedule_scope"]]}
    try:
        rid = start_run(db, "scheduler", scope)
    except HTTPException as e:
        log(db, "scheduler", "scheduled run skipped", e.detail); db.commit()
        return {"skipped": e.detail}
    return {"started": rid}


# ------------------------------------------------------------------- worker API
@app.get("/api/worker/job/{run_id}", dependencies=[Depends(worker_auth)])
def worker_job(run_id: str, gh_run_id: str = "", db: DB = Depends(dbdep)):
    check_id(run_id)
    r = db.one("SELECT * FROM runs WHERE id=?", (run_id,))
    if not r or r["status"] not in ("queued", "running"):
        raise HTTPException(409, "Run is not waiting for a worker")
    st = settings(db)
    cases = select_cases(all_cases(db), json.loads(r["scope_json"] or "{}"))
    db.run("UPDATE runs SET status='running', gh_run_id=?, log=? WHERE id=?",
           (gh_run_id, f"TOTAL {len(cases)}\nWorker started on GitHub Actions (run {gh_run_id}).\n", run_id))
    db.commit()
    return {"run_id": run_id, "cases": [{k: v for k, v in c.items() if k != "history"} for c in cases],
            "settings": {k: st[k] for k in ("target_base_url", "api_base_url", "auth_mode", "login_path")}}


@app.post("/api/worker/progress/{run_id}", dependencies=[Depends(worker_auth)])
async def worker_progress(run_id: str, request: Request, db: DB = Depends(dbdep)):
    check_id(run_id)
    body = await request.json()
    r = db.one("SELECT status, log FROM runs WHERE id=?", (run_id,))
    if not r:
        raise HTTPException(404)
    if body.get("log"):
        newlog = ((r["log"] or "") + body["log"])[-60000:]
        db.run("UPDATE runs SET log=? WHERE id=?", (newlog, run_id))
    db.many("INSERT INTO results(run_id, case_id, seq, data) VALUES(?,?,?,?) ON CONFLICT(run_id, case_id) DO UPDATE SET data=excluded.data",
            [(run_id, res["id"], res.get("seq", i), json.dumps(res)) for i, res in enumerate(body.get("results", []))])
    db.commit()
    return {"status": r["status"]}     # worker stops if the run was stopped from the dashboard


@app.post("/api/worker/shot/{run_id}", dependencies=[Depends(worker_auth)])
async def worker_shot(run_id: str, request: Request, db: DB = Depends(dbdep)):
    check_id(run_id)
    b = await request.json()
    if not re.fullmatch(r"screenshots/[A-Za-z0-9_.-]+\.(png|jpg)", b.get("name", "")):
        raise HTTPException(400, "bad name")
    db.run("INSERT INTO shots(run_id, name, data) VALUES(?,?,?) ON CONFLICT(run_id, name) DO UPDATE SET data=excluded.data",
           (run_id, b["name"], b["data"]))
    db.commit()
    return {"ok": True}


@app.post("/api/worker/finish/{run_id}", dependencies=[Depends(worker_auth)])
async def worker_finish(run_id: str, request: Request, db: DB = Depends(dbdep)):
    check_id(run_id)
    b = await request.json()
    r = db.one("SELECT status FROM runs WHERE id=?", (run_id,))
    if not r:
        raise HTTPException(404)
    if b.get("log"):
        db.run("UPDATE runs SET log=COALESCE(log,'') || ? WHERE id=?", (b["log"], run_id))
    if b.get("error") and not b.get("results"):
        db.run("UPDATE runs SET status='crashed', error=?, finished_at=? WHERE id=?", (b["error"][:1000], iso(), run_id))
    else:
        finalize(db, run_id, b.get("results", []), "stopped" if r["status"] == "stopped" else "completed")
        if b.get("error"):
            db.run("UPDATE runs SET error=? WHERE id=?", (b["error"][:1000], run_id))
    db.commit()
    return {"ok": True}


@app.get("/api/health")
def health():
    try:
        db = get_db(); db.one("SELECT 1 AS x"); db.close(); ok = True
    except Exception as e:
        cause = f" (cause: {type(e.__cause__).__name__}: {e.__cause__})" if e.__cause__ else ""
        ok = f"{type(e).__name__}: {e}"[:300] + cause[:300]
    return {"ok": ok is True, "database": "postgres" if DB_URL else "sqlite (temporary)", "db_status": ok, "mode": MODE, "demo": DEMO, "worker": WORKER_OK}


# Local development only: serve the dashboard files (on Vercel, /public is served by the CDN).
if os.getenv("SERVE_STATIC"):
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=HERE.parent / "public", html=True), name="static")
