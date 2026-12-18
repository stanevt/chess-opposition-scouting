#!/usr/bin/env python3
"""Chess opposition scouting app.

Opens a small window where you pick a team (suggestions come from the league's own data), see its
full timetable, and get its scouting PDF. The window shows a page served from your own computer
(nothing is sent anywhere except the league website). Close the window to stop the app.

If the window library is missing, or you run `python app.py --browser`, the same page opens in your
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
    """All of a team's fixtures, oldest first, with results and W/D/L for played matches."""
    today = dt.date.today()
    mine = sorted((f for f in fixtures(comp) if team in (f["home"], f["away"])),
                  key=lambda f: f["date"] or dt.date.max)
    rows, next_marked = [], False
    for f in mine:
        is_home = f["home"] == team
        outcome = None
        if f["played"]:
            a, b = core.score_of(f["result"])
            if a is not None:
                ours, theirs = (a, b) if is_home else (b, a)
                outcome = "W" if ours > theirs else "L" if ours < theirs else "D"
        is_next = not f["played"] and bool(f["date"]) and f["date"] >= today and not next_marked
        next_marked = next_marked or is_next
        rows.append({"date": core.day_str(f["date"]) if f["date"] else "TBC", "time": f["time"],
                     "home": f["home"] or "TBC", "away": f["away"] or "TBC", "home_is_team": is_home,
                     "result": f["result"] if f["played"] else "", "outcome": outcome,
                     "played": f["played"], "next": is_next})
    return {"team": team, "competition": comp, "rows": rows}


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
  #timetable { display:none; margin-top:48px; }
  .tt { border:1px solid var(--hairline); border-radius:12px; overflow:hidden; background:var(--canvas); }
  .tt .scroll { overflow-x:auto; }
  table { width:100%; border-collapse:collapse; font-size:14px; }
  th { text-align:left; font:500 12px/1.4 var(--sans); letter-spacing:1.5px; text-transform:uppercase; color:var(--muted); padding:12px 16px; border-bottom:1px solid var(--hairline); white-space:nowrap; }
  td { padding:11px 16px; border-bottom:1px solid var(--hairline); white-space:nowrap; color:var(--body); }
  tr:last-child td { border-bottom:0; }
  tr.played td { color:var(--muted); }
  tr.next td { background:var(--surface-card); color:var(--ink); }
  td .us { font-weight:600; color:var(--ink); }
  td .time { color:var(--muted); margin-left:8px; }
  td .tag { display:inline-block; margin-left:8px; padding:1px 9px; border-radius:9999px; background:var(--coral); color:#fff; font:500 11px/1.6 var(--sans); letter-spacing:1px; text-transform:uppercase; }
  td.res { text-align:right; font-variant-numeric:tabular-nums; }
  .dot { display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:8px; background:var(--hairline); }
  .dot.W { background:var(--success); } .dot.D { background:var(--amber); } .dot.L { background:var(--error); }
  #result { display:none; margin-top:48px; background:var(--dark); color:var(--on-dark); border-radius:12px; padding:24px; }
  #result .head { display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; margin-bottom:16px; }
  #result h2 { margin:0; color:var(--on-dark); }
  #result .actions { display:flex; gap:10px; flex-wrap:wrap; }
  .on-dark { display:inline-flex; align-items:center; height:40px; padding:0 20px; border-radius:8px; background:var(--dark-elevated);
    color:var(--on-dark); font:500 14px/1 var(--sans); text-decoration:none; }
  footer { max-width:912px; width:calc(100% - 48px); margin:0 auto 40px; padding-top:20px; border-top:1px solid var(--hairline); font-size:13px; color:var(--muted); }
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
        <div><button id="go" class="primary" disabled>Create PDF</button></div>
      </div>
      <p class="pill" id="next"></p>
      <p class="status" id="status">Loading teams from the league site…</p>
    </div>

    <section id="timetable">
      <h2 id="tt-title">Timetable</h2>
      <div class="tt"><div class="scroll">
        <table>
          <thead><tr><th>Date</th><th>Home</th><th>Away</th><th style="text-align:right">Result</th></tr></thead>
          <tbody id="tt-body"></tbody>
        </table>
      </div></div>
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
  if (chosen && $("team").value !== chosen.team) { chosen = null; $("go").disabled = true; $("next").textContent = ""; }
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
  $("go").disabled = false;
  $("next").textContent = t.next ? "Next match: " + t.next : "No fixtures left this season";
  $("result").style.display = "none";
  await loadTimetable(t);
}

/* ---- timetable ---- */
async function loadTimetable(t) {
  status("Loading the timetable…");
  try {
    const data = await (await get("/api/timetable", { team: t.team, competition: t.competition })).json();
    if (!chosen || chosen.team !== t.team) return;  // they picked something else meanwhile
    $("tt-title").textContent = t.team + " timetable";
    const body = $("tt-body"); body.replaceChildren();
    data.rows.forEach((r) => {
      const tr = el("tr", (r.played ? "played" : "") + (r.next ? " next" : ""));
      const d = el("td", "", r.date);
      if (r.time) d.append(el("span", "time", r.time));
      if (r.next) d.append(el("span", "tag", "Next"));
      const home = el("td"); home.append(el("span", r.home_is_team ? "us" : "", r.home));
      const away = el("td"); away.append(el("span", r.home_is_team ? "" : "us", r.away));
      const res = el("td", "res");
      if (r.played) { res.append(el("span", "dot " + (r.outcome || "")), document.createTextNode(r.result)); }
      tr.append(d, home, away, res); body.append(tr);
    });
    $("timetable").style.display = "block";
    status(data.rows.length + " matches. Press Create PDF for the scouting report.", "ok");
  } catch (e) { status("Could not load the timetable: " + e.message, "err"); }
}

/* ---- the PDF ---- */
async function makePdf() {
  const t = chosen; if (!t) return;
  $("go").disabled = true; status("Reading line-ups and building the PDF…");
  try {
    await get("/api/pdf", { team: t.team, competition: t.competition });  // builds it, and reports any problem
    const link = "/api/pdf?" + new URLSearchParams({ team: t.team, competition: t.competition, t: T });
    $("pdf").src = link; $("open").href = link; $("dl").href = link + "&download=1";
    $("rtitle").textContent = t.team; $("result").style.display = "block"; status("Done.", "ok");
  } catch (e) { status("Could not create the PDF: " + e.message, "err"); }
  finally { $("go").disabled = !chosen; }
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
$("go").onclick = makePdf;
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
setInterval(() => get("/api/ping", {}).catch(() => {}), 5000);
addEventListener("pagehide", () => navigator.sendBeacon("/api/bye?t=" + T));
get("/api/ping", {}).catch(() => {});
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
            page = PAGE.replace("__TOKEN__", TOKEN).replace("__FAVICON__", FAVICON).replace("__HOME__", HOME_CLUB)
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
        rows = wait_for("document.querySelectorAll('#tt-body tr').length", lambda v: bool(v))
        typed = js("(() => { const i = document.getElementById('team'); i.value = 'alw'; i.dispatchEvent(new Event('input')); return document.querySelectorAll('#list li[role=option]').length })()")
        js("selectTeamByName('Leeds D')")
        js("document.getElementById('go').click()")
        wait_for("document.getElementById('status').textContent", lambda v: v == "Done.")
        done, shown = status(), js("getComputedStyle(document.getElementById('result')).display")
        in_app = js("document.body.classList.contains('app')")
        outcome.update(ok=bool(n_teams and picked and rows and typed and done == "Done." and shown == "block"),
                       msg=f"teams_ready={n_teams!r} picked={picked!r} timetable_rows={rows!r} suggestions_for_alw={typed!r} "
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
