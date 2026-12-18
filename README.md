# Chess opposition scouting

Find out who your next opponents are likely to field. For any team in the Leeds Chess Association
leagues, this reads the league's match cards and builds a PDF with the team's remaining fixtures and,
for each upcoming opponent, the chance of every player sitting on each board, plus the opponent's
line-ups so far.

There are two ways to use it:

- **The app:** pick a team from suggestions, see its timetable and likely line-ups, create the PDF.
- **The script:** writes a PDF for every Leeds team in one go, ready to share.

## The app

The app opens in its own window. Start typing a team name, such as "Leeds D", and pick it from the
suggestions. Your club's teams are listed first, and the list comes straight from the league's data.

- **Timetable:** the next match is shown at the top, then what's coming up and the results so far.
- **Line Ups:** shows who the next opponent is likely to field on each board. Tap a board to see the
  alternatives and their chances. Below that is every player they've used, and their line-ups so far. Switch
  between your upcoming opponents at the top.
- **Player pages:** tap a player's name to see their season: rating, score, performance, the boards they
  play and every game in every competition, with results. Opponents' names open their own pages.
- **Create PDF:** builds the full scouting report, which appears in the window with **Save PDF** and
  **Open PDF** buttons.

Close the window to quit. It runs on your own computer and only talks to the league website.

**Download:** get the latest apps from the [Releases page](https://github.com/stanevt/chess-opposition-scouting/releases/latest).

**Mac (Apple silicon):** unzip `Chess-Scouting-Mac.zip` and open the app. It isn't signed, so the first time,
right-click it and choose Open.

**Windows:** run `Chess-Scouting-Windows.exe`. Windows may show "Windows protected your PC": choose More info,
then Run anyway. The window needs Microsoft's WebView2 Runtime, which comes with Windows 11 and recent Windows 10.
If a window can't open, the app opens the same page in your web browser instead.

**From source** (any computer with Python 3):

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt     # on Windows: .venv\Scripts\pip
.venv/bin/python scout_app.py
```

Add `--browser` to open it in your web browser instead of a window.

## The script

```bash
.venv/bin/python lms_scout.py
```

Writes one PDF per Leeds team into `output/<today's date>/`, and a copy into `output/latest/` so the
location never changes.

| Option | Meaning |
|---|---|
| `--club "Leeds"` | Your club name. Teams are the club name plus one short word, such as "Leeds D", so "Leeds University A" is not matched. |
| `--org 692` | The LMS organisation (692 is the Leeds Chess Association). |
| `--include "Division"` | Only competitions with this in the name. Use `--include ""` for every competition. |
| `--season ID` | A specific season. Default: the newest. |
| `--out output` | Where the PDFs go. |

## Running it every week

These set up `lms_scout.py` to run every Monday at 8am, so each team's PDF in `output/latest/` is fresh.
Do the "From source" setup above first. The computer needs to be on and logged in. If it was asleep or off
at 8am, the job runs when it next wakes.

### Mac

Open Terminal in the project folder, then paste this whole block to create the weekly job:

```bash
mkdir -p output
cat > ~/Library/LaunchAgents/org.chessteam.scouting.plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>org.chessteam.scouting</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PWD/.venv/bin/python</string>
    <string>$PWD/lms_scout.py</string>
  </array>
  <key>WorkingDirectory</key><string>$PWD</string>
  <key>StartCalendarInterval</key>
  <dict><key>Weekday</key><integer>1</integer><key>Hour</key><integer>8</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>$PWD/output/run.log</string>
  <key>StandardErrorPath</key><string>$PWD/output/run.log</string>
</dict>
</plist>
EOF
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/org.chessteam.scouting.plist
```

Run it once now to check it works (the PDFs appear in `output/latest/`, and any errors in `output/run.log`):

```bash
launchctl kickstart gui/$(id -u)/org.chessteam.scouting
```

To change the day or time, edit `Weekday` (0 or 7 is Sunday, 1 is Monday) and `Hour` in the file, then stop and
start it again. To stop the weekly job:

```bash
launchctl bootout gui/$(id -u)/org.chessteam.scouting
rm ~/Library/LaunchAgents/org.chessteam.scouting.plist
```

### Windows

Open PowerShell in the project folder, then paste this block to create the weekly job:

```powershell
$dir = (Get-Location).Path
$action = New-ScheduledTaskAction -Execute "$dir\.venv\Scripts\python.exe" -Argument "lms_scout.py" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday -At 8am
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable
Register-ScheduledTask -TaskName "Chess opposition scouting" -Action $action -Trigger $trigger -Settings $settings
```

Run it once now to check it works (the PDFs appear in `output\latest\`):

```powershell
Start-ScheduledTask -TaskName "Chess opposition scouting"
```

You can also see and change it in the Task Scheduler app, under "Chess opposition scouting". To stop the weekly job:

```powershell
Unregister-ScheduledTask -TaskName "Chess opposition scouting" -Confirm:$false
```

## Building the apps

**Mac, on a Mac:**

```bash
.venv/bin/pip install -r requirements-build.txt
.venv/bin/pyinstaller --noconfirm --windowed --icon assets/icon.icns --name "Chess Scouting" scout_app.py
```

The app is created in `dist/`.

**Windows and Mac, on GitHub:** `.github/workflows/build.yml` builds both. Open the repo's Actions tab,
choose Build apps, then Run workflow, and download the results when it finishes. Pushing a tag such as
`v1.1` also publishes them as a new GitHub Release.

## How it works

- **Data:** the league's data endpoint, the same one the open-source
  [ecf-lms-api](https://github.com/ojb500/ecf-lms-api) client uses. It is unofficial and could change.
  The script makes about two requests per competition per run, and the app a few per team.
- **Probabilities:** for each opponent, the share of their matches in which each player sat on each board.
  Recent matches count for more: each match counts 75% as much as the one after it (`DECAY` in
  `lms_scout.py`). A column adds up to 100% across all names (rounded so the whole numbers still add up).
  "Plays at all" is the share of matches a name appeared in, counted once per match.
- **Most likely line-up:** the one line-up with the highest total chance, so no player is put on two boards.
  "Default" and "New Player" can fill several.
- **Ratings:** each player's rating from their latest match card: the first number shown there, or the one in
  brackets when the first is 0000.
- **"New Player"** is an unnamed player on a match card. **"Default"** is a board the team left unfilled.
- **Limits:** it can't know who is available on the night, and clubs share players between their teams, so
  someone from a stronger side can drop in. Only about seven matches are in each sample, so read it as the
  likeliest line-up, not a prediction.

## Files

| File | What it is |
|---|---|
| `lms_scout.py` | Reads the league data, works out the probabilities, builds the PDFs. Also the command-line script. |
| `scout_app.py` | The app: a small window that uses `lms_scout.py`. |
| `requirements.txt` | What to install to run it. |
| `requirements-build.txt` | Extra, only for building the apps. |
| `assets/` | The app icon, and `make_og.py`, which makes the link-preview picture (`public/og.png`). |
| `.github/workflows/build.yml` | Builds the Windows `.exe` and the Mac app on GitHub. |
