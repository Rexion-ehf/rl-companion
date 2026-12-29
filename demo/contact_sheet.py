#!/usr/bin/env python3
"""Build the README hero/contact sheet from demo screenshots (requires Pillow)."""
import argparse
import os
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOTS = [
    ("live", "Live"), ("replay3d", "3D Replay"), ("announcer", "Match Announcer"),
    ("replay", "Replay 2D"), ("last", "Last Match"), ("playstyle", "Playstyle"),
    ("overview", "Overview"), ("session", "Session"), ("opps", "Opponents"),
]


def font(size, bold=False):
    names = (["DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "Arial Bold.ttf", "arialbd.ttf"]
             if bold else ["DejaVuSans.ttf", "LiberationSans-Regular.ttf", "Arial.ttf", "arial.ttf"])
    dirs = ["/usr/share/fonts/TTF", "/usr/share/fonts/truetype/dejavu",
            "/usr/share/fonts/dejavu", "/usr/share/fonts/truetype/liberation",
            "/usr/share/fonts/liberation-sans", "C:/Windows/Fonts", "/Library/Fonts"]
    for name in names:
        for d in [""] + dirs:
            try:
                return ImageFont.truetype(os.path.join(d, name) if d else name, size)
            except OSError:
                pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", default=os.path.join(ROOT, "docs", "screenshots"))
    args = ap.parse_args()
    with open(os.path.join(ROOT, "VERSION"), encoding="utf-8") as f:
        version = f.read().strip()
    width, height = 768, 450
    cols, pad, label, header = 3, 20, 34, 92
    rows = (len(SHOTS) + cols - 1) // cols
    canvas = Image.new("RGB", (cols * width + (cols + 1) * pad,
                               header + rows * (height + label + pad) + pad), "#090e1b")
    draw = ImageDraw.Draw(canvas)
    draw.text((pad, 20), "RL Companion", font=font(42, True), fill="#f8fafc")
    subtitle = "v" + version + "  |  1024 x 600 touch kiosk  |  Demo data"
    sf = font(24)
    draw.text((canvas.width - pad - draw.textlength(subtitle, font=sf), 34), subtitle,
              font=sf, fill="#94a3b8")
    for i, (name, title) in enumerate(SHOTS):
        x = pad + (i % cols) * (width + pad)
        y = header + (i // cols) * (height + label + pad)
        draw.text((x + 2, y), title, font=font(22, True), fill="#e2e8f0")
        with Image.open(os.path.join(args.dir, "kiosk-" + name + ".png")) as im:
            if im.size != (1024, 600):
                raise SystemExit("Unexpected screenshot size: " + name + " " + str(im.size))
            thumb = im.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
        canvas.paste(thumb, (x, y + label))
        draw.rectangle((x - 1, y + label - 1, x + width, y + label + height), outline="#334155")
    target = os.path.join(args.dir, "kiosk-contact-sheet.png")
    canvas.save(target, optimize=True)
    print(target)


if __name__ == "__main__":
    main()
