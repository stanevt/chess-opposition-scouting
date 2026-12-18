#!/usr/bin/env python3
"""Writes public/index.html, the page for the hosted (Vercel) version.

Run this after changing the page in scout_app.py, then commit public/index.html:
    python build_web.py
"""
import pathlib

import scout_app as app

SITE = "https://chess-opposition-scouting.vercel.app"
TITLE = "Opposition scouting"
DESCRIPTION = "Likely line-ups, ratings and fixtures for any Leeds Chess Association team."

# What a shared link shows (WhatsApp, iMessage, Slack, Facebook, X). The picture is public/og.png,
# made by assets/make_og.py. Links in these tags must be full addresses.
SHARE = f"""<title>{TITLE}</title>
<meta name="description" content="{DESCRIPTION}">
<link rel="canonical" href="{SITE}/">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<meta property="og:type" content="website">
<meta property="og:site_name" content="{TITLE}">
<meta property="og:title" content="{TITLE}">
<meta property="og:description" content="{DESCRIPTION}">
<meta property="og:url" content="{SITE}/">
<meta property="og:image" content="{SITE}/og.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="Opposition scouting: who will they field on each board?">
<meta property="og:locale" content="en_GB">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{TITLE}">
<meta name="twitter:description" content="{DESCRIPTION}">
<meta name="twitter:image" content="{SITE}/og.png">"""

page = (app.PAGE.replace("__TOKEN__", "").replace("__FAVICON__", app.FAVICON)
        .replace("__HOME__", app.HOME_CLUB).replace("__HOSTED__", "true"))
assert page.count("<title>Opposition scouting</title>") == 1
page = page.replace("<title>Opposition scouting</title>", SHARE)
out = pathlib.Path(__file__).parent / "public" / "index.html"
out.parent.mkdir(exist_ok=True)
out.write_text(page, encoding="utf-8")
print("wrote", out)
