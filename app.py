"""Entry point for the hosted version on Vercel. (The desktop app is scout_app.py.)

Vercel looks for this file by name and sends every address that isn't the static page here. The data
calls are /api/teams, /api/timetable, /api/lineups, /api/player and /api/pdf, answered by webapi.respond().
"""
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse

from webapi import respond

KINDS = {"teams", "timetable", "lineups", "player", "pdf"}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlparse(self.path).path
        kind = path[len("/api/"):] if path.startswith("/api/") else None
        if kind in KINDS:
            return respond(self, kind)
        body = b"Not found"
        self.send_response(404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


handler = Handler
