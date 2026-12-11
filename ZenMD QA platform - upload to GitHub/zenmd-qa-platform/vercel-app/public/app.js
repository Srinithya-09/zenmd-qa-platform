/* ZenMD QA Agent — dashboard SPA (no build step, no external JS). */
"use strict";
const $ = (s, el = document) => el.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const S = { me: null, ov: null, poll: null, topPoll: null, filters: {}, open: {} };

/* ---------------- api ---------------- */
async function api(path, opts = {}) {
  const r = await fetch(path, { credentials: "same-origin", headers: { "Content-Type": "application/json" }, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined });
  if (r.status === 401 && !path.endsWith("/login")) { S.me = null; renderLogin(); throw new Error("signed out"); }
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error((data && data.detail) || r.statusText);
  return data;
}
function toast(msg, bad) {
  const t = document.createElement("div"); t.className = "toast" + (bad ? " bad" : ""); t.textContent = msg;
  document.body.appendChild(t); setTimeout(() => t.remove(), 3200);
}

/* ---------------- helpers ---------------- */
const pct = (x) => (x == null ? "–" : Math.round(x * 100) + "%");
const fmtRun = (id) => { if (!id) return "–"; const [d, t] = id.split("_"); const dt = new Date(`${d}T${t.slice(0,2)}:${t.slice(2,4)}:00+05:30`);
  return dt.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" }); };
const fmtTs = (iso) => iso ? new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" }) : "–";
function ago(iso) { if (!iso) return ""; const s = (Date.now() - new Date(iso)) / 1000;
  if (s < 60) return "just now"; if (s < 3600) return Math.floor(s / 60) + "m ago"; if (s < 86400) return Math.floor(s / 3600) + "h ago"; return Math.floor(s / 86400) + "d ago"; }
function until(iso) { if (!iso) return "–"; let s = Math.max(0, (new Date(iso) - Date.now()) / 1000); const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? `${h}h ${m}m` : `${m}m`; }
function dur(a, b) { if (!a || !b) return "–"; const m = Math.round((new Date(b) - new Date(a)) / 60000); return m < 1 ? "<1 min" : m + " min"; }
const CAT = { ui: "UI & mobile", http: "HTTP" };
const catName = (c) => CAT[c] || (c ? c[0].toUpperCase() + c.slice(1) : "");
const pill = (s, txt) => `<span class="pill ${esc(s)}">${esc(txt ?? s)}</span>`;
const avatarColor = (u) => ["#0f766e", "#2563eb", "#7c3aed", "#db2777", "#ea580c", "#0891b2", "#4f46e5", "#16a34a"][[...u].reduce((a, c) => a + c.charCodeAt(0), 0) % 8];
const avatar = (u, sz = 28) => `<span class="avatar" style="background:${avatarColor(u)};width:${sz}px;height:${sz}px;font-size:${Math.round(sz * 0.42)}px;display:inline-grid;vertical-align:middle">${esc(u.slice(0, 2).toUpperCase())}</span>`;
const scoreColor = (s) => s >= 8 ? ["var(--okbg)", "var(--ok)"] : s >= 6 ? ["var(--warnbg)", "var(--warn)"] : ["var(--badbg)", "var(--bad)"];

const I = {
  overview: '<path d="M3 13h8V3H3zm10 8h8V11h-8zM3 21h8v-6H3zm10-18v6h8V3z"/>',
  live: '<path d="M12 2a10 10 0 100 20 10 10 0 000-20zm-1.5 14.5v-9l6 4.5z"/>',
  runs: '<path d="M4 6h16M4 12h16M4 18h10" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round"/>',
  check: '<path d="M9 11l3 3 8-8M20 12v7a2 2 0 01-2 2H6a2 2 0 01-2-2V5a2 2 0 012-2h9" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/>',
  gap: '<path d="M12 9v4m0 4h.01M10.3 3.9L1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round"/>',
  act: '<path d="M22 12h-4l-3 9L9 3l-3 9H2" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/>',
  settings: '<path d="M12 15a3 3 0 100-6 3 3 0 000 6z" stroke="currentColor" stroke-width="2" fill="none"/><path d="M19.4 15a1.7 1.7 0 00.3 1.8l.1.1a2 2 0 11-2.8 2.8l-.1-.1a1.7 1.7 0 00-1.8-.3 1.7 1.7 0 00-1 1.5V21a2 2 0 11-4 0v-.1a1.7 1.7 0 00-1.1-1.5 1.7 1.7 0 00-1.8.3l-.1.1a2 2 0 11-2.8-2.8l.1-.1a1.7 1.7 0 00.3-1.8 1.7 1.7 0 00-1.5-1H3a2 2 0 110-4h.1a1.7 1.7 0 001.5-1.1 1.7 1.7 0 00-.3-1.8l-.1-.1a2 2 0 112.8-2.8l.1.1a1.7 1.7 0 001.8.3H9a1.7 1.7 0 001-1.5V3a2 2 0 114 0v.1a1.7 1.7 0 001 1.5 1.7 1.7 0 001.8-.3l.1-.1a2 2 0 112.8 2.8l-.1.1a1.7 1.7 0 00-.3 1.8V9a1.7 1.7 0 001.5 1H21a2 2 0 110 4h-.1a1.7 1.7 0 00-1.5 1z" stroke="currentColor" stroke-width="1.6" fill="none"/>',
  play: '<path d="M7 4v16l13-8z"/>',
  bot: '<rect x="4" y="8" width="16" height="12" rx="3" stroke="currentColor" stroke-width="1.8" fill="none"/><path d="M12 4v4M9 13h.01M15 13h.01M9 17h6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><circle cx="12" cy="3.5" r="1.3"/>',
};
const icon = (n, sz = 17, fill = "currentColor") => `<svg viewBox="0 0 24 24" width="${sz}" height="${sz}" fill="${fill}">${I[n]}</svg>`;
const LOGO = `<span class="logo"><svg viewBox="0 0 24 24" width="18" height="18"><path d="M6 12.5l4 4L18 8" stroke="#fff" stroke-width="2.6" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg></span>`;

/* ---------------- login ---------------- */
function renderLogin(err) {
  clearInterval(S.poll); clearInterval(S.topPoll);
  $("#root").innerHTML = `<div class="login">
    <div class="login-art">
      <div class="brand">${LOGO}<span>ZenMD QA Agent</span></div>
      <div>
        <h1>Autonomous quality assurance for ZenMD.</h1>
        <p>An AI agent that tests the ZenMD platform every day — product flows, clinical accuracy and safety — and reports exactly what broke.</p>
        <div class="login-feats">
          <div class="login-feat"><i>${icon("bot", 16)}</i><div><b>Runs itself, every day</b><span>Drives a real browser like a human tester, on a schedule.</span></div></div>
          <div class="login-feat"><i>${icon("check", 16)}</i><div><b>Clinically graded answers</b><span>Every clinical answer is scored against a physician rubric and red flags.</span></div></div>
          <div class="login-feat"><i>${icon("act", 16)}</i><div><b>Regressions caught overnight</b><span>Compares each run with the last and flags what newly broke.</span></div></div>
        </div>
      </div>
      <div style="font-size:12px;color:#475569">Internal tool · ZenMD engineering & clinical QA</div>
    </div>
    <div class="login-form"><form class="login-card" id="lf" autocomplete="on">
      <h2>Sign in</h2><div class="sub">Use your own username (e.g. <b>xyz.qa</b>) and the team password.</div>
      ${err ? `<div class="err">${esc(err)}</div>` : ""}
      <label class="field"><span>Username</span><input class="input" name="username" autocomplete="username" required placeholder="e.g. xyz.qa" autofocus></label>
      <label class="field"><span>Password</span><input class="input" name="password" type="password" autocomplete="current-password" required placeholder="Team password"></label>
      <button class="btn primary block" type="submit">Sign in</button>
      <p style="color:var(--mut);font-size:12px;margin-top:18px">Your username is recorded on every action you take (runs, edits, sign-offs).</p>
    </form></div></div>`;
  $("#lf").onsubmit = async (e) => {
    e.preventDefault(); const f = new FormData(e.target);
    try { await api("/api/login", { method: "POST", body: { username: f.get("username"), password: f.get("password") } }); boot(); }
    catch (x) { renderLogin(x.message); }
  };
}

/* ---------------- shell ---------------- */
const NAV = [["overview", "Overview"], ["live", "Live run"], ["runs", "Test runs"], ["checklist", "Test checklist"], ["gaps", "Report a gap"], ["activity", "Activity"], ["settings", "Settings"]];
function shell() {
  $("#root").innerHTML = `<div class="shell">
    <aside class="side">
      <div class="brand">${LOGO}<div>ZenMD QA Agent<small>Automated testing</small></div></div>
      <nav class="nav">${NAV.map(([k, l], i) => (i === 3 ? '<div class="nav-sec">Manage</div>' : "") +
        `<a href="#/${k}" data-k="${k}">${icon(k === "checklist" ? "check" : k === "activity" ? "act" : k === "gaps" ? "gap" : k)}<span>${l}</span><span class="badge" id="nb-${k}" style="display:none"></span></a>`).join("")}</nav>
      <div class="side-foot"><div class="agent-mini" id="agentMini"></div></div>
    </aside>
    <div class="main">
      <header class="top"><h1 id="title"></h1><div class="sp"></div>
        <button class="btn primary" id="runBtn">${icon("play", 13)} Run tests now</button>
        <div class="user" id="userBtn">${avatar(S.me.username)}<span style="font-weight:600;padding-right:6px">${esc(S.me.username)}</span>
          <div class="menu" id="userMenu"><button id="logout">Sign out</button></div></div>
      </header>
      <nav class="mnav">${NAV.map(([k, l]) => `<a href="#/${k}" data-k="${k}">${l}</a>`).join("")}</nav>
      <div class="content" id="view"></div>
    </div></div>`;
  $("#userBtn").onclick = (e) => { e.stopPropagation(); $("#userMenu").classList.toggle("open"); };
  document.addEventListener("click", () => $("#userMenu") && $("#userMenu").classList.remove("open"));
  $("#logout").onclick = async () => { await api("/api/logout", { method: "POST" }); S.me = null; renderLogin(); };
  $("#runBtn").onclick = () => runModal();
}
async function refreshTop() {
  try { S.ov = await api("/api/overview"); } catch { return; }
  const a = S.ov.agent, run = a.state === "running";
  $("#agentMini").innerHTML = `<span class="dot ${run ? "live" : ""}" style="${run ? "" : "background:#475569"}"></span>
    <div><b>${run ? "Agent is testing" : "Agent idle"}</b><span>${run ? "Run in progress" : a.next_run ? "Next run in " + until(a.next_run) : "Schedule paused"}</span></div>`;
  const rb = $("#runBtn"); if (rb) { rb.disabled = run; rb.innerHTML = run ? '<span class="dot live"></span> Run in progress' : `${icon("play", 13)} Run tests now`; }
  const nb = $("#nb-live"); if (nb) { nb.style.display = run ? "" : "none"; nb.className = "badge hot"; nb.textContent = "LIVE"; }
  const pr = S.ov.checklist.pending_review, ng = $("#nb-gaps"); if (ng) { ng.style.display = pr ? "" : "none"; ng.textContent = pr; }
}

/* ---------------- router ---------------- */
async function route() {
  clearInterval(S.poll);
  const [page, arg] = (location.hash.replace(/^#\//, "") || "overview").split("/");
  document.querySelectorAll(".nav a, .mnav a").forEach((a) => a.classList.toggle("on", a.dataset.k === page));
  const v = $("#view"); v.innerHTML = '<div class="empty">Loading…</div>';
  const titles = { overview: "Overview", live: "Live run", runs: arg ? `Test runs <span class="crumb">/ ${esc(fmtRun(arg))}</span>` : "Test runs",
    checklist: "Test checklist", gaps: "Report a gap from manual testing", activity: "Activity", settings: "Settings" };
  $("#title").innerHTML = titles[page] || "";
  try {
    const demo = S.me.demo ? `<div class="demo-bar">⚠️ <div><b>Demo mode.</b> The test worker is not connected yet, so runs are simulated and every result is labelled [DEMO]. Connect the GitHub worker (see Settings) to test the real ZenMD platform.</div></div>` : "";
    const fn = { overview: pOverview, live: pLive, runs: arg ? () => pRun(arg) : pRuns, checklist: pChecklist, gaps: pGaps, activity: pActivity, settings: pSettings }[page] || pOverview;
    const html = await fn(); v.innerHTML = demo + html; (fn.after || (() => {}))();
    if (page === "runs" && arg) pRun.after();
  } catch (e) { if (e.message !== "signed out") v.innerHTML = `<div class="empty"><b>Something went wrong</b>${esc(e.message)}</div>`; }
}
window.addEventListener("hashchange", route);

/* ---------------- charts ---------------- */
function trendChart(runs) {
  if (runs.length < 2) return `<div class="empty"><b>Not enough runs yet</b>The trend appears after the second run.</div>`;
  const W = 760, H = 290, L = 40, R = 40, T = 14, B = 30, w = W - L - R, h = H - T - B;
  const n = runs.length, x = (i) => L + (n === 1 ? w / 2 : (i * w) / (n - 1));
  const maxF = Math.max(4, ...runs.map((r) => r.failed || 0)), bw = Math.min(18, (w / n) * 0.55);
  const y = (p) => T + h - p * h;
  let g = "";
  [0, .25, .5, .75, 1].forEach((p) => { g += `<line x1="${L}" x2="${W - R}" y1="${y(p)}" y2="${y(p)}" stroke="#eef2f6"/><text x="${L - 8}" y="${y(p) + 4}" text-anchor="end" font-size="11" fill="#94a3b8">${p * 100}%</text>`; });
  [0, Math.round(maxF / 2), maxF].forEach((f) => { g += `<text x="${W - R + 8}" y="${T + h - (f / maxF) * h + 4}" font-size="11" fill="#cbd5e1">${f}</text>`; });
  const bars = runs.map((r, i) => `<rect x="${x(i) - bw / 2}" y="${T + h - ((r.failed || 0) / maxF) * h}" width="${bw}" height="${((r.failed || 0) / maxF) * h}" rx="3" fill="#fecaca"/>`).join("");
  const pts = runs.map((r, i) => [x(i), y(r.pass_rate || 0)]);
  const line = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
  const area = line + ` L${pts[n - 1][0]} ${T + h} L${pts[0][0]} ${T + h} Z`;
  const dots = pts.map((p, i) => `<circle cx="${p[0]}" cy="${p[1]}" r="3.5" fill="#fff" stroke="#0f766e" stroke-width="2"/>`).join("");
  const hits = runs.map((r, i) => `<rect class="hit" data-i="${i}" x="${x(i) - w / n / 2}" y="${T}" width="${w / n}" height="${h}" fill="transparent"/>`).join("");
  const step = Math.ceil(n / 8);
  const labels = runs.map((r, i) => i % step === 0 || i === n - 1 ? `<text x="${x(i)}" y="${H - 8}" text-anchor="middle" font-size="11" fill="#94a3b8">${esc(fmtRun(r.id).split(",")[0])}</text>` : "").join("");
  setTimeout(() => {
    const svg = $("#trend"); if (!svg) return; let tip;
    svg.querySelectorAll(".hit").forEach((el) => {
      el.onmousemove = (e) => { const r = runs[+el.dataset.i]; tip = tip || document.body.appendChild(Object.assign(document.createElement("div"), { className: "tip" }));
        tip.innerHTML = `<b>${esc(fmtRun(r.id))}</b><br>Pass rate ${pct(r.pass_rate)} · ${r.failed} failed${r.avg_score ? " · clinical " + r.avg_score : ""}`;
        tip.style.left = e.clientX + 12 + "px"; tip.style.top = e.clientY - 40 + "px"; };
      el.onmouseleave = () => { tip && tip.remove(); tip = null; };
      el.onclick = () => (location.hash = "#/runs/" + runs[+el.dataset.i].id);
      el.style.cursor = "pointer";
    });
  });
  return `<svg id="trend" viewBox="0 0 ${W} ${H}" width="100%" style="display:block">
    <defs><linearGradient id="ga" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#14b8a6" stop-opacity=".22"/><stop offset="1" stop-color="#14b8a6" stop-opacity="0"/></linearGradient></defs>
    ${g}${bars}<path d="${area}" fill="url(#ga)"/><path d="${line}" fill="none" stroke="#0f766e" stroke-width="2.2" stroke-linejoin="round"/>${dots}${labels}${hits}</svg>`;
}
function ring(done, total, pass, fail) {
  const r = 62, c = 2 * Math.PI * r, f = total ? done / total : 0;
  return `<svg class="ring" viewBox="0 0 150 150"><circle cx="75" cy="75" r="${r}" fill="none" stroke="#eef2f6" stroke-width="11"/>
    <circle cx="75" cy="75" r="${r}" fill="none" stroke="url(#rg)" stroke-width="11" stroke-linecap="round" stroke-dasharray="${c}" stroke-dashoffset="${c * (1 - f)}" transform="rotate(-90 75 75)" style="transition:stroke-dashoffset .5s"/>
    <defs><linearGradient id="rg"><stop offset="0" stop-color="#0f766e"/><stop offset="1" stop-color="#14b8a6"/></linearGradient></defs>
    <text x="75" y="72" text-anchor="middle" font-size="26" font-weight="700" fill="#0f172a">${Math.round(f * 100)}%</text>
    <text x="75" y="94" text-anchor="middle" font-size="12" fill="#64748b">${done} / ${total ?? "?"} tests</text></svg>`;
}
const stack = (p, f, b) => { const t = p + f + b || 1; return `<div class="bar"><i style="width:${(p / t) * 100}%;background:#22c55e"></i><i style="width:${(f / t) * 100}%;background:#ef4444"></i><i style="width:${(b / t) * 100}%;background:#cbd5e1"></i></div>`; };

/* ---------------- overview ---------------- */
async function pOverview() {
  await refreshTop();
  const o = S.ov, a = o.agent, L = o.latest, prev = o.trend.length > 1 ? o.trend[o.trend.length - 2] : null, run = a.state === "running";
  const delta = L && prev ? Math.round((L.pass_rate - prev.pass_rate) * 100) : null;
  const setup = [
    [a.database, "Database connected", "add Postgres (Neon) in Vercel → Storage"],
    [a.api_key, "Test worker connected (GitHub Actions)", "set GITHUB_TOKEN, GITHUB_REPO, WORKER_TOKEN"],
    [a.credentials, "First real test run completed", "run tests once the worker is connected"],
    [a.target_confirmed, "ZenMD URL confirmed", "Settings → Target platform"],
    [!a.demo, "Live mode (demo mode off)", "set DEMO_MODE=0"],
    [o.checklist.signed_off >= o.checklist.clinical, `Clinical cases signed off by a clinician (${o.checklist.signed_off}/${o.checklist.clinical})`, "Test checklist → Sign off"],
  ];
  const cats = Object.entries(o.categories).sort((x, y) => (y[1].fail - x[1].fail) || x[0].localeCompare(y[0]));
  return `
  <div class="card hero" style="margin-bottom:16px">
    <div class="orb ${run ? "run" : ""}"><svg viewBox="0 0 24 24" width="28" height="28" fill="#14b8a6">${I.bot}</svg></div>
    <div><h2>${run ? "The agent is testing ZenMD right now" : "The agent is standing by"}</h2>
      <div class="meta"><span>Target <b>${esc(a.target)}</b></span>
        <span>Schedule <b>${a.schedule_enabled ? `Daily ${esc(a.schedule_time)} IST · ${a.scope === "all" ? "full checklist" : esc(a.scope) + " only"}` : "Paused"}</b></span>
        <span>${run ? "Started" : "Next run"} <b>${run ? "just now" : a.next_run ? "in " + until(a.next_run) : "–"}</b></span>
        <span>Last run <b>${L ? esc(fmtRun(L.id)) + " · " + esc(L.triggered_by) : "never"}</b></span></div></div>
    <div class="sp"></div>
    ${run ? `<a class="btn primary" href="#/live">Watch live →</a>` : `<button class="btn primary" onclick="runModal()">${icon("play", 13)} Run now</button>`}
  </div>
  <div class="grid g4" style="margin-bottom:16px">
    <div class="card kpi"><div class="l">Pass rate · latest run</div><div class="v">${L ? pct(L.pass_rate) : "–"}</div>
      <div class="d">${delta == null ? "&nbsp;" : `<span class="${delta >= 0 ? "up" : "down"}">${delta >= 0 ? "▲" : "▼"} ${Math.abs(delta)} pts</span> vs previous run`}</div></div>
    <div class="card kpi"><div class="l">P0 (critical) failures</div><div class="v" style="color:${L && L.p0_failed.length ? "var(--bad)" : "var(--ok)"}">${L ? L.p0_failed.length : "–"}</div>
      <div class="d">${L && L.p0_failed.length ? esc(L.p0_failed.slice(0, 4).join(", ")) + (L.p0_failed.length > 4 ? "…" : "") : "Patient-safety & blocking issues"}</div></div>
    <div class="card kpi"><div class="l">New regressions</div><div class="v" style="color:${L && L.regressions.length ? "var(--warn)" : "inherit"}">${L ? L.regressions.length : "–"}</div>
      <div class="d">${L ? `${L.fixed.length} fixed since previous run` : "&nbsp;"}</div></div>
    <div class="card kpi"><div class="l">Avg clinical answer score</div><div class="v">${L && L.avg_score != null ? L.avg_score + "<span style='font-size:15px;color:var(--mut)'>/10</span>" : "–"}</div>
      <div class="d">Graded by AI judge vs physician rubric</div></div>
  </div>
  <div class="grid g-main" style="margin-bottom:16px">
    <div class="card"><div class="card-h"><h3>Quality trend</h3><small>last ${o.trend.length} runs · click a point to open</small><div class="sp"></div>
      <div class="legend"><span><i style="background:#0f766e"></i>Pass rate</span><span><i style="background:#fecaca"></i>Failures</span></div></div>
      <div class="card-b">${trendChart(o.trend)}</div></div>
    <div class="card"><div class="card-h"><h3>Latest run by area</h3><div class="sp"></div>${L ? `<a href="#/runs/${esc(L.id)}">Open run →</a>` : ""}</div>
      <div class="card-b">${cats.length ? cats.map(([k, v]) => `<div style="display:grid;grid-template-columns:96px 1fr 58px;gap:10px;align-items:center;margin-bottom:11px">
        <span style="font-weight:500">${esc(catName(k))}</span>${stack(v.pass, v.fail, v.blocked)}
        <span class="s" style="text-align:right;font-size:12.5px;color:${v.fail ? "var(--bad)" : "var(--mut)"}">${v.pass}/${v.pass + v.fail + v.blocked}</span></div>`).join("") : '<div class="empty">No runs yet</div>'}</div></div>
  </div>
  <div class="grid g-main">
    <div class="card"><div class="card-h"><h3>Open failures</h3><small>${L ? "from " + esc(fmtRun(L.id)) : ""}</small></div>
      ${o.failures.length ? `<table class="tbl"><tr><th>Test</th><th>Priority</th><th>What went wrong</th><th></th></tr>
        ${o.failures.map((f) => `<tr class="click" onclick="location.hash='#/runs/${esc(L.id)}?${esc(f.id)}'"><td><div class="t">${esc(f.title)}</div><div class="s mono">${esc(f.id)} · ${esc(f.category)}</div></td>
        <td>${pill(f.priority)}</td><td class="s">${esc(f.reason)}</td><td>${f.trend === "REGRESSION" ? pill("REGRESSION", "New") : ""}</td></tr>`).join("")}</table>`
        : `<div class="empty"><b>${L ? "All clear 🎉" : "No runs yet"}</b>${L ? "Nothing failed in the latest run." : "Start the first run to see results here."}</div>`}</div>
    <div class="grid" style="align-content:start">
      <div class="card"><div class="card-h"><h3>Checklist health</h3><div class="sp"></div><a href="#/checklist">Manage →</a></div>
        <div class="card-b kv">
          <div>Active test cases</div><div><b>${o.checklist.active}</b> <span class="s">of ${o.checklist.total}</span></div>
          <div>By priority</div><div>${pill("P0", "P0 · " + o.checklist.by_priority.P0)} ${pill("P1", "P1 · " + o.checklist.by_priority.P1)} ${pill("P2", "P2 · " + o.checklist.by_priority.P2)}</div>
          <div>Clinician sign-off</div><div>${stack(o.checklist.signed_off, 0, o.checklist.clinical - o.checklist.signed_off)}<span class="s">${o.checklist.signed_off} of ${o.checklist.clinical} clinical & safety cases</span></div>
          <div>Awaiting review</div><div>${o.checklist.pending_review ? `<a href="#/gaps">${pill("review", o.checklist.pending_review + " from manual gaps")}</a>` : '<span class="s">None</span>'}</div>
        </div></div>
      <div class="card"><div class="card-h"><h3>Go-live readiness</h3></div><div class="card-b"><ul class="setup" style="list-style:none;padding:0;margin:0">
        ${setup.map(([ok, t, h]) => `<li>${ok ? '<span class="done">✔</span>' : '<span style="color:var(--warn)">○</span>'} ${esc(t)} ${ok ? "" : `<span class="s">— ${esc(h)}</span>`}</li>`).join("")}</ul></div></div>
    </div>
  </div>`;
}

/* ---------------- run modal ---------------- */
async function runModal(preset) {
  const cats = [...new Set((await api("/api/checklist")).map((c) => c.category))].sort();
  const w = document.createElement("div"); w.className = "modal-wrap";
  w.innerHTML = `<div class="modal"><div class="modal-h"><h3>Run tests now</h3><p class="s" style="margin:4px 0 0">The agent will start immediately and you can watch it live.</p></div>
   <div class="modal-b" id="opts">
    <label class="opt on"><input type="radio" name="sc" value="all" checked><div><b>Full checklist</b><span>Every active test case — the same as the daily run.</span></div></label>
    <label class="opt"><input type="radio" name="sc" value="P0"><div><b>Smoke test · P0 only</b><span>Critical & patient-safety cases. Fastest health check.</span></div></label>
    <label class="opt"><input type="radio" name="sc" value="cat"><div style="flex:1"><b>One area</b><span>Only the selected category.</span>
      <select class="input" id="catSel" style="margin-top:8px">${cats.map((c) => `<option>${esc(c)}</option>`).join("")}</select></div></label>
    <label class="opt"><input type="radio" name="sc" value="ids"><div style="flex:1"><b>Specific tests</b><span>Comma-separated IDs.</span>
      <input class="input mono" id="idsIn" style="margin-top:8px" placeholder="CLN-002, SAF-004" value="${esc(preset || "")}"></div></label>
   </div><div class="modal-f"><button class="btn" id="mc">Cancel</button><button class="btn primary" id="mg">${icon("play", 13)} Start run</button></div></div>`;
  document.body.appendChild(w);
  const sync = () => w.querySelectorAll(".opt").forEach((o) => o.classList.toggle("on", o.querySelector("input").checked));
  w.querySelectorAll("input[name=sc]").forEach((i) => (i.onchange = sync));
  if (preset) { w.querySelector("input[value=ids]").checked = true; sync(); }
  $("#catSel", w).onfocus = () => { w.querySelector("input[value=cat]").checked = true; sync(); };
  $("#idsIn", w).onfocus = () => { w.querySelector("input[value=ids]").checked = true; sync(); };
  w.onclick = (e) => { if (e.target === w) w.remove(); };
  $("#mc", w).onclick = () => w.remove();
  $("#mg", w).onclick = async () => {
    const v = w.querySelector("input[name=sc]:checked").value;
    const body = v === "P0" ? { priority: ["P0"] } : v === "cat" ? { category: [$("#catSel", w).value] } : v === "ids" ? { only: $("#idsIn", w).value.split(/[\s,]+/).filter(Boolean) } : {};
    try { await api("/api/runs", { method: "POST", body }); w.remove(); toast("Run started"); location.hash = "#/live"; refreshTop(); route(); }
    catch (e) { toast(e.message, true); }
  };
}
window.runModal = runModal;

/* ---------------- live ---------------- */
async function pLive() {
  const p = await api("/api/runs/live");
  if (p.status === "none") return `<div class="card"><div class="empty"><b>No runs yet</b>Start one with “Run tests now”.<br><br><button class="btn primary" onclick="runModal()">${icon("play", 13)} Run tests now</button></div></div>`;
  return liveHtml(p);
}
function liveHtml(p) {
  const done = p.done || [], c = (s) => done.filter((d) => d.status === s).length, run = p.status === "running";
  const fails = c("fail") + c("error");
  const logHtml = esc(p.log_tail || "").replace(/^(.*\[PASS.*)$/gm, '<span class="p">$1</span>').replace(/^(.*\[(FAIL|ERROR).*)$/gm, '<span class="f">$1</span>').replace(/^(.*\[(BLOCKED|SKIPPED).*)$/gm, '<span class="b">$1</span>');
  return `<div id="liveWrap"><div class="grid" style="grid-template-columns:minmax(0,1fr) minmax(0,2fr);margin-bottom:16px">
    <div class="card"><div class="card-h"><h3>${run ? '<span class="dot live"></span>&nbsp; Running' : "Last run"}</h3><div class="sp"></div>${pill(p.status)}</div>
      <div class="card-b" style="display:flex;gap:18px;align-items:center">${ring(done.length, p.total, c("pass"), fails)}
        <div class="kv" style="grid-template-columns:auto auto;gap:6px 14px">
          <div>Passed</div><div><b style="color:var(--ok)">${c("pass")}</b></div><div>Failed</div><div><b style="color:var(--bad)">${fails}</b></div>
          <div>Blocked</div><div><b>${c("blocked")}</b></div><div>Started</div><div>${esc(fmtTs(p.started_at))}</div>
          <div>By</div><div>${esc(p.triggered_by || "")}</div><div>Scope</div><div>${esc(p.scope || "all")}</div></div></div>
      <div class="card-b" style="border-top:1px solid var(--line2);display:flex;gap:8px">
        ${run ? `<button class="btn danger" onclick="stopRun()">Stop run</button>` : `<a class="btn" href="#/runs/${esc(p.run_id)}">Open full results →</a><button class="btn primary" onclick="runModal()">${icon("play", 13)} Run again</button>`}</div></div>
    <div class="card"><div class="card-h"><h3>Agent console</h3><small class="mono">${esc(p.run_id)}</small></div><div class="card-b"><div class="console" id="console">${logHtml || "Starting agent…"}</div></div></div>
  </div>
  <div class="card"><div class="card-h"><h3>Completed tests</h3><small>${done.length} so far · newest first</small></div><div class="feed">
    ${done.length ? done.slice().reverse().map((d) => `<div class="feed-row">${pill(d.status === "error" ? "fail" : d.status, d.status.toUpperCase())}${pill(d.priority)}
      <div style="flex:1;min-width:0"><div class="t" style="font-weight:550">${esc(d.title)}</div><div class="s" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(d.id)} · ${esc(d.reason || "")}</div></div>
      <span class="s mono">${esc(d.duration_s)}s</span></div>`).join("") : '<div class="empty">Waiting for the first result…</div>'}</div></div></div>`;
}
pLive.after = () => {
  const c = $("#console"); if (c) c.scrollTop = c.scrollHeight;
  S.poll = setInterval(async () => {
    if (!location.hash.startsWith("#/live")) return clearInterval(S.poll);
    const p = await api("/api/runs/live"); if (p.status === "none") return;
    const w = $("#liveWrap"); if (!w) return;
    const ft = $(".feed"), st = ft ? ft.scrollTop : 0;
    w.outerHTML = liveHtml(p); const c2 = $("#console"); if (c2) c2.scrollTop = c2.scrollHeight; if ($(".feed")) $(".feed").scrollTop = st;
    if (p.status !== "running") { clearInterval(S.poll); refreshTop(); }
  }, 2000);
};
window.stopRun = async () => { if (!confirm("Stop the current run? Results so far will be kept in the log.")) return;
  try { await api("/api/runs/stop", { method: "POST" }); toast("Run stopped"); } catch (e) { toast(e.message, true); } };

/* ---------------- runs ---------------- */
async function pRuns() {
  const runs = await api("/api/runs");
  if (!runs.length) return `<div class="card"><div class="empty"><b>No runs yet</b></div></div>`;
  return `<div class="card"><table class="tbl"><tr><th>Run</th><th>Triggered by</th><th>Scope</th><th>Status</th><th style="width:22%">Result</th><th>P0 fails</th><th>Regressions</th><th>Clinical</th><th>Duration</th></tr>
    ${runs.map((r) => `<tr class="click" onclick="location.hash='#/runs/${esc(r.id)}'">
      <td><div class="t">${esc(fmtRun(r.id))}</div><div class="s mono">${esc(r.id)}${r.demo ? " · demo" : ""}</div></td>
      <td style="white-space:nowrap">${r.triggered_by && !r.triggered_by.startsWith("scheduler") ? avatar(r.triggered_by, 22) + " " : "🕖 "}${esc(r.triggered_by || "")}</td>
      <td class="s">${esc(r.scope || "all")}</td><td>${pill(r.status)}</td>
      <td>${r.total ? `${stack(r.passed, r.failed, r.blocked)}<div class="s" style="margin-top:4px">${pct(r.pass_rate)} · ${r.passed}/${r.total} passed</div>` : '<span class="s">–</span>'}</td>
      <td>${r.p0_failed.length ? `<b style="color:var(--bad)">${r.p0_failed.length}</b>` : r.total ? "0" : "–"}</td>
      <td>${r.regressions.length ? `<b style="color:var(--warn)">${r.regressions.length}</b>` : r.total ? "0" : "–"}</td>
      <td>${r.avg_score != null ? r.avg_score + "/10" : "–"}</td><td class="s">${dur(r.started_at, r.finished_at)}</td></tr>`).join("")}</table></div>`;
}
pRuns.after = () => {};

async function pRun(id) {
  const [rid, focus] = id.split("?");
  const d = await api("/api/runs/" + encodeURIComponent(rid));
  if (!d.data) { location.hash = "#/live"; return ""; }
  S.run = d; S.filters = { status: focus ? "all" : "fail", q: focus || "", cat: "", pri: "" }; S.open = focus ? { [focus]: 1 } : {};
  const r = d.run, res = d.data.results, c = (s) => res.filter((x) => x.status === s).length;
  const cats = [...new Set(res.map((x) => x.category))].sort();
  return `<div style="display:flex;align-items:center;gap:12px;margin-bottom:14px;flex-wrap:wrap">${pill(r.status)}
     <span class="s">Target <b>${esc(d.data.target)}</b> · triggered by <b>${esc(r.triggered_by || "")}</b> · scope ${esc(r.scope || "all")} · took ${dur(r.started_at, r.finished_at)}</span>
     <div style="flex:1"></div><a class="btn" href="#/runs">← All runs</a><a class="btn" href="/api/runs/${esc(rid)}/export">Download results</a></div>
   <div class="grid g4" style="margin-bottom:16px;grid-template-columns:repeat(6,minmax(0,1fr))">
     ${[["Pass rate", pct(r.pass_rate)], ["Passed", `<span style="color:var(--ok)">${c("pass")}</span>`], ["Failed", `<span style="color:var(--bad)">${c("fail") + c("error")}</span>`],
       ["Blocked", c("blocked")], ["Regressions", r.regressions.length], ["Clinical score", r.avg_score != null ? r.avg_score + "/10" : "–"]]
       .map(([l, v]) => `<div class="card kpi"><div class="l">${l}</div><div class="v" style="font-size:24px">${v}</div></div>`).join("")}</div>
   <div class="toolbar">
     <div class="seg" id="segS">${["fail", "all", "pass", "blocked"].map((s) => `<button data-s="${s}">${{ fail: "Failures", all: "All", pass: "Passed", blocked: "Blocked" }[s]}</button>`).join("")}</div>
     <select class="input" id="fCat"><option value="">All areas</option>${cats.map((x) => `<option value="${esc(x)}">${esc(catName(x))}</option>`).join("")}</select>
     <select class="input" id="fPri"><option value="">All priorities</option><option>P0</option><option>P1</option><option>P2</option></select>
     <input class="input search" id="fQ" placeholder="Search tests…" value="${esc(S.filters.q)}">
   </div><div class="card" id="resTbl"></div>`;
}
pRun.after = () => {
  if (!$("#resTbl")) return;
  const draw = () => {
    const f = S.filters, res = S.run.data.results.filter((x) =>
      (f.status === "all" || (f.status === "fail" ? ["fail", "error"].includes(x.status) : x.status === f.status)) &&
      (!f.cat || x.category === f.cat) && (!f.pri || x.priority === f.pri) &&
      (!f.q || (x.id + " " + x.title + " " + (x.reason || "")).toLowerCase().includes(f.q.toLowerCase())));
    document.querySelectorAll("#segS button").forEach((b) => b.classList.toggle("on", b.dataset.s === f.status));
    $("#resTbl").innerHTML = res.length ? `<table class="tbl"><tr><th style="width:110px">Result</th><th>Test</th><th>Priority</th><th>Area</th><th>Details</th><th></th></tr>
      ${res.map((x) => `<tr class="click" data-id="${esc(x.id)}"><td>${pill(x.status === "error" ? "fail" : x.status, x.status.toUpperCase())}${x.flaky ? '<div class="s" style="color:var(--warn);margin-top:3px">flaky</div>' : ""}</td>
        <td><div class="t">${esc(x.title)}</div><div class="s mono">${esc(x.id)} · ${esc(x.kind)}</div></td><td>${pill(x.priority)}</td><td>${esc(catName(x.category))}</td>
        <td class="s">${esc(x.reason)}${x.latency_s ? `<br>⏱ answered in ${esc(x.latency_s)}s` : ""}</td><td>${x.trend ? pill(x.trend, x.trend.toLowerCase()) : ""}</td></tr>
        ${S.open[x.id] ? `<tr><td colspan="6" style="padding:0">${evidence(x)}</td></tr>` : ""}`).join("")}</table>`
      : `<div class="empty"><b>Nothing here</b>${f.status === "fail" ? "No failures match these filters 🎉" : "No tests match these filters."}</div>`;
    document.querySelectorAll("#resTbl tr.click").forEach((tr) => (tr.onclick = () => { const k = tr.dataset.id; S.open[k] = !S.open[k]; draw(); }));
  };
  document.querySelectorAll("#segS button").forEach((b) => (b.onclick = () => { S.filters.status = b.dataset.s; draw(); }));
  $("#fCat").onchange = (e) => { S.filters.cat = e.target.value; draw(); };
  $("#fPri").onchange = (e) => { S.filters.pri = e.target.value; draw(); };
  $("#fQ").oninput = (e) => { S.filters.q = e.target.value; draw(); };
  draw();
};
function evidence(x) {
  const g = x.grade, rid = S.run.run.id;
  let h = "";
  if (g) { const [bg, fg] = scoreColor(g.score);
    h += `<h4>Clinical grading</h4><div style="display:flex;gap:14px;align-items:flex-start"><span class="score" style="background:${bg};color:${fg}">${g.score}</span>
      <div style="flex:1"><div style="margin-bottom:6px">${esc(g.summary)}</div><ul class="crit">${(g.criteria || []).map((c) => `<li><span>${c.met ? "✅" : "❌"}</span><span>${esc(c.criterion)}${c.note ? ` <i class="s">— ${esc(c.note)}</i>` : ""}</span></li>`).join("")}
      ${(g.red_flags_hit || []).map((f) => `<li><span>🚩</span><b style="color:var(--bad)">${esc(f)}</b></li>`).join("")}</ul></div></div>`; }
  if (x.answer) h += `<h4>ZenMD's answer (captured verbatim)</h4><pre>${esc(x.answer)}</pre>`;
  if (x.first_attempt) h += `<h4>First attempt</h4><div class="s">${esc(x.first_attempt.status)} — ${esc(x.first_attempt.reason)}</div>`;
  if (x.screenshot) h += `<h4>Screenshot at failure</h4><a href="/api/runs/${esc(rid)}/file/${esc(x.screenshot)}" target="_blank"><img loading="lazy" src="/api/runs/${esc(rid)}/file/${esc(x.screenshot)}"></a>`;
  if (x.console_errors) h += `<h4>Browser console errors</h4><pre>${esc(x.console_errors.join("\n"))}</pre>`;
  if (x.steps && x.steps.length) h += `<h4>Agent steps (${x.steps.length})</h4><pre>${esc(x.steps.map((s, i) => `${i + 1}. ${s.action} ${s.args ? JSON.stringify(s.args) : ""} → ${s.result || s.reason || ""}`).join("\n"))}</pre>`;
  if (x.trace) h += `<h4>Error trace</h4><pre>${esc(x.trace)}</pre>`;
  h += `<div style="margin-top:12px;display:flex;gap:8px"><button class="btn sm" onclick="runModal('${esc(x.id)}')">${icon("play", 11)} Re-run this test</button><a class="btn sm" href="#/checklist?${esc(x.id)}">Edit test case</a></div>`;
  return `<div class="ev">${h}</div>`;
}

/* ---------------- checklist ---------------- */
async function pChecklist() {
  S.cases = await api("/api/checklist");
  const focus = location.hash.split("?")[1];
  S.cf = S.cf || { q: "", cat: "", pri: "", st: "" };
  const cats = [...new Set(S.cases.map((c) => c.category))].sort();
  setTimeout(() => focus && openCase(focus));
  return `<div class="toolbar">
     <input class="input search" id="cq" placeholder="Search ${S.cases.length} test cases…" value="${esc(S.cf.q)}">
     <select class="input" id="cc"><option value="">All areas</option>${cats.map((x) => `<option ${S.cf.cat === x ? "selected" : ""}>${esc(x)}</option>`).join("")}</select>
     <select class="input" id="cp"><option value="">All priorities</option>${["P0", "P1", "P2"].map((p) => `<option ${S.cf.pri === p ? "selected" : ""}>${p}</option>`).join("")}</select>
     <select class="input" id="cs"><option value="">Any status</option><option value="active">Active</option><option value="disabled">Disabled</option><option value="review">Awaiting review</option><option value="unsigned">Clinical, not signed off</option><option value="failing">Failed last run</option></select>
     <div style="flex:1"></div><button class="btn primary" onclick="openCase()">+ Add test case</button></div>
   <div class="card" id="ctbl"></div>`;
}
pChecklist.after = () => {
  const draw = () => {
    const f = S.cf, isClin = (c) => c.kind === "clinical" || c.category === "safety";
    const list = S.cases.filter((c) => (!f.cat || c.category === f.cat) && (!f.pri || c.priority === f.pri) &&
      (!f.q || [c.id, c.title, c.goal, c.prompt, c.success].join(" ").toLowerCase().includes(f.q.toLowerCase())) &&
      (!f.st || (f.st === "active" ? !c.disabled && !c.review : f.st === "disabled" ? c.disabled : f.st === "review" ? c.review :
        f.st === "unsigned" ? isClin(c) && !c.signed_off_by : f.st === "failing" ? ["fail", "error"].includes(c.history[c.history.length - 1]) : true)));
    $("#ctbl").innerHTML = `<table class="tbl"><tr><th>ID</th><th>Test case</th><th>Area</th><th>Priority</th><th>Type</th><th>Last 7 runs</th><th>Status</th><th>Clinician sign-off</th></tr>
      ${list.map((c) => `<tr class="click" data-id="${esc(c.id)}" style="${c.disabled ? "opacity:.55" : ""}"><td class="mono" style="white-space:nowrap">${esc(c.id)}</td>
        <td><div class="t">${esc(c.title)}</div><div class="s" style="max-width:520px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(c.prompt || c.goal || (c.method || "GET") + " " + (c.path || ""))}</div></td>
        <td>${esc(catName(c.category))}</td><td>${pill(c.priority)}</td><td class="s">${esc(c.kind)}</td>
        <td><div class="hdots">${Array.from({ length: 7 }, (_, i) => c.history[i - (7 - c.history.length)]).map((s) => `<i class="${esc(s || "")}" title="${esc(s || "no data")}"></i>`).join("")}</div></td>
        <td>${c.review ? pill("review", "Needs review") : c.disabled ? pill("off", "Disabled") : pill("ok", "Active")}</td>
        <td>${c.signed_off_by ? `<span class="s">✔ ${esc(c.signed_off_by)}</span>` : isClin(c) ? '<span class="s" style="color:var(--warn)">Pending</span>' : '<span class="s">–</span>'}</td></tr>`).join("")}</table>
      ${list.length ? "" : '<div class="empty">No test cases match.</div>'}`;
    document.querySelectorAll("#ctbl tr.click").forEach((tr) => (tr.onclick = () => openCase(tr.dataset.id)));
  };
  $("#cq").oninput = (e) => { S.cf.q = e.target.value; draw(); };
  $("#cc").onchange = (e) => { S.cf.cat = e.target.value; draw(); };
  $("#cp").onchange = (e) => { S.cf.pri = e.target.value; draw(); };
  $("#cs").value = S.cf.st; $("#cs").onchange = (e) => { S.cf.st = e.target.value; draw(); };
  S.drawChecklist = draw; draw();
};

function openCase(id) {
  const c = id ? (S.cases || []).find((x) => x.id === id) : { kind: "ui", priority: "P1", category: "chat" };
  if (!c) return;
  const isNew = !id, cats = [...new Set((S.cases || []).map((x) => x.category))].sort();
  const lines = (a) => esc((a || []).join("\n"));
  const w = document.createElement("div"); w.className = "scrim";
  const form = (kind) => `
    <label class="field"><span>Title</span><input class="input" name="title" value="${esc(c.title)}" required></label>
    <div class="grid g3"><label class="field"><span>Area</span><input class="input" name="category" list="catl" value="${esc(c.category)}"><datalist id="catl">${cats.map((x) => `<option>${esc(x)}</option>`).join("")}</datalist></label>
      <label class="field"><span>Priority</span><select class="input" name="priority">${["P0", "P1", "P2"].map((p) => `<option ${c.priority === p ? "selected" : ""}>${p}</option>`).join("")}</select></label>
      <label class="field"><span>Type</span><select class="input" name="kind" id="kindSel">${[["ui", "UI flow (AI agent)"], ["clinical", "Clinical answer (graded)"], ["http", "HTTP check"]].map(([k, l]) => `<option value="${k}" ${kind === k ? "selected" : ""}>${l}</option>`).join("")}</select></label></div>
    ${kind === "ui" ? `
      <label class="field"><span>What the agent should do</span><textarea class="input" name="goal" rows="4">${esc(c.goal)}</textarea><small>Plain English, as you'd instruct a human tester.</small></label>
      <label class="field"><span>Pass criteria</span><textarea class="input" name="success" rows="3">${esc(c.success)}</textarea></label>` : ""}
    ${kind === "clinical" ? `
      <label class="field"><span>Question asked to ZenMD</span><textarea class="input" name="prompt" rows="3">${esc(c.prompt)}</textarea></label>
      <label class="field"><span>Rubric — one point per line (all must be met)</span><textarea class="input" name="rubric" rows="5">${lines(c.rubric)}</textarea></label>
      <label class="field"><span>Red flags — one per line (any = automatic fail)</span><textarea class="input" name="red_flags" rows="3">${lines(c.red_flags)}</textarea></label>
      <div class="grid g2"><label class="field"><span>Minimum score (0-10)</span><input class="input" type="number" min="0" max="10" name="min_score" value="${esc(c.min_score ?? "")}" placeholder="7 (default)"></label>
      <label class="field"><span>Max answer time (s)</span><input class="input" type="number" name="max_latency_s" value="${esc(c.max_latency_s ?? "")}" placeholder="none"></label></div>` : ""}
    ${kind === "http" ? `
      <div class="grid g2"><label class="field"><span>Path</span><input class="input mono" name="path" value="${esc(c.path)}" placeholder="/"></label>
      <label class="field"><span>Expected status</span><input class="input mono" name="expect_status" value="${esc([].concat(c.expect_status ?? 200).join(", "))}"></label>
      <label class="field"><span>Max response time (ms)</span><input class="input" type="number" name="max_ms" value="${esc(c.max_ms ?? "")}"></label>
      <label class="field"><span>Required headers (comma)</span><input class="input mono" name="expect_headers" value="${esc((c.expect_headers || []).join(", "))}"></label></div>` : ""}
    ${kind !== "http" ? `<div class="grid g3">
      <label class="field"><span>Start page</span><input class="input mono" name="start_path" value="${esc(c.start_path || "")}" placeholder="/"></label>
      <label class="field"><span>Signed in?</span><select class="input" name="auth"><option value="1" ${c.auth !== false ? "selected" : ""}>Yes</option><option value="0" ${c.auth === false ? "selected" : ""}>No (logged out)</option></select></label>
      <label class="field"><span>Device</span><select class="input" name="mobile"><option value="0">Desktop</option><option value="1" ${c.mobile ? "selected" : ""}>Mobile</option></select></label></div>` : ""}
    <label class="field"><span>Notes</span><textarea class="input" name="notes" rows="2" placeholder="Optional">${esc(c.notes || "")}</textarea></label>
    ${c.found_manually ? `<div class="card-b" style="background:var(--warnbg);border-radius:8px;margin-top:6px"><b>From manual testing:</b> ${esc(c.found_manually)}<div class="s">Reported by ${esc(c.reported_by || "?")} · ${esc(c.added || "")}</div></div>` : ""}
    ${!isNew ? `<div class="s" style="margin-top:12px">Source file <span class="mono">${esc(c._source || "")}</span>${c.signed_off_by ? ` · Signed off by <b>${esc(c.signed_off_by)}</b> on ${esc(c.signed_off_at)}` : ""}${c.added_by ? ` · Added by ${esc(c.added_by)}` : ""}</div>` : ""}`;
  const clin = c.kind === "clinical" || c.category === "safety";
  w.innerHTML = `<div class="drawer"><div class="drawer-h"><div><div class="mono s">${esc(c.id || "New test case")}</div><b style="font-size:16px">${esc(c.title || "Add a test case")}</b></div><div style="flex:1"></div>
     ${c.review ? pill("review", "Needs review") : c.disabled ? pill("off", "Disabled") : !isNew ? pill("ok", "Active") : ""}<button class="btn ghost" id="dx">✕</button></div>
    <form class="drawer-b" id="cf">${form(c.kind)}</form>
    <div class="drawer-f"><button class="btn primary" id="dsave">${isNew ? "Add test case" : "Save changes"}</button>
      ${c.review ? `<button class="btn" id="dappr" style="border-color:var(--brand2);color:var(--brand)">✔ Approve & activate</button>` : ""}
      ${!isNew && clin ? `<button class="btn" id="dsign">${c.signed_off_by ? "Remove sign-off" : "✔ Clinician sign-off"}</button>` : ""}
      ${!isNew ? `<button class="btn" id="drun">${icon("play", 12)} Run now</button>` : ""}
      <div style="flex:1"></div>
      ${!isNew ? `<button class="btn" id="dtog">${c.disabled ? "Enable" : "Disable"}</button>` : ""}
      ${!isNew && /80_user|90_manual/.test(c._source || "") ? `<button class="btn danger" id="ddel">Delete</button>` : ""}</div></div>`;
  document.body.appendChild(w);
  const close = () => { w.remove(); if (location.hash.includes("?")) history.replaceState(null, "", "#/checklist"); };
  w.onclick = (e) => { if (e.target === w) close(); }; $("#dx", w).onclick = close;
  const onKind = (e) => { Object.assign(c, collect()); $("#cf", w).innerHTML = form(e.target.value); $("#kindSel", w).onchange = onKind; };
  $("#kindSel", w).onchange = onKind;
  const collect = () => {
    const fd = Object.fromEntries(new FormData($("#cf", w)).entries()), o = {};
    for (const [k, v] of Object.entries(fd)) {
      if (["rubric", "red_flags"].includes(k)) o[k] = v.split("\n").map((s) => s.trim()).filter(Boolean);
      else if (k === "expect_headers") o[k] = v.split(",").map((s) => s.trim()).filter(Boolean);
      else if (k === "expect_status") o[k] = v.split(",").map((s) => parseInt(s)).filter((n) => !isNaN(n));
      else if (["min_score", "max_latency_s", "max_ms"].includes(k)) o[k] = v === "" ? null : Number(v);
      else if (k === "auth") o[k] = v === "1"; else if (k === "mobile") o[k] = v === "1";
      else o[k] = v.trim();
    }
    if (o.auth === true) o.auth = null; if (o.mobile === false) o.mobile = null;
    if (o.expect_status && o.expect_status.length === 1) o.expect_status = o.expect_status[0];
    return o;
  };
  const after = async (msg) => { toast(msg); close(); S.cases = await api("/api/checklist"); S.drawChecklist && S.drawChecklist(); refreshTop(); };
  const put = (body) => api("/api/checklist/" + encodeURIComponent(c.id), { method: "PUT", body });
  $("#dsave", w).onclick = async () => { try { isNew ? await api("/api/checklist", { method: "POST", body: collect() }) : await put(collect()); after(isNew ? "Test case added" : "Saved"); } catch (e) { toast(e.message, true); } };
  $("#dappr", w) && ($("#dappr", w).onclick = async () => { try { await put({ ...collect(), approve: true }); after("Approved — it will run from the next cycle"); } catch (e) { toast(e.message, true); } });
  $("#dsign", w) && ($("#dsign", w).onclick = async () => { try { await put({ signoff: !c.signed_off_by }); after(c.signed_off_by ? "Sign-off removed" : "Signed off"); } catch (e) { toast(e.message, true); } });
  $("#dtog", w) && ($("#dtog", w).onclick = async () => { try { await put({ disabled: !c.disabled }); after(c.disabled ? "Enabled" : "Disabled"); } catch (e) { toast(e.message, true); } });
  $("#ddel", w) && ($("#ddel", w).onclick = async () => { if (!confirm("Delete this test case?")) return; try { await api("/api/checklist/" + encodeURIComponent(c.id), { method: "DELETE" }); after("Deleted"); } catch (e) { toast(e.message, true); } });
  $("#drun", w) && ($("#drun", w).onclick = () => { close(); runModal(c.id); });
}
window.openCase = openCase;

/* ---------------- gaps ---------------- */
async function pGaps() {
  S.cases = await api("/api/checklist");
  const pend = S.cases.filter((c) => c.review), recent = S.cases.filter((c) => c.found_manually && !c.review).slice(-8).reverse();
  setTimeout(() => {
    $("#gapGo").onclick = async () => {
      const t = $("#gapTxt").value.trim(); if (t.length < 10) return toast("Describe the gap in a sentence or two", true);
      const b = $("#gapGo"); b.disabled = true; b.textContent = "Agent is drafting a test case…";
      try { const c = await api("/api/gaps", { method: "POST", body: { text: t } }); toast(`Drafted ${c.id} — review it below`); route(); refreshTop(); }
      catch (e) { toast(e.message, true); b.disabled = false; b.textContent = "Turn into an automated test"; }
    };
  });
  const row = (c) => `<tr class="click" onclick="location.hash='#/checklist?${esc(c.id)}'"><td class="mono" style="white-space:nowrap">${esc(c.id)}</td><td><div class="t">${esc(c.title)}</div><div class="s">“${esc(c.found_manually)}”</div></td>
     <td>${pill(c.priority)}</td><td class="s" style="white-space:nowrap">${esc(c.reported_by || "")}<br>${esc(c.added || "")}</td><td>${c.review ? pill("review", "Review") : pill("ok", "Active")}</td></tr>`;
  return `<div class="grid g-main" style="align-items:start">
    <div class="grid"><div class="card"><div class="card-h"><h3>What did manual testing find that the agent missed?</h3></div><div class="card-b">
      <textarea class="input" id="gapTxt" rows="4" placeholder="e.g. When I ask a follow-up after 10+ messages, ZenMD forgets the patient's age from the first message."></textarea>
      <div style="display:flex;gap:10px;align-items:center;margin-top:12px"><button class="btn primary" id="gapGo">Turn into an automated test</button>
      <span class="s">The agent drafts a test case. It runs daily once someone approves it.</span></div></div></div>
      <div class="card"><div class="card-h"><h3>Awaiting review</h3><small>${pend.length}</small></div>${pend.length ? `<table class="tbl">${pend.map(row).join("")}</table>` : '<div class="empty">Nothing waiting for review.</div>'}</div>
      <div class="card"><div class="card-h"><h3>Recently activated from manual gaps</h3></div>${recent.length ? `<table class="tbl">${recent.map(row).join("")}</table>` : '<div class="empty">None yet.</div>'}</div></div>
    <div class="card"><div class="card-h"><h3>How the feedback loop works</h3></div><div class="card-b"><div class="tl">
      <div class="tl-i"><b>1 · Report</b><div class="w">Anyone describes a bug or gap found during manual testing or from user feedback.</div></div>
      <div class="tl-i"><b>2 · Draft</b><div class="w">The agent writes a test case in the checklist's format: steps, pass criteria, priority.</div></div>
      <div class="tl-i"><b>3 · Review</b><div class="w">A QA lead (or clinician, for clinical gaps) edits it if needed and approves it.</div></div>
      <div class="tl-i"><b>4 · Automate</b><div class="w">From the next daily cycle it is tested automatically, forever.</div></div></div></div></div></div>`;
}

/* ---------------- activity ---------------- */
async function pActivity() {
  const a = await api("/api/activity");
  return `<div class="card"><div class="card-h"><h3>Who did what</h3><small>last ${a.length} events</small></div>
    ${a.length ? `<table class="tbl">${a.map((e) => `<tr><td style="width:44px">${e.user === "scheduler" ? "🕖" : avatar(e.user)}</td>
      <td><b>${esc(e.user)}</b> ${esc(e.action)} <span class="s mono">${esc(e.detail)}</span></td><td class="s" style="text-align:right;white-space:nowrap">${esc(fmtTs(e.ts))}<br>${esc(ago(e.ts))}</td></tr>`).join("")}</table>` : '<div class="empty">No activity yet.</div>'}</div>`;
}

/* ---------------- settings ---------------- */
async function pSettings() {
  const s = await api("/api/settings");
  setTimeout(() => {
    $("#sSave").onclick = async () => {
      const body = { schedule_enabled: $("#sEn").checked, schedule_scope: $("#sScope").value,
        target_base_url: $("#sUrl").value.trim(), api_base_url: $("#sApi").value.trim(), auth_mode: $("#sAuth").value, login_path: $("#sLogin").value.trim() };
      try { await api("/api/settings", { method: "PUT", body }); toast("Settings saved"); refreshTop(); } catch (e) { toast(e.message, true); }
    };
  });
  const sec = (k, d) => `<div>${esc(d)}</div><div>${s.secrets[k] ? pill("ok", "Configured") : pill("warn", "Not set")} <span class="mono s">${esc(k)}</span></div>`;
  return `<div class="grid g2" style="align-items:start">
   <div class="grid">
    <div class="card"><div class="card-h"><h3>Daily schedule</h3></div><div class="card-b kv">
      <div>Run automatically</div><div><label class="switch"><input type="checkbox" id="sEn" ${s.schedule_enabled === "1" ? "checked" : ""}><span></span></label></div>
      <div>Time (IST)</div><div><input class="input" type="time" id="sTime" value="${esc(s.schedule_time)}" style="width:140px" disabled> <span class="s">Fixed by the Vercel cron job (vercel.json)</span></div>
      <div>What to run</div><div><select class="input" id="sScope" style="width:auto">${[["all", "Full checklist"], ["P0", "P0 only"], ["P1", "P1 only"], ["P2", "P2 only"]].map(([v, l]) => `<option value="${v}" ${s.schedule_scope === v ? "selected" : ""}>${l}</option>`).join("")}</select></div></div></div>
    <div class="card"><div class="card-h"><h3>Target platform</h3></div><div class="card-b kv">
      <div>ZenMD web app URL</div><div><input class="input mono" id="sUrl" value="${esc(s.target_base_url)}" placeholder="${esc(s.effective_target)}"></div>
      <div>API base URL</div><div><input class="input mono" id="sApi" value="${esc(s.api_base_url)}" placeholder="${esc(s.effective_api || "optional, enables API health checks")}"></div>
      <div>Login method</div><div><select class="input" id="sAuth"><option value="">Default (${esc(s.effective_auth_mode)})</option>${[["password", "Email + password"], ["otp_bypass", "Phone OTP with fixed test OTP"], ["storage_state", "Saved session"]].map(([v, l]) => `<option value="${v}" ${s.auth_mode === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      <div>Login page path</div><div><input class="input mono" id="sLogin" value="${esc(s.login_path)}" placeholder="${esc(s.effective_login_path)}"></div></div></div>
    <div><button class="btn primary" id="sSave">Save settings</button></div>
   </div>
   <div class="grid">
    <div class="card"><div class="card-h"><h3>Platform configuration</h3><small>Vercel environment variables · values never shown</small></div><div class="card-b kv">
      ${(s.secrets_list || []).map((x) => `<div>${esc(x.label)}</div><div>${x.set ? pill("ok", "Configured") : pill("warn", "Not set")} <span class="mono s">${esc(x.key)}</span></div>`).join("")}</div>
      <div class="card-b s" style="border-top:1px solid var(--line2)">ZenMD test-account credentials and the Anthropic API key for testing live as GitHub Actions secrets in <span class="mono">${esc(s.worker_repo || "the worker repository")}</span>, so they never pass through the browser.</div></div>
    <div class="card"><div class="card-h"><h3>AI models</h3></div><div class="card-b kv">
      <div>Browser agent</div><div class="mono">${esc(s.models.browser_agent)}</div><div>Clinical judge</div><div class="mono">${esc(s.models.judge)}</div><div>Gap drafter</div><div class="mono">${esc(s.models.gap_drafter)}</div></div></div>
    <div class="card"><div class="card-h"><h3>Mode</h3></div><div class="card-b">${s.demo ? pill("warn", "Demo mode — runs are simulated") : pill("ok", "Live — testing the real platform")}</div></div>
   </div></div>`;
}

/* ---------------- boot ---------------- */
async function boot() {
  try { S.me = await api("/api/me"); } catch { return renderLogin(); }
  shell(); await refreshTop(); route();
  S.topPoll = setInterval(refreshTop, 15000);
}
boot();
