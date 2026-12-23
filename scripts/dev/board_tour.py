"""Builds docs/assets/board-tour.gif from the real board page and staged data.

What it is:
    Renders an animated GIF tour of the swfactory board using the real board HTML
    and staged API responses (no agent, orca, gh, or real .factory state is touched).

When to use it:
    Run this after a visible change to the board UI or workflow to refresh docs/assets/board-tour.gif.

How to run it:
    uv run --with playwright playwright install chromium   # once
    uv run --with playwright --with pillow python scripts/dev/board_tour.py
"""

from __future__ import annotations

import argparse
import io
import os
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

SCRIPTS_DEV = Path(__file__).resolve().parent
REPO = SCRIPTS_DEV.parents[1]
sys.path.insert(0, str(SCRIPTS_DEV))
sys.path.insert(0, str(REPO / "src"))
from board_stage import (  # noqa: E402
    A_DESIGN,
    A_LEAD,
    ORIGIN,
    PR_URL,
    PROPOSED,
    Q_DESIGN,
    Q_LEAD,
    S,
    agent,
    change,
    make_handler,
    now,
    one,
    set_runs,
)

from swfactory import board  # noqa: E402  (only its page() is used: the real HTML)

W, H, CAP = 1100, 500, 52


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = [
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        Path("/System/Library/Fonts/Helvetica.ttc"),
        Path("/Library/Fonts/Arial Bold.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
        win_fonts / "arialbd.ttf",
        win_fonts / "arial.ttf",
    ]
    for path in candidates:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


FONT = _load_font(22)
BADGE = _load_font(19)


frames: list[tuple[Image.Image, int]] = []  # (PIL image, ms)
cursor = [60.0, 300.0]
last: list[Image.Image | None] = [None]


def compose(shot, caption, cur=None, ring=False):
    img = Image.new("RGB", (W, H + CAP), (17, 17, 17))
    img.paste(shot, (0, 0))
    d = ImageDraw.Draw(img)
    n, text = caption
    d.ellipse((16, H + 11, 46, H + 41), fill=(217, 119, 87))
    d.text((31, H + 26), str(n), font=BADGE, fill="white", anchor="mm")
    d.text((62, H + 26), text, font=FONT, fill="white", anchor="lm")
    if cur:
        x, y = cur
        if ring:
            d.ellipse((x - 16, y - 16, x + 16, y + 16), outline=(217, 119, 87), width=4)
        d.polygon(
            [
                (x, y), (x, y + 21), (x + 5, y + 16), (x + 9, y + 25),
                (x + 13, y + 23), (x + 9, y + 15), (x + 16, y + 15),
            ],
            fill="white",
            outline="black",
        )
    return img


class Tour:
    def __init__(self, page):
        self.page, self.caption, self.n = page, (1, ""), 0

    def shot(self):
        return Image.open(io.BytesIO(self.page.screenshot())).convert("RGB")

    def add(self, ms, ring=False, shot=None):
        shot = shot or self.shot()
        last[0] = shot
        frames.append((compose(shot, self.caption, tuple(cursor), ring), ms))
        return shot

    def say(self, n, text):
        self.caption = (n, text)

    def hold(self, ms):
        self.page.wait_for_timeout(300)
        self.add(int(ms * 0.62))

    def sync(self):  # the board polls: show what the staged server now says
        self.page.evaluate("poll(true)")
        self.page.wait_for_timeout(500)

    def to(self, locator, frames_n=5, dx=0, dy=0):
        box = locator.bounding_box()
        tx, ty = box["x"] + box["width"] / 2 + dx, box["y"] + box["height"] / 2 + dy
        sx, sy = cursor
        base = last[0] or self.shot()
        for i in range(1, frames_n + 1):
            t = i / frames_n
            t = t * t * (3 - 2 * t)
            cursor[:] = [sx + (tx - sx) * t, sy + (ty - sy) * t]
            frames.append((compose(base, self.caption, tuple(cursor)), 35))
        self.page.mouse.move(tx, ty)
        self.page.wait_for_timeout(200)
        self.add(160)

    def click(self, locator, wait=500, **kw):
        self.to(locator, **kw)
        self.add(110, ring=True, shot=last[0])
        locator.click()
        self.page.wait_for_timeout(wait)
        self.add(120)


def record_tour() -> None:
    page_html = board.page(token="stub-token")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": W, "height": H}, color_scheme="light", device_scale_factor=1)
        page = ctx.new_page()

        ctx.route("**/*", make_handler(page_html))
        page.on("popup", lambda pop: pop.close())
        page.add_init_script(
            "document.addEventListener('DOMContentLoaded',()=>{const s=document.createElement('style');"
            "s.textContent='.usage{display:flex !important}';document.head.append(s)})"
        )  # 1100 px hides it
        page.goto(ORIGIN + "/")
        page.wait_for_selector("#idea-input")
        tour = Tour(page)
        loc = page.locator

        def type_into(text, steps=3, wait=380):
            n = len(text)
            done = 0
            for k in range(1, steps + 1):
                upto = round(n * k / steps)
                page.keyboard.type(text[done:upto], delay=0)
                done = upto
                tour.hold(wait)

        # 1. write the idea
        tour.say(1, "Write an idea")
        tour.hold(1000)
        tour.click(loc("#idea-input"), wait=200)
        type_into("Waitlist for full rooms")
        page.keyboard.press("Enter")
        tour.hold(900)

        # 2. press Design, pick the agent
        tour.say(2, "Press Design and pick the agent")
        tour.click(page.get_by_role("button", name="Design", exact=True).first)
        tour.hold(1200)
        tour.click(loc("dialog button", has_text="Start design"))
        tour.sync()
        tour.hold(900)

        # 3. the designer asks: amber row, question, reply box
        tour.say(3, "The designer asks: answer it from the row")
        S["designer"] = agent("R-design", "designer", "claude", "asking", Q_DESIGN, can_reply=True)
        tour.sync()
        tour.hold(1400)
        tour.click(loc("textarea[data-key^='replytext:']"), wait=200)
        type_into(A_DESIGN, steps=2)
        page.keyboard.press("Control+Enter")
        page.wait_for_timeout(500)
        tour.hold(1300)

        # 4. the design arrives: summary first, scroll, approve
        tour.say(4, "The design arrives: read the summary, then Approve")
        S["ideas"] = []
        S["designer"] = None
        S["change"] = change("awaiting_approval", proposed=PROPOSED)
        tour.sync()
        tour.hold(900)
        tour.click(loc("button", has_text="Read design"), wait=800)
        tour.hold(1700)
        page.mouse.wheel(0, 260)
        tour.hold(1300)
        page.mouse.wheel(0, -2000)
        tour.hold(300)
        tour.click(loc("#drawer button", has_text="Approve CHG-1"), wait=300)
        tour.click(loc("#drawer button", has_text="Confirm: approve CHG-1"), wait=900)
        tour.hold(700)
        tour.click(loc("#drawer button[aria-label='Close']"), wait=500)

        # 5. send to To do, start, pick who implements and who reviews
        tour.say(5, "Send the first task to To do, press Start")
        tour.click(loc("button", has_text="Send to To do").first, wait=700)
        tour.hold(500)
        tour.click(loc("#tab-development"), wait=600)
        tour.hold(800)
        tour.click(loc(".card button", has_text="Start").first, wait=500)
        tour.say(5, "Choose who implements and who reviews")
        tour.hold(900)
        tour.to(loc("#f-reviewer"))
        loc("#f-reviewer").select_option("codex")
        tour.hold(1200)
        tour.click(loc("dialog button", has_text="Start").last, wait=800)

        # 6. the lead builds
        tour.say(6, "The lead builds on its own branch: checkpoints and criteria")
        tour.sync()
        tour.hold(900)
        t = one("CHG-1.1")
        t.update(
            last_checkpoint={"at": now(), "done": ["waitlist model and API written"], "next": "tests"},
            acceptance={"verified": 1, "total": 2},
            updated_at=now(),
        )
        tour.sync()
        tour.hold(1000)
        t.update(
            last_checkpoint={"at": now(), "done": ["checks pass, 2 of 2 criteria verified"], "next": "review"},
            acceptance={"verified": 2, "total": 2},
            updated_at=now(),
        )
        tour.sync()
        tour.hold(900)

        # 7. the lead asks on its card
        tour.say(7, "The lead asks you on its card: answer there")
        set_runs(t, agent("R-lead", "lead", "claude", "asking", Q_LEAD, can_reply=True, task="CHG-1.1"))
        t.update(
            needs_you=True,
            needs_text="An agent asks you: " + Q_LEAD,
            attention={"kind": "needs_you", "text": "An agent asks you: " + Q_LEAD},
        )
        tour.sync()
        tour.hold(1400)
        tour.click(loc("textarea[data-key^='replytext:']"), wait=200)
        type_into(A_LEAD, steps=2)
        page.keyboard.press("Control+Enter")
        page.wait_for_timeout(500)
        tour.hold(1300)

        # 8. another agent reviews
        tour.say(8, "Another agent reviews it")
        lead = agent("R-lead", "lead", "claude", "ended", active=False, task="CHG-1.1")
        set_runs(t, lead, agent("R-rev", "reviewer", "codex", "working", task="CHG-1.1"))
        t.update(state="in_review", column="in_review", review_status={"review": "running"}, updated_at=now())
        tour.sync()
        tour.hold(1700)

        # 9. ready to merge (teal), open the PR from the card
        tour.say(9, "Ready to merge: open its PR from the card")
        set_runs(
            t,
            agent("R-lead", "lead", "claude", "ended", active=False, task="CHG-1.1"),
            agent("R-rev", "reviewer", "codex", "ended", active=False, task="CHG-1.1"),
        )
        t.update(
            state="to_merge",
            column="in_review",
            checks="passed",
            review_status={"review": "passed"},
            pull_request={"number": 12, "url": PR_URL},
            liveness=None,
            updated_at=now(),
            attention={"kind": "ready_to_merge", "text": "Ready to merge: review PR #12"},
            next_step="merge PR #12 when ready (the person decides)",
        )
        tour.sync()
        tour.hold(1500)
        tour.click(loc(".card a.tag", has_text="PR #12"), wait=300)
        tour.hold(500)

        # 10. merged
        tour.say(10, "Merged on GitHub: the board moves it to Done")
        t.update(state="done", column="done", attention=None, merged_at=now(), updated_at=now())
        tour.sync()
        tour.hold(2400)
        browser.close()


def write_gif(out: Path, frames_dir: Path) -> None:
    frames_dir.mkdir(parents=True, exist_ok=True)
    for old in frames_dir.glob("f*.png"):
        old.unlink()
    merged: list[list] = []
    for img, ms in frames:  # identical neighbours become one longer frame
        if merged and merged[-1][0].tobytes() == img.tobytes():
            merged[-1][1] += ms
        else:
            merged.append([img, ms])
    for i, (img, _ms) in enumerate(merged):
        img.save(frames_dir / f"f{i:03d}.png")
    key = [
        "#0d74ce", "#0090ff", "#0d7a72", "#12a594", "#218358", "#30a46c", "#ab6400", "#f5a524",
        "#ce2c31", "#e5484d", "#d97757", "#21201c", "#f9f9f8", "#ffffff", "#e9e8e6",
    ]  # the board's own colours always survive
    picks = [im for im, _ in merged][::4]
    sample = Image.new("RGB", (W, (H + CAP) * len(picks)))
    for k, im in enumerate(picks):
        sample.paste(im, (0, k * (H + CAP)))
    base = sample.quantize(colors=128 - len(key), method=Image.Quantize.MEDIANCUT).getpalette()[: 3 * (128 - len(key))]
    table = Image.new("P", (1, 1))
    table.putpalette(([int(c[n : n + 2], 16) for c in key for n in (1, 3, 5)] + base + base[-3:] * 256)[:768])
    pal = [im.quantize(palette=table, dither=Image.Dither.NONE) for im, _ in merged]
    out.parent.mkdir(parents=True, exist_ok=True)
    pal[0].save(
        out,
        save_all=True,
        append_images=pal[1:],
        duration=[max(20, ms) for _, ms in merged],
        loop=0,
        optimize=True,
        disposal=1,
    )
    total = sum(ms for _, ms in merged) / 1000
    print(f"{len(merged)} frames, {total:.1f} s, {out.stat().st_size / 1e6:.2f} MB -> {out}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build docs/assets/board-tour.gif from staged board data.")
    parser.add_argument(
        "--out",
        type=Path,
        default=REPO / "docs" / "assets" / "board-tour.gif",
        help="Output GIF path (default: docs/assets/board-tour.gif)",
    )
    parser.add_argument(
        "--frames",
        type=Path,
        default=None,
        help="Optional directory to keep intermediate f*.png frames (default: a temporary directory)",
    )
    args = parser.parse_args()

    record_tour()
    if args.frames is not None:
        write_gif(args.out, args.frames)
    else:
        with tempfile.TemporaryDirectory(prefix="board-tour-frames-") as tmp:
            write_gif(args.out, Path(tmp))


if __name__ == "__main__":
    main()
