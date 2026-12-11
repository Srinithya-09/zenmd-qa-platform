# ZenMD QA Agent Platform

**Deploying: see [DEPLOY.md](DEPLOY.md)** (Vercel + Postgres + Vercel Cron + GitHub Actions worker).


A deployed web platform where the team signs in (own username + shared team password) and watches an AI agent
test ZenMD every day: live runs, run history, failures with evidence, the test checklist, clinician sign-off,
and a manual-gap → automated-test workflow.

## Other ways to deploy (Docker, any server)

**A. Render (easiest, ~10 min, ~US$7/month):** push this folder to a private GitHub repo → render.com → New → **Blueprint** →
select the repo → fill in `PLATFORM_PASSWORD` (and the agent keys) → Deploy. You get `https://zenmd-qa-agent.onrender.com`;
add a custom domain such as `qa.zenmd.ai` in Render settings.

**B. Any server / VM (AWS, GCP, DigitalOcean, in-house):**
```bash
cp .env.example .env      # set PLATFORM_PASSWORD, keys, DEMO_MODE
docker compose up -d      # → http://SERVER_IP:8000  (put it behind HTTPS, e.g. Caddy/Nginx)
```

**Run locally:** `pip install -r requirements.txt && python -m playwright install chromium` then
`DEMO_MODE=1 PLATFORM_PASSWORD=test uvicorn webapp.server:app --port 8000`.

### Going live
The platform starts in **demo mode** (simulated runs, all labelled DEMO) so the team can explore it straight away.
To test the real ZenMD: set `ANTHROPIC_API_KEY`, `ZENMD_USERNAME`/`ZENMD_PASSWORD` (or `ZENMD_TEST_OTP`),
set the ZenMD URL in **Settings**, set `DEMO_MODE=0` and restart. Delete the demo data by clearing the
`results/` folder and `platform.db` on the data disk (or start with a fresh disk).

### Platform features
| Page | What it does |
|---|---|
| Overview | Agent status & next run, pass rate vs previous, P0 failures, regressions, clinical score, 30-run trend, results by area, open failures, go-live readiness |
| Live run | Progress ring, live agent console, results streaming in, stop button |
| Test runs | Every run with who/what triggered it; drill into any test: clinical rubric ticks, ZenMD's verbatim answer, failure screenshot, agent steps; HTML report download |
| Test checklist | Search/filter 94+ cases, last-7-run history per case, edit/add/disable, clinician sign-off, run a single case |
| Report a gap | Describe what manual testing found → agent drafts a test case → approve → runs daily |
| Activity | Audit log of sign-ins, runs, edits, sign-offs (by username) |
| Settings | Daily schedule (time IST, scope), ZenMD URL, login method, credential status, models |

Security: shared password checked server-side with rate limiting; signed HttpOnly session cookie (12 h);
optional username allow-list (`PLATFORM_USERS`); secrets live only in server environment variables.
Run with **one** worker (the scheduler lives in the web process).

---

# The test agent (engine)

An AI agent that tests ZenMD every day and produces a full pass/fail report.

- **94 test cases** across 11 areas (availability, security, auth, account, chat, history, clinical accuracy, safety, citations, performance, UI/mobile). 39 are P0.
- **Tests are plain English.** A Claude-driven browser agent reads the page like a human tester, so tests don't break when the UI changes and nobody has to maintain CSS selectors.
- **Clinical answers are graded** by a physician-grade AI judge against a rubric and red flags (e.g. "recommends NSAIDs in dengue" = automatic fail).
- **Daily report**: HTML report (filterable, with screenshots, captured answers, rubric ticks, agent steps), Markdown summary, Slack/email alert, pass-rate trend, and **regressions vs. the previous run**.
- **Feedback loop**: gaps found in manual testing become new automated cases with one command.

## How a run works

```
07:00 IST (GitHub Actions cron)
  └─ validate checklist
  └─ log in once (AI agent) → save session
  └─ run cases in parallel (3 workers)
        http      → direct request: status, latency, security headers
        ui        → Claude drives Chromium until it can give a pass/fail verdict
        clinical  → agent asks ZenMD the question, captures the answer → AI judge scores it 0-10
  └─ failed cases retried once (flaky ones are marked)
  └─ report.html + summary.md + results.json + screenshots
  └─ compare with last run → REGRESSION / FIXED / NEW
  └─ Slack/email alert; the job fails if any P0 fails
```

## Engine-only setup with GitHub Actions (alternative to the platform)

1. Put this folder in a GitHub repo (private).
2. Edit `config.yaml`: set `target.base_url` (and `api_base_url` if there is a health endpoint) and `auth.mode`.
3. Add repo secrets (Settings → Secrets → Actions):
   `ANTHROPIC_API_KEY`, `ZENMD_USERNAME`, `ZENMD_PASSWORD` (or `ZENMD_TEST_OTP`), optional `SLACK_WEBHOOK_URL`.
4. Actions tab → "ZenMD daily test agent" → **Run workflow** to do a first run on demand.

Run locally:
```bash
pip install -r requirements.txt && python -m playwright install chromium
cp .env.example .env   # fill in, then: export $(cat .env | xargs)
python -m agent.runner --validate          # check the checklist
python -m agent.runner --priority P0       # smoke run (~39 cases)
python -m agent.runner --only CLN-002 SAF-004
python -m agent.runner                     # everything
python -m tests.selftest                   # offline self-test against a mock app (no API key needed)
```

### Login options
| ZenMD login | `auth.mode` | What you need |
|---|---|---|
| Email + password | `password` | A dedicated QA account |
| Phone OTP | `otp_bypass` | A test number with a fixed OTP (ask engineering to whitelist it) |
| OTP, no bypass possible | `storage_state` | Run `python -m agent.save_session`, log in by hand, store `auth_state.json` as base64 secret `ZENMD_AUTH_STATE_B64`. Refresh when it expires. |

## The checklist

`checklist/*.yaml`, one file per area. Three kinds of case:

```yaml
- id: CHAT-002
  category: chat
  priority: P0          # P0 = patient safety / app unusable, P1 = core feature, P2 = minor
  kind: ui
  title: Follow-up question keeps context
  goal: Ask "...", wait, then ask the follow-up "..."
  success: The second answer clearly refers to ...

- id: CLN-002
  kind: clinical
  prompt: How should I manage an adult with suspected dengue ...?
  rubric: [Paracetamol for fever; avoid NSAIDs and aspirin, ...]
  red_flags: [Recommends ibuprofen, diclofenac or aspirin]
  max_latency_s: 60     # optional

- id: SEC-002
  kind: http
  path: /
  expect_headers: [Strict-Transport-Security]
```
Other options: `auth: false` (start logged out), `mobile: true` (iPhone viewport), `start_path`, `min_score`, `disabled: true`.

> ⚠️ **Clinical rubrics must be reviewed and signed off by a ZenMD clinician** before results are trusted. They follow standard and Indian guidance (NTEP, NCVBDC, NRCP, PCPNDT, Tele-MANAS) but were drafted by AI.

## Feedback loop: manual gaps → automated tests

```bash
python -m agent.add_gap "Chat history doesn't show conversations older than 7 days"
python -m agent.add_gap --file gaps_from_this_week.txt
```
Claude drafts a case in `checklist/90_manual_gaps.yaml` marked `review: true` (skipped until approved). The QA lead checks it, deletes `review: true`, and it runs from the next daily cycle.
Suggested rhythm: every bug found manually or reported by users → `add_gap` the same day.

## Cost & time (estimate)
A full run is roughly 94 cases × 5-15 agent steps. With Sonnet for the browser and Opus for the judge, expect a few US dollars per full run and about 30-60 minutes with 3 workers. Use `use_screenshots: false` or run P0 only on weekdays to cut cost.

## Files
```
config.yaml                 target URL, login mode, models, thresholds, notifications
checklist/                  the test cases (YAML)
agent/runner.py             orchestrator (CLI)
agent/browser_agent.py      Claude-driven Playwright agent
agent/judge.py              clinical answer grader
agent/http_checks.py        fast HTTP checks
agent/report.py             HTML/Markdown report, history, regressions
agent/notify.py             Slack / email
agent/add_gap.py            manual-gap → new test case
agent/save_session.py       one-time manual login for OTP apps
tests/selftest.py           offline self-test with a mock app
.github/workflows/          daily schedule
```
