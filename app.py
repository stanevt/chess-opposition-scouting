#!/usr/bin/env python3
"""Chess opposition scouting app.

Starts a small page on your own computer (nothing is sent anywhere except the
league website), opens it in your browser, and lets you pick a team and get its
scouting PDF. Close the browser tab (or press Quit) to stop the app.
"""
import io
import json
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import lms_scout as core

ORG = "692"  # Leeds Chess Association
COMPETITION_FILTER = "Division"
CACHE_SECONDS = 600
TOKEN = secrets.token_urlsafe(16)
# assets/icon.svg as a small PNG for the browser tab (regenerate with assets/make_icons.py)
FAVICON = "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAACXBIWXMAAA7EAAAOxAGVKw4bAAADUElEQVR4nO2bXWvTUBjHd6Wi4BcRxY+hyLxSZD2t7ELwwgkK2qTT0VpfmApz4tjmZAiKyu4EdTiGKzhfSpOue+naqp26i9nWtXO1hs15Ec/jyFhtiznJSZpjzwN/enP6T55fnpy8nCdNTTx48ODBgwdxyIHm7VERHZFENCiL7pAsItlWCWhMEtCA5EWHPgVat9mW+IeT+7fihDvxDizjX9UJwgdhCf8GZwOHt1iafOysay+mnqp3wrWFktH2lj2WJC8L7gOS4P5R/yT/UQ0CKkVF9z6qyUd86CAus1/1Tk63BPdaVPA0U0ken+u7sZS6J0UMASmTQssuU8mvT3goSbLhzOvnFZq+drpszNxQX8WY9IObZWPiXd6qXoSVkDA1MWKTDlLyaz+VCiV6/WVjclKoYkzm1XDZmHeDnVW9SPcHn7rnDCUf9qOdeEIpsg4AV8G3qTOeHcQAJNHlMXLuOQ7A+nzgIgaA/3iHFgBlcUEtZT5vaOV7oWLMSjFfNkbJf6EGQBJc/UYAhGgBoCljFeB+Sg5AQOMcAAdAvrGvEy8tleMBbFa8W1RTA5dMKX5DNLUPdQVQSMqmSx48mAVQnE+ZBgAezAKodS0nEXgwC2BVKZoGAB5MApjwH6N26QMv5gDAIzAtAH8/TjMBINHTQQ0AeDEH4P3d69QAgBdzAOaGeqkBAC/mAMw/uUcNAHgxB2Ah9JgaAPBiDkA2PEoNAHgxByA/E6YGALyYA7D8cZYaAPBiDgC816MFALyYA7BaWqIGALyYAhA930oteU3gyQyAqStt1AGAJzMAJi+3VV3XMyPwdD6A9qNq+lEPvnO7b4nSD2+pss/jXAC1lrNoKnn7onMBwBK31QAAsmMBxLt9VF6D1bwcYu+ZLq9zAYBiwePq9NVTlgi87ZsECRZHk/1BVSlkLC9/TbDanOy7YDkA3cvji7Fx25LXlIuM6QZgaHmcpEGC5pOfbgBSiKACDDRIkLTI5CIvbAeQfTOit/yNtchAyDqbpOAuDV5aWL0yrCn7dgRv84S+8jfaJAVhpE3OUTLbJvenChq5UVKLhm6V1aKhm6W1aOh2eS0a+oOJzbHxyQx8tiKgYbwTo3YKH+1ncIdn+yczPHjw4MHjP4rf1d3o6YLWBZEAAAAASUVORK5CYII="

_lock = threading.Lock()
_cache = {}
_last_ping = {"t": time.time(), "seen": False, "bye": None}


def cached(key, loader):
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CACHE_SECONDS:
            return hit[1]
    value = loader()
    with _lock:
        _cache[key] = (time.time(), value)
    return value


def season():
    return cached("season", lambda: core.load_season(ORG))[1]


def fixtures(comp):
    return cached(("fx", comp), lambda: core.load_fixtures(ORG, comp))


def list_teams(club):
    rx = core.club_regex(club)
    out = []
    s = season()
    for comp in s["events"].values():
        if COMPETITION_FILTER.lower() not in comp.lower():
            continue
        fx = fixtures(comp)
        for team in sorted({t for f in fx for t in (f["home"], f["away"]) if rx.match(t)}):
            nxt = core.upcoming_for(team, fx)
            label = ""
            if nxt:
                f = nxt[0]
                home = f["home"] == team
                label = f"{core.day_str(f['date'])} v {(f['away'] if home else f['home']) or 'TBC'} ({'home' if home else 'away'})"
            out.append({"team": team, "competition": comp, "next": label})
    return {"season": s["name"].strip(), "teams": out}


def make_pdf(team, comp):
    fx = fixtures(comp)
    upcoming = core.upcoming_for(team, fx)
    if not upcoming:
        raise ValueError(f"{team} has no fixtures left this season.")
    lineups, n_boards = cached(("lu", comp), lambda: core.load_lineups(ORG, comp, fx))
    buf = io.BytesIO()
    core.build_pdf(buf, team, upcoming, lineups, n_boards)
    return buf.getvalue()


PAGE = """<!doctype html>
<html lang="en-GB"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#faf9f5">
<link rel="icon" href="data:image/png;base64,__FAVICON__">
<title>Opposition scouting</title>
<style>
  :root {
    --canvas:#faf9f5; --surface-card:#efe9de; --surface-strong:#e8e0d2;
    --dark:#181715; --dark-elevated:#252320; --dark-soft:#1f1e1b;
    --ink:#141413; --body:#3d3d3a; --muted:#6c6a64; --hairline:#e6dfd8;
    --coral:#cc785c; --coral-active:#a9583e; --on-dark:#faf9f5; --on-dark-soft:#a09d96;
    --teal:#5db8a6; --error:#c64545;
    --serif:"Copernicus","Tiempos Headline",Georgia,"Times New Roman",serif;
    --sans:"StyreneB",Inter,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--canvas); color:var(--body); font:400 16px/1.55 var(--sans); }
  .nav { height:64px; border-bottom:1px solid var(--hairline); }
  .nav .in { max-width:960px; height:100%; margin:0 auto; padding:0 24px; display:flex; align-items:center; justify-content:space-between; }
  .nav .name { font:500 14px/1.4 var(--sans); color:var(--ink); }
  main { max-width:960px; margin:0 auto; padding:48px 24px 64px; }
  h1 { font:400 48px/1.1 var(--serif); letter-spacing:-1px; color:var(--ink); margin:0 0 32px; }
  .card { background:var(--surface-card); border-radius:12px; padding:32px; }
  .row { display:flex; gap:12px; flex-wrap:wrap; align-items:flex-end; }
  .row + .row { margin-top:20px; }
  label { display:block; font:500 12px/1.4 var(--sans); letter-spacing:1.5px; text-transform:uppercase; color:var(--muted); margin-bottom:8px; }
  input, select { font:400 16px/1.55 var(--sans); height:40px; padding:10px 14px; color:var(--ink); background-color:var(--canvas);
    border:1px solid var(--hairline); border-radius:8px; min-width:0; }
  input:focus, select:focus { outline:none; border-color:var(--ink); }
  select { min-width:300px; appearance:none; padding-right:38px;
    background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='8' fill='none' stroke='%236c6a64' stroke-width='1.6'%3E%3Cpath d='M1 1.5l5 5 5-5'/%3E%3C/svg%3E");
    background-repeat:no-repeat; background-position:right 14px center; }
  button { font:500 14px/1 var(--sans); height:40px; padding:0 20px; border-radius:8px; border:1px solid transparent; cursor:pointer; }
  button:focus-visible, a:focus-visible { outline:2px solid var(--ink); outline-offset:2px; }
  .primary { background:var(--coral); color:#fff; }
  .primary:active { background:var(--coral-active); }
  .primary:disabled { background:var(--hairline); color:var(--muted); cursor:default; }
  .secondary { background:var(--canvas); color:var(--ink); border-color:var(--hairline); }
  .secondary:disabled { color:var(--muted); cursor:default; }
  .link { background:none; color:var(--ink); padding:0; height:auto; }
  .pill { display:inline-block; margin:20px 0 0; padding:4px 12px; border-radius:9999px; background:var(--canvas); border:1px solid var(--hairline);
    font:500 13px/1.4 var(--sans); color:var(--ink); }
  .pill:empty { display:none; }
  .status { margin:16px 0 0; font-size:14px; color:var(--muted); min-height:1.55em; }
  .status.ok::before { content:""; display:inline-block; width:8px; height:8px; margin-right:8px; border-radius:50%; background:var(--teal); }
  .status.err { color:var(--error); }
  #result { display:none; margin-top:32px; background:var(--dark); color:var(--on-dark); border-radius:12px; padding:24px; }
  #result .head { display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; margin-bottom:16px; }
  #result h2 { font:400 28px/1.2 var(--serif); letter-spacing:-0.3px; margin:0; color:var(--on-dark); }
  #result .actions { display:flex; gap:10px; flex-wrap:wrap; }
  .on-dark { display:inline-flex; align-items:center; height:40px; padding:0 20px; border-radius:8px; background:var(--dark-elevated);
    color:var(--on-dark); font:500 14px/1 var(--sans); text-decoration:none; }
  iframe { display:block; width:100%; height:78vh; border:0; border-radius:8px; background:var(--dark-soft); }
  @media (max-width:767px) { h1 { font-size:32px; } .card { padding:24px; } select { min-width:0; width:100%; } .row > div { flex:1 1 100%; } }
</style></head>
<body>
  <div class="nav"><div class="in"><span class="name">Opposition scouting</span><button id="quit" class="link">Quit</button></div></div>
  <main>
    <h1>Pick a team</h1>
    <div class="card">
      <div class="row">
        <div><label for="club">Club</label><input id="club" value="Leeds" size="16"></div>
        <div><button id="find" class="secondary">Find teams</button></div>
      </div>
      <div class="row">
        <div><label for="team">Team</label><select id="team" disabled></select></div>
        <div><button id="go" class="primary" disabled>Create PDF</button></div>
      </div>
      <p class="pill" id="next"></p>
      <p class="status" id="status">Loading teams from the league site…</p>
    </div>
    <div id="result">
      <div class="head">
        <h2 id="rtitle"></h2>
        <div class="actions"><a id="dl" class="on-dark" download>Download PDF</a><a id="open" class="on-dark" target="_blank" rel="noopener">Open in new tab</a></div>
      </div>
      <iframe id="pdf" title="Scouting PDF"></iframe>
    </div>
  </main>
<script>
const T = "__TOKEN__";
const $ = (id) => document.getElementById(id);
let teams = [];
function status(msg, kind) { const s = $("status"); s.textContent = msg; s.className = "status" + (kind ? " " + kind : ""); }
async function get(path, params) {
  const q = new URLSearchParams({ ...params, t: T });
  let r;
  try { r = await fetch(path + "?" + q); }
  catch (e) { throw new Error("the app has stopped. Close this tab and open Chess Scouting again."); }
  if (!r.ok) throw new Error((await r.text()) || r.statusText);
  return r;
}
async function findTeams() {
  $("find").disabled = true; $("go").disabled = true; $("team").disabled = true;
  status("Loading teams from the league site…");
  try {
    const data = await (await get("/api/teams", { club: $("club").value.trim() })).json();
    teams = data.teams;
    const sel = $("team"); sel.replaceChildren();
    teams.forEach((t, i) => { const o = document.createElement("option"); o.value = i; o.textContent = t.team + " (" + t.competition + ")"; sel.append(o); });
    if (!teams.length) { $("next").textContent = ""; status("No teams found for that club.", "err"); return; }
    sel.disabled = false; $("go").disabled = false; showNext();
    status(teams.length + " team" + (teams.length === 1 ? "" : "s") + " found. Pick one and press Create PDF.");
  } catch (e) { status("Could not load teams: " + e.message, "err"); }
  finally { $("find").disabled = false; }
}
function showNext() { const t = teams[$("team").value]; $("next").textContent = t ? (t.next ? "Next match: " + t.next : "No fixtures left this season") : ""; }
async function makePdf() {
  const t = teams[$("team").value]; if (!t) return;
  $("go").disabled = true; status("Reading line-ups and building the PDF…");
  try {
    const blob = await (await get("/api/pdf", { team: t.team, competition: t.competition })).blob();
    const url = URL.createObjectURL(blob);
    $("pdf").src = url; $("open").href = url; $("dl").href = url; $("dl").download = t.team + ".pdf";
    $("rtitle").textContent = t.team; $("result").style.display = "block"; status("Done.", "ok");
  } catch (e) { status("Could not create the PDF: " + e.message, "err"); }
  finally { $("go").disabled = false; }
}
$("find").onclick = findTeams; $("go").onclick = makePdf; $("team").onchange = showNext;
$("club").addEventListener("keydown", (e) => { if (e.key === "Enter") findTeams(); });
$("quit").onclick = async () => { try { await get("/api/quit", {}); } catch (e) {} document.body.innerHTML = "<main><h1>Stopped</h1><p>You can close this tab.</p></main>"; };
setInterval(() => get("/api/ping", {}).catch(() => {}), 5000);
addEventListener("pagehide", () => navigator.sendBeacon("/api/bye?t=" + T));
get("/api/ping", {}).catch(() => {});
findTeams();
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "ChessScouting"

    def log_message(self, *a):  # keep quiet
        pass

    def _send(self, code, body, ctype="text/plain; charset=utf-8", extra=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):  # used by the page's "closing" beacon
        self.do_GET()

    def do_GET(self):
        host = self.headers.get("Host", "")
        if host.split(":")[0] not in ("127.0.0.1", "localhost"):
            return self._send(403, "Forbidden")
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/":
            return self._send(200, PAGE.replace("__TOKEN__", TOKEN).replace("__FAVICON__", FAVICON), "text/html; charset=utf-8")
        if q.get("t") != TOKEN:
            return self._send(403, "Forbidden")
        try:
            if url.path == "/api/ping":
                _last_ping.update(t=time.time(), seen=True, bye=None)
                return self._send(200, "ok")
            if url.path == "/api/bye":  # the tab was closed or reloaded
                _last_ping["bye"] = time.time()
                return self._send(200, "ok")
            if url.path == "/api/quit":
                self._send(200, "bye")
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if url.path == "/api/teams":
                return self._send(200, json.dumps(list_teams(q.get("club", "Leeds"))), "application/json")
            if url.path == "/api/pdf":
                pdf = make_pdf(q["team"], q["competition"])
                return self._send(200, pdf, "application/pdf")
        except KeyError:
            return self._send(400, "Missing information in the request.")
        except Exception as exc:  # shown in the page
            return self._send(500, str(exc))
        self._send(404, "Not found")


def watchdog(server):
    """Stop when the tab is closed (and not reopened within a few seconds, which allows a
    reload), when pings have stopped for a long time (background tabs run timers slowly),
    or when the browser never opened the page."""
    start = time.time()
    while True:
        time.sleep(2)
        now = time.time()
        bye = _last_ping["bye"]
        closed = bye is not None and now - bye > 6
        silent = _last_ping["seen"] and now - _last_ping["t"] > 7200
        never = not _last_ping["seen"] and now - start > 90
        if closed or silent or never:
            server.shutdown()
            return


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=watchdog, args=(server,), daemon=True).start()
    threading.Timer(0.5, lambda: webbrowser.open(f"http://127.0.0.1:{port}/")).start()
    print(f"Chess scouting is running at http://127.0.0.1:{port}/  (close the browser tab to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
