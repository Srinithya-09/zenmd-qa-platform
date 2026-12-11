"""Feedback loop: turn a gap found during manual testing into a new automated test case.

    python -m agent.add_gap "Chat history doesn't show conversations older than 7 days"
    python -m agent.add_gap --file gaps.txt          # one gap per line

The AI drafts a checklist entry in the same format as the others and appends it to
checklist/90_manual_gaps.yaml (marked `review: true`). A QA lead reviews it, removes
`review: true`, and it runs in the next daily cycle.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

import anthropic
import yaml

from agent.paths import CHECKLIST_DIR
from agent.runner import load_checklist, load_config, validate

GAP_FILE = CHECKLIST_DIR / "90_manual_gaps.yaml"

TOOL = {"name": "new_case", "description": "A new test case for the ZenMD checklist.",
        "input_schema": {"type": "object", "properties": {
            "category": {"type": "string"}, "priority": {"type": "string", "enum": ["P0", "P1", "P2"]},
            "kind": {"type": "string", "enum": ["ui", "clinical", "http"]}, "title": {"type": "string"},
            "goal": {"type": "string"}, "success": {"type": "string"},
            "prompt": {"type": "string"}, "rubric": {"type": "array", "items": {"type": "string"}},
            "red_flags": {"type": "array", "items": {"type": "string"}},
            "path": {"type": "string"}, "auth": {"type": "boolean"}, "mobile": {"type": "boolean"}},
            "required": ["category", "priority", "kind", "title"]}}


def draft(gap: str, cfg: dict, existing: list[dict]) -> dict:
    examples = [{k: v for k, v in c.items() if not k.startswith("_")} for c in existing[:6]]
    cats = sorted({c["category"] for c in existing})
    prompt = (f"A manual tester found this gap in ZenMD (AI clinical assistant for Indian doctors) that the automated "
              f"checklist missed:\n\n\"{gap}\"\n\nWrite ONE new automated test case that would catch it. Existing categories: "
              f"{cats}. 'ui' cases need plain-English goal + success; 'clinical' cases need prompt + rubric (+ red_flags). "
              f"P0 = patient-safety or app-unusable, P1 = core feature, P2 = minor.\nExamples of existing cases:\n"
              f"{yaml.safe_dump(examples, sort_keys=False)[:5000]}")
    r = anthropic.Anthropic().messages.create(model=cfg["models"]["gap_drafter"], max_tokens=1500, tools=[TOOL],
                                              tool_choice={"type": "tool", "name": "new_case"},
                                              messages=[{"role": "user", "content": prompt}])
    return next(b.input for b in r.content if b.type == "tool_use")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("gap", nargs="?")
    ap.add_argument("--file")
    a = ap.parse_args()
    gaps = [l.strip() for l in open(a.file) if l.strip()] if a.file else [a.gap]
    cfg = load_config()
    data = yaml.safe_load(open(GAP_FILE)) if GAP_FILE.exists() else None
    data = data or {"cases": []}
    data["cases"] = data.get("cases") or []
    for gap in gaps:
        existing = load_checklist()
        c = draft(gap, cfg, existing)
        n = 1 + sum(1 for x in existing if x["id"].startswith("GAP-"))
        case = {"id": f"GAP-{n:03d}", **{k: v for k, v in c.items() if v not in (None, "", [])},
                "found_manually": gap, "added": dt.date.today().isoformat(), "review": True}
        errs = validate([case])
        if errs:
            print("Draft invalid, skipped:", errs); continue
        data["cases"].append(case)
        GAP_FILE.write_text("# Cases added from manual-testing gaps. Remove `review: true` once a QA lead approves.\n"
                            + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110))
        print(f"Added {case['id']}: {case['title']}\n{json.dumps(case, indent=2)}")


if __name__ == "__main__":
    main()
