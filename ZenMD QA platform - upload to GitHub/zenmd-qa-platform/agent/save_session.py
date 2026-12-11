"""For OTP-only logins: opens a real browser window, you log in once by hand, and the session is saved
to auth_state.json so the daily agent can reuse it (re-run when the session expires).

    python -m agent.save_session
"""
from playwright.sync_api import sync_playwright

from agent.paths import DATA_DIR as ROOT
from agent.runner import load_config


def main():
    cfg = load_config()
    out = ROOT / cfg["auth"]["storage_state_file"]
    with sync_playwright() as p:
        b = p.chromium.launch(headless=False)
        ctx = b.new_context(viewport=cfg["run"]["viewport"])
        page = ctx.new_page()
        page.goto(cfg["target"]["base_url"].rstrip("/") + cfg["auth"]["login_path"])
        input("Log in to ZenMD in the browser window, then press Enter here... ")
        ctx.storage_state(path=str(out))
        b.close()
    print(f"Saved session to {out}. Set auth.mode: storage_state in config.yaml.")


if __name__ == "__main__":
    main()
