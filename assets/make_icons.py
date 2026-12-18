#!/usr/bin/env python3
"""Regenerate icon.png, icon.icns (Mac), icon.ico (Windows) and favicon.b64 from icon.svg.

Needs `pip install pymupdf` and, for the .icns, macOS (it uses `iconutil`).
"""
import base64
import pathlib
import struct
import subprocess
import tempfile

import pymupdf

here = pathlib.Path(__file__).parent
svg = pymupdf.open(here / "icon.svg")[0]


def png(size):
    scale = size / 1024
    return svg.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=True).tobytes("png")


(here / "icon.png").write_bytes(png(1024))

# Windows .ico: PNG-compressed images at several sizes
sizes = [16, 24, 32, 48, 64, 128, 256]
images = [png(s) for s in sizes]
header = struct.pack("<HHH", 0, 1, len(sizes))
offset = 6 + 16 * len(sizes)
entries = b""
for s, data in zip(sizes, images):
    entries += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), offset)
    offset += len(data)
(here / "icon.ico").write_bytes(header + entries + b"".join(images))

# Browser-tab icon, embedded in scout_app.py
(here / "favicon.b64").write_text(base64.b64encode(png(64)).decode())

# Mac .icns via an iconset
with tempfile.TemporaryDirectory() as tmp:
    iconset = pathlib.Path(tmp) / "icon.iconset"
    iconset.mkdir()
    for base in (16, 32, 128, 256, 512):
        (iconset / f"icon_{base}x{base}.png").write_bytes(png(base))
        (iconset / f"icon_{base}x{base}@2x.png").write_bytes(png(base * 2))
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(here / "icon.icns")], check=True)
print("done")
