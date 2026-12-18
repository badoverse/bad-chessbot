#!/usr/bin/env python3
"""Tkinter GUI for venice_bot - chess.com bot with idle/playing/closed states.

Run:  .venv\\Scripts\\python.exe chessbot_gui.py   (or run_gui.bat)

States:
  IDLE    - browser is open, no game in progress; the bot does nothing
  PLAYING - a game is active (auto-detected or forced via "Play current game")
  CLOSED  - browser is closed / bot stopped
"""

import asyncio
import json
import os
import queue
import random
import re
import subprocess
import tempfile
import threading
import traceback
import urllib.error
import urllib.request
import tkinter as tk
from tkinter import messagebox

import chess.engine
from playwright.async_api import async_playwright

import venice_bot as vb

# ---------- palette: black & crimson, matching the logo ----------
BG = "#060607"
PANEL = "#0e0e11"
PANEL_2 = "#17171c"
BORDER = "#2b2226"
BORDER_HI = "#4a1a22"
ACCENT = "#e11d2e"
ACCENT_HI = "#ff3347"
ACCENT_DARK = "#7c1220"
FG = "#f2e9e9"
MUTED = "#9b8e92"
STATUS_COLORS = {"idle": "#f5a524", "playing": "#ff2e43", "closed": "#8b8b95"}
TC_CHOICES = [("1 min", 60), ("3 min", 180), ("5 min", 300), ("10 min", 600), ("15 + 10", 900)]

UPDATE_API = "https://api.github.com/repos/badoverse/bad-chessbot/releases/latest"
RELEASES_URL = "https://github.com/badoverse/bad-chessbot/releases/latest"


def _ver_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v))[:4]) or (0,)


def check_for_update(current=None):
    """Ask GitHub for the latest release. Raises on network/HTTP errors."""
    current = current or vb.APP_VERSION
    hdrs = {"User-Agent": f"BadChessbot/{current}", "Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(UPDATE_API, headers=hdrs)
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.load(r)
    tag = str(data.get("tag_name") or "").lstrip("vV")
    assets = data.get("assets") or []
    setup = next((a for a in assets
                  if str(a.get("name", "")).startswith("BadChessBot-Setup")
                  and str(a.get("name", "")).endswith(".exe")), None)
    return {"current": current, "latest": tag,
            "newer": _ver_tuple(tag) > _ver_tuple(current),
            "asset_url": (setup or {}).get("browser_download_url"),
            "asset_name": (setup or {}).get("name"),
            "html_url": data.get("html_url") or RELEASES_URL}


def download_file(url, dest, progress=None):
    """Download a release asset to dest; progress(pct, got, total) every ~5%."""
    hdrs = {"User-Agent": f"BadChessbot/{vb.APP_VERSION}"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got, last = 0, -1
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if total and progress:
                pct = int(got * 100 / total)
                if pct >= last + 5:
                    last = pct
                    progress(pct, got, total)
    return dest


def fmt_rating_side(label, who, before, after):
    """Format one side of the post-game rating log line."""
    before, after = before or {}, after or {}
    name = after.get("name") or before.get("name") or who
    b, a = before.get("rating"), after.get("rating")
    if a is None and b is None:
        return f"{label} ({name}): rating n/a"
    if b is not None and a is not None:
        return f"{label} ({name}): {b} -> {a} ({a - b:+d})"
    return f"{label} ({name}): {a if a is not None else b}"


class BotController:
    """Worker thread + asyncio loop that owns Playwright and Stockfish.

    GUI thread talks to it with send(cmd, **kw); it reports back by calling
    on_event(kind, payload) where kind is "log" or "state".
    """

    def __init__(self, on_event):
        self.on_event = on_event
        self.audit = vb.Audit()
        self._last_limit_note = ""
        self._loop = None
        self._q = None
        self._thread = None
        self._ready = threading.Event()

    # ---------- GUI thread API ----------
    def send(self, cmd, **kw):
        self.ensure_worker()
        self._loop.call_soon_threadsafe(self._q.put_nowait, (cmd, kw))

    def ensure_worker(self):
        if self._thread and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._thread_main, daemon=True)
        self._thread.start()
        self._ready.wait(5)

    def _thread_main(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._q = asyncio.Queue()
        self._ready.set()
        try:
            self._loop.run_until_complete(self._runner())
        except Exception:
            self.emit_log("controller crashed:\n" + traceback.format_exc())
        finally:
            self._loop.close()

    # ---------- worker -> GUI ----------
    def emit_log(self, text):
        self.on_event("log", text)

    def emit_state(self, status, detail=""):
        self.on_event("state", (status, detail))

    # ---------- async worker ----------
    async def _runner(self):
        page = br = engine = pw = None
        running = False
        cfg = vb.make_config()
        play_task = None
        stop_evt = threading.Event()
        force_play = False
        cooldown_until = 0.0

        async def teardown():
            nonlocal page, br, engine, pw, running
            running = False
            if br is not None:
                try:
                    await br.close()
                except Exception:
                    pass
            br = page = None
            if engine is not None:
                try:
                    engine.quit()
                except Exception:
                    pass
            engine = None
            if pw is not None:
                try:
                    await pw.stop()
                except Exception:
                    pass
            pw = None

        async def launch(c):
            nonlocal page, br, engine, pw, running
            await teardown()
            self.emit_log("Starting Stockfish ...")
            engine = await asyncio.to_thread(chess.engine.SimpleEngine.popen_uci, vb.ENGINE_PATH)
            engine.configure({"Threads": 2, "Hash": 256})
            self.emit_log("Launching browser ...")
            pw = await async_playwright().start()
            br = await pw.chromium.launch_persistent_context(
                user_data_dir=str(vb.PROFILE), headless=False,
                ignore_default_args=["--enable-automation"],
                args=["--disable-blink-features=AutomationControlled"],
                viewport={"width": 1440, "height": 900}, locale="en-US")
            await br.add_init_script(
                "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
            page = br.pages[0] if br.pages else await br.new_page()
            url = f"{vb.BASE}/play/computer" if c.vs_bot else f"{vb.BASE}/play/online"
            await page.goto(url)
            running = True

        async def run_game(c):
            nonlocal stop_evt
            online = vb.is_online_game(page)
            color = "b" if await vb.is_flipped(page) else "w"
            line = random.choice(vb.BOOK[color])
            hz = vb.Humanizer(c)
            before = await vb.read_ratings(page)
            self.emit_log(f"--- game as {color} | rating={c.rating} style={c.playstyle} "
                          f"think={c.think_base:.1f}s ---")
            stop_evt = threading.Event()
            stats = await vb.play_game(page, engine, c, hz, color, line, stop_event=stop_evt)
            res = stats.get("result") or "?"
            avg = sum(stats["cpls"]) / max(len(stats["cpls"]), 1)
            real_game = bool(stats["moves"] or stats["tags"])
            # accuracy is computed locally from the engine evals of each played
            # move (chess.com-style win% loss) - no Game Review navigation needed
            acc = stats.get("acc")
            # let the post-game screen render the updated ratings
            try:
                await page.wait_for_timeout(1500)
            except Exception:
                pass
            after = await vb.read_ratings(page)

            acc_txt = f"{acc:.1f}%" if isinstance(acc, (int, float)) else "n/a"
            self.emit_log(f"game finished: {res} (moves={stats['moves']}, avg_cpl={avg:.0f}, "
                          f"accuracy={acc_txt}, tags={stats['tags']})")
            self.emit_log("[ratings] "
                          + fmt_rating_side("You", "me", before.get("me"), after.get("me"))
                          + "  |  "
                          + fmt_rating_side("Opponent", "enemy", before.get("opp"), after.get("opp")))
            # optional end-of-game chat message (sent with configured probability)
            msg = (getattr(c, "end_message", "") or "").strip()
            try:
                prob = float(getattr(c, "end_message_prob", 0.2) or 0.0)
            except Exception:
                prob = 0.0
            if msg and real_game and random.random() < max(0.0, min(1.0, prob)):
                ok = await vb.send_chat(page, msg)
                self.emit_log(f'[chat] sent "{msg}"' if ok
                              else f'[chat] could not send "{msg}" (chat box not found)')
            try:
                if real_game or res != "?":
                    self.audit.log({"res": res if res != "?" else "D",
                                    "moves": stats["moves"],
                                    "topmatch": hz.game_top_match(), "avg_cpl": avg,
                                    "acc": acc, "tags": stats["tags"], "retune": None,
                                    "window": round(hz.window, 1),
                                    "my_rating": (after.get("me") or {}).get("rating") or (before.get("me") or {}).get("rating"),
                                    "opp_rating": (after.get("opp") or {}).get("rating") or (before.get("opp") or {}).get("rating")})
            except Exception:
                pass
            if online and real_game:
                try:
                    st = vb.record_online_result(res)
                    self.emit_log(f"[safety] online today: {st['online_wins']}/{c.max_online_wins_per_day} wins, "
                                  f"{st['online_games']}/{c.max_online_games_per_day} games, "
                                  f"streak {st['online_streak']}/{c.max_online_win_streak}")
                    blocked, why = vb.online_limit_reached(c, st)
                    if blocked:
                        self.emit_log(f"[safety] online play will pause now: {why}")
                except Exception:
                    pass
            return stats

        while True:
            # 1) process commands, waiting briefly so the monitor can tick
            try:
                cmd, kw = await asyncio.wait_for(self._q.get(), timeout=0.7)
            except asyncio.TimeoutError:
                cmd, kw = None, {}

            if cmd == "start":
                cfg = kw["cfg"]
                force_play = False
                try:
                    await launch(cfg)
                    self.emit_state("idle", "Browser open - waiting for a game")
                    opp = f"computer bot ({cfg.bot_name or 'Iron Pawn'})" if cfg.vs_bot else "online"
                    self.emit_log(f"Bot started | opponent: {opp} | rating {cfg.rating} | "
                                  f"style {cfg.playstyle} | think {cfg.think_base:.1f}s")
                except Exception as e:
                    await teardown()
                    self.emit_log(f"start failed: {e!r}")
                    self.emit_state("closed", f"Failed to start: {e}")
            elif cmd == "update":
                cfg = kw["cfg"]
            elif cmd == "new_game":
                cfg = kw.get("cfg") or cfg
                if not running or vb.page_closed(page):
                    self.emit_log("Bot is not running - press 'Start bot' first")
                else:
                    try:
                        self.emit_log("Starting a new game ...")
                        if cfg.vs_bot:
                            await vb.new_bot_game(page, cfg)
                        else:
                            await vb.new_game(page, cfg)
                    except Exception as e:
                        self.emit_log(f"new_game failed: {e!r}")
            elif cmd == "play_now":
                if not running or vb.page_closed(page):
                    self.emit_log("Bot is not running - press 'Start bot' first")
                else:
                    force_play = True
                    self.emit_log("Manual switch: playing the current page")
            elif cmd == "stop":
                force_play = False
                if play_task is not None and not play_task.done():
                    stop_evt.set()
                    play_task.cancel()
                if running and not vb.page_closed(page):
                    self.emit_state("idle", "Stopped - waiting for a game")
            elif cmd == "shutdown":
                force_play = False
                if play_task is not None and not play_task.done():
                    stop_evt.set()
                    play_task.cancel()
                    try:
                        await play_task
                    except BaseException:
                        pass
                play_task = None
                await teardown()
                self.emit_state("closed", "Bot stopped (browser closed)")

            # 2) reap a finished/stopped game task
            if play_task is not None and play_task.done():
                try:
                    play_task.result()
                except asyncio.CancelledError:
                    self.emit_log("Game stopped")
                except Exception as e:
                    self.emit_log(f"game error: {e!r}")
                play_task = None
                force_play = False
                # small cooldown so a post-game screen can never be re-detected
                # as a fresh game in the same instant
                cooldown_until = asyncio.get_running_loop().time() + 3.0
                if running and not vb.page_closed(page):
                    self.emit_state("idle", "Waiting for a game")

            # 3) monitor browser / page state
            if not running:
                continue
            if vb.page_closed(page):
                await teardown()
                self.emit_log("Browser closed")
                self.emit_state("closed", "Browser closed")
                continue
            if play_task is None:
                in_cooldown = asyncio.get_running_loop().time() < cooldown_until
                active = force_play or (not in_cooldown and await vb.detect_active_game(page))
                if active:
                    blocked, why = False, ""
                    if vb.is_online_game(page):
                        blocked, why = vb.online_limit_reached(cfg)
                    if blocked:
                        if self._last_limit_note != why:
                            self.emit_log(f"[safety] online game left unplayed: {why}")
                            self._last_limit_note = why
                        force_play = False
                        self.emit_state("idle", f"Safety stop - {why}")
                    else:
                        self._last_limit_note = ""
                        detail = "Manual: playing current page" if force_play else "Game detected - playing"
                        self.emit_state("playing", detail)
                        play_task = asyncio.create_task(run_game(cfg))


class ChessBotGUI:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        # NOTE: wrap in a function - passing self.events.put directly would call
        # put("log", text) and put the bare string "log" instead of a tuple.
        self.controller = BotController(lambda kind, payload: self.events.put((kind, payload)))
        self._update_info = None
        self._update_busy = False
        self._downloading = False
        root.title("Bad Chessbot")
        root.configure(bg=BG)
        root.geometry("940x810")
        root.minsize(840, 700)
        try:
            ico = vb.RES_DIR / "assets" / "logo.ico"
            if ico.exists():
                root.iconbitmap(default=str(ico))
        except Exception:
            pass
        self._build()
        self.root.after(100, self._drain_events)
        self.root.after(2500, lambda: self._start_update_check(silent=True))

    # ---------- UI ----------
    def _label(self, parent, text, **kw):
        kw.setdefault("bg", PANEL)
        kw.setdefault("fg", FG)
        return tk.Label(parent, text=text, **kw)

    def _build(self):
        # ---------------- header ----------------
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", padx=18, pady=(14, 0))
        self._logo_img = None
        try:
            logo_png = vb.RES_DIR / "assets" / "logo_64.png"
            if logo_png.exists():
                self._logo_img = tk.PhotoImage(file=str(logo_png))
        except Exception:
            self._logo_img = None
        if self._logo_img is not None:
            tk.Label(head, image=self._logo_img, bg=BG).pack(side="left", padx=(0, 12))
        title_box = tk.Frame(head, bg=BG)
        title_box.pack(side="left")
        tk.Label(title_box, text="BAD CHESSBOT", bg=BG, fg=FG,
                 font=("Segoe UI", 20, "bold")).pack(anchor="w")
        tk.Label(title_box, text=f"chess.com humanized bot  ·  v{vb.APP_VERSION}", bg=BG,
                 fg=MUTED, font=("Segoe UI", 9)).pack(anchor="w")
        self.status_lbl = tk.Label(head, text="●  CLOSED", bg=BG, fg=STATUS_COLORS["closed"],
                                   font=("Segoe UI", 16, "bold"))
        self.status_lbl.pack(side="right")
        self.detail_lbl = tk.Label(self.root, text="Bot not started - press 'Start bot'",
                                   bg=BG, fg=MUTED, font=("Segoe UI", 10), anchor="w")
        self.detail_lbl.pack(fill="x", padx=20, pady=(4, 0))

        # red divider line
        tk.Frame(self.root, bg=ACCENT, height=2).pack(fill="x", padx=18, pady=(10, 0))

        # ---------------- settings ----------------
        box = tk.Frame(self.root, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        box.pack(fill="x", padx=18, pady=(12, 0))
        tk.Label(box, text="SETTINGS", bg=PANEL, fg=ACCENT_HI,
                 font=("Segoe UI", 9, "bold")).grid(row=0, column=0, columnspan=6, sticky="w",
                                                     padx=14, pady=(10, 2))

        def field(col, label, row=1):
            tk.Label(box, text=label, bg=PANEL, fg=MUTED, font=("Segoe UI", 9),
                     anchor="w").grid(row=row, column=col, sticky="w", padx=(14, 6), pady=(8, 0))

        entry_kw = dict(bg=PANEL_2, fg=FG, insertbackground=ACCENT_HI, relief="flat",
                        highlightbackground=BORDER, highlightcolor=ACCENT,
                        highlightthickness=1, font=("Segoe UI", 10), width=14,
                        selectbackground=ACCENT_DARK, selectforeground=FG)

        def optionmenu(col, var, values, width):
            om = tk.OptionMenu(box, var, *values)
            om.configure(bg=PANEL_2, fg=FG, activebackground=BORDER_HI, activeforeground=FG,
                         relief="flat", highlightthickness=0, font=("Segoe UI", 10),
                         width=width, anchor="w", padx=8)
            om["menu"].configure(bg=PANEL_2, fg=FG, activebackground=ACCENT_DARK,
                                 activeforeground=FG, font=("Segoe UI", 10))
            om.grid(row=2, column=col, sticky="w", padx=(14, 10), pady=(3, 10))
            return om

        field(0, "Rating")
        self.rating_var = tk.StringVar(value="1300")
        tk.Entry(box, textvariable=self.rating_var, **entry_kw).grid(
            row=2, column=0, sticky="w", padx=(14, 10), pady=(3, 10), ipady=5)

        field(1, "Playstyle")
        self.style_var = tk.StringVar(value="Balanced")
        optionmenu(1, self.style_var, list(vb.PLAYSTYLES.keys()), 11)

        field(2, "Thinking time (s)")
        self.think_var = tk.StringVar(value="2.4")
        tk.Entry(box, textvariable=self.think_var, **entry_kw).grid(
            row=2, column=2, sticky="w", padx=(14, 10), pady=(3, 10), ipady=5)

        field(3, "Time control")
        self.tc_var = tk.StringVar(value="10 min")
        optionmenu(3, self.tc_var, [n for n, _ in TC_CHOICES], 9)

        field(4, "Opponent")
        self.opp_var = tk.StringVar(value="Computer bot")
        optionmenu(4, self.opp_var, ["Computer bot", "Online"], 13)

        field(5, "Bot name (computer)")
        self.bot_var = tk.StringVar(value="Iron Pawn")
        tk.Entry(box, textvariable=self.bot_var, **entry_kw).grid(
            row=2, column=5, sticky="w", padx=(14, 14), pady=(3, 10), ipady=5)

        field(0, "End-of-game message", row=3)
        self.msg_var = tk.StringVar(value="gg wp")
        tk.Entry(box, textvariable=self.msg_var, **{**entry_kw, "width": 34}).grid(
            row=4, column=0, columnspan=4, sticky="we", padx=(14, 10), pady=(3, 12), ipady=5)

        field(4, "Send chance (%)", row=3)
        self.msg_prob_var = tk.StringVar(value="20")
        tk.Entry(box, textvariable=self.msg_prob_var, **entry_kw).grid(
            row=4, column=4, sticky="w", padx=(14, 10), pady=(3, 12), ipady=5)

        field(5, "Target accuracy (%)", row=3)
        self.acc_var = tk.StringVar(value="")
        tk.Entry(box, textvariable=self.acc_var, **entry_kw).grid(
            row=4, column=5, sticky="w", padx=(14, 14), pady=(3, 12), ipady=5)

        # ---------------- buttons ----------------
        btns = tk.Frame(self.root, bg=BG)
        btns.pack(fill="x", padx=18, pady=(14, 0))

        def mkbtn(text, cmd, bg, fg, hover, width=15, padx=8, pady=9):
            b = tk.Button(btns, text=text, command=cmd, bg=bg, fg=fg, activebackground=hover,
                          activeforeground=fg, relief="flat", bd=0, highlightthickness=0,
                          font=("Segoe UI", 10, "bold"), width=width, cursor="hand2",
                          padx=padx, pady=pady)
            b.bind("<Enter>", lambda e: b.configure(bg=hover))
            b.bind("<Leave>", lambda e: b.configure(bg=bg))
            return b

        mkbtn("START BOT", self.on_start, ACCENT, "#ffffff", ACCENT_HI).pack(side="left", padx=(0, 8))
        mkbtn("New game", self.on_new_game, PANEL_2, FG, "#26262e").pack(side="left", padx=(0, 8))
        mkbtn("Play current game", self.on_play_now, ACCENT_DARK, "#ffffff", "#a0182b",
              width=17).pack(side="left", padx=(0, 8))
        mkbtn("Stop game", self.on_stop_game, PANEL_2, FG, "#26262e").pack(side="left", padx=(0, 8))
        shut = mkbtn("Shut down", self.on_shutdown, PANEL, "#ff6b76", "#2a1216")
        shut.configure(highlightbackground=BORDER_HI, highlightthickness=1)
        shut.pack(side="left", padx=(0, 8))

        self.update_btn = mkbtn("Check for updates", self.on_update_click, PANEL_2, "#ff8a95",
                                "#231318", width=19)
        self.update_btn.pack(side="right")

        hint = ("IDLE = browser open, nothing in progress; the bot does nothing. Start a game in the "
                "browser (or click 'New game') and it plays automatically once it detects a game. "
                "If it misses the game, click 'Play current game'.\n"
                "Online safeguards: daily caps (4 wins / 8 games / 3-win streak), looser moves at low "
                "ratings and longer thinks on critical positions. Computer bot games are unaffected.\n"
                "Target accuracy (%): optional - the humanizer adapts loose moves + window toward it "
                "(e.g. 80); blank = rating-based.")
        tk.Label(self.root, text=hint, bg=BG, fg=MUTED, justify="left", wraplength=890,
                 font=("Segoe UI", 9)).pack(fill="x", padx=20, pady=(10, 0))

        # ---------------- log ----------------
        self.log = tk.Text(self.root, bg="#0a0a0c", fg="#d9ccd0", insertbackground=ACCENT_HI,
                           relief="flat", font=("Consolas", 9), wrap="word", state="disabled",
                           height=14, highlightbackground=BORDER, highlightthickness=1,
                           selectbackground=ACCENT_DARK, selectforeground=FG, padx=8, pady=6)
        self.log.pack(fill="both", expand=True, padx=18, pady=(10, 14))
        self._log(f"Ready. Bad Chessbot v{vb.APP_VERSION} - press START BOT to launch the browser and Stockfish.")

    # ---------- helpers ----------
    def _log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text.rstrip() + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _set_status(self, status, detail=""):
        status = status if status in STATUS_COLORS else "closed"
        self.status_lbl.configure(text=f"●  {status.upper()}", fg=STATUS_COLORS[status])
        if detail:
            self.detail_lbl.configure(text=detail)

    def _drain_events(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                try:
                    if kind == "log":
                        self._log(payload)
                    elif kind == "state":
                        self._set_status(*payload)
                    elif kind == "update_check":
                        self._on_update_check_result(payload)
                    elif kind == "update_progress":
                        pct, got, total = payload
                        self._log(f"[update] downloading ... {pct}% ({got/1e6:.1f}/{total/1e6:.1f} MB)")
                    elif kind == "update_done":
                        self._on_update_downloaded(payload)
                except Exception:
                    pass
        except queue.Empty:
            pass
        finally:
            # always re-arm so one bad event can never freeze the UI updates
            self.root.after(100, self._drain_events)

    def _read_cfg(self):
        try:
            rating = int(self.rating_var.get().strip())
            if not 400 <= rating <= 3500:
                raise ValueError("rating must be 400-3500")
            think = float(self.think_var.get().strip())
            if not 0.1 <= think <= 60:
                raise ValueError("thinking time must be 0.1-60 seconds")
            prob = float((self.msg_prob_var.get().strip() or "0"))
            if not 0 <= prob <= 100:
                raise ValueError("send chance must be 0-100 (%)")
            acc_s = self.acc_var.get().strip()
            target_acc = 0.0
            if acc_s:
                target_acc = float(acc_s)
                if not 10 <= target_acc <= 99.5:
                    raise ValueError("accuracy target must be 10-99.5 (%) or blank for auto")
        except Exception as e:
            messagebox.showerror("Invalid settings", str(e))
            return None
        tc = dict(TC_CHOICES).get(self.tc_var.get(), 600)
        vs_bot = self.opp_var.get() != "Online"
        return vb.make_config(rating=rating, games=1, tc=tc, vs_bot=vs_bot,
                              bot_name=self.bot_var.get().strip() or "Iron Pawn",
                              playstyle=self.style_var.get(), think_base=think,
                              end_message=self.msg_var.get().strip(),
                              end_message_prob=prob / 100.0,
                              target_accuracy=target_acc)

    # ---------- button handlers ----------
    def on_start(self):
        cfg = self._read_cfg()
        if cfg:
            self.controller.send("start", cfg=cfg)

    def on_new_game(self):
        cfg = self._read_cfg()
        if not cfg:
            return
        if not cfg.vs_bot:
            if not messagebox.askyesno(
                    "Start an ONLINE game?",
                    "Opponent is set to Online. This will start a REAL online game on chess.com "
                    "with your account and may affect your rating.\n\nContinue?"):
                return
        self.controller.send("new_game", cfg=cfg)

    def on_play_now(self):
        self.controller.send("play_now")

    def on_stop_game(self):
        self.controller.send("stop")

    def on_shutdown(self):
        self.controller.send("shutdown")

    # ---------- self-update from GitHub releases ----------
    def _update_btn(self, text, accent=False, state="normal"):
        """Style the update button; accent=True makes it the crimson call-to-action."""
        b = self.update_btn
        bg, fg, hover = (ACCENT, "#ffffff", ACCENT_HI) if accent else (PANEL_2, "#ff8a95", "#231318")
        b.configure(text=text, bg=bg, fg=fg, activebackground=hover, state=state)
        b.bind("<Enter>", lambda e: b.configure(bg=hover) if str(b["state"]) != "disabled" else None)
        b.bind("<Leave>", lambda e: b.configure(bg=bg) if str(b["state"]) != "disabled" else None)

    def on_update_click(self):
        if self._downloading or self._update_busy:
            return
        if self._update_info and self._update_info.get("newer"):
            self._start_download(self._update_info)
        else:
            self._start_update_check()

    def _start_update_check(self, silent=False):
        if self._update_busy or self._downloading:
            return
        self._update_busy = True
        if not silent:
            self._update_btn("Checking...", state="disabled")

        def work():
            try:
                info = check_for_update()
            except Exception as e:
                info = {"error": str(e)}
            self.events.put(("update_check", {"info": info, "silent": silent}))
        threading.Thread(target=work, daemon=True).start()

    def _on_update_check_result(self, payload):
        info = payload.get("info") or {}
        silent = payload.get("silent")
        self._update_busy = False
        if info.get("error"):
            self._update_btn("Check for updates")
            if not silent:
                self._log(f"[update] check failed: {info['error']} (repo private or offline?)")
            return
        self._update_info = info
        if info.get("newer"):
            self._update_btn(f"Update to v{info['latest']}", accent=True)
            self._log(f"[update] new version available: v{info['latest']} (you have v{info.get('current')}) - "
                      f"click 'Update to v{info['latest']}' to download and install")
        else:
            self._update_btn("Up to date")
            if not silent:
                self._log(f"[update] you're up to date (v{info.get('current')})")

            def reset():
                if not (self._update_info or {}).get("newer"):
                    self._update_btn("Check for updates")
            self.root.after(4000, reset)

    def _start_download(self, info):
        url = info.get("asset_url")
        if not url:
            self._log("[update] release has no installer asset; opening releases page")
            import webbrowser
            webbrowser.open(info.get("html_url") or RELEASES_URL)
            return
        name = info.get("asset_name") or f"BadChessBot-Setup-{info['latest']}.exe"
        dest = os.path.join(tempfile.gettempdir(), name)
        self._downloading = True
        self._update_btn("Downloading...", state="disabled")
        self._log(f"[update] downloading {name} ...")

        def prog(pct, got, total):
            self.events.put(("update_progress", (pct, got, total)))

        def work():
            try:
                download_file(url, dest, prog)
                self.events.put(("update_done", {"path": dest, "name": name}))
            except Exception as e:
                self.events.put(("update_done", {"error": str(e)}))
        threading.Thread(target=work, daemon=True).start()

    def _on_update_downloaded(self, payload):
        self._downloading = False
        latest = (self._update_info or {}).get("latest", "")
        if payload.get("error"):
            self._log(f"[update] download failed: {payload['error']}")
            self._update_btn(f"Update to v{latest}" if latest else "Check for updates",
                             accent=bool(latest))
            return
        path = payload["path"]
        name = payload.get("name", os.path.basename(path))
        self._log(f"[update] downloaded {name} -> {path}")
        if not messagebox.askyesno(
                "Update ready",
                f"Downloaded {name}.\n\nBad Chessbot will close and the installer will start. Continue?"):
            self._update_btn(f"Update to v{latest}" if latest else "Check for updates",
                             accent=bool(latest))
            return
        self._log("[update] closing Bad Chessbot and launching the installer ...")
        try:
            self.controller.send("shutdown")
        except Exception:
            pass
        self.root.update_idletasks()
        self.root.after(900, lambda: self._launch_installer(path))

    def _launch_installer(self, path):
        try:
            subprocess.Popen(f'timeout /t 2 /nobreak >nul & start "" "{path}"', shell=True)
        except Exception as e:
            messagebox.showerror("Update", f"Could not start installer:\n{e}")
            return
        try:
            self.root.destroy()
        except Exception:
            pass


def main():
    lock = vb.acquire_single_instance()
    if lock is None:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "Chess Bot",
            "Another venice_bot / Chess Bot is already running - close it first "
            "(two bots on the same profile break each other).")
        root.destroy()
        return
    root = tk.Tk()
    ChessBotGUI(root)
    try:
        root.mainloop()
    except Exception:
        import traceback
        tb = traceback.format_exc()
        try:
            (vb.ROOT / "crash.log").open("a", encoding="utf-8").write(tb + "\n")
        except Exception:
            pass
        try:
            messagebox.showerror("Chess Bot crashed", tb)
        except Exception:
            pass
    finally:
        lock.close()


if __name__ == "__main__":
    main()
