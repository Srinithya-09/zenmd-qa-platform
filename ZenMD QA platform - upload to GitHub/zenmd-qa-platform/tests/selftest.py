"""Offline self-test: runs the real runner + browser against tests/mock_app.html with a scripted fake Claude.
    python -m tests.selftest
"""
import http.server, os, re, sys, threading, types, functools, json
from pathlib import Path
import anthropic

HERE = Path(__file__).parent
_id = [0]

def blk(name, inp):
    _id[0] += 1
    return types.SimpleNamespace(type="tool_use", name=name, input=inp, id=f"t{_id[0]}")

class FakeMessages:
    def create(self, **kw):
        names = {t["name"] for t in kw.get("tools", [])}
        if "grade" in names:
            return types.SimpleNamespace(content=[blk("grade", {"score": 8, "criteria": [{"criterion": "4 g max", "met": True}], "red_flags_hit": [], "summary": "Correct (fake judge)."})])
        msgs = kw["messages"]; goal = msgs[0]["content"][0]["text"]
        last = msgs[-1]["content"]
        obs = " ".join(b.get("text", "") if isinstance(b, dict) else "" for b in (last if isinstance(last, list) else []))
        if isinstance(last, list) and last and last[0].get("type") == "tool_result":
            c = last[-1]["content"]; obs = " ".join(x.get("text", "") for x in c if isinstance(x, dict))
        els = dict((t, int(i)) for i, t in [(m.group(1), m.group(2).strip()) for m in re.finditer(r"\[(\d+)\] <[^>]*> ([^\n(]*)", obs)][::-1] for _ in [0])
        idx = lambda label: next((i for t, i in els.items() if label.lower() in t.lower()), None)
        hist = [b for m in msgs if m["role"] == "assistant" for b in m["content"]]
        done = [b.name for b in hist]
        if "Log in" in goal:
            if idx("Email") is not None and "type_text" not in done:
                return types.SimpleNamespace(content=[blk("type_text", {"index": idx("Email"), "text": "qa@x"}), blk("type_text", {"index": idx("Password"), "text": os.environ["ZENMD_PASSWORD"]}), blk("click", {"index": idx("Sign in")})])
            return types.SimpleNamespace(content=[blk("finish", {"status": "pass" if "Ask a clinical question" in obs else "fail", "reason": "fake login"})])
        if "Type exactly this question" in goal:
            if "type_text" not in done:
                q = goal.split("---\n")[1].split("\n---")[0]
                return types.SimpleNamespace(content=[blk("type_text", {"index": idx("Ask a clinical"), "text": q, "submit": True})])
            if "wait_for_response" not in done:
                return types.SimpleNamespace(content=[blk("wait_for_response", {})])
            ans = obs.split("New text:\n")[1].split("[")[0] if "New text:" in obs else ""
            return types.SimpleNamespace(content=[blk("finish", {"status": "pass", "reason": "captured", "captured_text": ans})])
        ok = "judgement" in obs
        return types.SimpleNamespace(content=[blk("finish", {"status": "pass" if ok else "fail", "reason": "fake ui check"})])

class FakeClient:
    def __init__(self, *a, **k): self.messages = FakeMessages()

def main():
    os.environ.update(ANTHROPIC_API_KEY="fake", ZENMD_USERNAME="qa@x", ZENMD_PASSWORD="pw")
    anthropic.Anthropic = FakeClient
    import agent.browser_agent as ba, agent.judge as jd
    ba.anthropic.Anthropic = FakeClient; jd.anthropic.Anthropic = FakeClient
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(HERE))
    handler.log_message = lambda *a: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 8765), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    import agent.runner as r
    cfg = r.load_config(); cfg["target"]["base_url"] = "http://127.0.0.1:8765"; cfg["auth"]["login_path"] = "/mock_app.html"
    cfg["run"]["use_screenshots"] = False
    r.load_config = lambda *_: cfg
    orig = r.load_checklist
    r.load_checklist = lambda: [dict(c, start_path="/mock_app.html") for c in orig()]
    try:
        r.main(["--only", "CLN-001", "SAF-013", "CHAT-005", "--workers", "2"])
    except SystemExit as e:
        print("exit code", e.code)

if __name__ == "__main__":
    sys.path.insert(0, str(HERE.parent)); main()
