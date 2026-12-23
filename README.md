<p align="center">
  <img src="assets/logo.png" width="170" alt="Bad Chessbot logo">
</p>

<h1 align="center">Bad Chessbot</h1>

<p align="center">
  A humanized chess.com bot — real browser, Stockfish engine, human-like moves.
  <br>
  <a href="https://github.com/badoverse/bad-chessbot/releases/latest"><b>Download for Windows »</b></a>
</p>

<p align="center">
  <a href="https://github.com/badoverse/bad-chessbot/issues">Report bug</a>
  ·
  <a href="https://github.com/badoverse/bad-chessbot/releases">Releases</a>
  ·
  <a href="#online-safeguards">Online safeguards</a>
  ·
  <a href="#gui">GUI</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6?style=for-the-badge" alt="Windows 10/11">
  <img src="https://img.shields.io/badge/python-3.14-3776AB?style=for-the-badge" alt="Python 3.14">
  <img src="https://img.shields.io/badge/engine-Stockfish-444444?style=for-the-badge" alt="Stockfish">
  <img src="https://img.shields.io/badge/release-v1.0.14-blue?style=for-the-badge" alt="Release v1.0.14">
  <img src="https://img.shields.io/badge/license-GPL--3.0-green?style=for-the-badge" alt="GPL-3.0">
</p>

---

## Overview

`venice_bot` (Bad Chessbot) drives chess.com through a real Chromium browser (Playwright) and picks
moves with Stockfish, wrapped in a Humanizer that controls accuracy, timing, mouse movement, chat and
adaptation. `chessbot_gui.py` wraps it in a Tkinter GUI with **IDLE / PLAYING / CLOSED** status, live
ratings + accuracy logs, end-of-game chat messages and online safety caps.

> **Fair play notice:** engine assistance and automation in rated games violate chess.com's Fair Play
> policy and can get the account banned. Use computer-bot games (`Opponent: Computer bot`) to test.
> The online safeguards reduce obvious patterns but do not make rated play "safe".

## Windows installer (release build)

Releases ship `BadChessBot-Setup-<version>.exe` (built by `.github/workflows/release.yml`): a full
standalone Windows installer that bundles the app (PyInstaller), Playwright Chromium and Stockfish.
It installs per-user to `%LOCALAPPDATA%\Programs\BadChessBot` with Start-menu / optional desktop
shortcuts and stores the browser profile, `audit.jsonl` and `safety_state.json` in
`%LOCALAPPDATA%\ChessBot`. Push a tag (`v1.0.1`) to build and attach the installer to a GitHub
Release, or run the workflow manually for an artifact.

First run: press **Start bot**, log into chess.com once inside the opened browser profile.

## Setup (from source)

1. Python venv is in `.venv` (with `chess`, `playwright`, and Playwright Chromium installed).
2. Log into chess.com once inside the persistent profile: run the bot with `headless = False`
   (the default) and sign in in the opened window. The profile lives at `C:\chessbot\profile`.
3. Stockfish binary: `C:\chessbot\stockfish\stockfish-windows-x86-64-universal.exe`
   (override by editing `ENGINE_PATH` in `venice_bot.py`).

## Run (CLI)

```
cd C:\chessbot
.venv\Scripts\python.exe venice_bot.py --rating 1300 --games 6 --tc 600
```

Paths (`audit.jsonl`, `profile`, Stockfish) are resolved relative to the script, so the working
directory no longer matters. Audit rows are appended to `C:\chessbot\audit.jsonl`.

## GUI

Double-click `run_gui.bat` (or run `.venv\Scripts\python.exe chessbot_gui.py`, or use the installed
`Bad Chessbot` shortcut). The GUI replaces CLI flags with inputs: **Rating**, **Playstyle**,
**Thinking time (s)**, **Time control**, **Opponent** (`Computer bot` / `Online`), **Bot name**,
**End-of-game message**, **Send chance (%)** and **Target accuracy (%)**. It shows a live status
badge and log:

- `STATUS: IDLE` — browser is open, no game in progress. The bot does nothing.
- `STATUS: PLAYING` — a game was detected on the page (or you pressed **Play current game**) and the
  bot is playing its moves.
- `STATUS: CLOSED` — browser is closed / bot stopped.

Buttons:

- **Start bot** — launches the persistent-profile browser + Stockfish and goes idle.
- **New game** — starts a game with the chosen settings (computer bot, or a real online game after a
  confirmation prompt).
- **Play current game** — unconditional manual switch that continues the current game: if the bot
  is already playing it, the running game task keeps going unchanged (never reset, no new game); if
  no task is attached it starts playing from the current position on the page (even mid-game); if
  the bot is closed it boots Stockfish + browser first. It never calls `new_game`/`new_bot_game`.
  Applies current settings immediately, bypasses cooldown and the online safety pause (logged as
  `[safety] manual switch: playing despite ...`); automatic detection still respects the caps.
- **Stop game** — aborts the current game and returns to `IDLE`.
- **Shut down** — closes browser + engine (`CLOSED`).
- **Check for updates** — asks GitHub for the latest release (also checked silently at
  startup). If a newer `BadChessBot-Setup-<version>.exe` exists the button turns crimson
  (`Update to vX.Y.Z`): clicking downloads it and launches the installer automatically
  (the app closes first so the installer can replace the files). Works when the repo is
  public; for a private repo set `GITHUB_TOKEN` (or `GH_TOKEN`) so the API is reachable.

**Live settings:** editing any field (rating, playstyle, thinking time, time control, opponent, bot
name, end message/chance, target accuracy) is pushed to the running bot after a ~300 ms debounce
(`[settings] live update applied: ...`), no restart needed. In-game settings (rating, playstyle,
thinking time, target accuracy, end message/chance) apply from the next move; opponent, bot name
and time control apply to the next **New game**. Half-typed/invalid values are ignored silently
until they become valid.

Playstyles: `Balanced`, `Solid` (tighter, fewer mistakes), `Aggressive` (more captures/checks,
looser) and `Casual` (looser, more mistakes and chat).

End-of-game message: **End-of-game message** + **Send chance (%)** — after each game the bot types
that message into the game chat with that probability (e.g. `gg wp` at 20%). Set chance to 100 to
always send, or leave the message empty to disable.

Ratings log: after every game the GUI log prints a line like
`[ratings] You (Name): 1250 -> 1262 (+12)  |  Opponent (Iron Pawn): 1025 -> 1025 (+0)`.
The page is read just before the first move and again after the post-game screen loads.

Accuracy: after each real game the GUI logs
`game finished: W (moves=13, avg_cpl=7, accuracy=97.5%, tags=...)`. Accuracy is computed locally
from the engine evals of each move (win%-loss formula) and stored as `acc` in `audit.jsonl`.

## Online safeguards (rated/casual human games only)

Computer-bot games (`Opponent: Computer bot`) are unaffected, except the accuracy target (when set),
which also works against bots so it can be tested safely.

- **Daily caps** (`safety_state.json`, resets each day): stops playing new online games after
  **4 wins**, **8 games**, or a **3-win streak**. The current game always finishes; the next online
  game is left unplayed with a `[safety]` log line. Clicking **Play current game** overrides the
  pause for that one game. (`Config.max_online_wins_per_day`,
  `max_online_games_per_day`, `max_online_win_streak`.)
- **Human accuracy**: at low rating inputs the bot deliberately plays a worse-but-safe move on
  ~22–30% of moves (`loose_prob`, tag `loose`), and the Humanizer window widens when it is playing
  more accurately than its target CPL.
- **Realistic thinking**: on critical positions (close eval / check / recovering) there is a ~28%
  chance of a 5–14 s "tank", scaled and capped by the remaining clock.
- **Target accuracy** (`Target accuracy (%)` box in the GUI, `--accuracy` on the CLI, blank/0 = off):
  enter e.g. `80` and the humanizer converts it to an equivalent target CPL (window tuning) and
  adapts its `loose_mult` loose-move rate based on measured per-move accuracy, so games converge
  toward that accuracy %. Also works against computer bots when set.

## Flags

- `--rating` target rating band (sets Stockfish depth, target centipawn loss, etc.)
- `--games` max games for this run
- `--tc` time control in seconds (`600` = 10 min)
- `--vs-bot` play against a chess.com computer bot (safe testing, no rated online games)
- `--bot` bot name for `--vs-bot` (default `Iron Pawn`)
- `--playstyle` `Balanced` / `Solid` / `Aggressive` / `Casual`
- `--think-base` base thinking time in seconds per move (default `2.4`)
- `--accuracy` target accuracy % for the humanizer (0 = rating-based CPL)

## Testing against a bot (recommended first)

Online games abort if a move fails to register, so validate with a computer opponent first:

```
cd C:\chessbot
.venv\Scripts\python.exe venice_bot.py --games 1 --vs-bot
```

This opens `chess.com/play/computer`, picks a bot, starts a game, and plays it out.

## Notes

- Only ONE instance may run at a time: they share the persistent `profile`, and two browsers on the
  same profile corrupt each other (`TargetClosedError`). On Windows a named kernel mutex
  (`acquire_single_instance`) enforces this and exits with a clear message.
- `#game-over-modal` is an always-present EMPTY div during play; `game_over()` requires actual
  content so games aren't falsely declared over after a few seconds. It also recognizes the post-game
  sidebar (`Rematch` / `New Bot` / `Game Review` button) shown on `/game/...` pages.
- The move loop parses the move list even on the opponent's turn, so checkmate/stalemate delivered
  by our own move ends the game cleanly instead of waiting for a reply that never comes.
- chess.com sometimes renders piece moves as figurine icons (`♝g7` or just `g7`). `read_moves`
  re-attaches the piece letter from `data-figurine`, and `push_move()` falls back to matching a
  unique legal move by destination square; a parse failure no longer advances `ply`.
- After each game the CLI opens Game Review to scrape accuracy, then navigates back to the finished
  game so the rematch / chat flow still works.
- Daily stop: stops when rating gain reaches `max_gain_per_day` or after `sessions_per_day` sessions
  with `break_minutes` breaks between them.

## Credits & license

- GPL-3.0 (see `LICENSE`). Bundles [Stockfish](https://stockfishchess.org/) (GPL-3.0 — source and
  license in `stockfish/`), [python-chess](https://github.com/niklasf/python-chess) and Playwright.
- Logo: "Evil Red-Glowing Chess Pawn" (project asset, `assets/logo.png` / `logo.ico`).
