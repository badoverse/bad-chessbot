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
import time
import traceback
import urllib.error
import urllib.request
import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox
from tkinter import ttk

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
DOWNLOAD_STALL_SECS = 60
FONT = "Segoe UI"
STATUS_STYLES = {
    "idle":    {"fg": "#f5b544", "bg": "#241a08", "border": "#5a4312"},
    "playing": {"fg": "#ff3a4d", "bg": "#2a0b10", "border": "#7c1622"},
    "closed":  {"fg": "#a3a3ae", "bg": "#16161b", "border": "#33333c"},
}
BUTTON_STYLES = {
    "primary":   {"bg": ACCENT,    "hover": ACCENT_HI, "fg": "#ffffff", "border": ACCENT},
    "secondary": {"bg": "#15151a", "hover": "#202028", "fg": FG,        "border": "#2b2b34"},
    "darkred":   {"bg": "#6f1020", "hover": "#95172b", "fg": "#ffffff", "border": "#95172b"},
    "outline":   {"bg": "#0e0e12", "hover": "#221014", "fg": "#ff6b76", "border": "#4a1a22"},
    "update":    {"bg": "#15151a", "hover": "#231318", "fg": "#ff8a95", "border": "#3a1c22"},
    "accent":    {"bg": ACCENT,    "hover": ACCENT_HI, "fg": "#ffffff", "border": ACCENT},
    "disabled":  {"bg": "#131317", "hover": "#131317", "fg": "#5b5b66", "border": "#222228"},
}


def _round_rect(cv, x1, y1, x2, y2, r=10, **kw):
    """Draw a rounded rectangle on a Canvas (smooth polygon)."""
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, **kw)


class RoundButton(tk.Canvas):
    """Flat rounded Canvas button with hover / disabled states."""

    def __init__(self, parent, text, command, kind="secondary", width=150, height=40,
                 font=None, bg=BG):
        super().__init__(parent, width=width, height=height, bg=bg, highlightthickness=0, bd=0)
        self._cmd = command
        self._cw, self._ch = width, height
        self._text = text
        self._font = font or (FONT, 10, "bold")
        self._kind = kind
        self._state = "normal"
        self._draw()
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<Button-1>", self._click)
        self.configure(cursor="hand2")

    def _style(self):
        return BUTTON_STYLES["disabled" if self._state == "disabled" else self._kind]

    def _draw(self, hover=False):
        st = self._style()
        fill = st["hover"] if hover else st["bg"]
        self.delete("all")
        _round_rect(self, 1, 1, self._cw - 1, self._ch - 1, 11, fill=fill, outline=st["border"], width=1)
        self.create_text(self._cw / 2, self._ch / 2 + 0.5, text=self._text, fill=st["fg"], font=self._font)

    def _enter(self, _=None):
        if self._state != "disabled":
            self._draw(hover=True)

    def _leave(self, _=None):
        self._draw(hover=False)

    def _click(self, _=None):
        if self._state != "disabled" and callable(self._cmd):
            self._cmd()

    def set(self, text=None, kind=None, state=None):
        if text is not None:
            self._text = text
        if kind is not None:
            self._kind = kind
        if state is not None:
            self._state = state
            self.configure(cursor="hand2" if state != "disabled" else "arrow")
        self._draw()


class HeaderBar(tk.Canvas):
    """Gradient header with logo, title/subtitle and a pill-shaped status badge."""

    def __init__(self, parent, logo_img, title, subtitle):
        super().__init__(parent, height=100, bg=BG, highlightthickness=0, bd=0)
        self.logo = logo_img
        self._wid = 940
        self._status = "closed"
        self._title = title
        self._subtitle = subtitle
        self._f_title = tkfont.Font(family=FONT, size=21, weight="bold")
        self._f_sub = tkfont.Font(family=FONT, size=9)
        self._f_status = tkfont.Font(family=FONT, size=12, weight="bold")
        self.bind("<Configure>", self._on_resize)

    @staticmethod
    def _lerp(c1, c2, t):
        a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
        return "#" + "".join(f"{round(a[i] + (b[i] - a[i]) * t):02x}" for i in range(3))

    def _on_resize(self, ev):
        self._wid = max(600, ev.width)
        self._redraw()

    def set_status(self, status):
        self._status = status if status in STATUS_STYLES else "closed"
        self._redraw()

    def _redraw(self):
        w = self._wid
        self.delete("all")
        # vertical gradient: faint crimson at the top fading into the page bg
        top, H = "#260b10", 100
        for y in range(0, H, 2):
            self.create_rectangle(0, y, w, y + 2, outline="",
                                  fill=self._lerp(top, BG, (y / H) ** 0.8))
        # thin red accent bar on the left of the title block
        x = 22
        if self.logo is not None:
            self.create_image(x + 32, 50, image=self.logo)
            x += 82
        self.create_rectangle(x, 26, x + 4, 74, outline="", fill=ACCENT)
        tx = x + 16
        self.create_text(tx, 38, text=self._title, anchor="w", fill=FG, font=self._f_title)
        self.create_text(tx + 2, 67, text=self._subtitle, anchor="w", fill=MUTED, font=self._f_sub)
        # status pill (right)
        st = STATUS_STYLES.get(self._status, STATUS_STYLES["closed"])
        label = self._status.upper()
        tw = self._f_status.measure(label)
        pw, ph = tw + 56, 38
        x2 = w - 22
        x1 = x2 - pw
        y1 = 50 - ph / 2
        _round_rect(self, x1, y1, x2, y1 + ph, 18, fill=st["bg"], outline=st["border"], width=1)
        self.create_oval(x1 + 16, 45, x1 + 26, 55, outline="", fill=st["fg"])
        self.create_text(x1 + 38, 50.5, text=label, anchor="w", fill=st["fg"], font=self._f_status)
        # bottom accent line
        self.create_rectangle(0, 98, w, 100, outline="", fill=ACCENT)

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
            "asset_size": (setup or {}).get("size"),
            "html_url": data.get("html_url") or RELEASES_URL}


def download_file(url, dest, progress=None, activity=None):
    """Download a release asset to dest; progress(pct, got, total) every ~5%.

    activity(got, total) is called after every chunk so callers can detect a
    stalled transfer regardless of how slowly the percentage advances.
    """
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
            if activity:
                activity(got, total)
            if total and progress:
                pct = int(got * 100 / total)
                if pct >= last + 5:
                    last = pct
                    progress(pct, got, total)
    return dest


def apply_cfg_inplace(dst, src):
    """Copy settings from `src` into `dst`, keeping dst's identity.

    Running games hold a reference to the original Config object, so mutating it
    in place makes live GUI updates take effect without restarting the bot.
    """
    if src is None:
        return dst
    if dst is None:
        return src
    for k, v in vars(src).items():
        setattr(dst, k, v)
    return dst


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
                cfg = apply_cfg_inplace(cfg, kw.get("cfg"))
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
                # mutate in place so a running game picks up the new settings
                cfg = apply_cfg_inplace(cfg, kw.get("cfg"))
            elif cmd == "new_game":
                cfg = apply_cfg_inplace(cfg, kw.get("cfg"))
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
                cfg = apply_cfg_inplace(cfg, kw.get("cfg"))
                active_task = play_task is not None and not play_task.done()
                if not running or vb.page_closed(page):
                    # "Play current game" also boots Stockfish + the browser if
                    # the bot was closed / not started yet. launch() never calls
                    # new_game()/new_bot_game(); it just opens the play page so
                    # an ongoing game can be resumed.
                    try:
                        await launch(cfg)
                        self.emit_state("idle", "Browser open - waiting for a game")
                        opp = f"computer bot ({cfg.bot_name or 'Iron Pawn'})" if cfg.vs_bot else "online"
                        self.emit_log(f"Bot started | opponent: {opp} | rating {cfg.rating} | "
                                      f"style {cfg.playstyle} | think {cfg.think_base:.1f}s")
                        active_task = False
                    except Exception as e:
                        await teardown()
                        self.emit_log(f"start failed: {e!r}")
                        self.emit_state("closed", f"Failed to start: {e}")
                if running and not vb.page_closed(page):
                    if active_task:
                        # The bot is already playing the game on this page: keep
                        # that task (same game, same stats/humanizer) going.
                        # Never reset it or start a new game.
                        force_play = True
                        cooldown_until = 0.0
                        self.emit_log("Manual switch: continuing the current game")
                    else:
                        # No live game task: clean up a finished/old handle and
                        # attach to the game already on the page from its current
                        # position (no navigation, no "new game").
                        if play_task is not None:
                            if not play_task.done():
                                stop_evt.set()
                                play_task.cancel()
                            try:
                                await play_task
                            except BaseException:
                                pass
                            play_task = None
                            stop_evt = threading.Event()
                        force_play = True
                        cooldown_until = 0.0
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
                    manual = force_play
                    blocked, why, overridden = vb.online_gate(cfg, page, manual=manual)
                    if blocked:
                        if self._last_limit_note != why:
                            self.emit_log(f"[safety] online game left unplayed: {why}")
                            self._last_limit_note = why
                        force_play = False
                        self.emit_state("idle", f"Safety stop - {why}")
                    else:
                        if overridden:
                            self.emit_log(f"[safety] manual switch: playing despite {why}")
                        self._last_limit_note = ""
                        detail = "Manual: playing current page" if manual else "Game detected - playing"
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
        self._dl_token = 0
        self._dl_activity = 0.0
        root.title("Bad Chessbot")
        root.configure(bg=BG)
        root.geometry("980x870")
        root.minsize(880, 760)
        # Window / taskbar icon. iconbitmap(default=...) alone only replaced the
        # 32px class icon, so the title bar and taskbar still drew Tk's default
        # blue feather (WM_GETICON empty, small class icon untouched). Set the
        # 512px photo icon first, then iconbitmap WITHOUT `default=` so both
        # WM_GETICON small/big and the class icons are the red pawn logo.
        self._win_icon = None
        try:
            big = vb.RES_DIR / "assets" / "logo.png"
            if big.exists():
                self._win_icon = tk.PhotoImage(file=str(big))
                root.iconphoto(True, self._win_icon)
        except Exception:
            pass
        try:
            ico = vb.RES_DIR / "assets" / "logo.ico"
            if ico.exists():
                root.iconbitmap(str(ico))
        except Exception:
            pass
        self._build()
        self._live_after = None
        self._last_live_sig = None
        for _var in (self.rating_var, self.style_var, self.think_var, self.tc_var,
                     self.opp_var, self.bot_var, self.msg_var, self.msg_prob_var, self.acc_var):
            _var.trace_add("write", self._on_setting_changed)
        self.root.after(100, self._drain_events)
        self.root.after(2500, lambda: self._start_update_check(silent=True))

    # ---------- UI ----------
    def _label(self, parent, text, **kw):
        kw.setdefault("bg", PANEL)
        kw.setdefault("fg", FG)
        return tk.Label(parent, text=text, **kw)

    def _build(self):
        # ---------------- ttk styles (combobox + scrollbar) ----------------
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Dark.TCombobox", fieldbackground=PANEL_2, background=PANEL_2, foreground=FG,
                        arrowcolor=ACCENT_HI, bordercolor=BORDER, lightcolor=PANEL_2, darkcolor=PANEL_2,
                        selectbackground=PANEL_2, selectforeground=FG, padding=(8, 5), relief="flat")
        style.map("Dark.TCombobox",
                  fieldbackground=[("readonly", PANEL_2)],
                  foreground=[("readonly", FG)],
                  selectbackground=[("readonly", PANEL_2)],
                  selectforeground=[("readonly", FG)],
                  bordercolor=[("focus", ACCENT), ("active", BORDER_HI)],
                  arrowcolor=[("active", ACCENT_HI)])
        style.configure("Dark.Vertical.TScrollbar", background="#26262e", troughcolor=PANEL,
                        bordercolor=PANEL, darkcolor="#26262e", lightcolor="#26262e", arrowcolor=MUTED)
        style.map("Dark.Vertical.TScrollbar", background=[("active", ACCENT_DARK)])
        self.root.option_add("*TCombobox*Listbox.background", PANEL_2)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT_DARK)
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        self.root.option_add("*TCombobox*Listbox.font", (FONT, 10))

        # ---------------- header ----------------
        try:
            logo_png = vb.RES_DIR / "assets" / "logo_64.png"
            self._logo_img = tk.PhotoImage(file=str(logo_png)) if logo_png.exists() else None
        except Exception:
            self._logo_img = None
        self.header = HeaderBar(self.root, self._logo_img, "BAD CHESSBOT",
                                f"chess.com humanized bot  ·  v{vb.APP_VERSION}")
        self.header.pack(fill="x", padx=14, pady=(10, 0))
        self.detail_lbl = tk.Label(self.root, text="Bot not started — press START BOT",
                                   bg=BG, fg=MUTED, font=(FONT, 10), anchor="w")
        self.detail_lbl.pack(fill="x", padx=24, pady=(2, 0))

        # ---------------- settings card ----------------
        box = tk.Frame(self.root, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        box.pack(fill="x", padx=18, pady=(12, 0))
        tk.Label(box, text="◆  SETTINGS", bg=PANEL, fg=ACCENT_HI,
                 font=(FONT, 9, "bold")).grid(row=0, column=0, columnspan=6, sticky="w",
                                              padx=16, pady=(12, 0))

        def field(col, label, row):
            tk.Label(box, text=label, bg=PANEL, fg=MUTED, font=(FONT, 9),
                     anchor="w").grid(row=row, column=col, sticky="w", padx=(16, 6), pady=(7, 0))

        entry_kw = dict(bg=PANEL_2, fg=FG, insertbackground=ACCENT_HI, relief="flat",
                        highlightbackground=BORDER, highlightcolor=ACCENT, highlightthickness=1,
                        font=(FONT, 10), width=14, selectbackground=ACCENT_DARK, selectforeground=FG)

        def combo(col, var, values, width):
            cb = ttk.Combobox(box, textvariable=var, values=list(values), state="readonly",
                              style="Dark.TCombobox", width=width, font=(FONT, 10))
            cb.grid(row=2, column=col, sticky="w", padx=(16, 10), pady=(3, 10))
            return cb

        field(0, "Rating", 1)
        self.rating_var = tk.StringVar(value="1300")
        tk.Entry(box, textvariable=self.rating_var, **entry_kw).grid(
            row=2, column=0, sticky="w", padx=(16, 10), pady=(3, 10), ipady=4)

        field(1, "Playstyle", 1)
        self.style_var = tk.StringVar(value="Balanced")
        combo(1, self.style_var, vb.PLAYSTYLES.keys(), 12)

        field(2, "Thinking time (s)", 1)
        self.think_var = tk.StringVar(value="2.4")
        tk.Entry(box, textvariable=self.think_var, **entry_kw).grid(
            row=2, column=2, sticky="w", padx=(16, 10), pady=(3, 10), ipady=4)

        field(3, "Time control", 1)
        self.tc_var = tk.StringVar(value="10 min")
        combo(3, self.tc_var, [n for n, _ in TC_CHOICES], 9)

        field(4, "Opponent", 1)
        self.opp_var = tk.StringVar(value="Computer bot")
        combo(4, self.opp_var, ["Computer bot", "Online"], 13)

        field(5, "Bot name (computer)", 1)
        self.bot_var = tk.StringVar(value="Iron Pawn")
        tk.Entry(box, textvariable=self.bot_var, **entry_kw).grid(
            row=2, column=5, sticky="w", padx=(16, 16), pady=(3, 10), ipady=4)

        # divider between bot settings and behaviour settings
        tk.Frame(box, bg=BORDER, height=1).grid(row=3, column=0, columnspan=6, sticky="we",
                                                 padx=16, pady=(2, 0))

        field(0, "End-of-game message", 4)
        self.msg_var = tk.StringVar(value="gg wp")
        tk.Entry(box, textvariable=self.msg_var, **{**entry_kw, "width": 34}).grid(
            row=5, column=0, columnspan=4, sticky="we", padx=(16, 10), pady=(3, 14), ipady=4)

        field(4, "Send chance (%)", 4)
        self.msg_prob_var = tk.StringVar(value="20")
        tk.Entry(box, textvariable=self.msg_prob_var, **entry_kw).grid(
            row=5, column=4, sticky="w", padx=(16, 10), pady=(3, 14), ipady=4)

        field(5, "Target accuracy (%)", 4)
        self.acc_var = tk.StringVar(value="")
        tk.Entry(box, textvariable=self.acc_var, **entry_kw).grid(
            row=5, column=5, sticky="w", padx=(16, 16), pady=(3, 14), ipady=4)

        # ---------------- buttons ----------------
        btns = tk.Frame(self.root, bg=BG)
        btns.pack(fill="x", padx=18, pady=(14, 0))
        RoundButton(btns, "START BOT", self.on_start, kind="primary", width=138).pack(side="left", padx=(0, 8))
        RoundButton(btns, "New game", self.on_new_game, kind="secondary", width=118).pack(side="left", padx=(0, 8))
        RoundButton(btns, "Play current game", self.on_play_now, kind="darkred", width=158).pack(side="left", padx=(0, 8))
        RoundButton(btns, "Stop game", self.on_stop_game, kind="secondary", width=112).pack(side="left", padx=(0, 8))
        RoundButton(btns, "Shut down", self.on_shutdown, kind="outline", width=112).pack(side="left", padx=(0, 8))
        self.update_btn = RoundButton(btns, "Check for updates", self.on_update_click,
                                      kind="update", width=176)
        self.update_btn.pack(side="right")

        # ---------------- hints ----------------
        hint = ("IDLE = browser open, waiting; start a game in the browser (or click New game) and the bot takes over "
                "automatically. If it misses the game, click Play current game.\n"
                "Online safeguards: 4 wins / 8 games / 3-win streak per day  ·  looser moves at low ratings  ·  "
                "longer thinks on critical positions  ·  Target accuracy (%) blank = rating-based.")
        tk.Label(self.root, text=hint, bg=BG, fg=MUTED, justify="left", wraplength=900,
                 font=(FONT, 9)).pack(fill="x", padx=22, pady=(12, 0))

        # ---------------- activity log card ----------------
        log_card = tk.Frame(self.root, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        log_card.pack(fill="both", expand=True, padx=18, pady=(12, 8))
        lh = tk.Frame(log_card, bg=PANEL)
        lh.pack(fill="x", padx=12, pady=(8, 4))
        tk.Label(lh, text="◆  ACTIVITY LOG", bg=PANEL, fg=ACCENT_HI, font=(FONT, 9, "bold")).pack(side="left")

        body = tk.Frame(log_card, bg=PANEL)
        body.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.log = tk.Text(body, bg="#08080a", fg="#d9ccd0", insertbackground=ACCENT_HI, relief="flat",
                           font=("Consolas", 9), wrap="word", state="disabled", height=12,
                           highlightbackground=BORDER, highlightthickness=1, selectbackground=ACCENT_DARK,
                           selectforeground=FG, padx=10, pady=8)
        sb = ttk.Scrollbar(body, orient="vertical", command=self.log.yview, style="Dark.Vertical.TScrollbar")
        self.log.configure(yscrollcommand=sb.set)
        self.log.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y", padx=(6, 0))
        # coloured log tags
        self.log.tag_configure("ratings", foreground="#ff8a95")
        self.log.tag_configure("game", foreground="#ffffff", font=("Consolas", 9, "bold"))
        self.log.tag_configure("safety", foreground="#f5b544")
        self.log.tag_configure("chat", foreground="#7ee2a8")
        self.log.tag_configure("update", foreground="#8ab4ff")
        self.log.tag_configure("error", foreground="#ff4d5a")
        self.log.tag_configure("dim", foreground=MUTED)

        # ---------------- footer ----------------
        foot = tk.Frame(self.root, bg=BG)
        foot.pack(fill="x", padx=22, pady=(0, 8))
        tk.Label(foot, text=f"Bad Chessbot v{vb.APP_VERSION}", bg=BG, fg="#5e565a",
                 font=(FONT, 8)).pack(side="left")
        tk.Label(foot, text="GPL-3.0  ·  github.com/badoverse/bad-chessbot", bg=BG, fg="#5e565a",
                 font=(FONT, 8)).pack(side="right")

        self._log(f"Ready. Bad Chessbot v{vb.APP_VERSION} — press START BOT to launch the browser and Stockfish.")

    # ---------- helpers ----------
    def _log(self, text):
        s = str(text).rstrip()
        t = s.lstrip().lower()
        tag = None
        if t.startswith("[ratings]"):
            tag = "ratings"
        elif t.startswith("game finished") or t.startswith("--- game") or t.startswith("game stopped"):
            tag = "game"
        elif t.startswith("[safety]"):
            tag = "safety"
        elif t.startswith("[chat]"):
            tag = "chat"
        elif t.startswith("[update]"):
            tag = "update"
        elif "error" in t or "failed" in t or "could not" in t or t.startswith("[parse-fail"):
            tag = "error"
        elif t.startswith("ready.") or t.startswith("bot started"):
            tag = "dim"
        self.log.configure(state="normal")
        self.log.insert("end", s + "\n", (tag,) if tag else ())
        self.log.see("end")
        self.log.configure(state="disabled")

    def _set_status(self, status, detail=""):
        status = status if status in STATUS_COLORS else "closed"
        try:
            self.header.set_status(status)
        except Exception:
            pass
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
                        pct, got, total = payload[:3]
                        if len(payload) > 3 and payload[3] != self._dl_token:
                            continue
                        self._dl_activity = time.time()
                        self._log(f"[update] downloading ... {pct}% ({got/1e6:.1f}/{total/1e6:.1f} MB)")
                    elif kind == "update_done":
                        if payload.get("token") not in (None, self._dl_token):
                            continue
                        self._on_update_downloaded(payload)
                except Exception:
                    pass
        except queue.Empty:
            pass
        finally:
            # always re-arm so one bad event can never freeze the UI updates
            self.root.after(100, self._drain_events)

    def _read_cfg(self, silent=False):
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
            if not silent:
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

    # ---------- live settings (apply while the bot is running) ----------
    def _on_setting_changed(self, *_):
        """Debounce edits and push the new settings to the running bot."""
        try:
            if self._live_after is not None:
                self.root.after_cancel(self._live_after)
        except Exception:
            pass
        self._live_after = self.root.after(300, self._push_live_cfg)

    @staticmethod
    def _cfg_sig(c):
        return (c.rating, c.playstyle, round(c.think_base, 3), c.tc_seconds, c.vs_bot,
                c.bot_name, c.end_message, round(c.end_message_prob, 4),
                round(c.target_accuracy, 3))

    def _push_live_cfg(self):
        self._live_after = None
        # silent: half-typed values (e.g. "1" on the way to "1300") are skipped
        cfg = self._read_cfg(silent=True)
        if cfg is None:
            return
        self.controller.send("update", cfg=cfg)
        sig = self._cfg_sig(cfg)
        if sig == self._last_live_sig:
            return
        self._last_live_sig = sig
        opp = f"computer bot ({cfg.bot_name or 'Iron Pawn'})" if cfg.vs_bot else "online"
        tc_label = {sec: label for label, sec in TC_CHOICES}.get(cfg.tc_seconds, f"{cfg.tc_seconds}s")
        acc_txt = f"{cfg.target_accuracy:g}%" if cfg.target_accuracy > 0 else "auto"
        msg_txt = (f' | msg "{cfg.end_message}" {cfg.end_message_prob * 100:.0f}%'
                   if cfg.end_message else " | msg off")
        self._log(f"[settings] live update applied: rating={cfg.rating} | {cfg.playstyle} | "
                  f"think={cfg.think_base:g}s | {tc_label} | {opp} | target acc {acc_txt}{msg_txt}")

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
        cfg = self._read_cfg()
        if cfg:
            self.controller.send("play_now", cfg=cfg)

    def on_stop_game(self):
        self.controller.send("stop")

    def on_shutdown(self):
        self.controller.send("shutdown")

    # ---------- self-update from GitHub releases ----------
    def _update_btn(self, text, accent=False, state="normal"):
        """Update the self-update button (crimson call-to-action when accent)."""
        self.update_btn.set(text=text, kind="accent" if accent else "update", state=state)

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

    @staticmethod
    def _pick_download_dest(name):
        """Choose a writable destination for the installer (never a locked file).

        Prefers %LOCALAPPDATA%\\ChessBot\\updates\\<name>; if that path already
        exists and is locked (e.g. a running installer / antivirus scan) falls
        back to a timestamped filename instead of failing with PermissionError.
        """
        updir = os.path.join(str(vb.ROOT), "updates")
        try:
            os.makedirs(updir, exist_ok=True)
        except Exception:
            updir = tempfile.gettempdir()
        base, ext = os.path.splitext(name)
        cand = os.path.join(updir, name)
        for attempt in range(3):
            try:
                if os.path.exists(cand):
                    os.remove(cand)
                with open(cand + ".part", "ab"):
                    pass
                return cand
            except OSError:
                cand = os.path.join(updir, f"{base}-{time.strftime('%H%M%S')}-{attempt}{ext}")
        return os.path.join(tempfile.gettempdir(), f"{base}-{int(time.time())}{ext}")

    def _start_download(self, info):
        url = info.get("asset_url")
        if not url:
            self._log("[update] release has no installer asset; opening releases page")
            import webbrowser
            webbrowser.open(info.get("html_url") or RELEASES_URL)
            return
        name = info.get("asset_name") or f"BadChessBot-Setup-{info['latest']}.exe"
        # already downloaded completely? skip the download and offer to install it
        size = info.get("asset_size")
        for full in (os.path.join(str(vb.ROOT), "updates", name),
                     os.path.join(tempfile.gettempdir(), name)):
            try:
                if os.path.exists(full) and size and os.path.getsize(full) == int(size):
                    self._log(f"[update] {name} is already downloaded")
                    self._prompt_install(full, name)
                    return
            except Exception:
                pass
        dest = self._pick_download_dest(name)
        self._dl_token += 1
        token = self._dl_token
        self._downloading = True
        self._dl_activity = time.time()
        self._update_btn("Downloading...", state="disabled")
        self._log(f"[update] downloading {name} ...")
        self.root.after(5000, lambda: self._watch_download(token))

        def prog(pct, got, total):
            self.events.put(("update_progress", (pct, got, total, token)))

        def beat(got, total):
            # called from the worker thread after every chunk (watchdog heartbeat)
            self._dl_activity = time.time()

        def work():
            # IMPORTANT: use a new local (`dst`) and never assign to `dest` in
            # here. Assigning to `dest` (the old fallback branch did) makes it a
            # local for the whole function, so `dest + ".part"` raised
            # UnboundLocalError before the try block, silently killing the
            # thread and leaving the UI stuck on "Downloading..." forever.
            dst = dest
            tmp = dst + ".part"
            try:
                download_file(url, tmp, prog, beat)
                try:
                    if os.path.exists(dst):
                        os.remove(dst)
                    os.replace(tmp, dst)
                except Exception:
                    alt = os.path.join(os.path.dirname(dst),
                                       f"BadChessBot-Setup-{info.get('latest', 'new')}-{int(time.time())}.exe")
                    os.replace(tmp, alt)
                    dst = alt
                self.events.put(("update_done", {"path": dst, "name": name, "token": token}))
            except Exception as e:
                try:
                    os.remove(tmp)
                except Exception:
                    pass
                self.events.put(("update_done", {"error": str(e), "token": token}))
        try:
            threading.Thread(target=work, daemon=True).start()
        except Exception as e:
            self._downloading = False
            latest = (self._update_info or {}).get("latest", "")
            self._log(f"[update] could not start download: {e}")
            self._update_btn(f"Update to v{latest}" if latest else "Check for updates",
                             accent=bool(latest))

    def _watch_download(self, token):
        """Re-enable the update button if a download worker dies or stalls silently."""
        if not self._downloading or token != self._dl_token:
            return
        idle = time.time() - self._dl_activity
        if idle >= DOWNLOAD_STALL_SECS:
            self._downloading = False
            self._dl_token += 1  # ignore any late events from the abandoned worker
            latest = (self._update_info or {}).get("latest", "")
            self._log(f"[update] download stalled for {int(idle)}s - click the update button to retry")
            self._update_btn(f"Update to v{latest}" if latest else "Check for updates",
                             accent=bool(latest))
            return
        self.root.after(5000, lambda: self._watch_download(token))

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
        self._prompt_install(path, name)

    def _prompt_install(self, path, name):
        latest = (self._update_info or {}).get("latest", "")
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
            # a short ping delay gives this process time to exit before Inno Setup
            # starts (otherwise it complains that Bad Chessbot is still running)
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(f'ping -n 3 127.0.0.1 >nul & start "" "{path}"',
                             shell=True, creationflags=flags)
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
