#!/usr/bin/env python3
"""Regenerate public/og.png, the 1200 x 630 picture shown when a link to the hosted page is shared,
and public/apple-touch-icon.png, the icon a phone uses for the link.

Needs Pillow (`pip install pillow`) and the Georgia and Arial fonts that come with macOS.
"""
import pathlib

from PIL import Image, ImageDraw, ImageFont

here = pathlib.Path(__file__).parent
FONTS = pathlib.Path("/System/Library/Fonts/Supplemental")
W, H = 1200, 630
CANVAS, CARD, INK, BODY, MUTED, HAIR, CORAL = "#faf9f5", "#efe9de", "#141413", "#3d3d3a", "#6c6a64", "#e6dfd8", "#cc785c"


def font(name, size):
    return ImageFont.truetype(str(FONTS / name), size)


img = Image.new("RGB", (W, H), CANVAS)
d = ImageDraw.Draw(img)

# icon and name
icon = Image.open(here / "icon.png").convert("RGBA").resize((76, 76), Image.LANCZOS)
img.paste(icon, (80, 72), icon)
d.text((176, 110), "Opposition scouting", font=font("Georgia.ttf", 34), fill=INK, anchor="lm")

# headline and line under it
d.text((80, 200), "Who will they field", font=font("Georgia.ttf", 72), fill=INK)
d.text((80, 284), "on each board?", font=font("Georgia.ttf", 72), fill=INK)
d.text((80, 392), "Likely line-ups, ratings and fixtures for any Leeds Chess Association team.",
       font=font("Arial.ttf", 26), fill=BODY)

# a strip of board cards, like the app's Line Ups screen (sample shapes, no real names)
chances = [72, 46, 58, 36, 70]
x, y, w, h, gap = 80, 456, 196, 102, 15
for i, pct in enumerate(chances):
    left = x + i * (w + gap)
    d.rounded_rectangle((left, y, left + w, y + h), 14, fill=CANVAS, outline=CORAL if i == 0 else HAIR,
                        width=3 if i == 0 else 2)
    d.text((left + 18, y + 18), f"BOARD {i + 1}", font=font("Arial Bold.ttf", 15), fill=MUTED)
    d.rounded_rectangle((left + 18, y + 50, left + w - 18, y + 56), 3, fill=CARD)
    d.rounded_rectangle((left + 18, y + 50, left + 18 + (w - 36) * pct // 100, y + 56), 3, fill=CORAL)
    d.text((left + 18, y + 70), f"{pct}%", font=font("Arial.ttf", 18), fill=MUTED)

out = here.parent / "public" / "og.png"
img.save(out, optimize=True)
print("wrote", out)

touch = Image.new("RGB", (180, 180), CANVAS)
touch.paste(icon_full := Image.open(here / "icon.png").convert("RGBA").resize((180, 180), Image.LANCZOS), (0, 0), icon_full)
touch.save(here.parent / "public" / "apple-touch-icon.png", optimize=True)
print("wrote", here.parent / "public" / "apple-touch-icon.png")
