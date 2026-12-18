#!/usr/bin/env python3
"""Chess opposition scouting app.

Opens a small window where you pick a team (suggestions come from the league's own data), see its
full timetable, and get its scouting PDF. The window shows a page served from your own computer
(nothing is sent anywhere except the league website). Close the window to stop the app.

If the window library is missing, or you run `python scout_app.py --browser`, the same page opens in your
web browser instead; close the tab (or press Quit) to stop the app.
"""
import datetime as dt
import io
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import lms_scout as core

ORG = "692"  # Leeds Chess Association
HOME_CLUB = "Leeds"  # its teams are listed first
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


def list_teams():
    """Every team in the league's divisions, your club first."""
    home_re = core.club_regex(HOME_CLUB)
    out = []
    for comp in season()["events"].values():
        if COMPETITION_FILTER.lower() not in comp.lower():
            continue
        fx = fixtures(comp)
        for team in {t for f in fx for t in (f["home"], f["away"]) if t}:
            nxt = core.upcoming_for(team, fx)
            label = ""
            if nxt:
                f = nxt[0]
                home = f["home"] == team
                label = f"{core.day_str(f['date'])} v {(f['away'] if home else f['home']) or 'TBC'} ({'home' if home else 'away'})"
            out.append({"team": team, "competition": comp, "next": label,
                        "group": HOME_CLUB if home_re.match(team) else comp})
    out.sort(key=lambda t: (t["group"] != HOME_CLUB, t["group"], t["team"]))
    return {"season": season()["name"].strip(), "teams": out}


def timetable(team, comp):
    """A team's season split into the next match, what comes after it, and results (latest first)."""
    today = dt.date.today()
    mine = sorted((f for f in fixtures(comp) if team in (f["home"], f["away"])),
                  key=lambda f: f["date"] or dt.date.max)

    def entry(f):
        is_home = f["home"] == team
        d = f["date"]
        out = {"opponent": (f["away"] if is_home else f["home"]) or "To be decided",
               "venue": "Home" if is_home else "Away", "time": f["time"],
               "iso": d.isoformat() if d else "", "weekday": d.strftime("%a") if d else "",
               "day": str(d.day) if d else "?", "month": d.strftime("%b") if d else "",
               "date": core.day_str(d) if d else "TBC",
               "days_until": (d - today).days if d else None, "score": "", "outcome": None}
        if f["played"]:
            left, _, right = f["result"].partition("-")
            ours, theirs = (left, right) if is_home else (right, left)
            out["score"] = f"{ours.strip()} \u2013 {theirs.strip()}"  # our score first
            a, b = core.score_of(f["result"])
            if a is not None:
                mine_pts, their_pts = (a, b) if is_home else (b, a)
                out["outcome"] = "W" if mine_pts > their_pts else "L" if mine_pts < their_pts else "D"
        return out

    played = [entry(f) for f in mine if f["played"]]
    # dated in the past but with no result entered yet (postponed, or not filled in)
    waiting = [dict(entry(f), score="no result yet") for f in mine
               if not f["played"] and f["date"] and f["date"] < today]
    coming = [entry(f) for f in mine if not f["played"] and (not f["date"] or f["date"] >= today)]
    results = sorted(played + waiting, key=lambda r: r["iso"], reverse=True)
    return {"team": team, "competition": comp,
            "next": coming[0] if coming else None, "upcoming": coming[1:], "results": results}


def lineups_view(team, comp):
    """For each upcoming opponent: who is likely on each board, all players, and their line-ups so far."""
    fx = fixtures(comp)
    upcoming = core.upcoming_for(team, fx)
    lineups, n_boards = cached(("lu", comp), lambda: core.load_lineups(ORG, comp, fx))
    order = []
    for f in upcoming:
        opp = f["away"] if f["home"] == team else f["home"]
        if opp and opp not in order:
            order.append(opp)
    out = []
    for opp in order:
        dates = [{"date": core.day_str(f["date"]), "day": str(f["date"].day), "month": f["date"].strftime("%b"),
                  "venue": "Home" if f["home"] == team else "Away"}
                 for f in upcoming if opp in (f["home"], f["away"]) and f["date"]]
        history = lineups.get(opp, [])
        rows = core.matrix(history, n_boards) if history else []
        boards = []
        for b in range(n_boards):
            options = sorted(((p, vals[b]) for p, vals, _ in rows if vals[b] > 0), key=lambda x: -x[1])
            boards.append({"board": b + 1, "options": [{"player": p, "pct": v, "placeholder": p in core.PLACEHOLDERS}
                                                       for p, v in options[:6]]})
        out.append({"opponent": opp, "dates": dates, "matches": len(history), "boards": boards,
                    "players": [{"player": p, "boards": vals, "any": a, "placeholder": p in core.PLACEHOLDERS}
                                for p, vals, a in rows],
                    "history": [{"date": f"{d.day} {d.strftime('%b')}" if d != dt.date.min else "",
                                 "players": [bd.get(i, "") for i in range(1, n_boards + 1)]}
                                for d, bd in reversed(history)]})
    return {"team": team, "n_boards": n_boards, "opponents": out}


def make_pdf(team, comp):
    fx = fixtures(comp)
    upcoming = core.upcoming_for(team, fx)
    if not upcoming:
        raise ValueError(f"{team} has no fixtures left this season.")
    lineups, n_boards = cached(("lu", comp), lambda: core.load_lineups(ORG, comp, fx))
    buf = io.BytesIO()
    core.build_pdf(buf, team, upcoming, lineups, n_boards)
    return buf.getvalue()


def get_pdf(team, comp):
    return cached(("pdf", team, comp), lambda: make_pdf(team, comp))


PAGE = r"""<!doctype html>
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
    --teal:#5db8a6; --error:#c64545; --success:#5db872; --amber:#e8a55a;
    --serif:"Copernicus","Tiempos Headline",Georgia,"Times New Roman",serif;
    --sans:"StyreneB",Inter,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--canvas); color:var(--body); font:400 16px/1.55 var(--sans); }
  .nav { height:64px; border-bottom:1px solid var(--hairline); }
  .nav .in { max-width:960px; height:100%; margin:0 auto; padding:0 24px; display:flex; align-items:center; justify-content:space-between; }
  .brand { display:flex; align-items:center; gap:12px; color:var(--ink); }
  .brand svg { display:block; flex:none; }
  .brand .word { font:400 22px/1 var(--serif); letter-spacing:-0.3px; }
  button.icon { display:inline-flex; align-items:center; justify-content:center; width:36px; height:36px; padding:0; border-radius:50%;
    background:var(--canvas); color:var(--ink); border:1px solid var(--hairline); }
  button.icon:active { background:var(--surface-card); }
  main { max-width:960px; margin:0 auto; padding:48px 24px 64px; }
  h1 { font:400 48px/1.1 var(--serif); letter-spacing:-1px; color:var(--ink); margin:0 0 32px; }
  h2 { font:400 28px/1.2 var(--serif); letter-spacing:-0.3px; color:var(--ink); margin:0 0 16px; }
  .card { background:var(--surface-card); border-radius:12px; padding:32px; }
  .row { display:flex; gap:12px; flex-wrap:wrap; align-items:flex-end; }
  label { display:block; font:500 12px/1.4 var(--sans); letter-spacing:1.5px; text-transform:uppercase; color:var(--muted); margin-bottom:8px; }
  input { font:400 16px/1.55 var(--sans); height:40px; padding:10px 14px; color:var(--ink); background-color:var(--canvas);
    border:1px solid var(--hairline); border-radius:8px; min-width:0; width:100%; }
  input:focus { outline:none; border-color:var(--ink); }
  input:disabled { color:var(--muted); }
  .combo { position:relative; flex:1 1 340px; min-width:0; }
  ul.list { position:absolute; z-index:5; left:0; right:0; top:100%; margin:4px 0 0; padding:6px; list-style:none; background:var(--canvas);
    border:1px solid var(--hairline); border-radius:12px; max-height:320px; overflow:auto; box-shadow:0 8px 24px rgba(20,20,19,.10); }
  ul.list[hidden] { display:none; }
  ul.list li { display:flex; justify-content:space-between; align-items:baseline; gap:12px; padding:9px 10px; border-radius:8px; cursor:pointer; color:var(--ink); }
  ul.list li .comp { color:var(--muted); font-size:13px; white-space:nowrap; }
  ul.list li[aria-selected="true"] { background:var(--surface-card); }
  ul.list li.grp { cursor:default; padding:10px 10px 4px; font:500 12px/1.4 var(--sans); letter-spacing:1.5px; text-transform:uppercase; color:var(--muted); }
  ul.list li.none { cursor:default; color:var(--muted); }
  button { font:500 14px/1 var(--sans); height:40px; padding:0 20px; border-radius:8px; border:1px solid transparent; cursor:pointer; }
  button:focus-visible, a:focus-visible { outline:2px solid var(--ink); outline-offset:2px; }
  .primary { background:var(--coral); color:#fff; }
  .primary:active { background:var(--coral-active); }
  .primary:disabled { background:var(--hairline); color:var(--muted); cursor:default; }
  .link { background:none; color:var(--ink); padding:0; height:auto; }
  .pill { display:inline-block; margin:20px 0 0; padding:4px 12px; border-radius:9999px; background:var(--canvas); border:1px solid var(--hairline);
    font:500 13px/1.4 var(--sans); color:var(--ink); }
  .pill:empty { display:none; }
  .status { margin:16px 0 0; font-size:14px; color:var(--muted); min-height:1.55em; }
  .status.ok::before { content:""; display:inline-block; width:8px; height:8px; margin-right:8px; border-radius:50%; background:var(--teal); }
  .status.err { color:var(--error); }
  [hidden] { display:none !important; }
  #timetable { display:none; margin-top:32px; }
  .cap { font:500 12px/1.4 var(--sans); letter-spacing:1.5px; text-transform:uppercase; color:var(--muted); }
  .hero { background:var(--dark); color:var(--on-dark); border-radius:12px; padding:24px 28px; display:flex; justify-content:space-between; align-items:center; gap:16px; flex-wrap:wrap; }
  .hero .cap { color:var(--on-dark-soft); }
  .hero-opp { font:400 36px/1.15 var(--serif); letter-spacing:-0.5px; margin:8px 0 6px; color:var(--on-dark); }
  .hero-meta { color:var(--on-dark-soft); font-size:15px; display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
  .tag { display:inline-block; padding:1px 10px; border-radius:9999px; background:var(--surface-card); color:var(--body); font:500 12px/1.6 var(--sans); }
  .hero .tag { background:var(--dark-elevated); color:var(--on-dark); }
  .group { margin-top:32px; }
  .group .cap { margin:0 4px 12px; }
  ul.rows { list-style:none; margin:0; padding:0; }
  .up { display:flex; align-items:center; gap:16px; padding:12px 14px; border:1px solid var(--hairline); border-radius:12px; background:var(--canvas); margin-bottom:8px; }
  .tile { width:48px; height:52px; border-radius:8px; background:var(--surface-card); display:flex; flex-direction:column; align-items:center; justify-content:center; flex:none; }
  .tile b { font:400 21px/1 var(--serif); color:var(--ink); }
  .tile span { font:500 10px/1 var(--sans); letter-spacing:1px; text-transform:uppercase; color:var(--muted); margin-top:3px; }
  .up .who { flex:1; min-width:0; }
  .up .who .name { color:var(--ink); font-size:16px; }
  .up .who .sub { color:var(--muted); font-size:13px; }
  .res { display:flex; align-items:center; gap:14px; padding:10px 4px; border-bottom:1px solid var(--hairline); color:var(--muted); font-size:15px; }
  .res .badge { width:24px; height:24px; border-radius:50%; display:flex; align-items:center; justify-content:center; font:500 11px/1 var(--sans); flex:none; background:var(--hairline); color:var(--muted); }
  .res .badge.W { background:#e3f1e6; color:#27613a; } .res .badge.L { background:#f8e1e1; color:#8f2f2f; } .res .badge.D { background:#f9ecd6; color:#7a5a1d; }
  .res .date { width:56px; flex:none; }
  .res .opp { flex:1; min-width:0; color:var(--body); }
  .res .opp small { color:var(--muted); font-size:12px; }
  .res .score { color:var(--ink); font-weight:500; font-variant-numeric:tabular-nums; }
  .hero-actions { display:flex; gap:10px; flex-wrap:wrap; }
  .gray { background:var(--surface-card); color:var(--ink); }
  .hero .gray { background:var(--dark-elevated); color:var(--on-dark); }
  .sub { color:var(--muted); font-size:14px; }
  .chips { margin-top:16px; }
  button.chip { height:auto; padding:6px 12px; margin:0 6px 6px 0; border-radius:9999px; background:var(--canvas); color:var(--body); border:1px solid var(--hairline); font:500 13px/1.4 var(--sans); white-space:nowrap; }
  button.chip.on { background:var(--dark); color:var(--on-dark); border-color:var(--dark); }
  #lineups { display:none; margin-top:32px; }
  .lu-head { display:flex; justify-content:space-between; align-items:flex-start; gap:12px; flex-wrap:wrap; margin-top:12px; }
  .lu-head h2 { margin:0 0 4px; font-size:36px; line-height:1.1; letter-spacing:-0.5px; }
  .boards { display:grid; grid-template-columns:repeat(auto-fit, minmax(140px, 1fr)); gap:8px; margin-top:12px; }
  button.bc { display:block; height:auto; text-align:left; padding:12px; background:var(--canvas); border:1px solid var(--hairline); border-radius:12px; color:var(--ink); }
  button.bc.sel { border:2px solid var(--coral); padding:11px; }
  button.bc.unk { border-style:dashed; background:transparent; }
  button.bc > span { display:block; }
  button.bc .n { font:400 17px/1.2 var(--serif); margin:6px 0 10px; min-height:41px; }
  button.bc.unk .n { color:var(--muted); font-style:italic; }
  .bar { height:4px; border-radius:2px; background:var(--surface-card); overflow:hidden; }
  .bar i { display:block; height:100%; background:var(--coral); }
  button.bc.unk .bar i { background:#b4aea0; }
  button.bc .pct { font-size:12px; color:var(--muted); margin-top:6px; }
  .alts { background:var(--surface-card); border-radius:12px; padding:14px 18px; margin-top:12px; }
  .alt { display:flex; align-items:center; gap:12px; padding:5px 0; color:var(--ink); font-size:15px; }
  .alt .nm { width:min(200px, 45%); flex:none; }
  .alt .nm.ph { color:var(--muted); font-style:italic; }
  .alt .bar { flex:1; background:var(--canvas); }
  .alt .pc { width:38px; text-align:right; color:var(--muted); font-size:13px; }
  table.m { width:100%; border-collapse:collapse; font-size:14px; font-variant-numeric:tabular-nums; }
  table.m th { font:500 11px/1.4 var(--sans); letter-spacing:1px; text-transform:uppercase; color:var(--muted); text-align:right; padding:8px 8px; border-bottom:1px solid var(--hairline); white-space:nowrap; }
  table.m th.selcol { color:var(--coral-active); }
  table.m th:first-child, table.m td:first-child { text-align:left; }
  table.m td { padding:8px; text-align:right; border-bottom:1px solid var(--surface-card); color:var(--ink); }
  table.m td.z { color:#c9c4b8; } table.m td.a { font-weight:500; } table.m td.ph { font-style:italic; color:var(--muted); }
  table.m td.pick { outline:2px solid var(--coral); outline-offset:-2px; }
  .ln { display:flex; gap:12px; padding:9px 0; border-bottom:1px solid var(--surface-card); font-size:14px; color:var(--body); }
  .ln b { width:52px; flex:none; font-weight:400; color:var(--muted); }
  .ln span { flex:1; min-width:0; }
  .back { display:inline-flex; align-items:center; gap:6px; height:36px; padding:0 14px 0 10px; border-radius:8px; background:var(--canvas); border:1px solid var(--hairline); color:var(--ink); font:500 14px/1 var(--sans); }
  .back:active { background:var(--surface-card); }
  .exp { display:flex; align-items:center; justify-content:center; gap:8px; width:100%; height:40px; padding:0; margin-top:8px; border:0; border-radius:8px; background:var(--surface-card); color:var(--ink); font:500 14px/1 var(--sans); }
  .exp:active { background:var(--surface-strong); }
  .exp.foot { margin-top:0; border-radius:0 0 8px 8px; }
  #result { display:none; margin-top:48px; background:var(--dark); color:var(--on-dark); border-radius:12px; padding:24px; }
  #result .head { display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; margin-bottom:16px; }
  #result h2 { margin:0; color:var(--on-dark); }
  #result .actions { display:flex; gap:10px; flex-wrap:wrap; }
  .on-dark { display:inline-flex; align-items:center; height:40px; padding:0 20px; border-radius:8px; background:var(--dark-elevated);
    color:var(--on-dark); font:500 14px/1 var(--sans); text-decoration:none; }
  footer { max-width:912px; width:calc(100% - 48px); margin:0 auto 40px; padding-top:20px; border-top:1px solid var(--hairline); font-size:13px; color:var(--muted); }
  body.hosted #quit { display:none !important; }
  .app-only { display:none !important; }
  body.app .app-only { display:inline-flex !important; }
  body.app .web-only { display:none !important; }
  iframe { display:block; width:100%; height:78vh; border:0; border-radius:8px; background:var(--dark-soft); }
  @media (max-width:767px) { h1 { font-size:32px; } .card { padding:24px; } .row > div { flex:1 1 100%; } }
</style></head>
<body>
  <div class="nav"><div class="in"><span class="brand">
      <svg width="30" height="30" viewBox="100 100 824 824" role="img" aria-label="Chess rook">
        <rect x="100" y="100" width="824" height="824" rx="185" fill="#cc785c"/>
        <g fill="#faf9f5" transform="translate(512 505) scale(1.2) translate(-512 -505)">
          <path d="M352 250H422V300H477V250H547V300H602V250H672V360H352Z"/><polygon points="396,374 628,374 648,626 376,626"/>
          <rect x="348" y="638" width="328" height="48" rx="12"/><rect x="316" y="698" width="392" height="62" rx="18"/>
        </g>
      </svg>
      <span class="word">Opposition scouting</span></span>
    <button id="quit" class="icon web-only" title="Quit" aria-label="Quit">
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3v9"/><path d="M6.4 6.6a8 8 0 1 0 11.2 0"/></svg>
    </button></div></div>
  <main>
    <h1>Pick a team</h1>
    <div class="card">
      <div class="row">
        <div class="combo">
          <label for="team">Team</label>
          <input id="team" role="combobox" aria-expanded="false" aria-controls="list" aria-autocomplete="list" autocomplete="off"
                 spellcheck="false" placeholder="Start typing, for example Leeds D" disabled>
          <ul id="list" class="list" role="listbox" hidden></ul>
        </div>
      </div>
      <p class="status" id="status">Loading teams from the league site…</p>
    </div>

    <section id="timetable">
      <div class="hero" id="hero">
        <div>
          <div class="cap" id="hero-cap"></div>
          <div class="hero-opp" id="hero-opp"></div>
          <div class="hero-meta"><span id="hero-when"></span><span class="tag" id="hero-venue"></span></div>
        </div>
        <div class="hero-actions"><button id="lineups-btn" class="primary">Line Ups</button><button id="go" class="gray js-pdf">Create PDF</button></div>
      </div>
      <div class="group" id="coming">
        <div class="cap" id="coming-cap"></div>
        <ul class="rows" id="coming-list"></ul>
        <button class="exp" id="coming-more" hidden></button>
      </div>
      <div class="group" id="results">
        <div class="cap">Results</div>
        <ul class="rows" id="results-list"></ul>
        <button class="exp" id="results-more" hidden></button>
      </div>
    </section>

    <section id="lineups">
      <button class="back" id="lu-back"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 6l-6 6 6 6"/></svg>Timetable</button>
      <div class="lu-head">
        <div><h2 id="lu-title"></h2><div class="sub" id="lu-sub"></div></div>
        <button class="gray js-pdf" id="go2">Create PDF</button>
      </div>
      <div class="chips" id="lu-chips"></div>
      <div id="lu-empty" class="sub" hidden>They haven't played a match yet, so there are no line-ups to show.</div>
      <div id="lu-body">
        <div class="cap" style="margin-top:14px">Most likely line-up &middot; tap a board</div>
        <div class="boards" id="lu-boards"></div>
        <div class="alts" id="lu-alts"></div>
        <div class="group">
          <div class="cap">All players</div>
          <table class="m"><thead id="lu-thead"></thead><tbody id="lu-tbody"></tbody></table>
          <button class="exp foot" id="lu-more-players" hidden></button>
        </div>
        <div class="group">
          <div class="cap">Their line-ups so far</div>
          <div id="lu-history"></div>
          <button class="exp" id="lu-more-history" hidden></button>
        </div>
      </div>
    </section>

    <div id="result">
      <div class="head">
        <h2 id="rtitle"></h2>
        <div class="actions">
          <a id="dl" class="on-dark web-only" download>Download PDF</a><a id="open" class="on-dark web-only" target="_blank" rel="noopener">Open in new tab</a>
          <button id="save" class="on-dark app-only">Save PDF…</button><button id="openapp" class="on-dark app-only">Open PDF</button>
        </div>
      </div>
      <iframe id="pdf" title="Scouting PDF"></iframe>
    </div>
  </main>
  <footer>Created by Todor Stanev</footer>
<script>
const T = "__TOKEN__";
const HOSTED = __HOSTED__;  // true when served from the web (Vercel) instead of from your own computer
if (HOSTED) document.body.classList.add("hosted");
const $ = (id) => document.getElementById(id);
let all = [], shown = [], active = -1, chosen = null;

function markApp() { document.body.classList.add("app"); }
if (window.pywebview) markApp();
addEventListener("pywebviewready", markApp);

function status(msg, kind) { const s = $("status"); s.textContent = msg; s.className = "status" + (kind ? " " + kind : ""); }
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }

async function get(path, params) {
  const q = new URLSearchParams({ ...params, t: T });
  let r;
  try { r = await fetch(path + "?" + q); }
  catch (e) { throw new Error("the app has stopped. Close this window and open Chess Scouting again."); }
  if (!r.ok) throw new Error((await r.text()) || r.statusText);
  return r;
}

/* ---- suggestions ---- */
// A typed word matches a word that starts with it ("d" finds "Leeds D" but not "Leeds A"),
// or, from 3 letters, text inside a word ("wood" finds "Alwoodley").
function hasWord(text, w) {
  const parts = text.toLowerCase().split(/\s+/);
  return parts.some((p) => p.startsWith(w)) || (w.length >= 3 && text.toLowerCase().includes(w));
}
function matches() {
  const words = $("team").value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const byName = all.filter((t) => words.every((w) => hasWord(t.team, w)));
  if (byName.length) return byName;
  return all.filter((t) => words.every((w) => hasWord(t.team + " " + t.competition, w)));  // e.g. "division 3"
}
function renderList() {
  const list = $("list"); list.replaceChildren();
  shown = matches();
  if (!shown.length) { list.append(el("li", "none", "No team matches that.")); active = -1; return; }
  if (active < 0 || active >= shown.length) active = 0;
  let group = null;
  shown.forEach((t, i) => {
    if (t.group !== group) { group = t.group; list.append(el("li", "grp", group === "__HOME__" ? "Your club" : group)); }
    const li = el("li"); li.id = "opt-" + i; li.setAttribute("role", "option");
    li.setAttribute("aria-selected", i === active ? "true" : "false");
    li.append(el("span", "", t.team), el("span", "comp", t.competition));
    li.addEventListener("mousedown", (e) => { e.preventDefault(); choose(t); });
    list.append(li);
  });
  $("team").setAttribute("aria-activedescendant", "opt-" + active);
  const cur = $("opt-" + active); if (cur) cur.scrollIntoView({ block: "nearest" });
}
function openList() { renderList(); $("list").hidden = false; $("team").setAttribute("aria-expanded", "true"); }
function closeList() { $("list").hidden = true; $("team").setAttribute("aria-expanded", "false"); }

$("team").addEventListener("focus", () => { if (all.length) openList(); });
$("team").addEventListener("blur", closeList);
$("team").addEventListener("input", () => {
  if (chosen && $("team").value !== chosen.team) { chosen = null; $("timetable").style.display = "none"; $("lineups").style.display = "none"; $("result").style.display = "none"; }
  active = 0; openList();
});
$("team").addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown") { e.preventDefault(); if ($("list").hidden) openList(); else { active = Math.min(active + 1, shown.length - 1); renderList(); } }
  else if (e.key === "ArrowUp") { e.preventDefault(); active = Math.max(active - 1, 0); renderList(); }
  else if (e.key === "Enter") { if (!$("list").hidden && shown[active]) { e.preventDefault(); choose(shown[active]); } else if (chosen) makePdf(); }
  else if (e.key === "Escape") closeList();
});

async function choose(t) {
  chosen = t; $("team").value = t.team; closeList();
  $("result").style.display = "none"; $("lineups").style.display = "none";
  $("timetable").dataset.ready = ""; $("lineups").dataset.ready = ""; lu = null;
  await loadTimetable(t);
}

/* ---- timetable ---- */
const SHOW_COMING = 3, SHOW_RESULTS = 4;
const WORDS = { W: "Won", D: "Drawn", L: "Lost" };
function when(n) { return n === 0 ? "today" : n === 1 ? "tomorrow" : n > 1 ? "in " + n + " days" : ""; }

function buildComing(x) {
  const li = el("li", "up");
  const tile = el("div", "tile"); tile.append(el("b", "", x.day), el("span", "", x.month));
  const who = el("div", "who"); who.append(el("div", "name", x.opponent));
  const sub = [x.weekday, x.time].filter(Boolean).join(", ") + (x.days_until != null ? " \u00b7 " + when(x.days_until) : "");
  who.append(el("div", "sub", sub));
  li.append(tile, who, el("span", "tag", x.venue));
  return li;
}
function buildResult(x) {
  const li = el("li", "res");
  const badge = el("span", "badge " + (x.outcome || ""), x.outcome || "\u2013"); badge.title = WORDS[x.outcome] || "No result yet";
  const opp = el("span", "opp", x.opponent + " "); opp.append(el("small", "", "(" + x.venue.toLowerCase() + ")"));
  li.append(badge, el("span", "date", x.day + " " + x.month), opp, el("span", "score", x.score));
  return li;
}
function chevron(up) {
  const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
  [["width", "16"], ["height", "16"], ["viewBox", "0 0 24 24"], ["fill", "none"], ["stroke", "currentColor"], ["stroke-width", "2"],
   ["stroke-linecap", "round"], ["stroke-linejoin", "round"], ["aria-hidden", "true"]].forEach(([k, v]) => svg.setAttribute(k, v));
  path.setAttribute("d", up ? "M6 15l6-6 6 6" : "M6 9l6 6 6-6"); svg.append(path);
  return svg;
}
function wireMore(more, host, extra, noun) {
  more.hidden = extra <= 0;
  if (extra <= 0) return;
  let open = false;
  const label = "Show " + extra + " " + noun;
  const paint = () => { more.replaceChildren(document.createTextNode(open ? "Show fewer" : label), chevron(open)); more.setAttribute("aria-expanded", String(open)); };
  paint();
  more.onclick = () => { open = !open; host.querySelectorAll("[data-extra]").forEach((x) => { x.hidden = !open; }); paint(); };
}
function fillList(listId, moreId, items, limit, build, noun) {
  const list = $(listId);
  list.replaceChildren();
  items.forEach((x, i) => { const li = build(x); if (i >= limit) { li.hidden = true; li.dataset.extra = "1"; } list.append(li); });
  wireMore($(moreId), list, items.length - limit, noun);
}
function renderTimetable(data) {
  const n = data.next;
  if (n) {
    $("hero-cap").textContent = "Next match";
    $("hero-opp").textContent = n.opponent;
    $("hero-when").textContent = [n.date, n.time].filter(Boolean).join(", ");
    $("hero-venue").textContent = n.venue; $("hero-venue").hidden = false; $("go").hidden = false; $("lineups-btn").hidden = false;
  } else {
    $("hero-cap").textContent = "Season finished"; $("hero-opp").textContent = data.team;
    $("hero-when").textContent = "No matches left to play"; $("hero-venue").hidden = true; $("go").hidden = true; $("lineups-btn").hidden = true;
  }
  $("coming").hidden = !data.upcoming.length;
  $("coming-cap").textContent = "Coming up";
  fillList("coming-list", "coming-more", data.upcoming, SHOW_COMING, buildComing, "more matches");
  $("results").hidden = !data.results.length;
  fillList("results-list", "results-more", data.results, SHOW_RESULTS, buildResult, "earlier results");
  $("timetable").style.display = "block"; $("timetable").dataset.ready = "1";
}
async function loadTimetable(t) {
  status("Loading the timetable\u2026");
  try {
    const data = await (await get("/api/timetable", { team: t.team, competition: t.competition })).json();
    if (!chosen || chosen.team !== t.team) return;  // they picked something else meanwhile
    renderTimetable(data);
    status(data.next ? "Press Create PDF for the scouting report." : "That team has no matches left this season.", "ok");
  } catch (e) { status("Could not load the timetable: " + e.message, "err"); }
}

/* ---- line-ups ---- */
const LU_PLAYERS = 6, LU_HISTORY = 3;
const PLACEHOLDER = { "New Player": "Unknown new player", "Default": "Board left empty" };
let lu = null, luIdx = 0, luBoard = 0;
function who(p) { return PLACEHOLDER[p] || p; }
function surname(p) { return PLACEHOLDER[p] ? p.toLowerCase() : p; }
function showView(name) {
  $("timetable").style.display = name === "timetable" ? "block" : "none";
  $("lineups").style.display = name === "lineups" ? "block" : "none";
  window.scrollTo({ top: 0 });
}
function renderLineups() {
  const o = lu.opponents[luIdx];
  $("lu-title").textContent = o.opponent;
  $("lu-sub").textContent = o.dates.map((d) => d.date + ", " + d.venue.toLowerCase()).join(" \u00b7 ") + (o.matches ? " \u00b7 based on their " + o.matches + " matches" : "");
  const chips = $("lu-chips"); chips.replaceChildren();
  lu.opponents.forEach((x, i) => {
    const d = x.dates[0];
    const b = el("button", "chip" + (i === luIdx ? " on" : ""), x.opponent + (d ? " \u00b7 " + d.day + " " + d.month : ""));
    b.onclick = () => { luIdx = i; luBoard = 0; renderLineups(); };
    chips.append(b);
  });
  $("lu-body").hidden = !o.matches; $("lu-empty").hidden = !!o.matches;
  if (!o.matches) { $("lineups").dataset.ready = "1"; return; }

  const boards = $("lu-boards"); boards.replaceChildren();
  o.boards.forEach((b, i) => {
    const top = b.options[0];
    const card = el("button", "bc" + (i === luBoard ? " sel" : "") + (top && top.placeholder ? " unk" : ""));
    const bar = el("span", "bar"), fillEl = el("i"); fillEl.style.width = (top ? top.pct : 0) + "%"; bar.append(fillEl);
    card.append(el("span", "cap", "Board " + b.board), el("span", "n", top ? who(top.player) : "No data"), bar, el("span", "pct", top ? top.pct + "%" : ""));
    card.onclick = () => { luBoard = i; renderLineups(); };
    boards.append(card);
  });
  const sel = o.boards[luBoard], alts = $("lu-alts"); alts.replaceChildren();
  alts.append(el("div", "cap", "If you play board " + sel.board));
  sel.options.slice(0, 4).forEach((x) => {
    const r = el("div", "alt"), bar = el("span", "bar"), f = el("i"); f.style.width = x.pct + "%"; bar.append(f);
    r.append(el("span", "nm" + (x.placeholder ? " ph" : ""), who(x.player)), bar, el("span", "pc", x.pct + "%"));
    alts.append(r);
  });
  if (!sel.options.length) alts.append(el("div", "sub", "Nobody has played this board yet."));

  const head = $("lu-thead"); head.replaceChildren();
  const hr = el("tr"); hr.append(el("th", "", "Player"));
  for (let i = 1; i <= lu.n_boards; i++) hr.append(el("th", i - 1 === luBoard ? "selcol" : "", "Bd " + i));
  hr.append(el("th", "", "Plays")); head.append(hr);
  const body = $("lu-tbody"); body.replaceChildren();
  const topPlayer = sel.options[0] && sel.options[0].player;
  o.players.forEach((p, ri) => {
    const tr = el("tr"); if (ri >= LU_PLAYERS) { tr.hidden = true; tr.dataset.extra = "1"; }
    tr.append(el("td", p.placeholder ? "ph" : "", who(p.player)));
    p.boards.forEach((v, i) => {
      const td = el("td", v ? "" : "z", v + "%");
      if (v) td.style.background = "rgba(204,120,92," + (Math.min(v, 100) * 0.0072).toFixed(2) + ")";
      if (i === luBoard && p.player === topPlayer) td.classList.add("pick");
      tr.append(td);
    });
    tr.append(el("td", "a", p.any + "%")); body.append(tr);
  });
  wireMore($("lu-more-players"), body, o.players.length - LU_PLAYERS, "more players");

  const hist = $("lu-history"); hist.replaceChildren();
  o.history.forEach((h, i) => {
    const r = el("div", "ln"); if (i >= LU_HISTORY) { r.hidden = true; r.dataset.extra = "1"; }
    const sp = el("span");
    h.players.forEach((p, k) => { if (k) sp.append(", "); sp.append(el(PLACEHOLDER[p] ? "i" : "span", "", surname(p))); });
    r.append(el("b", "", h.date), sp); hist.append(r);
  });
  wireMore($("lu-more-history"), hist, o.history.length - LU_HISTORY, "earlier line-ups");
  $("lineups").dataset.ready = "1";
}
async function openLineups() {
  const t = chosen; if (!t) return;
  status("Loading line-ups\u2026");
  try {
    if (!lu || lu.team !== t.team) lu = await (await get("/api/lineups", { team: t.team, competition: t.competition })).json();
    if (!chosen || chosen.team !== t.team) return;
    luIdx = 0; luBoard = 0; renderLineups(); showView("lineups"); status("");
  } catch (e) { status("Could not load the line-ups: " + e.message, "err"); }
}
$("lineups-btn").onclick = openLineups;
$("lu-back").onclick = () => showView("timetable");

/* ---- the PDF ---- */
async function makePdf() {
  const t = chosen; if (!t) return;
  document.querySelectorAll(".js-pdf").forEach((b) => { b.disabled = true; }); status("Reading line-ups and building the PDF…");
  try {
    await get("/api/pdf", { team: t.team, competition: t.competition });  // builds it, and reports any problem
    const link = "/api/pdf?" + new URLSearchParams({ team: t.team, competition: t.competition, t: T });
    $("pdf").src = link; $("open").href = link; $("dl").href = link + "&download=1";
    $("rtitle").textContent = t.team; $("result").style.display = "block"; status("Done.", "ok");
    $("result").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (e) { status("Could not create the PDF: " + e.message, "err"); }
  finally { document.querySelectorAll(".js-pdf").forEach((b) => { b.disabled = !chosen; }); }
}
$("save").onclick = async () => {
  if (!chosen) return;
  try {
    const path = await pywebview.api.save_pdf(chosen.team, chosen.competition);
    status(path ? "Saved to " + path : "Not saved.", path ? "ok" : "");
  } catch (e) { status("Could not save the PDF: " + e, "err"); }
};
$("openapp").onclick = async () => {
  if (!chosen) return;
  try { await pywebview.api.open_pdf(chosen.team, chosen.competition); }
  catch (e) { status("Could not open the PDF: " + e, "err"); }
};
document.querySelectorAll(".js-pdf").forEach((b) => { b.onclick = makePdf; });
$("quit").onclick = async () => { try { await get("/api/quit", {}); } catch (e) {} document.body.innerHTML = "<main><h1>Stopped</h1><p>You can close this tab.</p></main>"; };

/* used by the app's self-test */
window.selectTeamByName = (name) => { const t = all.find((x) => x.team === name); if (t) choose(t); return !!t; };

async function start() {
  try {
    const data = await (await get("/api/teams", {})).json();
    all = data.teams;
    $("team").disabled = false;
    status(all.length + " teams found. Start typing a team name, or click the box to see them all.");
  } catch (e) { status("Could not load teams: " + e.message, "err"); }
}
if (!HOSTED) {  // tell the local app we're still here, and when the tab closes
  setInterval(() => get("/api/ping", {}).catch(() => {}), 5000);
  addEventListener("pagehide", () => navigator.sendBeacon("/api/bye?t=" + T));
  get("/api/ping", {}).catch(() => {});
}
start();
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
            page = PAGE.replace("__TOKEN__", TOKEN).replace("__FAVICON__", FAVICON).replace("__HOME__", HOME_CLUB).replace("__HOSTED__", "false")
            return self._send(200, page, "text/html; charset=utf-8")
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
                return self._send(200, json.dumps(list_teams()), "application/json")
            if url.path == "/api/timetable":
                return self._send(200, json.dumps(timetable(q["team"], q["competition"])), "application/json")
            if url.path == "/api/lineups":
                return self._send(200, json.dumps(lineups_view(q["team"], q["competition"])), "application/json")
            if url.path == "/api/pdf":
                pdf = get_pdf(q["team"], q["competition"])
                name = core.safe(q["team"]).encode("ascii", "ignore").decode() or "scouting"
                how = "attachment" if q.get("download") else "inline"
                return self._send(200, pdf, "application/pdf", {"Content-Disposition": f'{how}; filename="{name}.pdf"'})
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


def open_file(path):
    if sys.platform == "win32":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.run(["open", path], check=False)
    else:
        subprocess.run(["xdg-open", path], check=False)


class DesktopApi:
    """What the page can ask the desktop window to do (save or open the PDF)."""

    def __init__(self, webview):
        self._webview = webview
        self._window = None

    def save_pdf(self, team, competition):
        pdf = get_pdf(team, competition)
        dialog = getattr(self._webview, "FileDialog", None)
        kind = dialog.SAVE if dialog else self._webview.SAVE_DIALOG
        chosen = self._window.create_file_dialog(kind, save_filename=f"{core.safe(team)}.pdf",
                                                 file_types=("PDF files (*.pdf)",))
        if not chosen:
            return None
        path = chosen if isinstance(chosen, str) else chosen[0]
        with open(path, "wb") as f:
            f.write(pdf)
        return path

    def open_pdf(self, team, competition):
        pdf = get_pdf(team, competition)
        path = os.path.join(tempfile.gettempdir(), f"{core.safe(team)} scouting.pdf")
        with open(path, "wb") as f:
            f.write(pdf)
        open_file(path)
        return path


def run_window(webview, selftest=None):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    api = DesktopApi(webview)
    window = webview.create_window("Opposition scouting", f"http://127.0.0.1:{port}/", js_api=api,
                                   width=1040, height=860, min_size=(720, 560),
                                   background_color="#faf9f5", text_select=True)
    api._window = window
    outcome = {"ok": False, "msg": "the window never finished loading"}

    def selftest_job(win):
        """Used by `--selftest FILE`: load the teams, pick one, check the timetable, make a PDF, close."""
        def js(code):
            try:
                return win.evaluate_js(code)
            except Exception:
                return None

        def wait_for(code, test, seconds=120):
            end = time.time() + seconds
            while time.time() < end:
                value = js(code)
                if test(value):
                    return value
                time.sleep(1)
            return js(code)

        status = lambda: js("document.getElementById('status').textContent")
        if "found" not in (wait_for("document.getElementById('status').textContent", lambda v: "found" in (v or "")) or ""):
            outcome["msg"] = f"teams did not load: {status()!r}"
            return win.destroy()
        n_teams = js("document.getElementById('team').disabled === false")
        picked = js("selectTeamByName('Leeds D')")
        ready = wait_for("document.getElementById('timetable').dataset.ready", lambda v: bool(v))
        rows = js("document.querySelectorAll('#coming-list li, #results-list li').length") if ready else 0
        hero = js("document.getElementById('hero-opp').textContent")
        expanded = js("(() => { document.getElementById('coming-more').click(); return document.querySelectorAll('#coming-list li:not([hidden])').length })()")
        js("document.getElementById('lineups-btn').click()")
        lready = wait_for("document.getElementById('lineups').dataset.ready", lambda v: bool(v))
        boards = js("document.querySelectorAll('#lu-boards .bc').length") if lready else 0
        alts = js("(() => { document.querySelectorAll('#lu-boards .bc')[2].click(); return document.querySelectorAll('#lu-alts .alt').length })()") if lready else 0
        js("document.getElementById('lu-back').click()")
        typed = js("(() => { const i = document.getElementById('team'); i.value = 'alw'; i.dispatchEvent(new Event('input')); return document.querySelectorAll('#list li[role=option]').length })()")
        js("selectTeamByName('Leeds D')")
        js("document.getElementById('go').click()")
        wait_for("document.getElementById('status').textContent", lambda v: v == "Done.")
        done, shown = status(), js("getComputedStyle(document.getElementById('result')).display")
        in_app = js("document.body.classList.contains('app')")
        outcome.update(ok=bool(n_teams and picked and rows and typed and boards and alts and expanded == 8 and done == "Done." and shown == "block"),
                       msg=f"teams_ready={n_teams!r} picked={picked!r} timetable_rows={rows!r} next={hero!r} show_more_expands_to={expanded!r} lineup_boards={boards!r} board3_options={alts!r} suggestions_for_alw={typed!r} "
                           f"status={done!r} result={shown!r} app_mode={in_app!r}")
        win.destroy()

    webview.start(selftest_job if selftest else None, (window,) if selftest else None)
    server.shutdown()
    server.server_close()
    if selftest:
        with open(selftest, "w") as f:
            f.write(("OK " if outcome["ok"] else "FAIL ") + outcome["msg"] + "\n")
        sys.exit(0 if outcome["ok"] else 1)


def run_browser():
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


def main():
    args = sys.argv[1:]
    selftest = args[args.index("--selftest") + 1] if "--selftest" in args else None
    try:
        import webview
    except Exception:
        webview = None
    if webview and "--browser" not in args:
        try:
            return run_window(webview, selftest)
        except Exception:  # no window available on this computer: use the browser instead
            if selftest:
                raise
    run_browser()


if __name__ == "__main__":
    main()
