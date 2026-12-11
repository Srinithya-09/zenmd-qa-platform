# Deploy the ZenMD QA Agent Platform on Vercel

Architecture
- **Vercel** hosts the dashboard + backend API (`vercel-app/`), a **Postgres** database (Neon, from the Vercel Marketplace)
  and the **daily scheduler** (Vercel Cron, 07:00 IST).
- **GitHub Actions** (this repo) is the test worker: the platform starts it, it opens a real browser, tests ZenMD with the
  AI agent and streams results back. (A browser test cycle runs 30-60 min — longer than any Vercel function may run.)

## 1. Vercel project (about 5 min)
1. vercel.com → **Add New → Project** → import `Srinithya-09/zenmd-qa-platform`.
2. **Root Directory: `vercel-app`** (click Edit next to Root Directory). Framework preset: Other. → **Deploy**.
3. Project → **Storage → Create Database → Neon (Postgres)** → connect it to the project (this sets `DATABASE_URL`).
4. Project → **Settings → Environment Variables**, add:

| Name | Value |
|---|---|
| PLATFORM_PASSWORD | Test |
| SECRET_KEY | <any long random string> |
| WORKER_TOKEN | <the same random string in Vercel and GitHub> |
| GITHUB_REPO | Srinithya-09/zenmd-qa-platform |
| GITHUB_TOKEN | fine-grained token, see step 2 |
| ANTHROPIC_API_KEY | (optional) lets "Report a gap" draft tests with AI |

5. **Deployments → ⋯ → Redeploy** so the variables apply. Your link: `https://<project>.vercel.app`
   — open it on any phone or laptop and sign in as `xyz.qa` / `Test`.

Until step 2-3 are done the platform runs in **demo mode** (simulated runs, labelled DEMO).

## 2. GitHub token for the platform (2 min)
github.com → Settings → Developer settings → Fine-grained tokens → Generate:
repository access **only zenmd-qa-platform**, permission **Actions: Read and write**. Paste it as `GITHUB_TOKEN` in Vercel.

## 3. Worker secrets (repo → Settings → Secrets and variables → Actions → New repository secret)
| Name | Value |
|---|---|
| PLATFORM_URL | https://<project>.vercel.app |
| WORKER_TOKEN | <the same random string in Vercel and GitHub>  (same as Vercel) |
| ANTHROPIC_API_KEY | your Anthropic API key (console.anthropic.com) |
| ZENMD_USERNAME / ZENMD_PASSWORD | ZenMD test account |
| ZENMD_TEST_OTP | only if ZenMD uses phone OTP with a fixed test code |

Then in the dashboard → **Settings** → set the real ZenMD URL → **Run tests now**.

## Notes
- Password `Test` is weak and the site is public: anyone who guesses it can sign in. Change `PLATFORM_PASSWORD`
  any time; optionally set `PLATFORM_USERS=xyz.qa,abc.qa` to allow only listed usernames.
- Schedule: `vercel-app/vercel.json` cron `30 1 * * *` = 07:00 IST. Turn it on/off or limit to P0 in Settings.
- Local dev: `cd vercel-app && pip install -r requirements.txt && SERVE_STATIC=1 PLATFORM_PASSWORD=Test uvicorn api.index:app`.
