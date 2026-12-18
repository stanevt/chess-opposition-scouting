# Leeds weekly opposition scouting

`lms_scout.py` reads the ECF League Management System and writes one PDF per Leeds team
(Leeds A, B, C and D) with its remaining fixtures and, for each upcoming opponent, the chance
of each player sitting on each board plus their line-ups so far.

## One-time setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Run it

```bash
.venv/bin/python lms_scout.py
```

PDFs go to `output/<today's date>/`, and a copy to `output/latest/` so the link never changes.

Options:

- `--club "Leeds"` your club name (teams are the club name plus one short word, e.g. "Leeds D")
- `--org 692` the LMS organisation (692 is the Leeds Chess Association)
- `--include "Division"` only competitions with this in the name (`--include ""` for every competition)
- `--season ID` a specific season (default: the newest)
- `--out output` where the PDFs go

## Notes

- The data comes from the LMS REST endpoint used by the open-source
  [ecf-lms-api](https://github.com/ojb500/ecf-lms-api) client. It is unofficial and could change.
  The script makes about two requests per competition per run.
- Probabilities: for each opponent, the share of their matches in which each player sat on each board,
  with each match counting 75% as much as the one after it (`DECAY` in the script).
- "New Player" is an unnamed player on a match card; "Default" is a board the team left unfilled.
