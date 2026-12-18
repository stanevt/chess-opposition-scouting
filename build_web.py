#!/usr/bin/env python3
"""Writes public/index.html, the page for the hosted (Vercel) version.

Run this after changing the page in scout_app.py, then commit public/index.html:
    python build_web.py
"""
import pathlib

import scout_app as app

page = (app.PAGE.replace("__TOKEN__", "").replace("__FAVICON__", app.FAVICON)
        .replace("__HOME__", app.HOME_CLUB).replace("__HOSTED__", "true"))
out = pathlib.Path(__file__).parent / "public" / "index.html"
out.parent.mkdir(exist_ok=True)
out.write_text(page, encoding="utf-8")
print("wrote", out)
