#!/usr/bin/env python3
"""Weekly opposition scouting for every team in a chess club, from the ECF LMS.

For each team of your club (default: names starting with "Leeds") in every
competition of the chosen season, this writes one PDF:

  * the team's remaining fixtures, then
  * one page per upcoming opponent with the chance of each player sitting on
    each board (recent matches count for more) and the opponent's line-ups so far.

Data comes from the LMS REST endpoint that the open-source ecf-lms-api client
(github.com/ojb500/ecf-lms-api) uses. It is unofficial, so it could change.
The script makes about two requests per competition per run and identifies
itself with its own User-Agent.

Usage:
    python lms_scout.py                       # latest season, club "Leeds"
    python lms_scout.py --club Leeds --org 692 --out output
"""
import argparse
import datetime as dt
import json
import re
import shutil
import ssl
import sys
import time
import urllib.request
from xml.sax.saxutils import escape
from collections import defaultdict
from pathlib import Path

import certifi
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import HRFlowable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

BASE = "https://lms.englishchess.org.uk/lms/lmsrest/league/"
USER_AGENT = "chessteam-lms-scout/1.0 (weekly club scouting script)"
DECAY = 0.75  # each match counts 75% as much as the one after it
PLACEHOLDERS = {"New Player", "Default"}
MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}

GREEN = (35, 102, 76)
INK = colors.HexColor("#1d2a25")
MUTED = colors.HexColor("#5b6b64")
RULE = colors.HexColor("#dfe5e2")


# ---------------------------------------------------------------- LMS access
# Use certifi's list of trusted certificates rather than whatever the computer happens to have:
# a packaged app can't always find the system's list, which fails with CERTIFICATE_VERIFY_FAILED.
SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())


def api(endpoint, payload, retries=3):
    body = json.dumps(payload).encode()
    last = None
    for attempt in range(retries):
        req = urllib.request.Request(
            BASE + endpoint, data=body, method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json",
                     "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=60, context=SSL_CONTEXT) as r:
                text = r.read().decode("utf-8")
            if text.startswith("ERROR:"):
                raise RuntimeError(text)
            return json.loads(text)
        except Exception as exc:  # network blip, bad JSON, API error
            last = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{endpoint} {payload} failed: {last}")


def parse_date(text):
    m = re.search(r"(\d{1,2}) (\w{3}) (\d{2,4})", text)
    if not m:
        return None
    year = int(m.group(3))
    year += 2000 if year < 100 else 0
    return dt.date(year, MONTHS[m.group(2)], int(m.group(1)))


def fixtures_of(event_blocks):
    """Rows of the 'Fixtures' table: dicts with home, away, date, played."""
    rows = []
    for block in event_blocks:
        if not block.get("header") or block["header"][0] != "Home Team":
            continue
        for r in block["data"]:
            if len(r) < 4:
                continue
            played = bool(re.search(r"\d", r[1])) and r[1].replace(" ", "") not in ("0-0", "")
            rows.append({"home": r[0].strip(), "away": r[2].strip(),
                         "date": parse_date(r[3]), "time": r[4].strip() if len(r) > 4 else "",
                         "result": r[1].strip(), "played": played})
    return rows


def score_of(result):
    """'2½ - 1½' -> (2.5, 1.5); None, None if it can't be read."""
    def points(text):
        m = re.fullmatch(r"\s*(\d*)(½?)\s*", text)
        if not m or not (m.group(1) or m.group(2)):
            return None
        return float(m.group(1) or 0) + (0.5 if m.group(2) else 0)
    parts = result.split("-")
    if len(parts) != 2:
        return None, None
    return points(parts[0]), points(parts[1])


def full_name(raw):
    """'Robertson, Stewart' -> 'Stewart Robertson'."""
    if raw in PLACEHOLDERS or "," not in raw:
        return raw.strip()
    family, first = [p.strip() for p in raw.split(",", 1)]
    return f"{first} {family}" if first else family


def rating_of(text):
    """'2050 (2070)' -> 2050, the first rating on the match card.

    A player with no first rating shows as '0000 (1639)': then the number in brackets is used (where a card has
    both, they are usually within a few points of each other). None if there is no rating at all.
    """
    for number in re.findall(r"\d+", str(text or "")):
        if int(number):
            return int(number)
    return None


def ratings_from_cards(cards, fixtures):
    """team -> {player: rating}, each player's rating on their most recent match card."""
    when = {(f["home"], f["away"]): f["date"] for f in fixtures}
    seen = defaultdict(dict)  # team -> player -> (date, rating)
    for card in cards:
        home, away = card["header"][2].strip(), card["header"][4].strip()
        date = when.get((home, away)) or dt.date.min
        for row in card["data"]:
            if not isinstance(row, dict):
                continue
            for team, name, rating in ((home, row.get("hname"), row.get("hrating")),
                                       (away, row.get("aname"), row.get("arating"))):
                player, r = full_name(name or ""), rating_of(rating)
                if player and r and player not in PLACEHOLDERS and date >= seen[team].get(player, (dt.date.min,))[0]:
                    seen[team][player] = (date, r)
    return {team: {p: r for p, (_, r) in players.items()} for team, players in seen.items()}


def expected_rating(rows, ratings, board):
    """The opponent's average rating on one board (0-based), weighting each rated player by their chance there.

    None when under half of the chance there is on rated players (say it is mostly "New Player"), as an
    average of the few rated ones would mislead. "Default" (an unfilled board) has no player, so is left out."""
    pairs = [(vals[board], ratings[p]) for p, vals, _ in rows if vals[board] and p in ratings]
    weight = sum(w for w, _ in pairs)
    seated = sum(vals[board] for p, vals, _ in rows if p != "Default")
    if not weight or weight * 2 < seated:
        return None
    return round(sum(w * r for w, r in pairs) / weight)


def lineups_from_cards(cards, fixtures):
    """team -> list of (date, [player per board]) oldest first."""
    when = {(f["home"], f["away"]): f["date"] for f in fixtures}
    out = defaultdict(list)
    for card in cards:
        home, away = card["header"][2].strip(), card["header"][4].strip()
        date = when.get((home, away))
        sides = {home: {}, away: {}}
        for row in card["data"]:
            if not isinstance(row, dict):
                continue  # adjustment rows
            b = re.match(r"\s*(\d+)", row["board"])
            if not b:
                continue
            board = int(b.group(1))
            sides[home][board] = full_name(row["hname"])
            sides[away][board] = full_name(row["aname"])
        for team, boards in sides.items():
            if boards:
                out[team].append((date or dt.date.min, boards))
    for team in out:
        out[team].sort(key=lambda x: x[0])
    return out


# --------------------------------------------------------------- the maths
def round_column(values):
    """Whole-number percentages that add up to the rounded total (largest remainder), so 3 x 33.3 is 34, 33, 33."""
    floors = [int(v) for v in values]
    short = round(sum(values)) - sum(floors)
    by_remainder = sorted(range(len(values)), key=lambda i: floors[i] - values[i])  # largest remainder first
    for i in by_remainder[:max(short, 0)]:
        floors[i] += 1
    return floors


def matrix(lineups, n_boards):
    """(player, [% on each board], % of matches they played in at all), most frequent first.

    "At all" counts a match once even when the name fills several boards, as "Default" and "New Player" can.
    """
    n = len(lineups)
    weights = [DECAY ** (n - 1 - i) for i in range(n)]
    total = sum(weights)
    acc, anyp = {}, defaultdict(float)
    for w, (_, boards) in zip(weights, lineups):
        share = w / total * 100
        for board, player in boards.items():
            if board <= n_boards:
                acc.setdefault(player, [0.0] * n_boards)[board - 1] += share
        for player in {p for b, p in boards.items() if b <= n_boards}:
            anyp[player] += share
    players = list(acc)
    columns = [round_column([acc[p][b] for p in players]) for b in range(n_boards)]
    rows = [(p, [columns[b][i] for b in range(n_boards)], round(anyp[p])) for i, p in enumerate(players)]
    rows.sort(key=lambda r: -r[2])
    return rows


def best_lineup(rows, n_boards):
    """The single most likely line-up: one name per board, each real player on at most one board.

    Picks the assignment with the highest total chance (the most boards right, on average), so a player who is
    the top name on two boards goes where they are likelier and the other board gets its next name.
    "Default" and "New Player" may fill several boards. Returns, per board, (player, pct) or None.
    """
    # Columns: each real player once; each placeholder once per board, so it can fill several.
    cols = [(p, vals) for p, vals, _ in rows if p not in PLACEHOLDERS]
    cols += [(p, vals) for p, vals, _ in rows if p in PLACEHOLDERS for _ in range(n_boards)]
    cols += [(None, [0] * n_boards)] * n_boards  # "nobody", for boards with no history
    assigned = assign([[-vals[b] for _, vals in cols] for b in range(n_boards)])
    out = []
    for b, c in enumerate(assigned):
        player, vals = cols[c]
        out.append((player, vals[b]) if player is not None and vals[b] > 0 else None)
    return out


def assign(cost):
    """Hungarian algorithm: for an n x m cost matrix (n <= m), the column for each row with the lowest total."""
    n, m = len(cost), len(cost[0])
    INF = float("inf")
    u, v, p, way = [0.0] * (n + 1), [0.0] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minv, used = [INF] * (m + 1), [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], INF, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while j0:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
    result = [0] * n
    for j in range(1, m + 1):
        if p[j]:
            result[p[j] - 1] = j - 1
    return result


# ------------------------------------------------------------------- the PDF
def day_str(d, weekday=True):
    """'Wed 13 Jan 2027'. Avoids %-d, which Windows does not support."""
    return (d.strftime("%a ") if weekday else "") + f"{d.day} " + d.strftime("%b %Y")


def shade(pct):
    a = min(pct, 100) * 0.0085
    return colors.Color(*[1 - a * (1 - c / 255) for c in GREEN])


def styles():
    return {
        "title": ParagraphStyle("t", fontName="Times-Roman", fontSize=34, leading=38, textColor=INK),
        "h2": ParagraphStyle("h2", fontName="Times-Roman", fontSize=22, leading=26, textColor=INK),
        "when": ParagraphStyle("w", fontName="Helvetica", fontSize=11, leading=14, textColor=MUTED),
        "h3": ParagraphStyle("h3", fontName="Helvetica-Bold", fontSize=8.5, leading=11, textColor=MUTED,
                             spaceBefore=14, spaceAfter=5),
    }


def table(data, widths, extra=(), font=9.5):
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 8),
        ("TEXTCOLOR", (0, 0), (-1, 0), MUTED),
        ("FONT", (0, 1), (-1, -1), "Helvetica", font),
        ("TEXTCOLOR", (0, 1), (-1, -1), INK),
        ("LINEBELOW", (0, 0), (-1, 0), 1.2, colors.HexColor("#9fb0a8")),
        ("LINEBELOW", (0, 1), (-1, -1), 0.5, RULE),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        *extra,
    ]))
    return t


def build_pdf(path, team, upcoming, lineups, n_boards, ratings=None):
    ratings = ratings or {}
    s = styles()
    doc = SimpleDocTemplate(path if hasattr(path, "write") else str(path), pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm, title=team)
    width = A4[0] - 30 * mm
    story = [Paragraph(team, s["title"]), Spacer(1, 3 * mm),
             HRFlowable(width=42 * mm, thickness=2, color=colors.Color(*[c / 255 for c in GREEN]), hAlign="LEFT"),
             Spacer(1, 6 * mm), Paragraph("UPCOMING FIXTURES", s["h3"])]

    if upcoming:
        rows = [["Date", "Opponent", "Venue"]]
        for f in upcoming:
            home = f["home"] == team
            rows.append([day_str(f["date"]), (f["away"] if home else f["home"]) or "To be decided",
                         "Home" if home else "Away"])
        story.append(table(rows, [45 * mm, width - 75 * mm, 30 * mm], [("FONT", (1, 1), (1, -1), "Helvetica-Bold", 10.5)], 10.5))
    else:
        story.append(Paragraph("No fixtures left this season.", s["when"]))

    seen = []
    for f in upcoming:
        opp = f["away"] if f["home"] == team else f["home"]
        if opp and opp not in seen:
            seen.append(opp)
    for opp in seen:
        dates = [f"{day_str(f['date'])} ({'home' if f['home'] == team else 'away'})"
                 for f in upcoming if opp in (f["home"], f["away"])]
        story += [PageBreak(), Paragraph(opp, s["h2"]), Paragraph("  ·  ".join(dates), s["when"])]
        history = lineups.get(opp, [])
        if not history:
            story += [Spacer(1, 6 * mm), Paragraph("No line-ups yet: they haven't played a match this season.", s["when"])]
            continue
        story.append(Paragraph("CHANCE OF EACH PLAYER ON EACH BOARD", s["h3"]))
        head = ["Player", "Rating"] + [f"Board {b}" for b in range(1, n_boards + 1)] + ["Plays at all"]
        data, extra = [head], []
        rated = ratings.get(opp, {})
        rows = matrix(history, n_boards)
        name_style = ParagraphStyle("pl", fontName="Helvetica", fontSize=9.5, leading=11, textColor=INK)
        ph_style = ParagraphStyle("pph", parent=name_style, fontName="Helvetica-Oblique", textColor=MUTED)
        for i, (player, vals, anyp) in enumerate(rows, start=1):
            data.append([Paragraph(escape(player), ph_style if player in PLACEHOLDERS else name_style),
                         rated.get(player, "")] + [f"{v}%" for v in vals] + [f"{anyp}%"])
            extra.append(("TEXTCOLOR", (1, i), (1, i), MUTED))
            for c, v in enumerate(vals, start=2):
                if v:
                    extra.append(("BACKGROUND", (c, i), (c, i), shade(v)))
                else:
                    extra.append(("TEXTCOLOR", (c, i), (c, i), colors.HexColor("#b4beb9")))
            extra.append(("FONT", (-1, i), (-1, i), "Helvetica-Bold", 9.5))
        if rated:  # each board's average rating, weighted by each rated player's chance of sitting there
            exp = [expected_rating(rows, rated, b) for b in range(n_boards)]
            data.append(["Expected rating", ""] + [e or "-" for e in exp] + [""])
            extra += [("FONT", (0, -1), (-1, -1), "Helvetica-Bold", 9.5),
                      ("LINEABOVE", (0, -1), (-1, -1), 1.2, colors.HexColor("#9fb0a8"))]
        first, rcol = 46 * mm, 15 * mm
        rest = (width - first - rcol) / (n_boards + 1)
        story.append(table(data, [first, rcol] + [rest] * (n_boards + 1), [("ALIGN", (1, 0), (-1, -1), "RIGHT"), *extra]))

        story.append(Paragraph("THEIR LINE-UPS SO FAR", s["h3"]))
        head = ["Match"] + [f"Board {b}" for b in range(1, n_boards + 1)]
        cell = ParagraphStyle("cell", fontName="Helvetica", fontSize=9, leading=10.5, textColor=INK)
        data = [head]
        for date, boards in reversed(history):
            data.append([day_str(date, weekday=False) if date != dt.date.min else "-"]
                        + [Paragraph(escape(boards.get(b, "")), cell) for b in range(1, n_boards + 1)])
        first = 24 * mm
        story.append(table(data, [first] + [(width - first) / n_boards] * n_boards, font=9))
    doc.build(story)


# ------------------------------------------------- shared helpers (CLI + app)
def safe(name):
    return re.sub(r"[^\w .-]", "_", name).strip()


def club_regex(club):
    """Teams are the club name plus one short word, e.g. "Leeds D"."""
    return re.compile(rf"^{re.escape(club)}( \S+)?$")


def load_season(org, season_id=None):
    seasons = api("seasonsWithEvents", {"org": org})
    season_id = season_id or str(max(int(k) for k in seasons))
    return season_id, seasons[season_id]


def load_fixtures(org, comp):
    return fixtures_of(api("event", {"org": org, "name": comp}))


def load_lineups(org, comp, fixtures):
    cards = api("match", {"org": org, "name": comp})
    lineups = lineups_from_cards(cards, fixtures)
    n_boards = max((max(b) for hist in lineups.values() for _, b in hist), default=5)
    return lineups, n_boards, ratings_from_cards(cards, fixtures)


def upcoming_for(team, fixtures, today=None):
    today = today or dt.date.today()
    return sorted((f for f in fixtures if team in (f["home"], f["away"])
                   and not f["played"] and f["date"] and f["date"] >= today),
                  key=lambda f: f["date"])


# --------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--org", default="692", help="LMS organisation id (692 = Leeds Chess Association)")
    ap.add_argument("--club", default="Leeds",
                    help='Your club name. Teams are the club name plus one short word, e.g. "Leeds D" '
                         '(so "Leeds University A" is not matched)')
    ap.add_argument("--include", default="Division",
                    help='Only competitions whose name contains this (default "Division"; use "" for all)')
    ap.add_argument("--season", help="LMS season id (default: the newest)")
    ap.add_argument("--out", default="output", help="Output folder")
    args = ap.parse_args()

    _, season = load_season(args.org, args.season)
    print(f"Season: {season['name'].strip()}")

    today = dt.date.today()
    out_dir = Path(args.out) / today.isoformat()
    latest = Path(args.out) / "latest"
    out_dir.mkdir(parents=True, exist_ok=True)
    if latest.exists():
        shutil.rmtree(latest)
    latest.mkdir(parents=True)

    made = 0
    team_re = club_regex(args.club)
    for comp in season["events"].values():
        if args.include.lower() not in comp.lower():
            continue
        try:
            fixtures = load_fixtures(args.org, comp)
        except Exception as exc:
            print(f"  skip {comp}: {exc}")
            continue
        ours = sorted({t for f in fixtures for t in (f["home"], f["away"]) if team_re.match(t)})
        if not ours:
            continue
        time.sleep(1)
        lineups, n_boards, ratings = load_lineups(args.org, comp, fixtures)
        for team in ours:
            upcoming = upcoming_for(team, fixtures, today)
            if not upcoming:
                print(f"  {team} ({comp}): no fixtures left, skipped")
                continue
            name = f"{safe(team)} ({safe(comp)}).pdf"
            path = out_dir / name
            build_pdf(path, team, upcoming, lineups, n_boards, ratings)
            shutil.copy(path, latest / name)
            made += 1
            nxt = upcoming[0]
            opp = nxt["away"] if nxt["home"] == team else nxt["home"]
            print(f"  {team} ({comp}): {len(upcoming)} fixtures left, next {nxt['date']:%a %d %b} v {opp or 'TBC'} -> {path}")
        time.sleep(1)

    if not made:
        print(f'No teams starting with "{args.club}" found in this season.')
        sys.exit(1)


if __name__ == "__main__":
    main()
