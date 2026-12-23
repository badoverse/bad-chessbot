#!/usr/bin/env python3
"""Humanized chess.com bot. See README steps before running."""

import argparse, asyncio, collections, json, math, os, random, re, socket, sys, time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import chess
import chess.engine
from playwright.async_api import async_playwright

BASE = "https://www.chess.com"
APP_VERSION = "1.0.14"
FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    # installed build: read-only resources live in the app dir, writable data
    # (browser profile, audit, safety state) in %LOCALAPPDATA%\ChessBot
    RES_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    ROOT = Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "ChessBot"
    ROOT.mkdir(parents=True, exist_ok=True)
else:
    RES_DIR = Path(__file__).resolve().parent
    ROOT = Path(__file__).resolve().parent

def _find_engine():
    for c in (RES_DIR / "stockfish" / "stockfish-windows-x86-64-universal.exe",
              Path(sys.executable).resolve().parent / "stockfish" / "stockfish-windows-x86-64-universal.exe",
              ROOT / "stockfish" / "stockfish-windows-x86-64-universal.exe",
              Path(r"C:\chessbot\stockfish\stockfish-windows-x86-64-universal.exe")):
        if c.exists():
            return str(c)
    return str(RES_DIR / "stockfish" / "stockfish-windows-x86-64-universal.exe")

ENGINE_PATH = _find_engine()
AUDIT = ROOT / "audit.jsonl"
PROFILE = ROOT / "profile"
if FROZEN:
    # bundled Playwright Chromium (installer ships ms-playwright next to the app)
    for _b in (RES_DIR / "ms-playwright",
               Path(sys.executable).resolve().parent / "ms-playwright"):
        if _b.exists():
            os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_b))
            break
VERBOSE = os.environ.get("CHESSBOT_VERBOSE") == "1"
LOCK_PORT = 47831

class _MutexLock:
    def __init__(self, handle):
        self._handle = handle
        self._closed = False

    def close(self):
        if not self._closed and self._handle:
            self._closed = True
            try:
                import ctypes
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.CloseHandle.argtypes = [ctypes.c_void_p]
                k32.CloseHandle(self._handle)
            except Exception:
                pass

    def __del__(self):
        self.close()

def acquire_single_instance():
    """Only one bot may drive the persistent Chromium profile at a time.

    Windows: named kernel mutex - released automatically when the process dies
    (a TCP port can stay blocked by TIME_WAIT leftovers and falsely report
    another instance running). Other OSes: localhost socket lock.
    """
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.restype = ctypes.c_void_p
            k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = k32.CreateMutexW(None, False, "Local\\BadChessbotSingleInstance")
            if not handle:
                return None
            if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
                k32.CloseHandle(handle)
                return None
            return _MutexLock(handle)
        except Exception:
            pass
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", LOCK_PORT))
        s.listen(1)
        return s
    except OSError:
        return None

@dataclass
class Config:
    rating: int = 1300
    games: int = 6
    tc_seconds: int = 600
    target_cpl: float = 58.0
    acc_low: float = 72.0
    acc_high: float = 86.0
    topmatch_ceiling: float = 0.80
    max_gain_per_day: int = 80
    games_per_session: tuple = (4, 8)
    break_minutes: tuple = (9, 40)
    sessions_per_day: int = 3
    misclick_prob: float = 0.04
    read_pause: tuple = (0.4, 1.4)
    resign_eval: int = -900
    resign_streak: int = 4
    draw_band: int = 35
    chat_prob: float = 0.15
    rematch: tuple = (0.40, 0.35)
    headless: bool = False
    vs_bot: bool = False
    bot_name: str = ""
    playstyle: str = "Balanced"
    think_base: float = 2.4
    target_accuracy: float = 0.0   # >0: humanizer adapts to this accuracy % instead of rating CPL
    end_message: str = ""
    end_message_prob: float = 0.20
    # online safety (rated/casual games vs humans) - not applied to computer bots
    max_online_wins_per_day: int = 4
    max_online_games_per_day: int = 8
    max_online_win_streak: int = 3

    def depth(self):
        if self.rating < 1100: return 9
        if self.rating < 1400: return 11
        if self.rating < 1600: return 13
        if self.rating < 1900: return 16
        return 18

CPL_BY_RATING = [(900, 85), (1200, 58), (1500, 42), (1800, 30), (2100, 22)]

def cpl_for(rating):
    for r, c in CPL_BY_RATING:
        if rating <= r: return float(c)
    return 22.0

# Playstyle tweaks: accuracy (target CPL multiplier), blunder/misclick rate,
# chat frequency, move-choice window and capture/check appetite.
PLAYSTYLES = {
    "Balanced":   dict(cpl_mult=1.00, misclick=0.04, chat=0.15, window_mult=1.00, capture=1.15, check=1.05),
    "Solid":      dict(cpl_mult=0.80, misclick=0.015, chat=0.06, window_mult=0.85, capture=1.05, check=1.00),
    "Aggressive": dict(cpl_mult=1.10, misclick=0.05, chat=0.22, window_mult=1.10, capture=1.40, check=1.25),
    "Casual":     dict(cpl_mult=1.35, misclick=0.08, chat=0.30, window_mult=1.25, capture=1.10, check=1.05),
}

def make_config(rating=1300, games=6, tc=600, vs_bot=False, bot_name="",
                playstyle="Balanced", think_base=2.4,
                end_message="", end_message_prob=0.20, target_accuracy=0.0):
    """Build a Config from GUI/CLI settings, applying the playstyle preset."""
    style = PLAYSTYLES.get(playstyle, PLAYSTYLES["Balanced"])
    cfg = Config(rating=int(rating), games=int(games), tc_seconds=int(tc),
                 target_cpl=cpl_for(int(rating)), vs_bot=bool(vs_bot),
                 bot_name=bot_name or "", playstyle=playstyle if playstyle in PLAYSTYLES else "Balanced",
                 think_base=float(think_base), end_message=end_message or "",
                 end_message_prob=float(end_message_prob),
                 target_accuracy=float(target_accuracy or 0.0))
    cfg.misclick_prob = style["misclick"]
    cfg.chat_prob = style["chat"]
    return cfg

class Humanizer:
    def __init__(self, cfg):
        self.cfg = cfg
        self._cfg_sig = None
        self._style_name = None
        self.target = cfg.target_cpl
        self.window = 55.0
        self.hist = collections.deque(maxlen=40)
        self.acc_hist = collections.deque(maxlen=12)
        self.loose_mult = 1.0
        self.game = []
        self._clock = 600.0
        self.sync_cfg()

    def sync_cfg(self):
        """Re-read settings that may have been changed live from the GUI."""
        style_name = getattr(self.cfg, "playstyle", "Balanced")
        style = PLAYSTYLES.get(style_name, PLAYSTYLES["Balanced"])
        ta = float(getattr(self.cfg, "target_accuracy", 0.0) or 0.0)
        target_cpl = float(getattr(self.cfg, "target_cpl", 58.0))
        sig = (style_name, round(ta, 3), round(target_cpl, 3))
        if sig == self._cfg_sig:
            return
        first = self._cfg_sig is None
        old_style = self._style_name
        self._cfg_sig = sig
        self._style_name = style_name
        if ta > 0:
            # explicit accuracy target: convert it to an equivalent target CPL
            self.target = cpl_for_accuracy(ta)
        else:
            self.target = target_cpl * style["cpl_mult"]
        base_window = 55.0 * style["window_mult"]
        if first:
            self.window = base_window
        elif old_style and old_style != style_name:
            old_mult = PLAYSTYLES.get(old_style, PLAYSTYLES["Balanced"])["window_mult"]
            self.window = max(12.0, min(260.0, self.window * style["window_mult"] / old_mult))
        elif ta > 0:
            # switching to an explicit accuracy target: restart the window from
            # the style baseline so the loose-move controller can converge
            self.window = base_window

    def reset_game(self):
        self.game = []

    def window_now(self, board, best_cp):
        w = self.window
        if best_cp > 400:    w *= 2.6
        if best_cp < -150:   w *= 0.42
        if board.is_check(): w *= 0.55
        if self._clock < 45: w *= 2.2
        return max(10.0, min(w, 340.0))

    def record(self, cpl, acc=None):
        self.sync_cfg()
        self.hist.append(cpl); self.game.append(cpl)
        # ---- explicit accuracy target: adapt loose probability so measured
        # per-move accuracy converges to cfg.target_accuracy ----
        ta = float(getattr(self.cfg, "target_accuracy", 0.0) or 0.0)
        if acc is not None and ta > 0:
            self.acc_hist.append(acc)
            if len(self.acc_hist) >= 4:
                mean_acc = sum(self.acc_hist) / len(self.acc_hist)
                diff = mean_acc - ta
                if diff > 1.5:
                    self.loose_mult = min(3.0, self.loose_mult * 1.20)
                elif diff < -1.5:
                    self.loose_mult = max(0.15, self.loose_mult * 0.82)
        # adapt after a few moves (used to wait for 12, which was too late for
        # short games: the window never widened before the game ended)
        if len(self.hist) < 5: return
        # err > 0: playing worse than target -> tighten the move window
        # err < 0: playing more accurately than target -> widen it so worse
        # moves are considered (the old formula had the sign flipped, which
        # drove the window to the 12cp floor and produced 100% accuracy).
        err = (sum(self.hist) / len(self.hist) - self.target) / max(self.target, 1)
        self.window = max(12.0, min(self.window * (1 - 0.55 * err), 260.0))

    def game_top_match(self):
        return sum(1 for c in self.game if c < 10) / max(len(self.game), 1)

    def retune_from_accuracy(self, acc):
        if acc is None: return None
        if acc > self.cfg.acc_high:
            self.window = min(self.window * 1.22, 260.0); return "widen"
        if acc < self.cfg.acc_low:
            self.window = max(self.window * 0.82, 12.0); return "tighten"
        return "hold"

class Audit:
    def __init__(self): self.rows = []
    def log(self, row):
        row["ts"] = datetime.now().isoformat(timespec="seconds")
        self.rows.append(row)
        with AUDIT.open("a") as f: f.write(json.dumps(row) + "\n")
        acc = row["acc"] if row["acc"] is not None else "-"
        print(f'{row["ts"][:16]} {row["res"]} mv={row["moves"]} '
              f'top={row["topmatch"]:.0%} cpl={row["avg_cpl"]:.0f} '
              f'acc={acc} {row["tags"]} -> {row["retune"]}')
    def recent_topmatch(self, n=5):
        rows = self.rows[-n:]
        if len(rows) < n: return 0.0
        return sum(r["topmatch"] for r in rows) / len(rows)

BOOK = {
 "w": [["e4","e5","Nf3","Nc6","Bb5"], ["d4","d5","c4","e6","Nc3"],
       ["e4","c5","Nf3","d6","d4"],   ["d4","Nf6","c4","g6","Nc3"]],
 "b": [["e4","c5","Nf3","d6","d4"],   ["d4","Nf6","c4","e6","Nf3"],
       ["e4","e5","Nf3","Nc6","Bb5"], ["d4","d5","c4","c6","Nf3"]],
}

def book_move(board, color, line):
    if board.ply() >= len(line): return None
    if board.ply() % 2 != (0 if color == "w" else 1): return None
    try: return board.parse_san(line[board.ply()])
    except Exception: return None

FILES = "abcdefgh"
def sel(sq): return f".square-{FILES.index(sq[0])+1}{sq[1]}"

async def read_moves(page):
    try:
        return await page.evaluate("""() => {
            const sels = ['wc-simple-move-list .node-highlight-content',
                          '.vertical-move-list .node-highlight-content',
                          '.move-list .node-highlight-content'];
            // chess.com renders piece moves as an icon span + destination square,
            // e.g. <span data-figurine="N"></span> c3. The icon text isn't in
            // innerText, so re-attach the piece letter from data-figurine/class.
            const pieceLetter = (e) => {
                const fig = e.querySelector('[data-figurine]');
                if (fig) {
                    const f = (fig.getAttribute('data-figurine') || '').trim().toUpperCase();
                    if (f && f !== 'P') return f;
                }
                const icon = e.querySelector('[class*="icon-font-chess"]');
                if (icon) {
                    const m = (icon.className || '').match(/\\b(pawn|knight|bishop|rook|queen|king)-/);
                    if (m) return {pawn:'', knight:'N', bishop:'B', rook:'R', queen:'Q', king:'K'}[m[1]];
                }
                return '';
            };
            for (const s of sels) {
                const els = [...document.querySelectorAll(s)];
                if (els.length) return els.map(e => {
                    let txt = (e.innerText || '').replace(/\\s+/g, ' ').trim();
                    const letter = pieceLetter(e);
                    // Case-sensitive: a bishop move to the b-file ("b5") looks like
                    // it starts with "B" after uppercasing, so don't uppercase here.
                    if (letter && txt && !/^O-O/.test(txt) && !txt.startsWith(letter)) txt = letter + txt;
                    return txt;
                }).filter(Boolean);
            }
            return [];
        }""")
    except Exception:
        return []

async def read_board_pieces(page):
    try:
        return await page.evaluate("() => document.querySelectorAll('wc-chess-board .piece').length")
    except Exception:
        return 0

async def is_flipped(page):
    try:
        return await page.evaluate("""() => {
            const b = document.querySelector('wc-chess-board');
            if (!b) return false;
            return b.classList.contains('flipped') || b.getAttribute('data-flipped') === 'true';
        }""")
    except Exception:
        return False

async def game_over(page):
    try:
        # 1) Classic modal: #game-over-modal is an always-present EMPTY div during
        #    play; it only gets populated when the game actually ends.
        # 2) New post-game layout (computer / live games): the page navigates to
        #    /game/... and shows a visible Rematch / New Bot button.
        return await page.evaluate("""() => {
            const m = document.querySelector(
                '.game-over-modal-content, [data-test-element="game-over-modal"], #game-over-modal');
            if (m && (m.children.length > 0 || (m.innerText || '').trim().length > 0)) return true;
            const vis = (el) => !!(el && (el.offsetWidth || el.offsetHeight || el.getClientRects().length));
            for (const el of document.querySelectorAll('button, [role=button], a')) {
                if (!vis(el)) continue;
                const t = (el.innerText || '').trim().toLowerCase();
                if (t === 'rematch' || t === 'new bot' || t === '+ new bot' || t === 'new opponent'
                    || t === 'play again' || t === 'game review') return true;
            }
            // finished live/computer games show a visible "Game Review" button
            // (even when Rematch is an icon-only button without text)
            for (const sel of ['[data-cy="game-review"]', '.game-review-button']) {
                const e = document.querySelector(sel);
                if (vis(e)) return true;
            }
            return false;
        }""")
    except Exception:
        return False

async def over_text(page):
    try:
        return await page.evaluate("""() => {
            const m = document.querySelector('#game-over-modal, .game-over-modal-content');
            return m ? m.innerText : ''; }""")
    except Exception:
        return ''

async def read_ratings(page):
    """Read both players' ratings from the game page.

    Returns {"me": {"name", "rating"}, "opp": {"name", "rating"}}. The bottom
    player (below the board) is always the account owner; top is the opponent.
    Works by locating rating-like text above/below the board rather than relying
    on chess.com's changing container ids.
    """
    out = {"me": {"name": "", "rating": None}, "opp": {"name": "", "rating": None}}
    try:
        data = await page.evaluate(r"""() => {
            const board = document.querySelector('wc-chess-board');
            const br = board ? board.getBoundingClientRect() : null;
            const midY = br ? (br.top + br.bottom) / 2 : window.innerHeight / 2;
            const txt = (e) => (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim();
            const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };

            const ratings = [];
            const seen = new Set();
            for (const e of document.querySelectorAll('[class*="rating"], [data-cy*="rating"], [data-test-element*="rating"]')) {
                if (seen.has(e) || !vis(e)) continue;
                seen.add(e);
                const t = txt(e);
                if (!/^\(?\d{3,4}\)?$/.test(t)) continue;
                const r = e.getBoundingClientRect();
                ratings.push({ y: r.top + r.height / 2, rating: parseInt(t.replace(/\D/g, ''), 10) });
            }
            if (ratings.length < 2) {
                for (const e of document.querySelectorAll('span, a, div')) {
                    if (!vis(e) || e.children.length > 0) continue;
                    const t = txt(e);
                    const m = t.match(/^\((\d{3,4})\)$/);
                    if (!m) continue;
                    const r = e.getBoundingClientRect();
                    ratings.push({ y: r.top + r.height / 2, rating: parseInt(m[1], 10) });
                }
            }
            const above = ratings.filter(x => x.y < midY).sort((a, b) => b.y - a.y);
            const below = ratings.filter(x => x.y > midY).sort((a, b) => a.y - b.y);

            const names = [];
            const seenN = new Set();
            for (const e of document.querySelectorAll('[class*="username"], [class*="player-name"], [data-test-element*="username"]')) {
                if (seenN.has(e) || !vis(e)) continue;
                seenN.add(e);
                let t = txt(e);
                if (!t || t.length > 40) continue;
                t = t.replace(/\s*\(\d{3,4}\)\s*$/, '').trim();
                if (!t) continue;
                const r = e.getBoundingClientRect();
                names.push({ y: r.top + r.height / 2, name: t });
            }
            const nameAbove = names.filter(x => x.y < midY).sort((a, b) => b.y - a.y)[0];
            const nameBelow = names.filter(x => x.y > midY).sort((a, b) => a.y - b.y)[0];
            return {
                top: {rating: above.length ? above[0].rating : null, name: nameAbove ? nameAbove.name : ''},
                bottom: {rating: below.length ? below[0].rating : null, name: nameBelow ? nameBelow.name : ''},
            };
        }""")
        if data:
            top, bot = data.get("top") or {}, data.get("bottom") or {}
            out["opp"] = {"name": top.get("name") or "", "rating": top.get("rating")}
            out["me"] = {"name": bot.get("name") or "", "rating": bot.get("rating")}
    except Exception:
        pass
    return out

async def read_rating(page):
    return (await read_ratings(page)).get("me", {}).get("rating")

async def send_chat(page, text):
    """Type `text` into the chess.com game chat and press Enter. True if sent."""
    text = (text or "").strip()
    if not text:
        return False
    sels = ['#chat-input', '.chat-input-component textarea',
            '.chat-input-component [contenteditable="true"]',
            '[data-cy="chat-input"]', 'textarea[placeholder*="chat" i]',
            'input[placeholder*="chat" i]']

    async def _try():
        for s in sels:
            loc = page.locator(s).first
            try:
                await loc.wait_for(state="visible", timeout=1500)
                await loc.click()
                await page.keyboard.type(text, delay=random.randint(25, 70))
                await page.keyboard.press("Enter")
                return True
            except Exception:
                continue
        return False

    try:
        if await _try():
            return True
        # the chat panel may be collapsed: open the "Chat" tab/button and retry
        await js_click_visible(page, "Chat")
        await asyncio.sleep(0.6)
        return await _try()
    except Exception:
        return False

async def click_first(page, sels, timeout=3000):
    for s in sels:
        loc = page.locator(s).first
        try:
            await loc.wait_for(state="visible", timeout=timeout)
            await loc.click()
            return True
        except Exception:
            continue
    return False

async def human_click(page, selector):
    loc = page.locator(selector).first
    try:
        await loc.scroll_into_view_if_needed(timeout=1500)
        box = await loc.bounding_box()
    except Exception:
        return False
    if not box: return False
    tx = box["x"] + box["width"]  * random.uniform(0.32, 0.68)
    ty = box["y"] + box["height"] * random.uniform(0.32, 0.68)
    x0, y0 = await page.evaluate("() => [window.__mx ?? 420, window.__my ?? 380]")

    cx = (x0 + tx) / 2 + random.uniform(-75, 75)
    cy = (y0 + ty) / 2 + random.uniform(-75, 75)
    n = random.randint(12, 24)
    for i in range(1, n + 1):
        e = (i / n) ** 2 * (3 - 2 * (i / n))
        await page.mouse.move((1-e)**2*x0 + 2*(1-e)*e*cx + e*e*tx,
                              (1-e)**2*y0 + 2*(1-e)*e*cy + e*e*ty)
        await asyncio.sleep(random.uniform(0.006, 0.017))
    await page.mouse.move(tx + random.uniform(-13, 13), ty + random.uniform(-13, 13))
    await asyncio.sleep(random.uniform(0.03, 0.09))
    await page.mouse.move(tx, ty)
    await page.mouse.down()
    try:
        await asyncio.sleep(random.uniform(0.045, 0.095))
    finally:
        # always release the button even if this task is cancelled mid-press
        try:
            await page.mouse.up()
        except Exception:
            pass
    await page.evaluate(f"() => {{ window.__mx = {tx}; window.__my = {ty}; }}")
    return True

async def actuate(page, move, board, cfg):
    if random.random() < cfg.misclick_prob:
        # select the piece, then click an empty square it cannot move to
        # (a harmless deselect), then reselect and play the real move.
        dests = {m.to_square for m in board.legal_moves if m.from_square == move.from_square}
        empties = [chess.square_name(s) for s in chess.SQUARES
                   if board.piece_at(s) is None and s not in dests]
        if empties:
            await human_click(page, sel(chess.square_name(move.from_square)))
            await asyncio.sleep(random.uniform(0.15, 0.35))
            await human_click(page, sel(random.choice(empties)))
            await asyncio.sleep(random.uniform(0.25, 0.5))

    await human_click(page, sel(chess.square_name(move.from_square)))
    await asyncio.sleep(random.uniform(0.10, 0.34))
    await human_click(page, sel(chess.square_name(move.to_square)))

    if move.promotion:
        await asyncio.sleep(0.3)
        piece = {chess.QUEEN:"q", chess.KNIGHT:"n", chess.ROOK:"r", chess.BISHOP:"b"}[move.promotion]
        await click_first(page, [f".promotion-piece.{piece}",
                                 f"[class*='promotion'] [class*='{piece}']"])

def cp_of(score):
    if score.is_mate():
        m = score.mate()
        return 10000 - abs(m) * 10 if m > 0 else -10000 + abs(m) * 10
    return score.score(mate_score=10000)

def choose(board, infos, hz, prev_eval, ply):
    legal = list(board.legal_moves)
    if len(legal) == 1: return legal[0], 0.0, 0.0, "forced"

    scored = [(i["pv"][0], cp_of(i["score"].pov(board.turn))) for i in infos]
    _, best_cp = scored[0]
    gap = best_cp - scored[1][1] if len(scored) > 1 else 0
    w = hz.window_now(board, best_cp)
    tag = "normal"

    if gap > 250 and best_cp < 600 and random.random() < 0.35:
        w, tag = min(w, 35), "miss"
    if prev_eval - best_cp > 200:
        w, tag = min(w, 16), "recover"
    if hz.game_top_match() > 0.90 and ply > 22:
        w, tag = max(w, 90), "forcederr"
    for m, cp in scored[1:4]:
        if board.is_capture(m) and best_cp - cp < 70 and random.random() < 0.25:
            return m, cp, best_cp, "greed"

    pool = [c for c in scored if best_cp - c[1] <= w] or [scored[0]]
    style = PLAYSTYLES.get(hz.cfg.playstyle, PLAYSTYLES["Balanced"])
    weights = []
    for idx, (m, _) in enumerate(pool):
        wt = math.exp(-idx / 1.7)
        if board.is_capture(m): wt *= style["capture"]
        if board.gives_check(m): wt *= style["check"]
        p = board.piece_at(m.from_square)
        if p and p.piece_type == chess.PAWN and chess.square_distance(m.to_square, chess.D4) < 2:
            wt *= 1.10
        weights.append(wt)

    m = random.choices([c[0] for c in pool], weights)[0]
    return m, dict(scored)[m], best_cp, tag

def think(board, tag, best_cp, clock, ply, base_s=2.4):
    k = max(0.05, base_s / 2.4)
    if tag == "forced": return random.uniform(0.35, 0.85) * k
    if ply < 8:
        t = random.uniform(0.7, 2.8) * k
    else:
        base = max(0.15, base_s)
        if tag == "recover":  base *= 2.4
        if tag == "miss":     base *= 1.6
        if board.is_check():  base *= 2.0
        if best_cp > 500:     base *= 0.55
        if clock < 45:        base *= 0.45
        t = random.lognormvariate(math.log(base), 0.62)
        if random.random() < 0.05: t *= 3.2
        if random.random() < 0.08: t *= 0.35
    # realistic "tank" on critical positions (close eval / check / recovering)
    critical = (tag in ("recover", "normal") and abs(best_cp) < 150) or board.is_check()
    if critical and random.random() < 0.28:
        # cap the "tank" by the remaining clock so fast time controls stay safe
        tank = min(random.uniform(5.0, 14.0) * k, max(1.5, clock * 0.045))
        t = max(t, tank)
    return min(t, max(0.6, clock * 0.10))

ACC_RE = re.compile(r"\baccuracy\b[^0-9%]{0,60}(\d{1,3}(?:\.\d+)?)\s*%", re.I)

async def scrape_accuracy(page, color):
    game_url = page.url
    if not await click_first(page, ['[data-cy="game-review"]', '.game-review-button',
                                    'button:has-text("Game Review")'], 4000):
        return None
    acc = None
    try:
        await page.wait_for_timeout(6000)
        nums = await page.evaluate("""() => {
            const out = [];
            for (const e of document.querySelectorAll('.accuracy, [class*="accuracy"]')) {
                const m = (e.textContent || '').match(/(\\d{1,3}(?:\\.\\d+)?)\\s*%/);
                if (m) out.push(parseFloat(m[1]));
            }
            return out;
        }""")
        if nums:
            acc = nums[0] if color == "w" else nums[-1]
        else:
            txt = await page.evaluate("() => document.body.innerText")
            hits = [float(x) for x in ACC_RE.findall(txt)]
            if hits:
                acc = hits[0] if color == "w" else hits[-1]
    except Exception:
        pass
    finally:
        # Game Review navigates away from the finished game; return so the
        # post-game flow (rematch click, chat, result modal) still works.
        if game_url and page.url != game_url:
            try:
                await page.goto(game_url)
                await page.wait_for_timeout(2000)
            except Exception:
                pass
    return acc

async def wait_game_start(page, timeout=240):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            # /play/online has a preview board with 32 pieces, so only treat
            # the game as started once we're on an actual game page.
            if await detect_active_game(page):
                await asyncio.sleep(1.0)
                return True
        except Exception:
            pass
        await asyncio.sleep(0.5)
    return False

def page_closed(page):
    try:
        return page is None or page.is_closed()
    except Exception:
        return True

async def detect_active_game(page):
    """True when an unfinished game with a live board is on screen.

    /play/online and /play/computer show a 32-piece preview board before a game
    starts, so also require either a move in the list or a running clock.
    """
    try:
        if page_closed(page):
            return False
        u = page.url or ""
        if "/game/" not in u and "/play/computer/" not in u:
            return False
        if await game_over(page):
            return False
        info = await page.evaluate("""() => ({
            pieces: document.querySelectorAll('wc-chess-board .piece').length,
            moves: document.querySelectorAll('.node-highlight-content').length,
            clock: !!document.querySelector('#board-layout-bottom .clock-time-monospace, .clock-time-monospace'),
            list: !!document.querySelector('wc-simple-move-list, vertical-move-list, .vertical-move-list, .move-list'),
        })""")
        if info.get("pieces", 0) < 20:
            return False
        if not (info.get("moves", 0) > 0 or info.get("clock") or info.get("list")):
            return False
        # A page whose move list already forms a finished game is post-game,
        # even if that layout hides the Rematch / Game Review controls. Without
        # this check the controller restarts a bogus "W moves=0" game every 2s.
        if info.get("moves", 0) > 0:
            try:
                mv = await read_moves(page)
                b = chess.Board()
                for san in mv:
                    push_move(b, san)
                if b.is_game_over():
                    return False
            except Exception:
                pass
        return True
    except Exception:
        return False

FIGURINES = {
    "\u2654": "K", "\u2655": "Q", "\u2656": "R", "\u2657": "B", "\u2658": "N", "\u2659": "",
    "\u265a": "K", "\u265b": "Q", "\u265c": "R", "\u265d": "B", "\u265e": "N", "\u265f": "",
}

def clean_san(tok):
    s = (tok or "").replace("\u00a0", " ").replace("\u200b", "").strip()
    for k, v in FIGURINES.items():
        s = s.replace(k, v)
    s = s.replace("0-0-0", "O-O-O").replace("0-0", "O-O")
    s = re.sub(r"^\s*\d+\s*\.+\s*", "", s)          # "12." / "12..."
    s = s.replace("\u2026", "").strip(". ")
    s = re.sub(r"[!?]+$", "", s).strip()
    s = s.replace("+", "").replace("#", "").strip()
    return s

def push_move(board, raw):
    """Apply one move scraped from chess.com's move list to `board`.

    chess.com can render piece moves as figurine icons, so the scraped text may
    be '♝g7', 'Bg7' or just 'g7' (icon stripped). Try SAN first, then fall back
    to matching a unique legal move by destination square.
    """
    san = clean_san(raw)
    if san:
        try:
            board.push_san(san)
            return
        except Exception:
            pass
    dest = san[-2:] if len(san) >= 2 else ""
    if dest in chess.SQUARE_NAMES:
        cands = [m for m in board.legal_moves
                 if chess.square_name(m.to_square) == dest]
        if len(cands) > 1 and san and san[0] in "KQRBN":
            want = {"K": chess.KING, "Q": chess.QUEEN, "R": chess.ROOK,
                    "B": chess.BISHOP, "N": chess.KNIGHT}[san[0]]
            typed = [m for m in cands
                     if board.piece_at(m.from_square).piece_type == want]
            if typed:
                cands = typed
        if len(cands) == 1:
            board.push(cands[0])
            return
    raise ValueError(f"unparseable move {raw!r} (cleaned {san!r})")

def board_result(board, color):
    """'W' / 'L' / 'D' for a finished board from our perspective, else None."""
    if board is None or not board.is_game_over():
        return None
    if board.is_checkmate():
        winner = "b" if board.turn == chess.WHITE else "w"
        return "W" if winner == color else "L"
    return "D"

SAFETY = ROOT / "safety_state.json"

def load_safety_state():
    try:
        st = json.loads(SAFETY.read_text())
    except Exception:
        st = {}
    today = datetime.now().strftime("%Y-%m-%d")
    if st.get("date") != today:
        st = {"date": today, "online_wins": 0, "online_games": 0, "online_streak": 0}
    return st

def save_safety_state(st):
    try:
        SAFETY.write_text(json.dumps(st))
    except Exception:
        pass

def record_online_result(res):
    """Track today's online (human) games and update streak counters."""
    st = load_safety_state()
    st["online_games"] = st.get("online_games", 0) + 1
    if res == "W":
        st["online_wins"] = st.get("online_wins", 0) + 1
        st["online_streak"] = st.get("online_streak", 0) + 1
    else:
        st["online_streak"] = 0
    save_safety_state(st)
    return st

def online_limit_reached(cfg, st=None):
    """True when today's online safety caps say the bot should stop playing."""
    st = st or load_safety_state()
    if st.get("online_wins", 0) >= cfg.max_online_wins_per_day:
        return True, f"daily online win cap reached ({st.get('online_wins')}/{cfg.max_online_wins_per_day})"
    if st.get("online_games", 0) >= cfg.max_online_games_per_day:
        return True, f"daily online game cap reached ({st.get('online_games')}/{cfg.max_online_games_per_day})"
    if st.get("online_streak", 0) >= cfg.max_online_win_streak:
        return True, f"online win streak cap reached ({st.get('online_streak')}/{cfg.max_online_win_streak}) - take a break"
    return False, ""

def is_online_game(page):
    """True for human online games (/game/live|daily/...), False for computer bots."""
    try:
        u = page.url or ""
    except Exception:
        return False
    if "/play/computer/" in u or "/game/computer/" in u:
        return False
    return "/game/" in u


def online_gate(cfg, page, manual=False):
    """Decide whether the current page may be played.

    Returns (blocked, why, overridden). Automatic detection respects the daily
    online caps, while `manual=True` (the GUI's 'Play current game' button)
    lets the user explicitly override the pause for this game.
    """
    if not is_online_game(page):
        return False, "", False
    blocked, why = online_limit_reached(cfg)
    if blocked and not manual:
        return True, why, False
    return False, why, bool(blocked and manual)

LOOSE_BY_RATING = [(900, 0.30), (1200, 0.22), (1500, 0.14), (1800, 0.08), (9999, 0.03)]

def loose_prob(rating, playstyle="Balanced"):
    """Chance per move to deliberately play a worse (but safe) move online."""
    base = next((p for r, p in LOOSE_BY_RATING if rating <= r), 0.03)
    st = PLAYSTYLES.get(playstyle, PLAYSTYLES["Balanced"])
    return max(0.0, min(0.55, base * st["cpl_mult"]))

async def pick_loose_move(eng, board, infos, best_cp, cfg):
    """Choose a suboptimal (but not losing) legal move to keep accuracy human.

    Evaluates a few random non-top moves with Stockfish root_moves and accepts
    one that loses at least 40cp but stays above a rating-safe floor.
    """
    top = set()
    for i in infos[:2]:
        try:
            top.add(i["pv"][0])
        except Exception:
            pass
    cands = [m for m in board.legal_moves if m not in top and not m.promotion]
    if not cands:
        return None
    if best_cp >= 300:
        # far ahead: allow giving some of it back (but stay clearly better/equal)
        floor = max(20, int(best_cp * 0.10))
    elif best_cp >= 150:
        floor = max(-80, int(best_cp * 0.25))
    elif best_cp >= 0:
        floor = max(-160, best_cp - 200)
    else:
        floor = best_cp - 90
    d = max(5, cfg.depth() - 3)
    for m in random.sample(cands, min(8, len(cands))):
        try:
            info = await asyncio.to_thread(
                lambda mv=m: eng.analyse(board, chess.engine.Limit(depth=d, time=0.25), root_moves=[mv]))
            cp = cp_of(info["score"].pov(board.turn))
        except Exception:
            continue
        if cp <= best_cp - 40 and cp >= floor:
            return m, cp
    return None

def cpl_for_accuracy(acc):
    """Approximate average CPL that yields `acc`% under move_accuracy().

    Inverts  acc = 103.1668*exp(-0.04354*loss) - 3.1669  and converts the
    win%-loss to centipawns near an equal eval (~0.092 win% per cp).
    """
    acc = max(5.0, min(99.0, float(acc)))
    loss = max(0.0, -math.log((acc + 3.1669) / 103.1668) / 0.04354)
    return loss / 0.092

def loose_prob_for_accuracy(acc):
    """Base chance of a deliberate loose move for an explicit accuracy target."""
    return max(0.02, min(0.60, (100.0 - float(acc)) / 100.0 * 1.4))

def win_prob(cp):
    """Win probability (%) for the side to move from an eval in centipawns."""
    cp = max(-9000.0, min(9000.0, float(cp)))
    return 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.00368208 * cp)) - 1.0)

def move_accuracy(best_cp, played_cp):
    """Chess.com-style per-move accuracy from the win% lost by not playing best."""
    loss = max(0.0, win_prob(best_cp) - win_prob(played_cp))
    acc = 103.1668 * math.exp(-0.04354 * loss) - 3.1669
    return max(0.0, min(100.0, acc))

async def play_game(page, eng, cfg, hz, color, line, stop_event=None):
    def stopped():
        return stop_event is not None and stop_event.is_set()

    hz.reset_game()
    # ply = -1 so that as White the initial empty move list (len 0) is not
    # skipped by the `len(moves) <= ply` guard below (which deadlocked W).
    prev_eval, ply, tags, cpls = 0, -1, collections.Counter(), []
    accs = []
    resign_run, last, fails = 0, None, 0
    final_board = None
    my_parity = 0 if color == "w" else 1

    while True:
        if stopped(): break
        if await game_over(page):
            # Page may have navigated to the post-game screen: parse whatever is
            # there so the result can be reported even without modal text.
            try:
                mv = await read_moves(page)
                b = chess.Board()
                for san in mv:
                    push_move(b, san)
                final_board = b
            except Exception:
                pass
            break

        moves = await read_moves(page)
        # NOTE: an empty list is a valid state at the start of a game when we
        # are White (ply = -1, last = None) so only skip unchanged positions.
        if moves == last:
            await asyncio.sleep(0.35); continue
        if not moves:
            # No moves yet: only treat as the initial position when this is an
            # actual game page (not the /play/computer or /play/online preview
            # board), so "Play current game" on an idle page waits quietly.
            u = page.url or ""
            if ("/game/" not in u and "/play/computer/" not in u) or await read_board_pieces(page) < 20:
                await asyncio.sleep(0.5); continue

        # Parse whenever the move list changes, even on the opponent's turn: if
        # OUR move ended the game (checkmate/stalemate) no reply will come and
        # the turn-parity check below would otherwise wait forever.
        try:
            board = chess.Board()
            for san in moves:
                push_move(board, san)
            fails = 0
            last = list(moves)
        except Exception as e:
            if len(moves) > ply and len(moves) % 2 == my_parity:
                fails += 1
                if VERBOSE:
                    print(f"[parse-fail {fails}] moves={moves} err={e}", flush=True)
                if fails > 3: break
            # Do NOT advance `ply` here: it would stall the loop forever on
            # our own turn (and burn the clock). Just retry the same position.
            last = None
            await asyncio.sleep(0.5)
            continue

        final_board = board
        if board.is_game_over():
            break
        if len(moves) <= ply or len(moves) % 2 != my_parity:
            await asyncio.sleep(0.35); continue
        if VERBOSE:
            print(f"[state] url={page.url} moves={len(moves)} board_ply={board.ply()} "
                  f"turn={'w' if board.turn else 'b'} our='{color}' last={moves[-1] if moves else '-'}",
                  flush=True)

        clock = 600.0
        try:
            clock = await page.evaluate("""() => {
                const e = document.querySelector('#board-layout-bottom .clock-time-monospace');
                if (!e) return 600;
                const parts = e.textContent.trim().split(':').map(p => p.replace(/\\D/g, ''));
                if (parts.some(p => p === '')) return 600;
                return parts.reduce((acc, p) => acc * 60 + parseInt(p, 10), 0);
            }""")
            if not clock: clock = 600.0
        except Exception: pass
        hz._clock = clock

        bm = book_move(board, color, line)
        if bm:
            await asyncio.sleep(random.uniform(0.7, 2.4))
            ok = False
            for _attempt in range(3):
                await actuate(page, bm, board, cfg)
                for _ in range(12):
                    await asyncio.sleep(0.3)
                    if await game_over(page) or len(await read_moves(page)) > len(moves):
                        ok = True
                        break
                if ok:
                    break
            if not ok:
                print("book move not registered, retrying", flush=True)
                last = None  # retry the same position instead of deadlocking
                continue
            prev_eval, ply = 0, len(moves) + 1
            tags["book"] += 1
            continue

        await asyncio.sleep(random.uniform(*cfg.read_pause))
        d = cfg.depth()
        tcap = min(max(clock * 0.08, 1.5), max(2.0, cfg.think_base * 3.0))
        infos = await asyncio.to_thread(
            lambda: eng.analyse(board, chess.engine.Limit(depth=d, time=tcap), multipv=8))
        hz.sync_cfg()
        move, cp, best, tag = choose(board, infos, hz, prev_eval, ply)
        # Accuracy safeguard: sometimes deliberately play a worse (but still
        # safe) move so accuracy stays in a believable human band. If an
        # explicit target accuracy is set, use (and adapt) that instead.
        ta = float(getattr(cfg, "target_accuracy", 0.0) or 0.0)
        if (not cfg.vs_bot or ta > 0) and tag != "forced" and len(infos) > 2:
            lp = loose_prob_for_accuracy(ta) if ta > 0 else loose_prob(cfg.rating, cfg.playstyle)
            if ta > 0:
                lp = min(0.85, lp * getattr(hz, "loose_mult", 1.0))
            if random.random() < lp:
                alt = await pick_loose_move(eng, board, infos, best, cfg)
                if alt is not None:
                    move, cp = alt
                    tag = "loose"
        await asyncio.sleep(think(board, tag, best, clock, ply, cfg.think_base))
        if stopped(): break

        if await game_over(page):
            try:
                mv = await read_moves(page)
                b = chess.Board()
                for san in mv:
                    push_move(b, san)
                final_board = b
            except Exception:
                pass
            break
        registered = False
        for _attempt in range(3):
            await actuate(page, move, board, cfg)
            for _ in range(12):
                await asyncio.sleep(0.3)
                if await game_over(page) or len(await read_moves(page)) > len(moves):
                    registered = True
                    break
            if registered:
                break
            print("move not registered, retrying", flush=True)

        if registered:
            cpl = max(0, best - cp); cpls.append(cpl)
            macc = move_accuracy(best, cp)
            accs.append(macc)
            hz.record(cpl, macc)
            tags[tag] += 1
        prev_eval = best
        if not registered:
            # let the main loop re-detect the position and try again
            last = None
            continue
        ply = len(moves) + 1

        resign_run = resign_run + 1 if best < cfg.resign_eval else 0
        if resign_run >= cfg.resign_streak:
            await click_first(page, ['[data-cy="resign"]', '.resign-button'])
            await click_first(page, ['[data-cy="resign-confirm"]', '.resign-confirm-button'])
            break

        if abs(best) < cfg.draw_band and board.ply() > 40:
            await click_first(page, ['[data-cy="accept-draw"]', '.accept-draw'], 600)

    acc_out = round(sum(accs) / len(accs), 1) if accs else None
    return {"cpls": cpls, "tags": dict(tags), "moves": len(cpls),
            "result": board_result(final_board, color), "acc": acc_out}

TC_LABELS = {60: "1 min", 180: "3 min", 300: "5 min", 600: "10 min",
             900: "15 + 10", 1800: "15 + 10"}

async def js_click(page, js_pred):
    """Click the first element matching a JS predicate; returns its text or None."""
    try:
        return await page.evaluate(f"""() => {{
            const pred = {js_pred};
            for (const el of document.querySelectorAll('button, [role=button], a')) {{
                const t = (el.innerText || '').trim();
                if (pred(t)) {{ el.click(); return t; }}
            }}
            return null;
        }}""")
    except Exception:
        return None

async def js_click_visible(page, text):
    """Click the first VISIBLE button/link whose exact innerText is `text`."""
    try:
        return await page.evaluate("""(text) => {
            const els = [...document.querySelectorAll('button, [role=button], a')]
                .filter(e => e.offsetParent && (e.innerText || '').trim() === text);
            if (!els.length) return false;
            els[els.length - 1].click();
            return true;
        }""", text)
    except Exception:
        return False

async def new_bot_game(page, cfg):
    try:
        name = cfg.bot_name or "Iron Pawn"
        await page.goto(f"{BASE}/play/computer")
        await page.wait_for_timeout(5000)
        picked = await page.evaluate("""(name) => {
            const cards = [...document.querySelectorAll('li.bot-component')];
            let el = cards.find(c => (c.getAttribute('data-bot-selection-name') || '')
                                       .toLowerCase() === name.toLowerCase());
            if (!el && cards.length) el = cards[2] || cards[cards.length - 1];
            if (!el) return null;
            el.click();
            return el.getAttribute('data-bot-selection-name');
        }""", name)
        print(f"bot selected: {picked}", flush=True)
        for _ in range(20):
            await page.wait_for_timeout(500)
            if "/play/computer/" in (page.url or ""):
                break
        # Wait for the bot page to settle: clicking the bot card often starts
        # (or resumes) a live game straight away, which mounts the move list.
        live = False
        for _ in range(16):  # up to 8 s
            await page.wait_for_timeout(500)
            live = await page.evaluate("""() => !!document.querySelector('wc-simple-move-list')""")
            if live:
                break
        if live and not await game_over(page):
            print("resumed live bot game", flush=True)
            return
        if not live:
            await page.wait_for_timeout(1500)
            live = await page.evaluate("""() => !!document.querySelector('wc-simple-move-list')""")
            if live and not await game_over(page):
                print("live bot game started", flush=True)
                return
        # otherwise we get "New Game" + "Continue" buttons; click New Game -> options -> Play.
        if not await js_click_visible(page, "New Game"):
            print("New Game button not found", flush=True)
        await page.wait_for_timeout(1500)
        label = TC_LABELS.get(cfg.tc_seconds, f"{cfg.tc_seconds // 60} min")
        await js_click_visible(page, label)
        await page.wait_for_timeout(500)
        if not await js_click_visible(page, "Play"):
            print("bot Play button not found", flush=True)
    except Exception as e:
        print(f"new_bot_game error: {e}", flush=True)

async def new_game(page, cfg):
    if cfg.vs_bot:
        await new_bot_game(page, cfg)
        return
    try:
        await page.goto(f"{BASE}/play/online")
        await page.wait_for_timeout(3500)
        # legacy play UI: direct time-control buttons
        if await click_first(page, [f'[data-cy="time-control-{cfg.tc_seconds}"]',
                                    f'.time-control-{cfg.tc_seconds}'], 2500):
            return
        # current play UI: time dropdown -> option -> Start Game
        label = TC_LABELS.get(cfg.tc_seconds, f"{cfg.tc_seconds // 60} min")
        opened = await js_click(
            page, "(t) => /(min|hour|day)\\s*\\((Rapid|Blitz|Bullet|Classical|Daily)\\)/i.test(t) && t.length < 40")
        if not opened:
            print("time dropdown not found, using current selection")
        await page.wait_for_timeout(900)
        picked = await js_click(
            page, f"(t) => t === {json.dumps(label)}")
        if not picked:
            print(f"time option '{label}' not found, using current selection")
        await page.wait_for_timeout(600)
        started = await js_click(page, "(t) => t === 'Start Game'")
        if not started:
            await click_first(page, ['[data-cy="start-game"]'], 2000)
            print("Start Game button not found")
    except Exception as e:
        print(f"new_game error: {e}")

async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rating", type=int, default=1300)
    ap.add_argument("--games", type=int, default=6)
    ap.add_argument("--tc", type=int, default=600)
    ap.add_argument("--vs-bot", action="store_true",
                    help="test against a computer bot on /play/computer")
    ap.add_argument("--bot", default="", help="bot name for --vs-bot (default Iron Pawn)")
    ap.add_argument("--playstyle", default="Balanced",
                    choices=list(PLAYSTYLES.keys()), help="bot playstyle persona")
    ap.add_argument("--think-base", type=float, default=2.4, dest="think_base",
                    help="base thinking time in seconds per move")
    ap.add_argument("--accuracy", type=float, default=0.0,
                    help="target accuracy %% for the humanizer (0 = rating-based CPL)")
    args = ap.parse_args()

    if not Path(ENGINE_PATH).exists():
        raise SystemExit(f"engine not found:\n  {ENGINE_PATH}\n"
                         f"fix ENGINE_PATH or unzip stockfish there.")

    lock = acquire_single_instance()
    if lock is None:
        raise SystemExit("another venice_bot is already running - close it first "
                         "(two bots on the same profile break each other).")

    cfg = make_config(rating=args.rating, games=args.games, tc=args.tc,
                      vs_bot=args.vs_bot, bot_name=args.bot,
                      playstyle=args.playstyle, think_base=args.think_base,
                      target_accuracy=args.accuracy)
    hz, audit = Humanizer(cfg), Audit()
    eng = chess.engine.SimpleEngine.popen_uci(ENGINE_PATH)
    eng.configure({"Threads": 2, "Hash": 256})

    async with async_playwright() as p:
        br = await p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE), headless=cfg.headless,
            ignore_default_args=["--enable-automation"],
            args=["--disable-blink-features=AutomationControlled"],
            viewport={"width": random.choice([1366,1440,1512,1536]),
                      "height": random.choice([768,820,864,900])},
            locale="en-US")
        await br.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        page = br.pages[0] if br.pages else await br.new_page()
        await page.goto(f"{BASE}/play/online")

        start_rating = await read_rating(page) or cfg.rating
        played = sessions = 0
        stopped = False

        while played < cfg.games and sessions < cfg.sessions_per_day and not stopped:
            session_target = min(cfg.games, played + random.randint(*cfg.games_per_session))
            rematched = False

            start_fails = 0
            while played < session_target:
                if not cfg.vs_bot:
                    blocked, why = online_limit_reached(cfg)
                    if blocked:
                        print(f"[safety] stopping online play: {why}", flush=True)
                        stopped = True
                        break
                if not rematched:
                    await new_game(page, cfg)
                rematched = False
                if not await wait_game_start(page):
                    start_fails += 1
                    print("no game started, retrying", flush=True)
                    if start_fails >= 3:
                        break
                    continue
                start_fails = 0

                color = "b" if await is_flipped(page) else "w"
                line = random.choice(BOOK[color])
                print(f"--- game {played+1} as {color} ---")

                stats = await play_game(page, eng, cfg, hz, color, line)
                await page.wait_for_timeout(1500)
                res = stats.get("result")
                if not res:
                    res_txt = (await over_text(page)).lower()
                    res = "W" if "you won" in res_txt else "L" if "you lost" in res_txt else "D"
                played += 1

                end_rating = await read_rating(page)
                if random.random() < cfg.chat_prob:
                    await click_first(page, ['#chat-input', '.chat-input-component textarea'], 700)
                    try:
                        await page.keyboard.type(random.choice(["gg", "gg wp", "gg"]))
                        await page.keyboard.press("Enter")
                    except Exception: pass

                acc = None if cfg.vs_bot else await scrape_accuracy(page, color)
                retune = hz.retune_from_accuracy(acc)
                if audit.recent_topmatch() > cfg.topmatch_ceiling:
                    hz.window = min(hz.window * 1.15, 260.0); retune = "ceiling"

                avg = sum(stats["cpls"]) / max(len(stats["cpls"]), 1)
                audit.log({"res": res, "moves": stats["moves"],
                           "topmatch": hz.game_top_match(), "avg_cpl": avg,
                           "acc": acc if acc is not None else stats.get("acc"),
                           "tags": stats["tags"], "retune": retune,
                           "window": round(hz.window, 1)})
                if not cfg.vs_bot:
                    st = record_online_result(res)
                    print(f"[safety] online today: {st['online_wins']}/{cfg.max_online_wins_per_day} wins, "
                          f"{st['online_games']}/{cfg.max_online_games_per_day} games, "
                          f"streak {st['online_streak']}/{cfg.max_online_win_streak}", flush=True)

                if start_rating and end_rating and end_rating - start_rating >= cfg.max_gain_per_day:
                    print("daily gain cap hit"); stopped = True; break

                if res == "W" and played < session_target and not cfg.vs_bot:
                    r = random.random()
                    if r < cfg.rematch[0]:
                        if await click_first(page, ['[data-cy="rematch"]', '.rematch-button'], 1500):
                            rematched = True
                            await wait_game_start(page)
                            continue
                    elif r > cfg.rematch[0] + cfg.rematch[1]:
                        await page.wait_for_timeout(14000)

                if not cfg.vs_bot:
                    await page.goto(f"{BASE}/play/online")

            if stopped or played >= cfg.games: break
            sessions += 1
            if sessions >= cfg.sessions_per_day: break
            mins = random.randint(*cfg.break_minutes)
            print(f"--- break {mins} min ---")
            await asyncio.sleep(mins * 60)

        eng.quit()
        await br.close()
        lock.close()

if __name__ == "__main__":
    asyncio.run(main())