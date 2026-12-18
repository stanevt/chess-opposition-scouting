"""Request handling for the hosted (Vercel) version: one small function per data call.

Each file in api/ exposes `handler = make_handler("<kind>")`, which Vercel runs for /api/<kind>.
It reuses the same code as the desktop app (scout_app.py and lms_scout.py).
"""
import json
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

import scout_app as app
import lms_scout as core

# Vercel's CDN keeps each answer for 10 minutes, so the league site is not asked again on every click.
CACHE = "public, s-maxage=600, stale-while-revalidate=3600"


def make_handler(kind):
    class handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body, ctype="text/plain; charset=utf-8", cache=None, extra=None):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache or "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            try:
                if kind == "teams":
                    return self._send(200, json.dumps(app.list_teams()), "application/json", CACHE)
                if kind == "timetable":
                    return self._send(200, json.dumps(app.timetable(q["team"], q["competition"])), "application/json", CACHE)
                if kind == "lineups":
                    return self._send(200, json.dumps(app.lineups_view(q["team"], q["competition"])), "application/json", CACHE)
                if kind == "pdf":
                    pdf = app.get_pdf(q["team"], q["competition"])
                    name = core.safe(q["team"]).encode("ascii", "ignore").decode() or "scouting"
                    how = "attachment" if q.get("download") else "inline"
                    return self._send(200, pdf, "application/pdf", CACHE, {"Content-Disposition": f'{how}; filename="{name}.pdf"'})
            except KeyError:
                return self._send(400, "Missing information in the request.")
            except Exception as exc:  # shown in the page
                return self._send(500, str(exc))
            self._send(404, "Not found")

    return handler
