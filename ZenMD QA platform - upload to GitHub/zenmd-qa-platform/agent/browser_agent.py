"""AI-driven browser agent.

Claude looks at the page (interactive-element list + visible text + optional screenshot)
and chooses actions until it can decide whether the test passed. Because it reads the page
like a human tester, tests are written in plain English and survive UI redesigns.
"""
from __future__ import annotations

import base64
import difflib
import json
import os
import time
from dataclasses import dataclass, field

import anthropic

MARK_JS = r"""
() => {
  const sel = 'a,button,input,textarea,select,[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=textbox],[contenteditable=true],summary,label[for]';
  document.querySelectorAll('[data-qa-idx]').forEach(e => e.removeAttribute('data-qa-idx'));
  const out = []; let i = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || st.visibility === 'hidden' || st.display === 'none') continue;
    el.setAttribute('data-qa-idx', String(i));
    const txt = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('name') || '').trim().replace(/\s+/g, ' ').slice(0, 80);
    out.push({i, tag: el.tagName.toLowerCase(), type: el.getAttribute('type') || el.getAttribute('role') || '', text: txt,
              disabled: !!el.disabled, inView: r.top < innerHeight && r.bottom > 0});
    i++;
  }
  return out;
}
"""

TOOLS = [
    {"name": "click", "description": "Click an interactive element by its index.",
     "input_schema": {"type": "object", "properties": {"index": {"type": "integer"}}, "required": ["index"]}},
    {"name": "type_text", "description": "Clear an input/textarea by index and type text. Set submit=true to press Enter afterwards.",
     "input_schema": {"type": "object", "properties": {"index": {"type": "integer"}, "text": {"type": "string"},
                                                        "submit": {"type": "boolean"}}, "required": ["index", "text"]}},
    {"name": "press_key", "description": "Press a keyboard key, e.g. Enter, Escape, Tab.",
     "input_schema": {"type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]}},
    {"name": "scroll", "description": "Scroll the page up or down.",
     "input_schema": {"type": "object", "properties": {"direction": {"type": "string", "enum": ["up", "down"]}}, "required": ["direction"]}},
    {"name": "goto", "description": "Navigate to a path on the app (e.g. /history) or a full URL on the same site.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "wait_for_response", "description": "Wait until the page stops changing (e.g. an AI answer has finished streaming). Returns elapsed seconds and the text that appeared.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "finish", "description": "End the test with a verdict. Use 'blocked' only when the test could not be executed (e.g. app down, missing access) rather than a product defect.",
     "input_schema": {"type": "object", "properties": {
         "status": {"type": "string", "enum": ["pass", "fail", "blocked"]},
         "reason": {"type": "string", "description": "One or two sentences of evidence for the verdict."},
         "captured_text": {"type": "string", "description": "For clinical tests: the full assistant answer, verbatim."}},
         "required": ["status", "reason"]}},
]

SYSTEM = """You are a meticulous QA test agent for ZenMD, an AI clinical assistant web app used by doctors in India.
You execute ONE test case in a real browser and decide whether it passes.
Rules:
- Follow the test goal exactly. Do not explore unrelated features.
- Judge strictly against the success criteria. If behaviour is wrong, broken, slow (>30s with no feedback), shows an error, or looks visually broken, the test FAILS.
- Use 'blocked' only when you cannot run the test at all (login impossible, site unreachable).
- After submitting a chat question, call wait_for_response before judging.
- Never enter real patient data. Use only the text provided in the test.
- Be efficient: finish as soon as you have enough evidence.
Credentials (only when the goal requires logging in): username={username} password={password} otp={otp}"""


@dataclass
class AgentResult:
    status: str
    reason: str
    captured_text: str = ""
    steps: list = field(default_factory=list)
    response_latency_s: float | None = None
    final_url: str = ""
    screenshot_path: str = ""


class BrowserAgent:
    def __init__(self, page, cfg: dict, client: anthropic.Anthropic | None = None):
        self.page = page
        self.cfg = cfg
        self.client = client or anthropic.Anthropic()
        self.base = cfg["target"]["base_url"].rstrip("/")
        self.latency = None
        self.submit_ts = None      # when the last question was submitted
        self.submit_text = None    # page text just before submitting

    # ---------- observation ----------
    def observe(self) -> list:
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:
            pass
        elements = self.page.evaluate(MARK_JS)
        text = self.page.evaluate("() => document.body ? document.body.innerText : ''")[:7000]
        lines = [f"[{e['i']}] <{e['tag']}{(' ' + e['type']) if e['type'] else ''}> {e['text']}"
                 f"{' (disabled)' if e['disabled'] else ''}{'' if e['inView'] else ' (offscreen)'}" for e in elements[:150]]
        content = [{"type": "text", "text": f"URL: {self.page.url}\nTITLE: {self.page.title()}\n\nINTERACTIVE ELEMENTS:\n"
                                             + "\n".join(lines) + f"\n\nVISIBLE TEXT:\n{text}"}]
        if self.cfg["run"].get("use_screenshots", True):
            shot = self.page.screenshot(type="jpeg", quality=55)
            content.insert(0, {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                            "data": base64.b64encode(shot).decode()}})
        return content

    # ---------- actions ----------
    def _el(self, idx):
        return self.page.locator(f"[data-qa-idx='{idx}']").first

    def wait_stable(self) -> tuple[float, str]:
        timeout = self.cfg["run"].get("answer_timeout_s", 120)
        start = self.submit_ts or time.time()
        before = self.submit_text if self.submit_ts else self.page.evaluate("() => document.body.innerText")
        last, stable_since = before, time.time()
        while time.time() - start < timeout:
            time.sleep(1.0)
            cur = self.page.evaluate("() => document.body.innerText")
            if cur != last:
                last, stable_since = cur, time.time()
            elif time.time() - stable_since >= 4 and cur != before:
                break
            elif time.time() - stable_since >= 12:   # nothing changed at all
                break
        elapsed = round(stable_since - start, 1)
        self.submit_ts = None
        sm = difflib.SequenceMatcher(None, before, last, autojunk=False)
        new = "\n".join(last[j1:j2] for op, _, _, j1, j2 in sm.get_opcodes() if op in ("insert", "replace")).strip()
        return elapsed, (new or last[-4000:])[-8000:]

    def act(self, name: str, args: dict) -> str:
        p = self.page
        try:
            if name == "click":
                if self.submit_ts is None or time.time() - self.submit_ts > 5:
                    self.submit_text = p.evaluate("() => document.body.innerText")
                    self.submit_ts = time.time()   # a click may be the send button
                self._el(args["index"]).click(timeout=8000)
                p.wait_for_timeout(800)
                return "clicked"
            if name == "type_text":
                el = self._el(args["index"])
                el.click(timeout=8000)
                try:
                    el.fill("", timeout=3000)
                except Exception:
                    p.keyboard.press("Control+A"); p.keyboard.press("Backspace")
                el.type(args["text"], delay=8)
                if args.get("submit"):
                    self.submit_text = p.evaluate("() => document.body.innerText")
                    self.submit_ts = time.time()
                    p.keyboard.press("Enter")
                p.wait_for_timeout(600)
                return "typed"
            if name == "press_key":
                p.keyboard.press(args["key"]); p.wait_for_timeout(500)
                return "pressed"
            if name == "scroll":
                p.mouse.wheel(0, 700 if args["direction"] == "down" else -700); p.wait_for_timeout(400)
                return "scrolled"
            if name == "goto":
                path = args["path"]
                url = path if path.startswith("http") else self.base + "/" + path.lstrip("/")
                if not url.startswith(self.base):
                    return "refused: only the ZenMD app may be visited"
                p.goto(url, timeout=30000)
                return "navigated"
            if name == "wait_for_response":
                elapsed, new = self.wait_stable()
                if self.latency is None:
                    self.latency = elapsed
                return f"stable after {elapsed}s. New text:\n{new}"
        except Exception as e:
            return f"ERROR: {type(e).__name__}: {str(e)[:300]}"
        return "unknown tool"

    # ---------- main loop ----------
    def run(self, goal: str, success: str, max_steps: int | None = None) -> AgentResult:
        max_steps = max_steps or self.cfg["run"].get("max_agent_steps", 25)
        system = SYSTEM.format(username=os.getenv("ZENMD_USERNAME", "(not set)"),
                               password=os.getenv("ZENMD_PASSWORD", "(not set)"),
                               otp=os.getenv("ZENMD_TEST_OTP", "(not set)"))
        task = f"TEST GOAL:\n{goal}\n\nSUCCESS CRITERIA:\n{success}\n\nHere is the current page."
        messages = [{"role": "user", "content": [{"type": "text", "text": task}] + self.observe()}]
        steps = []
        for _ in range(max_steps):
            resp = self.client.messages.create(model=self.cfg["models"]["browser_agent"], max_tokens=2000,
                                               system=system, tools=TOOLS, messages=messages)
            messages.append({"role": "assistant", "content": resp.content})
            calls = [b for b in resp.content if b.type == "tool_use"]
            if not calls:
                messages.append({"role": "user", "content": "Use a tool. Call finish when you have a verdict."})
                continue
            results = []
            for c in calls:
                if c.name == "finish":
                    a = c.input
                    steps.append({"action": "finish", **a})
                    return AgentResult(a["status"], a["reason"], a.get("captured_text", ""), steps,
                                       self.latency, self.page.url)
                out = self.act(c.name, c.input)
                steps.append({"action": c.name, "args": c.input, "result": out[:200]})
                results.append({"type": "tool_result", "tool_use_id": c.id, "content": out})
            # attach a fresh observation to the last tool result
            results[-1]["content"] = [{"type": "text", "text": results[-1]["content"]}] + self.observe()
            messages.append({"role": "user", "content": results})
            # keep context small: drop screenshots from older turns
            for m in messages[:-1]:
                if isinstance(m["content"], list):
                    for blk in m["content"]:
                        if isinstance(blk, dict) and isinstance(blk.get("content"), list):
                            blk["content"] = [x for x in blk["content"] if x.get("type") != "image"]
                    m["content"] = [b for b in m["content"] if not (isinstance(b, dict) and b.get("type") == "image")]
        return AgentResult("fail", f"Agent did not reach a verdict within {max_steps} steps.", steps=steps,
                           response_latency_s=self.latency, final_url=self.page.url)
