"""Generate black / crimson installer artwork from assets/logo.png.

Outputs (all in packaging/installer_assets/, kept out of the app bundle):
  installer_wizard.png  - large left panel for Welcome / Finished pages
  installer_small.png   - square logo badge for the top-right of wizard pages
  installer_back.png    - subtle page background for the whole wizard

Requires Pillow (dev-only; not needed to build the app).
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
OUT = ROOT / "packaging" / "installer_assets"
OUT.mkdir(parents=True, exist_ok=True)
LOGO = Image.open(ASSETS / "logo.png").convert("RGBA")

FONT_BOLD = r"C:\Windows\Fonts\segoeuib.ttf"
FONT_SEMI = r"C:\Windows\Fonts\seguisb.ttf"
if not Path(FONT_SEMI).exists():
    FONT_SEMI = r"C:\Windows\Fonts\segoeui.ttf"
FONT_REG = r"C:\Windows\Fonts\segoeui.ttf"
FONT_COND = r"C:\Windows\Fonts\bahnschrift.ttf"

CRIMSON = (225, 29, 46)
CRIMSON_HI = (255, 58, 77)
INK = (7, 7, 9)


def lerp(a, b, t):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def gradient(w, h, stops):
    """Vertical gradient; stops = [(pos0..1, (r,g,b)), ...] sorted."""
    img = Image.new("RGB", (w, h), stops[0][1])
    px = img.load()
    for y in range(h):
        t = y / max(1, h - 1)
        for i in range(len(stops) - 1):
            p0, c0 = stops[i]
            p1, c1 = stops[i + 1]
            if p0 <= t <= p1:
                k = (t - p0) / max(1e-9, p1 - p0)
                c = lerp(c0, c1, k)
                break
        else:
            c = stops[-1][1]
        for x in range(w):
            px[x, y] = c
    return img


def radial_glow(w, h, cx, cy, rx, ry, color, peak):
    """Soft elliptical glow as an RGBA layer."""
    sw, sh = max(1, w // 6), max(1, h // 6)
    small = Image.new("L", (sw, sh), 0)
    p = small.load()
    for y in range(sh):
        fy = ((y + 0.5) * h / sh - cy) / ry
        for x in range(sw):
            fx = ((x + 0.5) * w / sw - cx) / rx
            d = (fx * fx + fy * fy) ** 0.5
            if d < 1.0:
                p[x, y] = int(peak * ((1.0 - d) ** 2.2))
    mask = small.resize((w, h), Image.BICUBIC)
    layer = Image.new("RGBA", (w, h), color + (0,))
    layer.putalpha(mask)
    return layer


def scaled_logo(width):
    w, h = LOGO.size
    return LOGO.resize((width, round(h * width / w)), Image.LANCZOS)


def add_logo_glow(canvas, logo, cx, cy, blur=46, alpha=170, color=CRIMSON):
    """Composite a blurred crimson halo + the logo centred at (cx, cy)."""
    lw, lh = logo.size
    a = logo.getchannel("A")
    halo = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    tint = Image.new("RGBA", (lw, lh), color + (0,))
    scaled_alpha = a.point(lambda v: min(255, int(v * alpha / 255)))
    tint.putalpha(scaled_alpha)
    halo.paste(tint, (round(cx - lw / 2), round(cy - lh / 2)), tint)
    halo = halo.filter(ImageFilter.GaussianBlur(blur))
    canvas.alpha_composite(halo)
    canvas.alpha_composite(logo, (round(cx - lw / 2), round(cy - lh / 2)))


def tracked_text(draw, center_x, y, text, font, fill, tracking=0.0):
    widths = [draw.textlength(ch, font=font) for ch in text]
    total = sum(widths) + tracking * (len(text) - 1)
    x = center_x - total / 2
    for ch, w in zip(text, widths):
        draw.text((x, y), ch, font=font, fill=fill)
        x += w + tracking
    return total


def rounded_mask(size, radius):
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
    return m


def make_wizard():
    """404x772 large side panel (design rendered at 2x then downsampled)."""
    S = 2
    W, H = 404 * S, 772 * S
    base = gradient(W, H, [
        (0.00, (30, 7, 12)),
        (0.28, (14, 6, 8)),
        (0.58, (7, 7, 9)),
        (0.84, (10, 5, 7)),
        (1.00, (26, 6, 11)),
    ]).convert("RGBA")

    # ambient red glow behind the logo and at the bottom edge
    base.alpha_composite(radial_glow(W, H, W * 0.50, H * 0.38, W * 0.62, H * 0.36, CRIMSON, 120))
    base.alpha_composite(radial_glow(W, H, W * 0.50, H * 0.98, W * 0.75, H * 0.16, CRIMSON, 70))

    # faint chessboard fade at the very bottom (unobtrusive texture)
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    cell = 44 * S
    start_y = H - 3 * cell
    for row in range(3):
        for col in range(W // cell + 2):
            if (row + col) % 2 == 0:
                y0 = start_y + row * cell
                fade = int(16 * (1 - row / 3.2))
                od.rectangle((col * cell - (row * cell) // 2, y0, col * cell - (row * cell) // 2 + cell, y0 + cell),
                             fill=(255, 60, 80, fade))
    base.alpha_composite(overlay)

    # top crimson hairline
    line = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ld = ImageDraw.Draw(line)
    for x in range(W):
        k = 1 - abs(x - W / 2) / (W / 2)
        ld.point((x, 3 * S), fill=CRIMSON_HI + (int(190 * k),))
        ld.point((x, 4 * S), fill=CRIMSON_HI + (int(140 * k),))
    base.alpha_composite(line)

    # logo with glow
    logo = scaled_logo(340 * S)
    add_logo_glow(base, logo, W * 0.50, 300 * S, blur=44 * S, alpha=185)

    draw = ImageDraw.Draw(base)
    f_bad = ImageFont.truetype(FONT_BOLD, 27 * S)
    f_title = ImageFont.truetype(FONT_BOLD, 45 * S)
    f_tag = ImageFont.truetype(FONT_REG, 12 * S)
    f_foot = ImageFont.truetype(FONT_REG, 10 * S)

    # divider
    dy = 512 * S
    for x in range(W // 2 - 86 * S, W // 2 + 86 * S):
        k = 1 - abs(x - W / 2) / (86 * S)
        draw.point((x, dy), fill=CRIMSON_HI + (int(230 * k),))
        draw.point((x, dy + 1), fill=CRIMSON_HI + (int(160 * k),))

    tracked_text(draw, W / 2, 532 * S, "BAD", f_bad, CRIMSON_HI + (255,), tracking=11 * S)
    tracked_text(draw, W / 2, 570 * S, "CHESSBOT", f_title, (246, 243, 245, 255), tracking=2 * S)
    tracked_text(draw, W / 2, 644 * S, "HUMANIZED CHESS.COM BOT", f_tag, (164, 148, 154, 255), tracking=3 * S)
    tracked_text(draw, W / 2, 734 * S, "github.com/badoverse/bad-chessbot", f_foot, (112, 98, 104, 255), tracking=0.6 * S)

    out = base.convert("RGB").resize((404, 772), Image.LANCZOS)
    out.save(OUT / "installer_wizard.png", optimize=True)
    print("wrote installer_wizard.png", out.size)


def make_small():
    """147x147 square logo badge for the top-right corner."""
    S = 2
    size = 147 * S
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    mask = rounded_mask((size, size), 26 * S)
    bg = gradient(size, size, [(0.0, (26, 7, 11)), (0.5, (10, 7, 9)), (1.0, (24, 6, 11))]).convert("RGBA")
    bg.alpha_composite(radial_glow(size, size, size * 0.5, size * 0.5, size * 0.62, size * 0.62, CRIMSON, 130))
    logo = scaled_logo(118 * S)
    add_logo_glow(bg, logo, size * 0.5, size * 0.5, blur=14 * S, alpha=150)
    img.paste(bg, (0, 0), mask)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((3 * S, 3 * S, size - 3 * S - 1, size - 3 * S - 1), radius=24 * S,
                        outline=CRIMSON + (235,), width=3 * S)
    out = img.resize((147, 147), Image.LANCZOS)
    out.save(OUT / "installer_small.png", optimize=True)
    print("wrote installer_small.png", out.size)


def make_back():
    """1192x864 subtle page background (black with a low red haze)."""
    W, H = 1192, 864
    base = gradient(W, H, [(0.0, (11, 7, 9)), (0.5, (7, 7, 9)), (1.0, (11, 6, 8))]).convert("RGBA")
    # low-key crimson haze in the corners, well below text contrast
    base.alpha_composite(radial_glow(W, H, W * 0.97, H * 0.97, W * 0.52, H * 0.58, CRIMSON, 52))
    base.alpha_composite(radial_glow(W, H, W * 0.04, H * 0.04, W * 0.34, H * 0.36, CRIMSON, 34))
    # giant faint pawn watermark bottom-right
    watermark = scaled_logo(560)
    wa = watermark.getchannel("A").point(lambda v: int(v * 20 / 255))
    wm = Image.new("RGBA", watermark.size, (255, 60, 80, 0))
    wm.putalpha(wa)
    base.alpha_composite(wm, (W - 520, H - 560))
    # fade bottom edge darker
    out = base.convert("RGB")
    out.save(OUT / "installer_back.png", optimize=True)
    print("wrote installer_back.png", out.size)


if __name__ == "__main__":
    make_wizard()
    make_small()
    make_back()
