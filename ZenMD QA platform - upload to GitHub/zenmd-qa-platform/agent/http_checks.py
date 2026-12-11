"""Fast deterministic HTTP checks (availability, latency, security headers)."""
from __future__ import annotations

import time

import httpx


def run_http(case: dict, cfg: dict) -> dict:
    base = cfg["target"]["api_base_url"] if case.get("base") == "api" else cfg["target"]["base_url"]
    if not base:
        return {"status": "skipped", "reason": "api_base_url not configured"}
    url = base.rstrip("/") + "/" + case.get("path", "").lstrip("/")
    expect = case.get("expect_status", 200)
    expect = expect if isinstance(expect, list) else [expect]
    problems = []
    try:
        t0 = time.time()
        r = httpx.request(case.get("method", "GET"), url, timeout=30, follow_redirects=case.get("follow_redirects", True))
        ms = int((time.time() - t0) * 1000)
    except Exception as e:
        return {"status": "fail", "reason": f"Request failed: {type(e).__name__}: {e}"}
    if r.status_code not in expect:
        problems.append(f"status {r.status_code}, expected {expect}")
    if case.get("max_ms") and ms > case["max_ms"]:
        problems.append(f"took {ms} ms (limit {case['max_ms']} ms)")
    for h in case.get("expect_headers", []):
        if h.lower() not in {k.lower() for k in r.headers}:
            problems.append(f"missing header {h}")
    for h in case.get("forbid_headers", []):
        if h.lower() in {k.lower() for k in r.headers}:
            problems.append(f"leaks header {h}: {r.headers.get(h)}")
    if case.get("expect_text") and case["expect_text"].lower() not in r.text.lower():
        problems.append(f"body missing '{case['expect_text']}'")
    if case.get("expect_https_redirect") and not str(r.url).startswith("https://"):
        problems.append(f"final URL not HTTPS: {r.url}")
    return {"status": "fail" if problems else "pass",
            "reason": "; ".join(problems) or f"HTTP {r.status_code} in {ms} ms",
            "latency_ms": ms}
