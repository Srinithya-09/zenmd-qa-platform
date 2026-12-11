"""Sends the run summary to Slack and/or email. Both are optional."""
from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage
from pathlib import Path

import httpx


def notify(summary: dict, out_dir: Path, cfg: dict) -> None:
    md = (out_dir / "summary.md").read_text()
    icon = "🔴" if summary["alert"] else "🟢"
    hook = os.getenv(cfg["notify"].get("slack_webhook_env", "SLACK_WEBHOOK_URL"))
    if hook:
        text = f"{icon} {summary['headline']}"
        if summary["p0_failed"]:
            text += "\nP0 failing: " + ", ".join(summary["p0_failed"])
        if summary["regressions"]:
            text += "\nRegressions: " + ", ".join(summary["regressions"])
        run_url = os.getenv("REPORT_URL")
        if run_url:
            text += f"\nFull report: {run_url}"
        try:
            httpx.post(hook, json={"text": text}, timeout=15)
        except Exception as e:
            print(f"Slack notify failed: {e}")

    em = cfg["notify"].get("email", {})
    if em.get("enabled") and os.getenv(em["smtp_host_env"]):
        msg = EmailMessage()
        msg["Subject"] = f"{icon} {summary['headline']}"
        msg["From"] = os.getenv(em["smtp_user_env"])
        msg["To"] = ", ".join(em["to"])
        msg.set_content(md)
        msg.add_attachment((out_dir / "report.html").read_bytes(), maintype="text", subtype="html",
                           filename=f"zenmd-report-{summary['run_id']}.html")
        try:
            with smtplib.SMTP(os.getenv(em["smtp_host_env"]), 587) as s:
                s.starttls()
                s.login(os.getenv(em["smtp_user_env"]), os.getenv(em["smtp_pass_env"]))
                s.send_message(msg)
        except Exception as e:
            print(f"Email notify failed: {e}")
