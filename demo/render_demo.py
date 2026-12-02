#!/usr/bin/env python3
"""Render the BriefBot demo run log into a 1280x720 mp4.

Honest footage: every terminal line comes verbatim from
demo-run-javascript.log, a real run recorded with `script` on
1 Dec 2026 (topic "What is JavaScript?", TokenHarbor
deepseek-v4.1-flash:free, $0). The log carries no timing, so pacing is
synthesised for readability (one line at a time); no line is edited,
added, or reordered. Title/end cards are labelled as cards.

Usage: python3 render_demo.py   (writes briefbot-demo.mp4 next to it)
"""
import re
import subprocess
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
LOG = ROOT / "demo-run-javascript.log"
OUT = ROOT / "briefbot-demo.mp4"
FRAMES = ROOT / "frames_tmp"
FRAMES.mkdir(exist_ok=True)

W, H = 1280, 720
FPS = 10
BG = (13, 17, 23)
FG = (230, 237, 243)
DIM = (139, 148, 158)
GREEN = (63, 185, 80)
YELLOW = (210, 153, 34)

MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
MONO_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"


def font(size, bold=False):
    return ImageFont.truetype(MONO_BOLD if bold else MONO, size)


def clean_lines():
    raw = LOG.read_text(errors="replace")
    raw = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", raw)
    lines = []
    for line in raw.splitlines():
        line = line.rstrip()
        if not line.strip():
            continue
        if line.startswith("Script started") or line.startswith("Script done"):
            continue
        lines.append(line)
    return lines


def wrap(lines, width=104):
    out = []
    for line in lines:
        if len(line) <= width:
            out.append(line)
        else:
            out.extend(textwrap.wrap(line, width=width) or [""])
    return out


def draw_terminal(draw, visible, footer):
    draw.rectangle([0, 0, W, H], fill=BG)
    draw.rectangle([0, 0, W, 44], fill=(22, 27, 34))
    draw.text((20, 12), "BriefBot  —  live run:  \"What is JavaScript?\"", font=font(20, bold=True), fill=FG)
    right = "TokenHarbor · deepseek-v4.1-flash:free · $0"
    rf = font(16)
    draw.text((W - 20 - draw.textlength(right, font=rf), 12), right, font=rf, fill=DIM)
    y = 62
    f = font(18)
    for line in visible:
        if line.startswith("--- phase"):
            draw.text((20, y), line[:104], font=font(18, bold=True), fill=YELLOW)
        elif line.startswith("[approval]"):
            draw.text((20, y), line[:104], font=font(18, bold=True), fill=GREEN)
        elif line.startswith("session="):
            draw.text((20, y), line[:104], font=f, fill=DIM)
        else:
            draw.text((20, y), line[:104], font=f, fill=FG)
        y += 24
    draw.text((20, H - 30), footer, font=font(15), fill=DIM)


def card(title, lines, accent):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 8], fill=accent)
    d.text((80, 150), title, font=font(46, bold=True), fill=FG)
    y = 250
    for line in lines:
        d.text((80, y), line, font=font(22), fill=DIM if line.startswith(" ") else FG)
        y += 44
    return img


def save(img, i):
    img.save(FRAMES / f"frame_{i:05d}.png")


def main():
    lines = wrap(clean_lines())
    print(f"{len(lines)} wrapped lines from log")
    i = 0
    title = card("BriefBot", [
        "A research brief agent on OpenMinion 0.1",
        "Cortensor Hackathon #5",
        "",
        "Real run, 1 Dec 2026 — topic: \"What is JavaScript?\"",
        "Model: deepseek-v4.1-flash:free via TokenHarbor — cost $0",
    ], GREEN)
    for _ in range(5 * FPS):
        save(title, i); i += 1
    visible = []
    per_line = int(0.9 * FPS)
    for line in lines:
        visible.append(line)
        visible = visible[-24:]
        frame = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(frame)
        draw_terminal(d, list(visible), "Real run output, replayed line by line for readability — nothing edited")
        for _ in range(per_line):
            save(frame, i); i += 1
    for _ in range(4 * FPS):
        save(frame, i); i += 1
    end = card("Done — full chain, ~2 minutes", [
        "✓  search: 8 real results (MDN, Wikipedia, GeeksforGeeks, W3Schools)",
        "✓  fetch: 3 sources read, brief saved with approval",
        "✓  validated JSON brief: 8 findings, 4 open questions",
        "",
        " briefs/what-is-javascript.md  +  .json   ·   cost $0",
    ], GREEN)
    for _ in range(8 * FPS):
        save(end, i); i += 1
    print(f"{i} frames = {i / FPS:.1f}s")
    subprocess.run([
        "ffmpeg", "-y", "-framerate", str(FPS), "-i", str(FRAMES / "frame_%05d.png"),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(OUT),
    ], check=True, capture_output=True)
    print("wrote", OUT)


if __name__ == "__main__":
    main()
