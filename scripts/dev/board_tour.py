"""Builds docs/assets/board-tour.mp4 from the real board page and staged data.

What it is:
    Renders a video tour (MP4, or a GIF with `--out x.gif`) of the swfactory board using the real
    board HTML and staged API responses (no agent, orca, gh, or real .factory state is touched).

When to use it:
    Run this after a visible change to the board UI or workflow to refresh docs/assets/board-tour.mp4,
    then upload the MP4 on github.com (drag it into an issue comment) and put the
    `github.com/user-attachments/...` link it gives in the README: GitHub plays only uploaded videos.

How to run it:
    uv run --with playwright playwright install chromium   # once
    uv run --with playwright --with pillow --with imageio-ffmpeg python scripts/dev/board_tour.py
"""

from __future__ import annotations

import argparse
import functools
import io
import os
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

SCRIPTS_DEV = Path(__file__).resolve().parent
REPO = SCRIPTS_DEV.parents[1]
sys.path.insert(0, str(SCRIPTS_DEV))
sys.path.insert(0, str(REPO / "src"))
from board_stage import (  # noqa: E402
    ORIGIN,
    PR_URL,
    PROPOSED,
    Q_DESIGN,
    Q_LEAD,
    S,
    agent,
    change,
    make_handler,
    mk,
    now,
    one,
    set_runs,
)

from swfactory.board import page as board_html  # noqa: E402  (only its page() is used: the real HTML)

W, H, CAP = 1100, 500, 52  # CSS pixels: the page, and the caption bar under it
SCALE = 2  # device pixels per CSS pixel: sharp text
FPS = 30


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


FONT = _load_font(22 * SCALE)
BADGE = _load_font(19 * SCALE)


# A frame is what to draw, not the drawing: (screenshot PNG, caption, cursor, ring, ms). Frames share
# their screenshot, so a long tour at 2x stays small in memory; `compose` draws each one when written.
Frame = tuple[bytes, tuple[int, str], tuple[float, float], bool, int]
frames: list[Frame] = []
cursor = [60.0, 300.0]
last: list[bytes | None] = [None]


@functools.lru_cache(maxsize=4)
def _decode(shot: bytes) -> Image.Image:
    return Image.open(io.BytesIO(shot)).convert("RGB")


def compose(frame: Frame) -> Image.Image:
    shot, (n, text), (cx, cy), ring, _ms = frame
    k = SCALE
    img = Image.new("RGB", (W * k, (H + CAP) * k), (17, 17, 17))
    img.paste(_decode(shot), (0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((16 * k, (H + 11) * k, 46 * k, (H + 41) * k), fill=(217, 119, 87))
    d.text((31 * k, (H + 26) * k), str(n), font=BADGE, fill="white", anchor="mm")
    d.text((62 * k, (H + 26) * k), text, font=FONT, fill="white", anchor="lm")
    x, y = cx * k, cy * k
    if ring:
        d.ellipse((x - 16 * k, y - 16 * k, x + 16 * k, y + 16 * k), outline=(217, 119, 87), width=4 * k)
    arrow = [(0, 0), (0, 21), (5, 16), (9, 25), (13, 23), (9, 15), (16, 15)]
    d.polygon([(x + ax * k, y + ay * k) for ax, ay in arrow], fill="white", outline="black", width=k)
    return img


class Tour:
    def __init__(self, page):
        self.page, self.caption, self.n = page, (1, ""), 0

    def shot(self) -> bytes:
        return self.page.screenshot()

    def add(self, ms, ring=False, shot=None):
        shot = shot or self.shot()
        last[0] = shot
        frames.append((shot, self.caption, (cursor[0], cursor[1]), ring, ms))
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
            frames.append((base, self.caption, (cursor[0], cursor[1]), False, 35))
        self.page.mouse.move(tx, ty)
        self.page.wait_for_timeout(200)
        self.add(160)

    def click(self, locator, wait=500, **kw):
        self.to(locator, **kw)
        self.add(110, ring=True, shot=last[0])
        locator.click()
        self.page.wait_for_timeout(wait)
        self.add(120)


def stage_other_feature() -> None:
    """A second feature already under way: one task being built, one being reviewed."""
    S["more_changes"] = [{**change("in_development", ["CHG-2.1", "CHG-2.2"]), "id": "CHG-2",
                          "title": "Search rooms by size", "summary": "Filter rooms by capacity."}]
    S["more_tasks"] = [
        mk("CHG-2.1", "in_progress", change="CHG-2", title="Filter rooms by capacity", agent="antigravity",
           reviewer="claude", liveness="alive", attempts=1, started_at=now(), updated_at=now(),
           last_checkpoint={"at": now(), "done": ["capacity filter written"], "next": "tests"},
           acceptance={"verified": 1, "total": 2}, column="in_progress",
           runs=[agent("R-lead-2", "lead", "antigravity", "working", "writing capacity tests", task="CHG-2.1")]),
        mk("CHG-2.2", "in_review", change="CHG-2", title="Show free rooms first", agent="claude",
           reviewer="codex", liveness="alive", attempts=1, started_at=now(), updated_at=now(),
           review_status={"review": "running"}, acceptance={"verified": 1, "total": 1}, column="in_review",
           runs=[agent("R-lead-3", "lead", "claude", "ended", active=False, task="CHG-2.2"),
                 agent("R-rev-3", "reviewer", "codex", "working", "checking the sort tests", task="CHG-2.2")]),
    ]


def record_tour(theme: str) -> None:
    page_html = board_html.page(token="stub-token")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": W, "height": H}, color_scheme=theme, device_scale_factor=SCALE)
        page = ctx.new_page()

        ctx.route("**/*", make_handler(page_html))
        page.on("popup", lambda pop: pop.close())
        page.add_init_script(
            "document.addEventListener('DOMContentLoaded',()=>{const s=document.createElement('style');"
            "s.textContent='.usage{display:flex !important}';document.head.append(s)})"
        )  # 1100 px hides it
        page.goto(ORIGIN + "/")
        page.wait_for_selector("button.idea-add")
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
        tour.click(loc("button.idea-add"), wait=300)
        tour.click(loc("#idea-title-input"), wait=200)
        type_into("Waitlist for full rooms")
        tour.click(loc("#idea-input"), wait=200)
        type_into("When a room is full, people join a waitlist", steps=4)
        tour.click(loc("form.idea-composer button[type=submit]"), wait=900)

        # 2. press Design, pick the agent
        tour.say(2, "Press Design and pick the agent")
        tour.click(page.get_by_role("button", name="Design", exact=True).first)
        tour.hold(1200)
        tour.click(loc("dialog button", has_text="Start design"))
        tour.sync()
        tour.hold(900)

        # 3. the designer asks: its question is on the card; the answer goes in its terminal
        tour.say(3, "The designer asks: answer in its terminal")
        S["designer"] = agent("R-design", "designer", "claude", "asking", Q_DESIGN, can_reply=True)
        tour.sync()
        tour.hold(2400)

        # 4. the design arrives: summary first, then approve
        tour.say(4, "The design arrives: read the summary, then Approve")
        S["ideas"] = []
        S["designer"] = None
        S["change"] = change("awaiting_approval", proposed=PROPOSED)
        tour.sync()
        tour.hold(900)
        tour.click(loc(".feat-row").first, wait=500)
        tour.click(loc("button.link", has_text="Read the design").first, wait=800)
        tour.hold(1700)
        page.mouse.wheel(0, 260)
        tour.hold(1300)
        page.mouse.wheel(0, -2000)
        tour.hold(300)
        tour.click(loc("#drawer button", has_text="Approve").first, wait=300)
        tour.click(loc("#drawer button", has_text="Confirm").first, wait=900)
        tour.hold(700)
        tour.click(loc("#drawer button[aria-label='Close']"), wait=500)

        # 5. send to To do, start, pick who implements and who reviews
        tour.say(5, "Send the first task to To do, press Start")
        tour.click(loc("button", has_text="Send to To do").first, wait=700)
        tour.hold(500)
        stage_other_feature()  # Development is not empty: another feature is already being built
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
        tour.say(7, "The lead asks on its card: answer in its terminal")
        set_runs(t, agent("R-lead", "lead", "claude", "asking", Q_LEAD, can_reply=True, task="CHG-1.1"))
        t.update(
            needs_you=True,
            needs_text="An agent asks you: " + Q_LEAD,
            attention={"kind": "needs_you", "text": "An agent asks you: " + Q_LEAD},
        )
        tour.sync()
        tour.hold(2400)

        # 8. another agent reviews
        tour.say(8, "Another agent reviews it")
        lead = agent("R-lead", "lead", "claude", "ended", active=False, task="CHG-1.1")
        set_runs(t, lead, agent("R-rev", "reviewer", "codex", "working", task="CHG-1.1"))
        t.update(state="in_review", column="in_review", review_status={"review": "running"}, updated_at=now())
        tour.sync()
        tour.hold(1700)

        # 9. ready to merge (teal), open the PR from the card
        tour.say(9, "Ready to merge: press Merge")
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
        tour.click(loc(".card button", has_text="Merge").first, wait=300)

        # 10. merged
        tour.say(10, "Merged: the board moves it to Done")
        tour.sync()
        tour.hold(2400)
        browser.close()


def _merged() -> list[tuple[Frame, int]]:
    """Identical neighbours become one longer frame."""
    merged: list[tuple[Frame, int]] = []
    for frame in frames:
        if merged and merged[-1][0][:4] == frame[:4]:
            merged[-1] = (merged[-1][0], merged[-1][1] + frame[4])
        else:
            merged.append((frame, frame[4]))
    return merged


def write_video(out: Path) -> None:
    """An H.264 MP4 (or any container ffmpeg knows by its suffix) at FPS, each frame held for its time."""
    import imageio_ffmpeg  # only the video needs it

    merged = _merged()
    size = (W * SCALE, (H + CAP) * SCALE)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.suffix == ".webm":
        codec, params = "libvpx-vp9", ["-b:v", "0", "-crf", "34"]
    else:
        codec, params = "libx264", ["-preset", "slow", "-crf", "22", "-tune", "stillimage", "-movflags", "+faststart"]
    writer = imageio_ffmpeg.write_frames(str(out), size, fps=FPS, codec=codec, pix_fmt_out="yuv420p",
                                         output_params=params, macro_block_size=2)
    writer.send(None)
    shown = 0.0  # frames are placed on the FPS grid by their cumulative time, so no drift
    for frame, ms in merged:
        data = compose(frame).tobytes()
        start, shown = round(shown * FPS / 1000), shown + max(20, ms)
        for _ in range(max(1, round(shown * FPS / 1000) - start)):
            writer.send(data)
    writer.close()
    print(f"{len(merged)} frames, {shown / 1000:.1f} s, {out.stat().st_size / 1e6:.2f} MB -> {out}")


def write_gif(out: Path) -> None:
    """A GIF at 1x (256 colours at most: text is softer than in the video)."""
    merged = [(compose(f).resize((W, H + CAP), Image.Resampling.LANCZOS), ms) for f, ms in _merged()]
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
    parser = argparse.ArgumentParser(description="Build docs/assets/board-tour.mp4 from staged board data.")
    parser.add_argument(
        "--out",
        type=Path,
        default=REPO / "docs" / "assets" / "board-tour.mp4",
        help="Output path; its suffix picks the format: .mp4 (default), .webm or .gif",
    )
    parser.add_argument("--theme", choices=("dark", "light"), default="dark", help="Board theme (default: dark)")
    args = parser.parse_args()

    record_tour(args.theme)
    (write_gif if args.out.suffix == ".gif" else write_video)(args.out)


if __name__ == "__main__":
    main()
