"""Request handling for the hosted (Vercel) version: one small function per data call.

app.py (the entry point Vercel runs) calls respond() for each kind of request. It reuses the same code as the
desktop app (scout_app.py and lms_scout.py).
"""
import json
from urllib.parse import parse_qs, urlparse

import scout_app as app
import lms_scout as core

# Vercel's CDN keeps each answer for 10 minutes, so the league site is not asked again on every click.
CACHE = "public, s-maxage=600, stale-while-revalidate=3600"


def respond(h, kind):
    """Answer one GET request on handler `h` (a BaseHTTPRequestHandler)."""

    def send(code, body, ctype="text/plain; charset=utf-8", cache=None, extra=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        h.send_response(code)
        h.send_header("Content-Type", ctype)
        h.send_header("Content-Length", str(len(data)))
        h.send_header("Cache-Control", cache or "no-store")
        for k, v in (extra or {}).items():
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(data)

    q = {k: v[0] for k, v in parse_qs(urlparse(h.path).query).items()}
    try:
        if kind == "teams":
            return send(200, json.dumps(app.list_teams()), "application/json", CACHE)
        if kind == "timetable":
            return send(200, json.dumps(app.timetable(q["team"], q["competition"])), "application/json", CACHE)
        if kind == "lineups":
            return send(200, json.dumps(app.lineups_view(q["team"], q["competition"])), "application/json", CACHE)
        if kind == "player":
            return send(200, json.dumps(app.player_view(q["name"], q.get("team", ""))), "application/json", CACHE)
        if kind == "pdf":
            pdf = app.get_pdf(q["team"], q["competition"])
            name = core.safe(q["team"]).encode("ascii", "ignore").decode() or "scouting"
            how = "attachment" if q.get("download") else "inline"
            return send(200, pdf, "application/pdf", CACHE, {"Content-Disposition": f'{how}; filename="{name}.pdf"'})
    except KeyError:
        return send(400, "Missing information in the request.")
    except Exception as exc:  # shown in the page
        return send(500, str(exc))
    send(404, "Not found")
