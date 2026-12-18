#!/usr/bin/env python3
"""Tkinter GUI for venice_bot - chess.com bot with idle/playing/closed states.

Run:  .venv\\Scripts\\python.exe chessbot_gui.py   (or run_gui.bat)

States:
  IDLE    - browser is open, no game in progress; the bot does nothing
  PLAYING - a game is active (auto-detected or forced via "Play current game")
  CLOSED  - browser is closed / bot stopped
"""

import asyncio
import queue
import random
import threading
import traceback
import tkinter as tk
from tkinter import messagebox

import chess.engine
from playwright.async_api import async_playwright

import venice_bot as vb

# ---------- palette ----------
BG = "#0f141a"
PANEL = "#161d26"
PANEL_2 = "#1d2632"
BORDER = "#2a3644"
FG = "#e6edf3"
MUTED = "#8b98a8"
STATUS_COLORS = {"idle": "#f59e0b", "playing": "#22c55e", "closed": "#ef4444"}
TC_CHOICES = [("1 min", 60), ("3 min", 180), ("5 min", 300), ("10 min", 600), ("15 + 10", 900)]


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
                active = force_play or await vb.detect_active_game(page)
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
        root.title("Bad Chessbot")
        root.configure(bg=BG)
        root.geometry("900x770")
        root.minsize(780, 640)
        try:
            ico = vb.RES_DIR / "assets" / "logo.ico"
            if ico.exists():
                root.iconbitmap(default=str(ico))
        except Exception:
            pass
        self._build()
        self.root.after(100, self._drain_events)

    # ---------- UI ----------
    def _label(self, parent, text, **kw):
        kw.setdefault("bg", PANEL)
        kw.setdefault("fg", FG)
        return tk.Label(parent, text=text, **kw)

    def _build(self):
        pad = dict(padx=14, pady=(12, 0))

        # header / status
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", **pad)
        self._logo_img = None
        try:
            logo_png = vb.RES_DIR / "assets" / "logo_64.png"
            if logo_png.exists():
                self._logo_img = tk.PhotoImage(file=str(logo_png))
        except Exception:
            self._logo_img = None
        if self._logo_img is not None:
            tk.Label(head, image=self._logo_img, bg=BG).pack(side="left", padx=(0, 10))
            title_txt = "Bad Chessbot"
        else:
            title_txt = "\u265f  Bad Chessbot"
        tk.Label(head, text=title_txt, bg=BG, fg=FG,
                 font=("Segoe UI", 18, "bold")).pack(side="left")
        self.status_lbl = tk.Label(head, text="STATUS: CLOSED", bg=BG, fg=STATUS_COLORS["closed"],
                                   font=("Segoe UI", 14, "bold"))
        self.status_lbl.pack(side="right")
        self.detail_lbl = tk.Label(self.root, text="Bot not started - press 'Start bot'",
                                   bg=BG, fg=MUTED, font=("Segoe UI", 10), anchor="w")
        self.detail_lbl.pack(fill="x", padx=16, pady=(2, 0))

        # settings
        box = tk.Frame(self.root, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        box.pack(fill="x", padx=14, pady=(10, 0))
        tk.Label(box, text="SETTINGS", bg=PANEL, fg=MUTED,
                 font=("Segoe UI", 9, "bold")).grid(row=0, column=0, columnspan=6, sticky="w",
                                                     padx=12, pady=(8, 2))

        def field(col, label, row=1):
            tk.Label(box, text=label, bg=PANEL, fg=MUTED, font=("Segoe UI", 9),
                     anchor="w").grid(row=row, column=col, sticky="w", padx=(12, 6), pady=(6, 0))

        entry_kw = dict(bg=PANEL_2, fg=FG, insertbackground=FG, relief="flat",
                        highlightbackground=BORDER, highlightthickness=1,
                        font=("Segoe UI", 10), width=14)

        field(0, "Rating")
        self.rating_var = tk.StringVar(value="1300")
        tk.Entry(box, textvariable=self.rating_var, **entry_kw).grid(
            row=2, column=0, sticky="w", padx=(12, 10), pady=(2, 10), ipady=4)

        field(1, "Playstyle")
        self.style_var = tk.StringVar(value="Balanced")
        om = tk.OptionMenu(box, self.style_var, *vb.PLAYSTYLES.keys())
        om.configure(bg=PANEL_2, fg=FG, activebackground=BORDER, activeforeground=FG,
                     relief="flat", highlightthickness=0, font=("Segoe UI", 10), width=11)
        om["menu"].configure(bg=PANEL_2, fg=FG)
        om.grid(row=2, column=1, sticky="w", padx=(12, 10), pady=(2, 10))

        field(2, "Thinking time (s)")
        self.think_var = tk.StringVar(value="2.4")
        tk.Entry(box, textvariable=self.think_var, **entry_kw).grid(
            row=2, column=2, sticky="w", padx=(12, 10), pady=(2, 10), ipady=4)

        field(3, "Time control")
        self.tc_var = tk.StringVar(value="10 min")
        om = tk.OptionMenu(box, self.tc_var, *[n for n, _ in TC_CHOICES])
        om.configure(bg=PANEL_2, fg=FG, activebackground=BORDER, activeforeground=FG,
                     relief="flat", highlightthickness=0, font=("Segoe UI", 10), width=9)
        om["menu"].configure(bg=PANEL_2, fg=FG)
        om.grid(row=2, column=3, sticky="w", padx=(12, 10), pady=(2, 10))

        field(4, "Opponent")
        self.opp_var = tk.StringVar(value="Computer bot")
        om = tk.OptionMenu(box, self.opp_var, "Computer bot", "Online")
        om.configure(bg=PANEL_2, fg=FG, activebackground=BORDER, activeforeground=FG,
                     relief="flat", highlightthickness=0, font=("Segoe UI", 10), width=13)
        om["menu"].configure(bg=PANEL_2, fg=FG)
        om.grid(row=2, column=4, sticky="w", padx=(12, 10), pady=(2, 10))

        field(5, "Bot name (computer)")
        self.bot_var = tk.StringVar(value="Iron Pawn")
        tk.Entry(box, textvariable=self.bot_var, **entry_kw).grid(
            row=2, column=5, sticky="w", padx=(12, 12), pady=(2, 10), ipady=4)

        field(0, "End-of-game message", row=3)
        self.msg_var = tk.StringVar(value="gg wp")
        tk.Entry(box, textvariable=self.msg_var, **{**entry_kw, "width": 34}).grid(
            row=4, column=0, columnspan=4, sticky="we", padx=(12, 10), pady=(2, 10), ipady=4)

        field(4, "Send chance (%)", row=3)
        self.msg_prob_var = tk.StringVar(value="20")
        tk.Entry(box, textvariable=self.msg_prob_var, **entry_kw).grid(
            row=4, column=4, sticky="w", padx=(12, 10), pady=(2, 10), ipady=4)

        field(5, "Target accuracy (%)", row=3)
        self.acc_var = tk.StringVar(value="")
        tk.Entry(box, textvariable=self.acc_var, **entry_kw).grid(
            row=4, column=5, sticky="w", padx=(12, 12), pady=(2, 10), ipady=4)

        # buttons
        btns = tk.Frame(self.root, bg=BG)
        btns.pack(fill="x", padx=14, pady=(12, 0))

        def mkbtn(text, cmd, color=PANEL_2, fg=FG, width=16):
            b = tk.Button(btns, text=text, command=cmd, bg=color, fg=fg, activebackground=BORDER,
                          activeforeground=FG, relief="flat", bd=0, font=("Segoe UI", 10, "bold"),
                          width=width, cursor="hand2", padx=8, pady=8)
            b.pack(side="left", padx=(0, 8))
            return b

        mkbtn("Start bot", self.on_start, color="#1f6feb")
        mkbtn("New game", self.on_new_game)
        mkbtn("Play current game", self.on_play_now, color="#15803d")
        mkbtn("Stop game", self.on_stop_game)
        mkbtn("Shut down", self.on_shutdown, color="#7f1d1d")

        hint = ("IDLE = browser open, nothing in progress: the bot does nothing. Start a game in the "
                "browser (or click 'New game'); the bot plays automatically once it detects a game. "
                "If it misses the game, click 'Play current game'.\n"
                "Online safeguards: daily caps (4 wins / 8 games / 3-win streak), looser moves at low "
                "ratings (human accuracy) and longer thinks on critical positions. Computer bot games are unaffected.\n"
                "Accuracy % (optional): set a target accuracy (e.g. 80) and the humanizer adapts its loose-move "
                "rate + move window toward it (works vs bots too); blank = rating-based.")
        tk.Label(self.root, text=hint, bg=BG, fg=MUTED, justify="left", wraplength=840,
                 font=("Segoe UI", 9)).pack(fill="x", padx=16, pady=(8, 0))

        # log
        self.log = tk.Text(self.root, bg="#0b0f14", fg="#c9d4e0", insertbackground=FG, relief="flat",
                           font=("Consolas", 9), wrap="word", state="disabled", height=14,
                           highlightbackground=BORDER, highlightthickness=1)
        self.log.pack(fill="both", expand=True, padx=14, pady=(10, 6))
        self._log("Ready. Press 'Start bot' to launch the browser and Stockfish.")

    # ---------- helpers ----------
    def _log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text.rstrip() + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _set_status(self, status, detail=""):
        status = status if status in STATUS_COLORS else "closed"
        self.status_lbl.configure(text=f"STATUS: {status.upper()}", fg=STATUS_COLORS[status])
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
