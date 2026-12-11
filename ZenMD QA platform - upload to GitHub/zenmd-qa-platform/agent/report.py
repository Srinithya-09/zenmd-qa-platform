"""Builds report.html, summary.md and history.jsonl, and compares against the previous run."""
from __future__ import annotations

import glob
import html
import json
from collections import Counter, defaultdict
from pathlib import Path

from jinja2 import Template

from agent.paths import RESULTS_DIR


def _previous(run_id: str) -> dict | None:
    prev = sorted(p for p in glob.glob(str(RESULTS_DIR / "*" / "results.json")) if run_id not in p)
    return json.load(open(prev[-1])) if prev else None


def write_reports(run: dict, out_dir: Path, cfg: dict) -> dict:
    res = run["results"]
    counts = Counter(r["status"] for r in res)
    executed = [r for r in res if r["status"] in ("pass", "fail", "error")]
    pass_rate = counts["pass"] / len(executed) if executed else 0
    p0_failed = [r for r in res if r["priority"] == "P0" and r["status"] in ("fail", "error")]

    prev = _previous(run["run_id"])
    prev_map = {r["id"]: r["status"] for r in prev["results"]} if prev else {}
    for r in res:
        p = prev_map.get(r["id"])
        r["trend"] = ("NEW" if p is None else
                      "REGRESSION" if p == "pass" and r["status"] in ("fail", "error") else
                      "FIXED" if p in ("fail", "error") and r["status"] == "pass" else "")
    regressions = [r for r in res if r["trend"] == "REGRESSION"]
    fixed = [r for r in res if r["trend"] == "FIXED"]

    by_cat = defaultdict(Counter)
    for r in res:
        by_cat[r["category"]][r["status"]] += 1

    clinical = [r for r in res if r["kind"] == "clinical" and r.get("grade")]
    avg_score = round(sum(r["grade"]["score"] for r in clinical) / len(clinical), 1) if clinical else None

    headline = (f"ZenMD test run {run['run_id']}: {counts['pass']}/{len(executed)} passed ({pass_rate:.0%})"
                f" | P0 failures: {len(p0_failed)} | regressions: {len(regressions)}"
                + (f" | blocked: {counts['blocked']}" if counts["blocked"] else "")
                + (f" | avg clinical score: {avg_score}/10" if avg_score is not None else ""))
    summary = {"run_id": run["run_id"], "headline": headline, "pass_rate": round(pass_rate, 3),
               "counts": dict(counts), "p0_failed": [r["id"] for r in p0_failed],
               "regressions": [r["id"] for r in regressions], "fixed": [r["id"] for r in fixed],
               "avg_clinical_score": avg_score, "total": len(res),
               "alert": bool(p0_failed) or pass_rate < cfg["thresholds"]["overall_pass_rate_alert"]}

    with open(RESULTS_DIR / "history.jsonl", "a") as f:
        f.write(json.dumps({k: summary[k] for k in ("run_id", "pass_rate", "counts", "avg_clinical_score",
                                                     "p0_failed", "regressions")}) + "\n")

    # ---- markdown
    md = [f"# {headline}", "", f"Target: {run['target']} ({run['environment']}) · Duration {run['duration_min']} min · Login: {run['login']}", ""]
    if p0_failed:
        md += ["## 🔴 P0 failures"] + [f"- **{r['id']}** {r['title']} — {r['reason']}" for r in p0_failed] + [""]
    if regressions:
        md += ["## ⚠️ Regressions (passed last run)"] + [f"- **{r['id']}** {r['title']} — {r['reason']}" for r in regressions] + [""]
    if fixed:
        md += ["## ✅ Fixed since last run"] + [f"- {r['id']} {r['title']}" for r in fixed] + [""]
    md += ["## By category", "| Category | Pass | Fail | Error | Blocked |", "|---|---|---|---|---|"]
    md += [f"| {c} | {v['pass']} | {v['fail']} | {v['error']} | {v['blocked']} |" for c, v in sorted(by_cat.items())]
    md += ["", "## All failures"] + [f"- [{r['priority']}] **{r['id']}** {r['title']} — {r['reason']}"
                                      for r in res if r["status"] in ("fail", "error")]
    (out_dir / "summary.md").write_text("\n".join(md))

    # ---- html
    history = [json.loads(l) for l in open(RESULTS_DIR / "history.jsonl")][-30:]
    (out_dir / "report.html").write_text(TEMPLATE.render(run=run, res=res, s=summary, by_cat=sorted(by_cat.items()),
                                                         history=history, esc=html.escape))
    return summary


TEMPLATE = Template(r"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>ZenMD Test Report {{ run.run_id }}</title>
<style>
:root{--ok:#1a7f37;--bad:#c62828;--warn:#b26a00;--mut:#667;--bd:#e3e5ea}
body{font:14px/1.45 -apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:#f7f8fa;color:#1d2330}
header{background:#14213d;color:#fff;padding:22px 32px}header h1{margin:0;font-size:20px}header p{margin:4px 0 0;opacity:.8}
main{padding:24px 32px;max-width:1300px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:22px}
.tile{background:#fff;border:1px solid var(--bd);border-radius:10px;padding:14px}.tile b{font-size:26px;display:block}
.tile span{color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.04em}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--bd);border-radius:10px;overflow:hidden;margin-bottom:22px}
th,td{padding:8px 10px;border-bottom:1px solid var(--bd);text-align:left;vertical-align:top}th{background:#eef0f4;font-size:12px;text-transform:uppercase}
.pill{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:600;color:#fff}
.pass{background:var(--ok)}.fail,.error{background:var(--bad)}.blocked,.skipped{background:#8a8f99}
.REGRESSION{color:var(--bad);font-weight:700}.FIXED{color:var(--ok);font-weight:700}.NEW{color:var(--mut)}
details summary{cursor:pointer;color:#2456c7}pre{white-space:pre-wrap;background:#f3f4f7;padding:8px;border-radius:6px;max-height:320px;overflow:auto}
.filters button{margin:0 6px 10px 0;padding:5px 12px;border:1px solid var(--bd);background:#fff;border-radius:16px;cursor:pointer}
.spark{display:flex;gap:3px;align-items:flex-end;height:50px}.spark div{width:14px;background:#4a6fd1;border-radius:2px 2px 0 0}
</style></head><body>
<header><h1>ZenMD automated test report — {{ run.run_id }}</h1>
<p>{{ run.target }} · {{ run.environment }} · {{ run.duration_min }} min · login: {{ run.login }}</p></header><main>
<div class="tiles">
<div class="tile"><span>Pass rate</span><b>{{ "%.0f"|format(s.pass_rate*100) }}%</b></div>
<div class="tile"><span>Passed</span><b style="color:var(--ok)">{{ s.counts.get('pass',0) }}</b></div>
<div class="tile"><span>Failed / error</span><b style="color:var(--bad)">{{ s.counts.get('fail',0)+s.counts.get('error',0) }}</b></div>
<div class="tile"><span>Blocked</span><b>{{ s.counts.get('blocked',0) }}</b></div>
<div class="tile"><span>P0 failures</span><b style="color:{{ 'var(--bad)' if s.p0_failed else 'var(--ok)' }}">{{ s.p0_failed|length }}</b></div>
<div class="tile"><span>Regressions</span><b>{{ s.regressions|length }}</b></div>
<div class="tile"><span>Avg clinical score</span><b>{{ s.avg_clinical_score if s.avg_clinical_score is not none else '–' }}</b></div>
</div>
{% if history|length > 1 %}<h3>Pass-rate trend (last {{ history|length }} runs)</h3>
<div class="spark">{% for h in history %}<div title="{{ h.run_id }}: {{ '%.0f'|format(h.pass_rate*100) }}%" style="height:{{ (h.pass_rate*50)|int + 2 }}px"></div>{% endfor %}</div><br>{% endif %}
<h3>By category</h3><table><tr><th>Category</th><th>Pass</th><th>Fail</th><th>Error</th><th>Blocked</th></tr>
{% for c,v in by_cat %}<tr><td>{{ c }}</td><td>{{ v['pass'] }}</td><td>{{ v['fail'] }}</td><td>{{ v['error'] }}</td><td>{{ v['blocked'] }}</td></tr>{% endfor %}</table>
<h3>All test cases</h3>
<div class="filters"><button onclick="f('')">All</button><button onclick="f('fail')">Failures</button><button onclick="f('pass')">Passed</button><button onclick="f('blocked')">Blocked</button></div>
<table id="t"><tr><th>ID</th><th>Pri</th><th>Category</th><th>Test</th><th>Result</th><th>Trend</th><th>Details</th></tr>
{% for r in res %}<tr data-s="{{ 'fail' if r.status=='error' else r.status }}"><td>{{ r.id }}</td><td>{{ r.priority }}</td><td>{{ r.category }}</td>
<td>{{ r.title }}{% if r.flaky %} <small style="color:var(--warn)">(flaky)</small>{% endif %}</td>
<td><span class="pill {{ r.status }}">{{ r.status|upper }}</span></td><td class="{{ r.trend }}">{{ r.trend }}</td>
<td>{{ r.reason }}{% if r.latency_s %}<br><small>response {{ r.latency_s }}s</small>{% endif %}
{% if r.answer or r.grade or r.steps or r.screenshot or r.console_errors %}<details><summary>evidence</summary>
{% if r.screenshot %}<p><a href="{{ r.screenshot }}">screenshot</a></p>{% endif %}
{% if r.grade %}<ul>{% for c in r.grade.criteria %}<li>{{ '✅' if c.met else '❌' }} {{ c.criterion }}{% if c.note %} — <i>{{ c.note }}</i>{% endif %}</li>{% endfor %}
{% for f in r.grade.red_flags_hit %}<li>🚩 {{ f }}</li>{% endfor %}</ul>{% endif %}
{% if r.answer %}<pre>{{ r.answer }}</pre>{% endif %}
{% if r.console_errors %}<pre>{{ r.console_errors|join('\n') }}</pre>{% endif %}
{% if r.steps %}<pre>{% for st in r.steps %}{{ loop.index }}. {{ st.action }} {{ st.args|default('') }} → {{ st.result|default(st.reason) }}
{% endfor %}</pre>{% endif %}</details>{% endif %}</td></tr>{% endfor %}</table>
</main><script>function f(s){document.querySelectorAll('#t tr[data-s]').forEach(r=>r.style.display=(!s||r.dataset.s===s)?'':'none')}</script></body></html>""",
                    autoescape=True)
