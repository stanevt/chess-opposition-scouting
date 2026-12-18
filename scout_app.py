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
from concurrent.futures import ThreadPoolExecutor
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
            label, n_opp, n_when, n_venue = "", "", "", ""
            if nxt:
                f = nxt[0]
                home = f["home"] == team
                n_opp = (f["away"] if home else f["home"]) or "TBC"
                n_when = f"{f['date'].strftime('%a')} {f['date'].day} {f['date'].strftime('%b')}"
                n_venue = "home" if home else "away"
                label = f"{core.day_str(f['date'])} v {n_opp} ({n_venue})"
            out.append({"team": team, "competition": comp, "next": label, "next_opp": n_opp, "next_when": n_when,
                        "next_venue": n_venue, "group": HOME_CLUB if home_re.match(team) else comp})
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
               "tbc": not (f["away"] if is_home else f["home"]),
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
    lineups, n_boards, ratings = cached(("lu", comp), lambda: core.load_lineups(ORG, comp, fx))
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
        rated = ratings.get(opp, {})
        boards = []
        picks = core.best_lineup(rows, n_boards) if rows else [None] * n_boards
        for b in range(n_boards):
            options = sorted(((p, vals[b]) for p, vals, _ in rows if vals[b] > 0), key=lambda x: -x[1])
            pick = picks[b]
            boards.append({"board": b + 1,
                           # the name for this board in the single most likely line-up (no one on two boards)
                           "pick": {"player": pick[0], "pct": pick[1], "placeholder": pick[0] in core.PLACEHOLDERS,
                                    "rating": rated.get(pick[0])} if pick else None,
                           "options": [{"player": p, "pct": v, "placeholder": p in core.PLACEHOLDERS,
                                        "rating": rated.get(p)} for p, v in options[:6]]})
        out.append({"opponent": opp, "dates": dates, "matches": len(history), "boards": boards,
                    "players": [{"player": p, "boards": vals, "any": a, "placeholder": p in core.PLACEHOLDERS,
                                 "rating": rated.get(p)}
                                for p, vals, a in rows],
                    "history": [{"date": f"{d.day} {d.strftime('%b')}" if d != dt.date.min else "",
                                 "players": [bd.get(i, "") for i in range(1, n_boards + 1)]}
                                for d, bd in reversed(history)]})
    return {"team": team, "n_boards": n_boards, "opponents": out}


def season_games():
    """Every game this season, in every competition (divisions, cups, rapidplay), for the player pages."""
    def one(comp):
        try:
            fx = fixtures(comp)
        except Exception:  # individual competitions may have no fixtures table
            fx = []
        return core.games_from_cards(core.api("match", {"org": ORG, "name": comp}), fx, comp)

    def load():
        comps = list(season()["events"].values())
        with ThreadPoolExecutor(max_workers=8) as pool:  # about 10 competitions: fetch them side by side
            return [g for games in pool.map(one, comps) for g in games]

    return cached("games", load)


def player_view(name, team=""):
    """One player's season: rating, score, boards and every game, newest first."""
    rec = core.player_record(season_games(), name, team or None)
    if not rec["games"]:
        raise ValueError(f"No games found for {name} this season.")
    games = []
    for g in rec["games"]:
        d = g["date"]
        games.append({"day": str(d.day) if d else "", "month": d.strftime("%b") if d else "",
                      "opponent": g["opponent"], "opp_rating": g["opp_rating"], "opp_team": g["opp_team"] or "",
                      "opp_link": g["opponent"] not in core.NOT_PLAYERS,
                      "match": g["match"], "competition": g["competition"], "board": g["board"] if g["team"] else None,
                      "outcome": None if g["score"] is None else "W" if g["score"] == 1 else "D" if g["score"] == 0.5 else "L",
                      "default": g["default"]})
    boards = rec["boards"]
    usual = max(boards, key=lambda b: boards[b][0]) if boards else None
    first = rec["first_rating_date"]
    # a bare club name ("Farsley", from a cup) adds nothing next to one of its teams ("Farsley A")
    teams = [t for t in rec["teams"] if not (core.club_of(t) == t and any(o != t and core.club_of(o) == t for o in rec["teams"]))]
    return {"player": name, "teams": teams, "played": rec["played"],
            "points": rec["points"], "wins": rec["wins"], "draws": rec["draws"], "losses": rec["losses"],
            "rating": rec["rating"],
            "rating_change": rec["rating"] - rec["first_rating"] if rec["rating"] and rec["first_rating"] else None,
            "rating_since": first.strftime("%B") if first else "",
            "avg_opp": rec["avg_opp"], "performance": rec["performance"], "performance_games": rec["performance_games"],
            "usual_board": usual, "usual_board_games": boards[usual][0] if usual else 0,
            "board_games": sum(v[0] for v in boards.values()),
            "boards": [{"board": b, "games": boards.get(b, (0, 0))[0], "points": boards.get(b, (0, 0))[1]}
                       for b in range(1, max(boards, default=0) + 1)],
            "games": games}


def make_pdf(team, comp):
    fx = fixtures(comp)
    upcoming = core.upcoming_for(team, fx)
    if not upcoming:
        raise ValueError(f"{team} has no fixtures left this season.")
    lineups, n_boards, ratings = cached(("lu", comp), lambda: core.load_lineups(ORG, comp, fx))
    buf = io.BytesIO()
    core.build_pdf(buf, team, upcoming, lineups, n_boards, ratings)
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
  .nav { position:sticky; top:0; z-index:10; height:56px; background:var(--canvas); border-bottom:1px solid transparent; }
  .nav.scrolled { border-bottom-color:var(--hairline); }
  .nav .in { max-width:960px; height:100%; margin:0 auto; padding:0 24px; display:flex; align-items:center; justify-content:space-between; }
  button.brand { display:flex; align-items:center; gap:10px; color:var(--ink); height:auto; padding:0; border:0; background:none; cursor:pointer; flex:none; }
  /* each screen's own back button is shown in the bar under the navbar (#subbar), so it stays in reach while
     scrolling; the page's title appears small next to it once the big title has scrolled away */
  #team-view > .back, #lineups > .back, #player > .back, #report > .back { display:none; }
  .subbar { position:sticky; top:56px; z-index:9; height:52px; background:rgba(250,249,245,.94);
    -webkit-backdrop-filter:blur(10px); backdrop-filter:blur(10px); border-bottom:1px solid transparent; transition:border-color .2s; }
  .subbar .in { max-width:960px; height:100%; margin:0 auto; padding:0 24px; display:flex; align-items:center; gap:14px; }
  .subbar .back { flex:none; max-width:min(240px, 45vw); }
  #sub-back-label { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .subbar .t { min-width:0; color:var(--ink); font:400 18px/1.2 var(--serif); white-space:nowrap; overflow:hidden; text-overflow:ellipsis;
    opacity:0; transform:translateY(4px); transition:opacity .2s, transform .2s; }
  .subbar.titled { border-bottom-color:var(--hairline); }
  .subbar.titled .t { opacity:1; transform:none; }
  body.deep .nav.scrolled { border-bottom-color:transparent; }
  body.deep main { padding-top:16px; }
  @media (prefers-reduced-motion: reduce) { .subbar .t { transition:none; } }
  .brand svg { display:block; flex:none; }
  button.icon { display:inline-flex; align-items:center; justify-content:center; width:36px; height:36px; padding:0; border-radius:50%;
    background:var(--canvas); color:var(--ink); border:1px solid var(--hairline); }
  button.icon:active { background:var(--surface-card); }
  main { max-width:960px; margin:0 auto; padding:32px 24px 24px; }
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
  ul.list { position:absolute; z-index:5; left:0; right:0; top:100%; margin:8px 0 0; padding:8px; list-style:none; background:#fff;
    border:1px solid var(--hairline); border-radius:14px; max-height:360px; overflow:auto; box-shadow:0 8px 24px rgba(20,20,19,.10); }
  ul.list[hidden] { display:none; }
  ul.list li { display:flex; justify-content:space-between; align-items:baseline; gap:12px; padding:10px 12px; border-radius:9px; cursor:pointer; color:var(--ink); font-size:16px; }
  ul.list li b { font-weight:600; }
  ul.list li .comp { color:var(--muted); font-size:13px; white-space:nowrap; }
  ul.list li[aria-selected="true"] { background:var(--surface-card); }
  ul.list li.grp { cursor:default; padding:10px 12px 4px; font:500 12px/1.4 var(--sans); letter-spacing:1.5px; text-transform:uppercase; color:var(--muted); }
  ul.list li.none { cursor:default; color:var(--muted); }
  .landing { position:relative; padding:24px 0 8px; }
  .landing h1 { font-size:48px; max-width:470px; margin:0 0 26px; }
  .landing .board { position:absolute; right:0; top:22px; }
  .landing .combo { flex:none; width:100%; }
  .sf { display:flex; align-items:center; gap:12px; height:56px; padding:0 18px; background:#fff; border:1px solid var(--hairline); border-radius:14px;
    box-shadow:0 1px 0 rgba(20,20,19,.04), 0 6px 18px rgba(20,20,19,.06); }
  .sf:focus-within { border-color:var(--ink); }
  .sf > svg { color:var(--muted); flex:none; }
  .sf input { flex:1; height:100%; padding:0; border:0; background:transparent; font:400 17px/1.4 var(--sans); }
  .sf input:focus { outline:none; }
  .kbd { flex:none; font:500 11px/1 var(--sans); color:var(--muted); border:1px solid var(--hairline); border-radius:5px; padding:3px 7px; }
  #search { min-height:70vh; }
  #home { margin-top:36px; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(170px, 1fr)); gap:12px; margin-top:12px; }
  button.tc { display:block; height:auto; text-align:left; padding:16px 18px; background:var(--surface-card); border:0; border-radius:12px; color:var(--ink); }
  button.tc:active { background:var(--surface-strong); }
  button.tc > span { display:block; }
  .tc .n { font:400 26px/1.1 var(--serif); }
  .tc .d { font-size:12px; color:var(--muted); margin-top:3px; }
  .tc .nx { margin-top:16px; font-size:14px; line-height:1.4; color:var(--ink); }
  .tc .nx small { display:block; color:var(--muted); font-size:12px; margin-top:2px; }
  button { font:500 14px/1 var(--sans); height:40px; padding:0 20px; border-radius:8px; border:1px solid transparent; cursor:pointer; }
  button:focus-visible, a:focus-visible { outline:2px solid var(--ink); outline-offset:2px; }
  .primary { background:var(--coral); color:#fff; }
  .primary:active { background:var(--coral-active); }
  .primary:disabled { background:var(--hairline); color:var(--muted); cursor:default; }
  .link { background:none; color:var(--ink); padding:0; height:auto; }
  .pill { display:inline-block; margin:20px 0 0; padding:4px 12px; border-radius:9999px; background:var(--canvas); border:1px solid var(--hairline);
    font:500 13px/1.4 var(--sans); color:var(--ink); }
  .pill:empty { display:none; }
  .status { margin:12px 0 0; font-size:14px; color:var(--muted); }
  .status:empty { display:none; }
  #team-view { display:none; }
  #team-title { margin:0 0 6px; }
  #team-view > .back, #lineups > .back { margin-bottom:16px; }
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
  .up.go { cursor:pointer; transition:border-color .12s, background-color .12s; }
  .up.go:hover { border-color:var(--muted); }
  .up.go:active { background:var(--surface-card); }
  .up.go:focus-visible { outline:2px solid var(--ink); outline-offset:2px; }
  .up .chev { flex:none; color:var(--muted); display:flex; }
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
  .rt { margin-left:6px; color:var(--muted); font:400 13px/1 var(--sans); font-variant-numeric:tabular-nums; }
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
  table.m td.rt { color:var(--muted); }
  table.m td.pick { outline:2px solid var(--coral); outline-offset:-2px; }
  .tscroll { overflow-x:auto; -webkit-overflow-scrolling:touch; }
  .tscroll table.m { min-width:max-content; }
  .tscroll table.m th:first-child, .tscroll table.m td:first-child { position:sticky; left:0; background:var(--canvas); z-index:1; }
  .ln { display:flex; gap:12px; padding:9px 0; border-bottom:1px solid var(--surface-card); font-size:14px; color:var(--body); }
  .ln b { width:52px; flex:none; font-weight:400; color:var(--muted); }
  .ln span { flex:1; min-width:0; }
  .back { display:inline-flex; align-items:center; gap:6px; height:36px; padding:0 14px 0 10px; border-radius:8px; background:var(--canvas); border:1px solid var(--hairline); color:var(--ink); font:500 14px/1 var(--sans); }
  .back:active { background:var(--surface-card); }
  .exp { display:flex; align-items:center; justify-content:center; gap:8px; width:100%; height:40px; padding:0; margin-top:8px; border:0; border-radius:8px; background:var(--surface-card); color:var(--ink); font:500 14px/1 var(--sans); }
  .exp:active { background:var(--surface-strong); }
  .exp.foot { margin-top:0; border-radius:0 0 8px 8px; }
  #report { display:none; }
  #report > .back { margin-bottom:16px; }
  #report h1 { margin:0 0 6px; }
  .report-bar { position:sticky; top:56px; z-index:4; display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap;
    background:var(--canvas); padding:14px 0; margin-top:6px; }
  .report-bar .status { margin:0; }
  #report-actions { display:flex; gap:8px; flex-wrap:wrap; margin-left:auto; }
  .btn { display:inline-flex; align-items:center; height:40px; padding:0 20px; border-radius:8px; border:0; cursor:pointer; font:500 14px/1 var(--sans); text-decoration:none; }
  .btn.primary { background:var(--coral); color:#fff; }
  .btn.primary:active { background:var(--coral-active); }
  .btn.gray { background:var(--surface-card); color:var(--ink); }
  .btn.off { background:var(--hairline); color:var(--muted); pointer-events:none; }
  #report-retry { display:none; }
  #report-actions.failed > :not(#report-retry) { display:none !important; }
  #report-actions.failed #report-retry { display:inline-flex; }
  .view { background:var(--surface-strong); border-radius:12px; padding:16px; }
  .view iframe { display:block; width:100%; height:78vh; border:0; border-radius:8px; background:#fff; }
  .skel { display:flex; justify-content:center; padding:8px 0; }
  .skel .page { width:min(380px, 100%); height:min(70vh, 520px); background:#fff; border-radius:4px; padding:28px 26px; box-shadow:0 0 0 1px rgba(20,20,19,.06); }
  .skel .l { height:10px; border-radius:5px; background:var(--surface-card); margin-bottom:14px; }
  .dots { display:inline-flex; gap:5px; margin-left:8px; vertical-align:middle; }
  .dots i { width:6px; height:6px; border-radius:50%; background:var(--coral); display:inline-block; }
  @media (prefers-reduced-motion: no-preference) {
    @keyframes pulse { 50% { opacity:.35; } }
    .skel .l, .dots i { animation:pulse 1.3s ease-in-out infinite; }
    .dots i:nth-child(2) { animation-delay:.15s; } .dots i:nth-child(3) { animation-delay:.3s; }
  }
  /* player page */
  button.plink { display:inline; height:auto; padding:0; border:0; background:none; font:inherit; color:inherit; text-align:inherit; cursor:pointer;
    text-decoration:underline; text-decoration-color:var(--hairline); text-decoration-thickness:1px; text-underline-offset:3px; }
  button.plink:hover { text-decoration-color:var(--coral); }
  #player { display:none; }
  #player > .back { margin-bottom:16px; }
  .pl-head { display:flex; justify-content:space-between; align-items:flex-end; gap:24px; flex-wrap:wrap; margin:12px 0 8px; }
  .pl-head h1 { margin:0; font-size:44px; letter-spacing:-.5px; }
  .pl-meta { margin-top:10px; display:flex; gap:8px; flex-wrap:wrap; align-items:center; color:var(--muted); font-size:14px; }
  .pl-rating { text-align:right; }
  .pl-rating .big { color:var(--ink); font:400 44px/1 var(--serif); font-variant-numeric:tabular-nums; }
  .pl-rating .s { color:var(--muted); font-size:13px; margin-top:4px; }
  .pl-up { color:#27613a; } .pl-down { color:#8f2f2f; }
  #pl-next { margin:24px 0; }
  #pl-next .t { font:400 22px/1.25 var(--serif); margin-top:4px; }
  #pl-next .pc { font:400 34px/1 var(--serif); font-variant-numeric:tabular-nums; text-align:right; }
  #pl-next .pcl { color:var(--on-dark-soft); font-size:13px; text-align:right; }
  .pl-stats { display:grid; grid-template-columns:repeat(4, 1fr); gap:12px; margin:24px 0 28px; }
  #pl-next:not([hidden]) + .pl-stats { margin-top:0; }
  .pl-stat { background:var(--surface-card); border-radius:12px; padding:16px 18px; }
  .pl-stat .v { color:var(--ink); font:400 30px/1.1 var(--serif); margin-top:6px; font-variant-numeric:tabular-nums; }
  .pl-stat .s { color:var(--muted); font-size:13px; margin-top:2px; }
  .wdl { display:flex; height:6px; border-radius:3px; overflow:hidden; margin-top:10px; background:var(--canvas); }
  .wdl i { display:block; height:100%; }
  .pl-boards { display:grid; grid-template-columns:repeat(auto-fit, minmax(110px, 1fr)); gap:8px; margin:12px 0 32px; }
  .pl-bd { border:1px solid var(--hairline); border-radius:12px; padding:12px; }
  .pl-bd .n { color:var(--ink); font:400 22px/1 var(--serif); margin:8px 0 10px; font-variant-numeric:tabular-nums; }
  .pl-bd .s { color:var(--muted); font-size:12px; margin-top:6px; }
  .pl-g { display:grid; grid-template-columns:48px 1fr auto 32px; align-items:center; gap:16px; padding:12px 14px; border:1px solid var(--hairline); border-radius:12px; margin-bottom:8px; }
  .pl-g .opp { color:var(--ink); font-weight:500; }
  .pl-g .opp.ph { color:var(--muted); font-style:italic; font-weight:400; }
  .pl-g .ctx { color:var(--muted); font-size:13px; margin-top:2px; }
  .pl-g .bdc { color:var(--muted); font-size:13px; white-space:nowrap; }
  .pl-g .def { font-size:12px; color:var(--muted); margin-left:6px; }
  .pl-g .badge { width:32px; height:32px; border-radius:50%; display:flex; align-items:center; justify-content:center; font:500 13px/1 var(--sans); background:var(--hairline); color:var(--muted); }
  .pl-g .badge.W { background:#e3f1e6; color:#27613a; } .pl-g .badge.L { background:#f8e1e1; color:#8f2f2f; } .pl-g .badge.D { background:#f9ecd6; color:#7a5a1d; }
  @media (max-width:640px) {
    .pl-head h1 { font-size:34px; } .pl-rating { text-align:left; } .pl-rating .big { font-size:34px; }
    .pl-stats { grid-template-columns:repeat(2, 1fr); }
    .pl-g { grid-template-columns:48px 1fr 32px; } .pl-g .bdc { display:none; }
  }
  /* On a phone the team list is a full-screen sheet instead of a dropdown: the keyboard and Safari's address
     field cover the bottom of the screen, so the sheet is sized to the part you can actually see (--vvh, --vvt,
     set from visualViewport in fitSheet) and the results scroll inside it. */
  .cancel { display:none; }
  /* nothing else may show while the sheet is open: iOS can scroll the page under a fixed sheet while the keyboard
     slides up, and the team squares would show through at the edges */
  body.sheeting .nav, body.sheeting .subbar, body.sheeting #home, body.sheeting .landing h1, body.sheeting .landing .board,
  body.sheeting .landing .status, body.sheeting footer { visibility:hidden; }
  html.sheeting, body.sheeting { overflow:hidden; }
  body.sheeting .combo { position:fixed; z-index:50; left:0; right:0; width:auto; top:var(--vvt, 0px); height:var(--vvh, 100dvh);
    display:flex; flex-direction:column; background:var(--canvas); }
  body.sheeting .sbar { display:flex; align-items:center; gap:10px; flex:none; padding:10px 12px 10px 14px; border-bottom:1px solid var(--hairline); }
  body.sheeting .sf { flex:1; min-width:0; height:46px; padding:0 12px; box-shadow:none; border-radius:12px; }
  body.sheeting .kbd { display:none; }
  body.sheeting .cancel { display:block; flex:none; height:auto; padding:10px 2px; border:0; background:none; color:var(--coral-active); font:500 16px/1 var(--sans); }
  body.sheeting ul.list { position:static; flex:1; min-height:0; margin:0; padding:0 0 64px; max-height:none; overflow-y:auto; overscroll-behavior:contain;
    border:0; border-radius:0; box-shadow:none; background:var(--canvas); -webkit-overflow-scrolling:touch; }
  body.sheeting ul.list li { display:block; min-height:56px; padding:9px 16px; border-radius:0; border-bottom:1px solid var(--surface-card); }
  body.sheeting ul.list li .comp { display:block; margin-top:2px; white-space:normal; }
  body.sheeting ul.list li.grp { position:sticky; top:0; z-index:1; min-height:0; padding:14px 16px 6px; border-bottom:0; background:var(--canvas); }
  body.sheeting ul.list li.none { padding:20px 16px; }
  footer { display:flex; justify-content:space-between; gap:12px; flex-wrap:wrap; max-width:912px; width:calc(100% - 48px); margin:0 auto 16px; padding-top:12px; border-top:1px solid var(--hairline); font-size:13px; line-height:1.4; color:var(--muted); }
  footer a { color:inherit; text-decoration:underline; text-underline-offset:3px; }
  footer a:hover { color:var(--ink); }
  body.hosted #quit { display:none !important; }
  .app-only { display:none !important; }
  body.app .app-only { display:inline-flex !important; }
  body.app .web-only { display:none !important; }
  @media (max-width:700px) { .landing .board { display:none; } .landing h1 { font-size:34px; } }
  @media (max-width:767px) { h1 { font-size:32px; } .card { padding:24px; } .row > div { flex:1 1 100%; } }
</style></head>
<body>
  <div class="nav" id="nav"><div class="in"><button type="button" class="brand" id="home-link" title="Home" aria-label="Opposition scouting, home">
      <svg width="28" height="28" viewBox="100 100 824 824" aria-hidden="true">
        <rect x="100" y="100" width="824" height="824" rx="185" fill="#cc785c"/>
        <g fill="#faf9f5" transform="translate(512 505) scale(1.2) translate(-512 -505)">
          <path d="M352 250H422V300H477V250H547V300H602V250H672V360H352Z"/><polygon points="396,374 628,374 648,626 376,626"/>
          <rect x="348" y="638" width="328" height="48" rx="12"/><rect x="316" y="698" width="392" height="62" rx="18"/>
        </g>
      </svg></button>
    <button id="quit" class="icon web-only" title="Quit" aria-label="Quit">
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6L6 18"/><path d="M6 6l12 12"/></svg>
    </button></div></div>
  <div class="subbar" id="subbar" hidden><div class="in">
    <button type="button" class="back" id="sub-back"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5"/><path d="M11 6l-6 6 6 6"/></svg><span id="sub-back-label"></span></button>
    <span class="t" id="sub-title" aria-hidden="true"></span>
  </div></div>
  <main>
    <section id="search">
      <div class="landing">
        <svg class="board" width="168" height="56" viewBox="0 0 168 56" aria-hidden="true"><g fill="#efe9de"><rect x="0" y="0" width="28" height="28"/><rect x="56" y="0" width="28" height="28"/><rect x="112" y="0" width="28" height="28"/><rect x="28" y="28" width="28" height="28"/><rect x="84" y="28" width="28" height="28"/><rect x="140" y="28" width="28" height="28"/></g></svg>
        <h1>Know who you'll face.</h1>
        <div class="combo">
          <div class="sbar"><div class="sf">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
            <input id="team" role="combobox" aria-label="Search for a team" aria-expanded="false" aria-controls="list" aria-autocomplete="list"
                   autocomplete="off" spellcheck="false" placeholder="Loading teams&hellip;" disabled>
            <span class="kbd" aria-hidden="true">/</span>
          </div><button type="button" class="cancel" id="cancel">Cancel</button></div>
          <ul id="list" class="list" role="listbox" hidden></ul>
        </div>
        <p class="status" id="status"></p>
      </div>
      <div id="home" hidden>
        <div class="cap">__HOME__ teams</div>
        <div class="grid" id="home-grid"></div>
      </div>
    </section>

    <section id="team-view">
      <button class="back" id="back-search"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5"/><path d="M11 6l-6 6 6 6"/></svg>Back to search</button>
      <h1 id="team-title"></h1>
      <div class="sub" id="team-comp"></div>
      <p class="status" id="status-team"></p>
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
    </section>

    <section id="lineups">
      <button class="back" id="lu-back"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5"/><path d="M11 6l-6 6 6 6"/></svg>Timetable</button>
      <p class="status" id="status-lu"></p>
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
          <div class="tscroll"><table class="m"><thead id="lu-thead"></thead><tbody id="lu-tbody"></tbody></table></div>
          <button class="exp foot" id="lu-more-players" hidden></button>
        </div>
        <div class="group">
          <div class="cap">Their line-ups so far</div>
          <div id="lu-history"></div>
          <button class="exp" id="lu-more-history" hidden></button>
        </div>
      </div>
    </section>

    <section id="player">
      <button class="back" id="pl-back"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5"/><path d="M11 6l-6 6 6 6"/></svg><span id="pl-back-label">Line Ups</span></button>
      <p class="status" id="status-pl"></p>
      <div id="pl-body" hidden>
        <div class="pl-head">
          <div><h1 id="pl-name"></h1><div class="pl-meta" id="pl-meta"></div></div>
          <div class="pl-rating" id="pl-rating"><div class="cap">Rating</div><div class="big" id="pl-rating-v"></div><div class="s" id="pl-rating-s"></div></div>
        </div>
        <div class="hero" id="pl-next" hidden>
          <div><div class="cap">Next against you</div><div class="t" id="pl-next-t"></div></div>
          <div><div class="pc" id="pl-next-pc"></div><div class="pcl" id="pl-next-l"></div></div>
        </div>
        <div class="pl-stats" id="pl-stats"></div>
        <div class="cap">Boards played</div>
        <div class="pl-boards" id="pl-boards"></div>
        <div class="cap">Games this season</div>
        <div style="margin-top:12px" id="pl-games"></div>
        <button class="exp" id="pl-more" hidden></button>
      </div>
    </section>

    <section id="report">
      <button class="back" id="report-back"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5"/><path d="M11 6l-6 6 6 6"/></svg><span id="report-back-label">Timetable</span></button>
      <h1 id="report-title"></h1>
      <div class="sub" id="report-sub">Scouting report</div>
      <div class="report-bar">
        <p class="status" id="report-msg"></p>
        <div id="report-actions">
          <a id="dl" class="btn primary web-only" download>Download PDF</a><a id="open" class="btn gray web-only" target="_blank" rel="noopener">Open in new tab</a>
          <button id="save" class="btn primary app-only">Save PDF</button><button id="openapp" class="btn gray app-only">Open PDF</button>
          <button id="report-retry" class="btn primary">Try again</button>
        </div>
      </div>
      <div class="view" id="viewer">
        <div class="skel" id="skel"><div class="page"><div class="l" style="width:42%;height:16px"></div><div class="l" style="width:14%;height:4px;margin-bottom:22px"></div><div class="l"></div><div class="l"></div><div class="l"></div><div class="l" style="width:70%"></div><div class="l"></div><div class="l"></div></div></div>
        <iframe id="pdf" title="Scouting report" hidden></iframe>
      </div>
    </section>
  </main>
  <footer><span>Created by Todor Stanev</span><a href="https://github.com/stanevt/chess-opposition-scouting" target="_blank" rel="noopener">View on GitHub</a></footer>
<script>
const T = "__TOKEN__";
const HOSTED = __HOSTED__;  // true when served from the web (Vercel) instead of from your own computer
if (HOSTED) document.body.classList.add("hosted");
const $ = (id) => document.getElementById(id);
const HOME = "__HOME__";  // your club: its teams are shown first
let all = [], shown = [], active = -1, chosen = null, tt = null;

function markApp() { document.body.classList.add("app"); }
if (window.pywebview) markApp();
addEventListener("pywebviewready", markApp);

let view = "search";
function status(msg, kind) {  // the message sits under the back button of whichever screen is showing
  document.querySelectorAll(".status").forEach((x) => { x.textContent = ""; x.className = "status"; });
  const s = $(view === "search" ? "status" : view === "lineups" ? "status-lu" : view === "player" ? "status-pl" : view === "report" ? "report-msg" : "status-team");
  s.textContent = msg || ""; s.className = "status" + (kind ? " " + kind : "");
}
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
function highlight(text, words) {  // the part you typed, in bold
  const low = text.toLowerCase(), spans = [];
  words.forEach((w) => {
    const m = new RegExp("(^|\\s)" + w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).exec(low);
    const i = m ? m.index + m[1].length : (w.length >= 3 ? low.indexOf(w) : -1);
    if (i >= 0) spans.push([i, i + w.length]);
  });
  spans.sort((a, b) => a[0] - b[0]);
  const out = document.createDocumentFragment(); let pos = 0;
  spans.forEach(([a, b]) => {
    if (b <= pos) return;
    a = Math.max(a, pos);
    out.append(document.createTextNode(text.slice(pos, a)), el("b", "", text.slice(a, b))); pos = b;
  });
  out.append(document.createTextNode(text.slice(pos)));
  return out;
}
function renderList() {
  const list = $("list"); list.replaceChildren();
  const words = $("team").value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  shown = matches();
  if (!shown.length) { list.append(el("li", "none", "No team matches that.")); active = -1; return; }
  if (active < 0 || active >= shown.length) active = 0;
  let group = null;
  shown.forEach((t, i) => {
    if (t.group !== group) { group = t.group; list.append(el("li", "grp", group === HOME ? HOME + " teams" : group)); }
    const li = el("li"); li.id = "opt-" + i; li.setAttribute("role", "option");
    li.setAttribute("aria-selected", i === active ? "true" : "false");
    const nm = el("span"); nm.append(highlight(t.team, words));
    li.append(nm, el("span", "comp", t.next_opp ? t.next_when + " \u00b7 v " + t.next_opp : "Season finished"));
    li.addEventListener("mousedown", (e) => { e.preventDefault(); choose(t); });
    list.append(li);
  });
  $("team").setAttribute("aria-activedescendant", "opt-" + active);
  const cur = $("opt-" + active); if (cur) cur.scrollIntoView({ block: "nearest" });
}
/* On a phone the list is a full-screen sheet (see the CSS); everywhere else it is the dropdown. */
const PHONE = matchMedia("(max-width:700px), (pointer:coarse) and (max-height:520px)");
const sheeting = () => document.body.classList.contains("sheeting");
function fitSheet() {  // the sheet is exactly the part of the screen not covered by the keyboard
  const vv = window.visualViewport, r = document.documentElement.style;
  r.setProperty("--vvh", (vv ? vv.height : innerHeight) + "px");
  r.setProperty("--vvt", (vv ? vv.offsetTop : 0) + "px");
}
if (window.visualViewport) { visualViewport.addEventListener("resize", fitSheet); visualViewport.addEventListener("scroll", fitSheet); }
function setSheet(on) {
  document.documentElement.classList.toggle("sheeting", on); document.body.classList.toggle("sheeting", on);
  if (on) { fitSheet(); window.scrollTo({ top: 0 }); }
}
function openList() {
  if (PHONE.matches && !sheeting()) setSheet(true);
  renderList(); $("list").hidden = false; $("team").setAttribute("aria-expanded", "true");
  if (sheeting()) $("list").scrollTop = 0;
}
function closeList() { setSheet(false); $("list").hidden = true; $("team").setAttribute("aria-expanded", "false"); }

$("team").addEventListener("focus", () => { if (all.length) openList(); });
$("team").addEventListener("blur", () => { if (!sheeting()) closeList(); });  // the sheet stays open when the keyboard goes away
$("cancel").addEventListener("click", () => { $("team").value = ""; $("team").blur(); closeList(); });
// dragging the results puts the keyboard away, so you can see all of them
$("list").addEventListener("touchmove", () => { if (sheeting() && document.activeElement === $("team")) $("team").blur(); }, { passive: true });
$("team").addEventListener("input", () => { active = 0; openList(); });
$("team").addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown") { e.preventDefault(); if ($("list").hidden) openList(); else { active = Math.min(active + 1, shown.length - 1); renderList(); } }
  else if (e.key === "ArrowUp") { e.preventDefault(); active = Math.max(active - 1, 0); renderList(); }
  else if (e.key === "Enter") { if (!$("list").hidden && shown[active]) { e.preventDefault(); choose(shown[active]); } }
  else if (e.key === "Escape") closeList();
});

async function choose(t) {
  chosen = t; closeList(); lu = null;
  if (document.activeElement === $("team")) $("team").blur();  // so the keyboard goes away on a phone
  $("team").value = t.team;
  resetReport(); $("timetable").style.display = "none";
  $("timetable").dataset.ready = ""; $("lineups").dataset.ready = "";
  $("team-title").textContent = t.team; $("team-comp").textContent = t.competition;
  showView("team");
  await loadTimetable(t);
}
function backToSearch(focus = true) {
  chosen = null; lu = null;
  resetReport();
  $("timetable").style.display = "none"; $("timetable").dataset.ready = ""; $("lineups").dataset.ready = "";
  $("team").value = "";
  showView("search"); status("");
  if (focus && !PHONE.matches) $("team").focus();  // focusing opens the team list, so Home leaves it closed
}
$("back-search").onclick = () => backToSearch();
$("home-link").onclick = () => { if (view !== "search") backToSearch(false); };
$("sub-back").onclick = () => {  // does what the current screen's own back button does
  const id = { timetable: "back-search", lineups: "lu-back", player: "pl-back", report: "report-back" }[view];
  if (id) $(id).click();
};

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
  if (x.iso && !x.tbc) {  // tap a future match to see who they are likely to field
    li.classList.add("go"); li.tabIndex = 0; li.setAttribute("role", "button");
    li.setAttribute("aria-label", "Line-ups for " + x.opponent + ", " + x.date);
    const c = el("span", "chev"); c.append(chevron(false)); c.firstChild.style.transform = "rotate(-90deg)";
    li.append(c);
    li.onclick = () => openLineups(x.opponent);
    li.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openLineups(x.opponent); } };
  }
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
  tt = data;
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
    status(data.next ? "" : "That team has no matches left this season.");
  } catch (e) { status("Could not load the timetable: " + e.message, "err"); }
}

/* ---- line-ups ---- */
const LU_PLAYERS = 6, LU_HISTORY = 3;
const PLACEHOLDER = { "New Player": "Unknown new player", "Default": "Board left empty" };
let lu = null, luIdx = 0, luBoard = 0;
function who(p) { return PLACEHOLDER[p] || p; }
function surname(p) { return PLACEHOLDER[p] ? p.toLowerCase() : p; }
function showView(name) {  // "search", "team" (timetable), "lineups", "player" or "report"
  view = name === "team" ? "timetable" : name;
  $("search").style.display = name === "search" ? "block" : "none";
  $("team-view").style.display = name === "team" ? "block" : "none";
  $("lineups").style.display = name === "lineups" ? "block" : "none";
  $("report").style.display = name === "report" ? "block" : "none";
  $("player").style.display = name === "player" ? "block" : "none";
  const back = $({ team: "back-search", lineups: "lu-back", player: "pl-back", report: "report-back" }[name]);
  $("subbar").hidden = !back; $("sub-back-label").textContent = back ? back.textContent.trim() : "";
  document.body.classList.toggle("deep", !!back);
  window.scrollTo({ top: 0 });
  subTitle();
}
// the bar's small title: the screen's big title, once that has scrolled up under the bar
const TITLES = { timetable: "team-title", lineups: "lu-title", player: "pl-name", report: "report-title" };
function subTitle() {
  const h = $(TITLES[view]), bar = $("subbar");
  if (!h || bar.hidden) return;
  const gone = h.getBoundingClientRect().bottom < bar.getBoundingClientRect().bottom;
  $("sub-title").textContent = h.textContent;
  bar.classList.toggle("titled", gone && !!h.textContent);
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
    const top = b.pick;  // from the most likely line-up as a whole, so no one appears on two boards
    const card = el("button", "bc" + (i === luBoard ? " sel" : "") + (top && top.placeholder ? " unk" : ""));
    const bar = el("span", "bar"), fillEl = el("i"); fillEl.style.width = (top ? top.pct : 0) + "%"; bar.append(fillEl);
    const name = el("span", "n", top ? who(top.player) : "No data");
    if (top && top.rating) name.append(el("span", "rt", String(top.rating)));
    card.append(el("span", "cap", "Board " + b.board), name, bar, el("span", "pct", top ? top.pct + "%" : ""));
    card.onclick = () => { luBoard = i; renderLineups(); };
    boards.append(card);
  });
  const sel = o.boards[luBoard], alts = $("lu-alts"); alts.replaceChildren();
  alts.append(el("div", "cap", "If you play board " + sel.board));
  sel.options.slice(0, 4).forEach((x) => {
    const r = el("div", "alt"), bar = el("span", "bar"), f = el("i"); f.style.width = x.pct + "%"; bar.append(f);
    const nm = el("span", "nm" + (x.placeholder ? " ph" : ""));
    nm.append(x.placeholder ? who(x.player) : playerLink(x.player, o.opponent));
    if (x.rating) nm.append(el("span", "rt", String(x.rating)));
    r.append(nm, bar, el("span", "pc", x.pct + "%"));
    alts.append(r);
  });
  if (!sel.options.length) alts.append(el("div", "sub", "Nobody has played this board yet."));

  const head = $("lu-thead"); head.replaceChildren();
  const hr = el("tr"); hr.append(el("th", "", "Player"), el("th", "", "Rating"));
  for (let i = 1; i <= lu.n_boards; i++) hr.append(el("th", i - 1 === luBoard ? "selcol" : "", "Bd " + i));
  hr.append(el("th", "", "Plays")); head.append(hr);
  const body = $("lu-tbody"); body.replaceChildren();
  const topPlayer = sel.pick && sel.pick.player;
  o.players.forEach((p, ri) => {
    const tr = el("tr"); if (ri >= LU_PLAYERS) { tr.hidden = true; tr.dataset.extra = "1"; }
    const nameTd = el("td", p.placeholder ? "ph" : ""); nameTd.append(p.placeholder ? who(p.player) : playerLink(p.player, o.opponent));
    tr.append(nameTd, el("td", "rt", p.rating ? String(p.rating) : ""));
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
    h.players.forEach((p, k) => { if (k) sp.append(", "); sp.append(PLACEHOLDER[p] ? el("i", "", surname(p)) : (p ? playerLink(p, o.opponent) : "")); });
    r.append(el("b", "", h.date), sp); hist.append(r);
  });
  wireMore($("lu-more-history"), hist, o.history.length - LU_HISTORY, "earlier line-ups");
  $("lineups").dataset.ready = "1";
}
async function openLineups(opponent) {
  const t = chosen; if (!t) return;
  if (typeof opponent !== "string") opponent = null;  // called straight from the Line Ups button: start with the next match
  status("Loading line-ups\u2026");
  try {
    if (!lu || lu.team !== t.team) lu = await (await get("/api/lineups", { team: t.team, competition: t.competition })).json();
    if (!chosen || chosen.team !== t.team) return;
    luIdx = Math.max(0, lu.opponents.findIndex((o) => o.opponent === opponent)); luBoard = 0;
    renderLineups(); showView("lineups"); status("");
  } catch (e) { status("Could not load the line-ups: " + e.message, "err"); }
}
$("lineups-btn").onclick = () => openLineups();
$("lu-back").onclick = () => { showView("team"); status(""); };

/* ---- player page ---- */
const PL_GAMES = 8;
let plStack = [];  // players opened one after another, so Back returns to the previous one
function fmtPts(x) { const w = Math.floor(x); return (w || x === 0 ? String(w) : "") + (x % 1 ? "\u00bd" : ""); }
function playerLink(name, team) {  // a player's name that opens their page
  const b = el("button", "plink", name); b.type = "button";
  b.onclick = (e) => { e.stopPropagation(); openPlayer(name, team); };
  return b;
}
function nextAgainstYou(name) {  // from your upcoming opponents' line-ups: how likely they play you, and where
  if (!lu || !chosen) return null;
  const order = [lu.opponents[luIdx]].concat(lu.opponents.filter((_, i) => i !== luIdx));  // the one you came from first
  const o = order.find((x) => x && x.dates.length && x.players.some((q) => q.player === name));
  const p = o && o.players.find((x) => x.player === name);
  if (!p) return null;
  const best = p.boards.reduce((bi, v, i, a) => (v > a[bi] ? i : bi), 0);
  if (!p.boards[best]) return null;
  const d = o.dates[0], home = d.venue === "Home";
  return { title: (home ? chosen.team + " v " + o.opponent : o.opponent + " v " + chosen.team) + " \u00b7 " + d.date,
           pct: p.boards[best], board: best + 1 };
}
function stat(cap, value, sub, extra) {
  const s = el("div", "pl-stat"); s.append(el("div", "cap", cap), el("div", "v", value));
  if (extra) s.append(extra);
  s.append(el("div", "s", sub)); return s;
}
function renderPlayer(p) {
  $("pl-name").textContent = p.player;
  const meta = $("pl-meta"); meta.replaceChildren();
  p.teams.forEach((t) => meta.append(el("span", "tag", t)));
  meta.append(el("span", "", "This season \u00b7 " + p.played + (p.played === 1 ? " game" : " games")));
  $("pl-rating").hidden = !p.rating;
  $("pl-rating-v").textContent = p.rating || "";
  const rs = $("pl-rating-s"); rs.replaceChildren();
  if (p.rating_change) {
    rs.append(el("span", p.rating_change > 0 ? "pl-up" : "pl-down", (p.rating_change > 0 ? "\u25b2 " : "\u25bc ") + Math.abs(p.rating_change)),
              document.createTextNode(" since " + p.rating_since));
  } else if (p.rating_since) rs.textContent = "Unchanged since " + p.rating_since;

  const nx = nextAgainstYou(p.player);
  $("pl-next").hidden = !nx;
  if (nx) { $("pl-next-t").textContent = nx.title; $("pl-next-pc").textContent = nx.pct + "%"; $("pl-next-l").textContent = "likely on board " + nx.board; }

  const stats = $("pl-stats"); stats.replaceChildren();
  const n = p.wins + p.draws + p.losses, bar = el("div", "wdl");
  [[p.wins, "#6fae7f"], [p.draws, "#e8a55a"], [p.losses, "#d07a7a"]].forEach(([k, c]) => {
    if (!k) return; const i = el("i"); i.style.width = (100 * k / n) + "%"; i.style.background = c; bar.append(i);
  });
  stats.append(stat("Score", fmtPts(p.points) + " / " + n, p.wins + " won \u00b7 " + p.draws + " drawn \u00b7 " + p.losses + " lost", n ? bar : null));
  const diff = p.performance && p.rating ? p.performance - p.rating : null;
  stats.append(stat("Performance", p.performance || "\u2013",
    diff == null ? (p.performance ? "from " + p.performance_games + " games" : "no rated games yet")
                 : Math.abs(diff) + (diff >= 0 ? " above" : " below") + " their rating"));
  stats.append(stat("Opponents", p.avg_opp || "\u2013", "average rating"));
  stats.append(stat("Usual board", p.usual_board ? "Board " + p.usual_board : "\u2013",
    p.usual_board ? p.usual_board_games + " of " + p.board_games + " team games" : ""));

  const boards = $("pl-boards"); boards.replaceChildren();
  const count = Math.max(p.boards.length, lu ? lu.n_boards : 0), most = Math.max(1, ...p.boards.map((b) => b.games));
  for (let i = 0; i < count; i++) {
    const b = p.boards[i] || { board: i + 1, games: 0, points: 0 };
    const c = el("div", "pl-bd"), bar2 = el("div", "bar"), f = el("i"); f.style.width = (100 * b.games / most) + "%"; bar2.append(f);
    c.append(el("div", "cap", "Board " + b.board), el("div", "n", String(b.games)), bar2,
             el("div", "s", b.games ? fmtPts(b.points) + " / " + b.games : "\u2013"));
    boards.append(c);
  }

  const list = $("pl-games"); list.replaceChildren();
  p.games.forEach((g, i) => {
    const r = el("div", "pl-g"); if (i >= PL_GAMES) { r.hidden = true; r.dataset.extra = "1"; }
    const tile = el("div", "tile"); tile.append(el("b", "", g.day || "?"), el("span", "", g.month));
    const mid = el("div"), opp = el("div");
    if (g.opp_link) { const a = playerLink(g.opponent, g.opp_team); a.classList.add("opp"); opp.append(a); }
    else opp.append(el("span", "opp ph", g.opponent === "Default" ? "No opponent" : who(g.opponent)));
    if (g.opp_rating) opp.append(el("span", "rt", String(g.opp_rating)));
    if (g.default) opp.append(el("span", "def", g.outcome === "W" ? "won by default" : g.outcome === "L" ? "lost by default" : "default"));
    mid.append(opp, el("div", "ctx", [g.match, g.competition].filter(Boolean).join(" \u00b7 ")));
    const badge = el("span", "badge " + (g.outcome || ""), g.outcome === "D" ? "\u00bd" : g.outcome || "\u2013");
    badge.title = WORDS[g.outcome] || "No result";
    r.append(tile, mid, el("span", "bdc", g.board ? "Board " + g.board : ""), badge);
    list.append(r);
  });
  wireMore($("pl-more"), list, p.games.length - PL_GAMES, "more games");
  $("pl-body").hidden = false; $("player").dataset.ready = "1";
}
async function loadPlayer(name, team) {
  $("pl-body").hidden = true; $("player").dataset.ready = "";
  $("pl-back-label").textContent = plStack.length > 1 ? plStack[plStack.length - 2].name : "Line Ups";
  showView("player"); status("Loading " + name + "\u2026");
  try {
    const p = await (await get("/api/player", { name: name, team: team || "" })).json();
    const top = plStack[plStack.length - 1];
    if (view !== "player" || !top || top.name !== name) return;  // they moved on meanwhile
    renderPlayer(p); status("");
  } catch (e) { status("Could not load " + name + ": " + e.message, "err"); }
}
function openPlayer(name, team) {
  if (view !== "player") plStack = [];
  plStack.push({ name: name, team: team });
  loadPlayer(name, team);
}
$("pl-back").onclick = () => {
  plStack.pop();
  const prev = plStack[plStack.length - 1];
  if (prev) loadPlayer(prev.name, prev.team);
  else { showView("lineups"); status(""); }
};

/* ---- the report (PDF) screen ---- */
let report = { team: null, ready: false, from: "team" };
function dots() { const d = el("span", "dots"); d.append(el("i"), el("i"), el("i")); return d; }
function resetReport() {
  report = { team: null, ready: false, from: "team" };
  $("report").dataset.ready = ""; $("pdf").removeAttribute("src"); $("pdf").hidden = true; $("skel").hidden = false;
}
function actions(state) {  // "off" while building, "on" when ready, "failed" when it couldn't be built
  const box = $("report-actions");
  box.classList.toggle("failed", state === "failed");
  box.querySelectorAll(".btn").forEach((b) => b.classList.toggle("off", state === "off"));
}
async function makePdf() {
  const t = chosen; if (!t) return;
  report.from = view === "lineups" ? "lineups" : "team";
  $("report-back-label").textContent = report.from === "lineups" ? "Line Ups" : "Timetable";
  $("report-title").textContent = t.team;
  showView("report");
  if (report.team === t.team && report.ready) return;  // already built: show it straight away
  report.team = t.team; report.ready = false;
  await buildReport(t);
}
async function buildReport(t) {
  const pages = tt ? 1 + new Set([tt.next].concat(tt.upcoming).filter(Boolean).map((x) => x.opponent)).size : 0;
  $("report-sub").textContent = "Scouting report"; $("report").dataset.ready = "";
  actions("off"); $("viewer").hidden = false; $("pdf").hidden = true; $("pdf").removeAttribute("src"); $("skel").hidden = false;
  status("Building the report"); $("report-msg").append(dots());
  try {
    await get("/api/pdf", { team: t.team, competition: t.competition });  // builds it, and reports any problem
    if (!chosen || chosen.team !== t.team) return;
    const link = "/api/pdf?" + new URLSearchParams({ team: t.team, competition: t.competition, t: T });
    const show = () => { $("skel").hidden = true; $("pdf").hidden = false; };
    $("pdf").onload = show; setTimeout(show, 2500);
    $("pdf").src = link; $("open").href = link; $("dl").href = link + "&download=1";
    report.ready = true; $("report").dataset.ready = "1";
    $("report-sub").textContent = "Scouting report" + (pages ? " \u00b7 " + pages + " pages" : "");
    status(""); actions("on");
  } catch (e) {
    $("viewer").hidden = true; actions("failed");
    status("Could not build the report: " + e.message, "err");
  }
}
$("report-retry").onclick = () => { if (chosen) { report.ready = false; buildReport(chosen); } };
$("report-back").onclick = () => { showView(report.from); status(""); };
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

function renderHome() {  // one card for each of your club's teams
  const mine = all.filter((t) => t.group === HOME), grid = $("home-grid");
  grid.replaceChildren(); $("home").hidden = !mine.length;
  mine.forEach((t) => {
    const b = el("button", "tc"), nx = el("span", "nx");
    if (t.next_opp) nx.append(document.createTextNode(t.next_opp), el("small", "", t.next_when + " \u00b7 " + t.next_venue));
    else nx.append(document.createTextNode("Season finished"));
    b.append(el("span", "n", t.team), el("span", "d", t.competition.replace(/^League /, "")), nx);
    b.onclick = () => choose(t);
    grid.append(b);
  });
}
addEventListener("scroll", () => { $("nav").classList.toggle("scrolled", scrollY > 4); subTitle(); }, { passive: true });
addEventListener("keydown", (e) => {  // "/" jumps to the search, as on most sites
  if (e.key === "/" && view === "search" && document.activeElement !== $("team") && !$("team").disabled) { e.preventDefault(); $("team").focus(); }
});

async function start() {
  try {
    const data = await (await get("/api/teams", {})).json();
    all = data.teams;
    $("team").disabled = false;
    $("team").placeholder = "Search any team"; renderHome();
  } catch (e) { $("team").placeholder = "Couldn't load teams"; status("Could not load teams: " + e.message, "err"); }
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
            if url.path == "/api/player":
                return self._send(200, json.dumps(player_view(q["name"], q.get("team", ""))), "application/json")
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
        n_teams = wait_for("document.getElementById('team').disabled === false", lambda v: v is True)
        if n_teams is not True:
            outcome["msg"] = f"teams did not load: {status()!r}"
            return win.destroy()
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
        js("document.getElementById('back-search').click()")
        back = js("getComputedStyle(document.getElementById('search')).display !== 'none' && getComputedStyle(document.getElementById('team-view')).display === 'none'")
        cards = js("document.querySelectorAll('#home-grid .tc').length")
        js("document.querySelectorAll('#home-grid .tc')[3].click()")
        card_open = wait_for("document.getElementById('team-title').textContent", lambda v: v == "Leeds D")
        js("document.getElementById('back-search').click()")
        typed = js("(() => { const i = document.getElementById('team'); i.value = 'alw'; i.dispatchEvent(new Event('input')); return document.querySelectorAll('#list li[role=option]').length })()")
        js("selectTeamByName('Leeds D')")
        js("document.getElementById('go').click()")
        built = wait_for("document.getElementById('report').dataset.ready", lambda v: bool(v))
        shown = js("getComputedStyle(document.getElementById('report')).display")
        pages = js("document.getElementById('report-sub').textContent")
        js("document.getElementById('report-back').click()")
        back_to = js("getComputedStyle(document.getElementById('team-view')).display")
        in_app = js("document.body.classList.contains('app')")
        outcome.update(ok=bool(n_teams and picked and rows and typed and boards and alts and back and cards == 4 and card_open == "Leeds D" and expanded == 8 and built and shown == "block" and "pages" in (pages or "") and back_to == "block"),
                       msg=f"teams_ready={n_teams!r} picked={picked!r} timetable_rows={rows!r} next={hero!r} show_more_expands_to={expanded!r} lineup_boards={boards!r} board3_options={alts!r} back_to_search={back!r} leeds_cards={cards!r} card_opens={card_open!r} suggestions_for_alw={typed!r} "
                           f"report={shown!r} sub={pages!r} back_to_team={back_to!r} app_mode={in_app!r}")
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
