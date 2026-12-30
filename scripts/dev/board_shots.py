"""Takes screenshots of the real swfactory board in headless Chromium with staged data.

What it is:
    Serves the real swfactory board HTML with Playwright request interception and staged
    /api/* data (no board server, agent, or .factory state is touched), opens it in
    Chromium, and saves screenshots of Planning, an open feature, its design, Development, an open
    task panel, ⚙ Config, Activity, the dark theme, and a mobile width while checking for page/console errors.

When to use it:
    Run this after a board UI change to visually inspect the rendered pages across viewports.

How to run it:
    uv run --with playwright playwright install chromium   # once
    uv run --with playwright python scripts/dev/board_shots.py [--out DIR]
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

SCRIPTS_DEV = Path(__file__).resolve().parent
REPO = SCRIPTS_DEV.parents[1]
sys.path.insert(0, str(SCRIPTS_DEV))
sys.path.insert(0, str(REPO / "src"))

from board_stage import (  # noqa: E402
    ORIGIN,
    Q_LEAD,
    agent,
    change,
    make_handler,
    mk,
    now,
)

from swfactory.board import page as board_html  # noqa: E402


def _staged_data() -> dict:
    state = {
        "ideas": [
            {
                "id": "I-1",
                "title": "Rate limiting",
                "text": "Add rate limiting to the booking API",
                "created_at": now(),
                "state": "open",
                "designing": None,
            },
            {
                "id": "I-2",
                "title": "Notify waitlist expiry",
                "text": "Send a reminder 2 hours before an offer expires",
                "created_at": now(),
                "state": "open",
                "designing": None,
                "origin": {"task": "CHG-1.2", "file": "waitlist.py:42"},
            },
        ],
        "change": change("in_development", ["CHG-1.1", "CHG-1.2", "CHG-1.3", "CHG-1.4", "CHG-1.5", "CHG-1.6"]),
        "tasks": [
            mk(
                "CHG-1.1",
                "done",
                agent="claude",
                reviewer="codex",
                branch="chg-1.1-add-waitlist-model-api",
                acceptance={"verified": 2, "total": 2},
                merged_at=now(),
                updated_at=now(),
                column="done",
            ),
            mk(
                "CHG-1.2",
                "in_progress",
                agent="claude",
                reviewer="codex",
                branch="chg-1.2-offer-freed-place",
                liveness="alive",
                attempts=1,
                started_at=now(),
                updated_at=now(),
                next_step="write waitlist expiry test",
                last_checkpoint={
                    "at": now(),
                    "done": ["offer service written"],
                    "next": "write waitlist expiry test",
                },
                acceptance={"verified": 1, "total": 2},
                runs=[agent("R-lead", "lead", "claude", "working", "writing waitlist expiry test", task="CHG-1.2")],
                column="in_progress",
            ),
            mk(
                "CHG-1.3",
                "in_review",
                agent="claude",
                reviewer="codex",
                branch="chg-1.3-email-offer",
                liveness="alive",
                attempts=1,
                started_at=now(),
                updated_at=now(),
                review_status={"review": "running"},
                acceptance={"verified": 1, "total": 1},
                runs=[
                    agent("R-lead-3", "lead", "claude", "ended", active=False, task="CHG-1.3"),
                    agent("R-rev-3", "reviewer", "codex", "working", "checking mailer tests", task="CHG-1.3"),
                ],
                column="in_review",
            ),
            mk(
                "CHG-1.4",
                "in_progress",
                title="Expire unaccepted offers after 24 hours",
                agent="claude",
                reviewer="codex",
                branch="chg-1.4-expire-offers",
                liveness="alive",
                attempts=1,
                started_at=now(),
                updated_at=now(),
                needs_you=True,
                needs_text="An agent asks you: " + Q_LEAD,
                attention={"kind": "needs_you", "text": "An agent asks you: " + Q_LEAD},
                acceptance={"verified": 0, "total": 1},
                runs=[agent("R-lead-4", "lead", "claude", "asking", Q_LEAD, can_reply=True, task="CHG-1.4")],
                column="in_progress",
            ),
            mk(
                "CHG-1.5",
                "blocked",
                reason="waiting for the schema migration",
                title="Pause waitlist offers during maintenance",
                agent="claude",
                reviewer="codex",
                branch="chg-1.5-pause-offers",
                liveness="alive",
                lead_run="R-lead-5",
                attempts=1,
                started_at=now(),
                updated_at=now(),
                blocked_suggestion="continue",
                attention={
                    "kind": "blocked",
                    "text": "Stopped: waiting for the schema migration",
                    "suggestion": "continue",
                },
                acceptance={"verified": 0, "total": 1},
                runs=[agent("R-lead-5", "lead", "claude", "waiting", "waiting for your decision", task="CHG-1.5")],
                column="in_progress",
            ),
            mk(
                "CHG-1.6",
                "blocked",
                reason="design_change_requested",
                title="Reorder waitlist after decline",
                agent="claude",
                reviewer="codex",
                branch="chg-1.6-reorder-waitlist",
                liveness="dead",
                attempts=1,
                started_at=now(),
                updated_at=now(),
                blocked_detail="Clarify whether declined offers move to the back of the line.",
                attention={"kind": "design_change_requested", "text": "Waiting for the design change"},
                acceptance={"verified": 0, "total": 1},
                column="in_progress",
            ),
        ],
        "designer": None,
    }
    return state


def capture_shots(out_dir: Path, lang: str = "en") -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    page_html = board_html.page(token="stub-token", lang=lang)
    state = _staged_data()
    handler = make_handler(page_html, state=state)
    errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1280, "height": 900}, color_scheme="light")
        ctx.route("**/*", handler)
        page = ctx.new_page()
        page.on("popup", lambda pop: pop.close())
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
        page.on(
            "console",
            lambda msg: errors.append(f"console.{msg.type}: {msg.text}") if msg.type == "error" else None,
        )

        page.goto(ORIGIN + "/")
        page.wait_for_selector("#tab-planning")
        page.wait_for_timeout(400)
        page.screenshot(path=str(out_dir / "1-planning.png"))

        page.click(".feat-row")
        page.wait_for_timeout(300)
        page.screenshot(path=str(out_dir / "2-feature.png"))

        page.evaluate("openChange('CHG-1')")
        page.wait_for_selector("#drawer .md", state="attached")  # the full design is folded under its summary
        page.wait_for_timeout(300)
        page.screenshot(path=str(out_dir / "2-design.png"))
        page.evaluate("closeDrawer()")
        page.wait_for_timeout(200)

        page.click("#tab-development")
        page.wait_for_timeout(400)
        page.screenshot(path=str(out_dir / "3-development.png"))

        page.evaluate("openTask('CHG-1.2')")
        page.wait_for_selector(".agent-card")
        page.wait_for_timeout(300)
        page.screenshot(path=str(out_dir / "4-task.png"))

        page.evaluate("closeDrawer()")
        page.wait_for_timeout(200)
        page.click("#config-btn")  # usage, agents, execution, theme and alerts live in ⚙ Config
        page.wait_for_selector("body.config-open #config-drawer")
        page.wait_for_timeout(200)
        page.screenshot(path=str(out_dir / "7-config.png"))
        page.evaluate("chooseTheme('dark')")
        page.wait_for_timeout(300)
        page.screenshot(path=str(out_dir / "8-config-dark.png"))
        page.evaluate("setConfigOpen(false)")
        page.wait_for_timeout(200)
        page.screenshot(path=str(out_dir / "5-dark.png"))
        page.click("#activity-btn")
        page.wait_for_timeout(200)
        page.screenshot(path=str(out_dir / "10-activity-dark.png"))

        mobile_ctx = browser.new_context(viewport={"width": 390, "height": 800}, color_scheme="dark")
        mobile_ctx.route("**/*", handler)
        mobile = mobile_ctx.new_page()
        mobile.on("pageerror", lambda exc: errors.append(f"mobile pageerror: {exc}"))
        mobile.on(
            "console",
            lambda msg: errors.append(f"mobile console.{msg.type}: {msg.text}") if msg.type == "error" else None,
        )
        mobile.goto(f"{ORIGIN}/#CHG-1.2")
        mobile.wait_for_selector(".agent-card")
        mobile.wait_for_timeout(400)
        mobile.screenshot(path=str(out_dir / "6-phone.png"))
        mobile.evaluate("closeDrawer()")
        mobile.wait_for_timeout(200)
        mobile.click("#config-btn")
        mobile.wait_for_selector("body.config-open #config-drawer")
        mobile.wait_for_timeout(200)
        mobile.screenshot(path=str(out_dir / "9-config-phone.png"))
        overflow = mobile.evaluate("document.documentElement.scrollWidth")

        # About the width of Orca's browser pane beside a terminal: the header must still fit.
        narrow_ctx = browser.new_context(viewport={"width": 880, "height": 640}, color_scheme="light")
        narrow_ctx.route("**/*", handler)
        narrow = narrow_ctx.new_page()
        narrow.on("pageerror", lambda exc: errors.append(f"narrow pageerror: {exc}"))
        narrow.goto(ORIGIN + "/")
        narrow.wait_for_selector("#tab-planning")
        narrow.wait_for_timeout(400)
        narrow.screenshot(path=str(out_dir / "10-narrow.png"))
        narrow_overflow = narrow.evaluate("document.documentElement.scrollWidth")
        print(f"Saved screenshots to: {out_dir}")
        print(f"Mobile scrollWidth: {overflow}")
        print(f"Narrow (880) scrollWidth: {narrow_overflow}")
        browser.close()

    if errors:
        print("Browser errors:", errors, file=sys.stderr)
        return 1
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Capture screenshots of the swfactory board with staged data.")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output directory for PNG screenshots (default: a new temporary directory, printed)",
    )
    parser.add_argument("--lang", default="en", help="Board language, as `[language] artifacts` (default: en)")
    args = parser.parse_args()
    out_dir = args.out if args.out is not None else Path(tempfile.mkdtemp(prefix="board-shots-"))
    raise SystemExit(capture_shots(out_dir, args.lang))


if __name__ == "__main__":
    main()
