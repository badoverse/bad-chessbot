# venice_bot (Bad Chessbot)

<img src="assets/logo.png" width="130" align="right" alt="Bad Chessbot logo">

Humanized chess.com bot (Playwright + python-chess + Stockfish).

## Windows installer (release build)

Releases ship `BadChessBot-Setup-<version>.exe` (built by
`.github/workflows/release.yml`): a full standalone installer that bundles the app
(PyInstaller), Playwright Chromium and Stockfish. It installs per-user to
`%LOCALAPPDATA%\Programs\BadChessBot` and stores the browser profile, `audit.jsonl` and
`safety_state.json` in `%LOCALAPPDATA%\ChessBot`. Push a tag (`v1.0.0`) to build and attach
the installer to a GitHub Release, or run the workflow manually for an artifact.

## Setup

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

Paths (`audit.jsonl`, `profile`, Stockfish) are resolved relative to the script, so the
working directory no longer matters. Audit rows are appended to `C:\chessbot\audit.jsonl`.

## Run (GUI)

Double-click `run_gui.bat` (or run `.venv\Scripts\python.exe chessbot_gui.py`).

The GUI replaces CLI flags with inputs: **Rating**, **Playstyle**, **Thinking time (s)**,
**Time control**, **Opponent** (`Computer bot` / `Online`) and **Bot name**. It shows a
live status badge and log:

- `STATUS: IDLE` - browser is open, no game in progress. The bot does nothing.
- `STATUS: PLAYING` - a game was detected on the page (or you pressed **Play current
  game**) and the bot is playing its moves.
- `STATUS: CLOSED` - browser is closed / bot stopped.

Buttons:

- **Start bot** - launches the persistent-profile browser + Stockfish and goes idle.
- **New game** - starts a game with the chosen settings (computer bot, or a real online
  game after a confirmation prompt).
- **Play current game** - manual switch to `PLAYING` when auto-detection misses a game
  that is already on screen.
- **Stop game** - aborts the current game and returns to `IDLE`.
- **Shut down** - closes browser + engine (`CLOSED`).

Playstyles: `Balanced`, `Solid` (tighter, fewer mistakes), `Aggressive` (more
captures/checks, looser) and `Casual` (looser, more mistakes and chat).

End-of-game message: **End-of-game message** + **Send chance (%)** - after each game the
bot types that message into the game chat with that probability (e.g. `gg wp` at 20%).
Set chance to 100 to always send or leave the message empty to disable.

Ratings log: after every game the GUI log prints a line like
`[ratings] You (Name): 1250 -> 1262 (+12)  |  Opponent (Iron Pawn): 1025 -> 1025 (+0)`.
The page is read just before the first move and again after the post-game screen loads.

Accuracy: after each real game the GUI opens Game Review, scrapes your accuracy, returns
to the finished game and logs
`game finished: W (moves=13, avg_cpl=7, accuracy=97.5%, tags=...)`. The value is also
stored as `acc` in `audit.jsonl`. A finished live-game page (visible `Game Review` button)
now counts as game over, so the bot doesn't mistake it for a new game.

## Online safeguards (rated/casual human games only)

Computer-bot games (`Opponent: Computer bot`) are unaffected. For online games:

- **Daily caps** (`safety_state.json` in `C:\chessbot`, resets each day): stops playing new
  online games after **4 wins**, **8 games**, or a **3-win streak**. The current game always
  finishes; the next online game is left unplayed with a `[safety]` log line.
  (`Config.max_online_wins_per_day`, `max_online_games_per_day`, `max_online_win_streak`.)
- **Human accuracy**: at low rating inputs the bot deliberately plays a worse-but-safe move
  on ~22-30% of moves (`loose_prob`, tag `loose`), and the Humanizer window widens when it
  is playing more accurately than its target CPL (the old formula had the sign flipped).
- **Realistic thinking**: on critical positions (close eval / check / recovering) there is
  a ~28% chance of a 5–14 s "tank", scaled and capped by the remaining clock.
- Accuracy is computed locally from the engine evals of each move (win%-loss formula) and
  shown in the GUI log + `audit.jsonl`.
- **Target accuracy** (`Accuracy %` box in the GUI, `--accuracy` on the CLI, 0/blank = off):
  enter e.g. `80` and the humanizer converts it to an equivalent target CPL (window tuning)
  and adapts its `loose_mult` loose-move rate based on measured per-move accuracy, so games
  converge toward that accuracy %. Also works against computer bots when set.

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
It skips Game Review / accuracy scraping, rematch, and the `/play/online` redirect.
Watch `run_test.log` (or the console) for `[state]` lines and `move not registered` retries.

## Notes

- Only ONE instance may run at a time: they share the persistent `profile`, and two
  browsers on the same profile corrupt each other (`TargetClosedError`). A local socket
  lock (`acquire_single_instance`) enforces this and exits with a clear message.
- `#game-over-modal` is an always-present EMPTY div during play; `game_over()` requires
  actual content so games aren't falsely declared over after a few seconds. It also
  recognizes the post-game sidebar (`Rematch` / `New Bot` button) that chess.com shows
  on `/game/...` pages after computer/live games.
- The move loop parses the move list even on the opponent's turn, so checkmate/stalemate
  delivered by our own move ends the game cleanly instead of waiting for a reply that
  never comes. The result (`W`/`L`/`D`) is derived from the final board when no modal
  text is present.
- After each game the bot opens Game Review to scrape accuracy, then navigates back to
  the finished game so the rematch / chat flow still works.
- Daily stop: stops when rating gain reaches `max_gain_per_day` or after
  `sessions_per_day` sessions with `break_minutes` breaks between them.
- chess.com sometimes renders piece moves as figurine icons (`♝g7` or just `g7`).
  `push_move()` falls back to matching a unique legal move by destination square, and a
  parse failure no longer advances `ply` (which used to deadlock the loop until the clock
  ran out).
