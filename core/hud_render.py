"""High-precision 2x-supersampled Pillow HUD artwork, icons, glow panels, and holographic stage renderer."""
import functools
import math
import os
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageTk
from core.hud_theme import FONT_DISPLAY, FONT_MONO, FONT_UI, TTF_PATHS, hex_to_rgba


@functools.lru_cache(maxsize=64)
def load_font(kind="ui", px_size=14):
    """Load a cached TrueType font at exact pixel height."""
    path = TTF_PATHS.get(kind) or TTF_PATHS["ui"]
    sz = max(8, int(round(px_size)))
    if os.path.isfile(path):
        try:
            f = ImageFont.truetype(path, sz)
            if kind == "display" and hasattr(f, "set_variation_by_axes"):
                try:
                    f.set_variation_by_axes([600, 100])
                except Exception:
                    pass
            return f
        except Exception:
            pass
    for fallback in (TTF_PATHS["ui_bold"], TTF_PATHS["ui"], TTF_PATHS["mono"]):
        if os.path.isfile(fallback):
            try:
                return ImageFont.truetype(fallback, sz)
            except Exception:
                pass
    return ImageFont.load_default()


def fit_text_px(text, font_kind="ui", px_size=10, max_px=160):
    """Truncate text cleanly with ellipsis only if its rendered pixel width exceeds max_px."""
    s = str(text or "")
    if not s or max_px <= 16:
        return ""
    f = load_font(font_kind, px_size)
    try:
        if f.getlength(s) <= max_px:
            return s
        ell = "..."
        ell_w = f.getlength(ell)
        lo, hi = 0, len(s)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if f.getlength(s[:mid]) + ell_w <= max_px:
                lo = mid
            else:
                hi = mid - 1
        return (s[:max(1, lo)].rstrip() + ell) if lo > 0 else s[:1]
    except Exception:
        return s


def chamfer_points(x0, y0, x1, y1, ch):
    """Return 8-vertex chamfered rectangle polygon points."""
    ch = max(0, min(ch, (x1 - x0) / 3.0, (y1 - y0) / 3.0))
    return [
        (x0 + ch, y0),
        (x1 - ch, y0),
        (x1, y0 + ch),
        (x1, y1 - ch),
        (x1 - ch, y1),
        (x0 + ch, y1),
        (x0, y1 - ch),
        (x0, y0 + ch),
    ]


def _vertical_gradient(w, h, top_rgba, bot_rgba):
    """Fast vertical linear gradient RGBA image using 1px-wide strip resize."""
    strip = Image.new("RGBA", (1, max(2, h)))
    pix = []
    denom = max(1, h - 1)
    for y in range(h):
        t = y / denom
        r = int(top_rgba[0] + (bot_rgba[0] - top_rgba[0]) * t)
        g = int(top_rgba[1] + (bot_rgba[1] - top_rgba[1]) * t)
        b = int(top_rgba[2] + (bot_rgba[2] - top_rgba[2]) * t)
        a = int(top_rgba[3] + (bot_rgba[3] - top_rgba[3]) * t)
        pix.append((r, g, b, a))
    strip.putdata(pix)
    return strip.resize((max(1, w), max(1, h)), Image.Resampling.NEAREST)


def _radial_glow(w, h, cx, cy, rx, ry, color_rgba):
    """Create a smooth radial bloom ellipse layer."""
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=color_rgba)
    blur = max(8, int(min(rx, ry) * 0.45))
    return layer.filter(ImageFilter.GaussianBlur(blur))


@functools.lru_cache(maxsize=12)
def render_backdrop(w, h, mode="dark"):
    """Render atmospheric futuristic circuit-grid backdrop."""
    w, h = max(320, int(w)), max(200, int(h))
    if mode == "light":
        base = _vertical_gradient(w, h, (226, 238, 248, 255), (210, 226, 242, 255))
        return base

    base = _vertical_gradient(w, h, (3, 10, 22, 255), (4, 15, 33, 255))
    # Central deep blue radial illumination behind Mark 85 column
    cx, cy = int(w * 0.41), int(h * 0.42)
    base = Image.alpha_composite(base, _radial_glow(w, h, cx, cy, int(w * 0.28), int(h * 0.34), (14, 72, 148, 120)))
    base = Image.alpha_composite(base, _radial_glow(w, h, int(w * 0.5), int(h * 0.98), int(w * 0.28), int(h * 0.08), (22, 180, 165, 55)))
    # Subtle warm right-edge rim glow visible in Figma frame
    base = Image.alpha_composite(base, _radial_glow(w, h, w, int(h * 0.5), int(w * 0.03), int(h * 0.45), (218, 130, 32, 48)))

    # Crisp micro circuit-board traces
    ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    trace_c = (24, 118, 192, 42)
    node_c = (45, 212, 255, 70)
    step = max(38, w // 34)
    for x in range(step, w, step * 2):
        d.line([(x, 0), (x, int(h * 0.08))], fill=trace_c, width=1)
        d.line([(x, int(h * 0.92)), (x, h)], fill=trace_c, width=1)
    # Circuit corner clusters
    for sx, dx in ((int(w * 0.015), 1), (int(w * 0.985), -1)):
        for k in range(5):
            yy = int(h * (0.12 + k * 0.18))
            d.line([(sx, yy), (sx + dx * 28, yy), (sx + dx * 42, yy + 14)], fill=trace_c, width=1)
            nx = sx + dx * 42
            d.ellipse([nx - 2, yy + 12, nx + 2, yy + 16], fill=node_c)
    return Image.alpha_composite(base, ov)


@functools.lru_cache(maxsize=96)
def render_chamfer_panel(w, h, mode="dark", chamfer=9, danger=False, header_h=28, fill_top=None, fill_bot=None):
    """Render a 2x-supersampled chamfered glass HUD panel with neon corner accents."""
    w, h = max(24, int(w)), max(24, int(h))
    s = 2
    W, H = w * s, h * s
    pad = 4 * s
    ch = chamfer * s

    if mode == "light":
        top_c = hex_to_rgba(fill_top or "#ffffff", 242)
        bot_c = hex_to_rgba(fill_bot or "#edf4fb", 245)
        b_col = (210, 62, 74, 230) if danger else (130, 174, 212, 230)
        hi_col = (220, 48, 64, 255) if danger else (0, 130, 200, 255)
        glow_col = (220, 60, 75, 45) if danger else (0, 140, 220, 40)
    else:
        top_c = hex_to_rgba(fill_top or ("#130d19" if danger else "#071b33"), 226)
        bot_c = hex_to_rgba(fill_bot or ("#0a0b16" if danger else "#041022"), 234)
        b_col = (166, 36, 52, 220) if danger else (24, 96, 152, 220)
        hi_col = (255, 76, 94, 255) if danger else (64, 224, 255, 255)
        glow_col = (230, 44, 66, 85) if danger else (39, 211, 255, 78)

    poly = chamfer_points(pad, pad, W - pad - 1, H - pad - 1, ch)

    # Outer glow layer
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.polygon(poly, outline=glow_col, width=3 * s)
    glow = glow.filter(ImageFilter.GaussianBlur(3 * s))

    # Clipped vertical gradient fill
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).polygon(poly, fill=255)
    grad = _vertical_gradient(W, H, top_c, bot_c)
    fill_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    fill_layer.paste(grad, (0, 0), mask)

    out = Image.alpha_composite(glow, fill_layer)
    d = ImageDraw.Draw(out)

    # Subtle top inner sheen
    sheen_col = (255, 110, 125, 42) if danger else ((0, 140, 210, 35) if mode == "light" else (85, 220, 255, 38))
    d.line([(pad + ch, pad + s), (W - pad - ch, pad + s)], fill=sheen_col, width=s)

    # Main 1px crisp chamfer border
    d.polygon(poly, outline=b_col, width=s)

    # Bright corner accent notches
    tick = min(14 * s, max(6 * s, ch + 6 * s))
    x0, y0, x1, y1 = pad, pad, W - pad - 1, H - pad - 1
    corners = [
        [(x0, y0 + ch + tick // 2), (x0, y0 + ch), (x0 + ch, y0), (x0 + ch + tick // 2, y0)],
        [(x1 - ch - tick // 2, y0), (x1 - ch, y0), (x1, y0 + ch), (x1, y0 + ch + tick // 2)],
        [(x1, y1 - ch - tick // 2), (x1, y1 - ch), (x1 - ch, y1), (x1 - ch - tick // 2, y1)],
        [(x0 + ch + tick // 2, y1), (x0 + ch, y1), (x0, y1 - ch), (x0, y1 - ch - tick // 2)],
    ]
    for pts in corners:
        d.line(pts, fill=hi_col, width=2 * s)

    # Header divider glow line
    if header_h and header_h * s + pad < H - pad - 8:
        hy = pad + header_h * s
        div_c = (150, 36, 52, 130) if danger else ((150, 190, 225, 140) if mode == "light" else (28, 120, 185, 120))
        d.line([(pad + 6 * s, hy), (W - pad - 6 * s, hy)], fill=div_c, width=s)
        acc_c = (255, 76, 94, 210) if danger else (50, 218, 255, 200)
        d.line([(pad + 6 * s, hy), (pad + min(64 * s, (W - 2 * pad) // 3), hy)], fill=acc_c, width=s)

    return out.resize((w, h), Image.Resampling.LANCZOS)


@functools.lru_cache(maxsize=32)
def render_tab_pill(w, h, label, active=False, mode="dark"):
    """Render a 2x-supersampled chamfered HUD navigation tab."""
    w, h = max(40, int(w)), max(20, int(h))
    s = 2
    W, H = w * s, h * s
    pad = 3 * s
    ch = 8 * s
    poly = chamfer_points(pad, pad, W - pad - 1, H - pad - 1, ch)

    if active:
        top_c = (32, 148, 232, 245)
        bot_c = (14, 82, 156, 248)
        border_c = (96, 232, 255, 255)
        glow_c = (39, 211, 255, 165)
        txt_c = (255, 255, 255, 255)
    elif mode == "light":
        top_c = (240, 247, 253, 240)
        bot_c = (224, 236, 248, 245)
        border_c = (150, 185, 218, 220)
        glow_c = (0, 120, 190, 25)
        txt_c = (48, 82, 114, 255)
    else:
        top_c = (9, 30, 56, 225)
        bot_c = (5, 19, 38, 235)
        border_c = (26, 86, 138, 220)
        glow_c = (30, 160, 230, 45)
        txt_c = (145, 188, 224, 245)

    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).polygon(poly, outline=glow_c, width=3 * s)
    glow = glow.filter(ImageFilter.GaussianBlur(3 * s))

    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).polygon(poly, fill=255)
    grad = _vertical_gradient(W, H, top_c, bot_c)
    fill_l = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    fill_l.paste(grad, (0, 0), mask)

    out = Image.alpha_composite(glow, fill_l)
    d = ImageDraw.Draw(out)
    d.polygon(poly, outline=border_c, width=s)
    if active:
        d.line([(pad + ch, H - pad - 1), (W - pad - ch, H - pad - 1)], fill=(155, 244, 255, 255), width=2 * s)

    f = load_font("display", max(10, int(h * 0.42)) * s)
    bbox = d.textbbox((0, 0), label, font=f)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tx = (W - tw) / 2 - bbox[0]
    ty = (H - th) / 2 - bbox[1]
    d.text((tx, ty), label, font=f, fill=txt_c)
    return out.resize((w, h), Image.Resampling.LANCZOS)


@functools.lru_cache(maxsize=64)
def render_glow_button(w, h, style="dark", chamfer=6, mode="dark"):
    """Render glossy chamfered button surface with outer glow ('red', 'blue', 'cyan', 'dark', 'amber')."""
    w, h = max(24, int(w)), max(18, int(h))
    s = 2
    W, H = w * s, h * s
    pad = 3 * s
    ch = chamfer * s
    poly = chamfer_points(pad, pad, W - pad - 1, H - pad - 1, ch)

    if style == "red":
        top_c, bot_c = (212, 36, 52, 245), (138, 17, 30, 248)
        border_c, glow_c = (255, 96, 112, 255), (255, 52, 72, 150)
    elif style == "blue":
        top_c, bot_c = (28, 128, 218, 245), (12, 68, 134, 248)
        border_c, glow_c = (78, 212, 255, 255), (39, 190, 255, 130)
    elif style == "cyan":
        top_c, bot_c = (22, 122, 206, 245), (10, 62, 124, 248)
        border_c, glow_c = (94, 232, 255, 255), (39, 211, 255, 175)
    elif style == "amber":
        top_c, bot_c = (46, 52, 42, 230), (20, 32, 46, 238)
        border_c, glow_c = (226, 176, 72, 230), (245, 176, 65, 75)
    elif mode == "light":
        top_c, bot_c = (238, 245, 252, 245), (218, 232, 246, 245)
        border_c, glow_c = (120, 168, 210, 220), (0, 120, 190, 35)
    else:
        top_c, bot_c = (11, 35, 64, 232), (6, 21, 42, 238)
        border_c, glow_c = (28, 98, 152, 225), (32, 168, 232, 55)

    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).polygon(poly, outline=glow_c, width=3 * s)
    glow = glow.filter(ImageFilter.GaussianBlur(3 * s))

    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).polygon(poly, fill=255)
    grad = _vertical_gradient(W, H, top_c, bot_c)
    fill_l = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    fill_l.paste(grad, (0, 0), mask)

    out = Image.alpha_composite(glow, fill_l)
    d = ImageDraw.Draw(out)
    d.line([(pad + ch, pad + s), (W - pad - ch, pad + s)], fill=(255, 255, 255, 55), width=s)
    d.polygon(poly, outline=border_c, width=s)
    return out.resize((w, h), Image.Resampling.LANCZOS)


@functools.lru_cache(maxsize=64)
def render_health_ring(size, pct, mode="dark", label="OVERALL"):
    """Render segmented glowing circular radial health ring (96% OVERALL)."""
    size = max(56, int(size))
    s = 2
    S = size * s
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    cx, cy = S / 2, S / 2

    # Subtle inner radial teal glow
    glow_c = (32, 218, 175, 52) if mode == "dark" else (0, 140, 200, 35)
    img = Image.alpha_composite(img, _radial_glow(S, S, cx, cy, S * 0.34, S * 0.34, glow_c))
    d = ImageDraw.Draw(img)

    # Outer dashed/ticked tech ring
    r_out = S * 0.45
    for i in range(40):
        ang = math.radians(i * 9)
        r1 = r_out - (3 * s if i % 5 == 0 else 1.5 * s)
        r2 = r_out + 1.5 * s
        col = (60, 205, 240, 155 if i % 5 == 0 else 70) if mode == "dark" else (0, 118, 184, 120)
        d.line([(cx + r1 * math.cos(ang), cy + r1 * math.sin(ang)),
                (cx + r2 * math.cos(ang), cy + r2 * math.sin(ang))], fill=col, width=s)

    # Inner dark circle fill
    r_in = S * 0.30
    in_fill = (5, 24, 42, 210) if mode == "dark" else (240, 248, 255, 230)
    d.ellipse([cx - r_in, cy - r_in, cx + r_in, cy + r_in], fill=in_fill, outline=(32, 130, 168, 150), width=s)

    # Track arc
    r_arc = S * 0.37
    box = [cx - r_arc, cy - r_arc, cx + r_arc, cy + r_arc]
    track_c = (15, 58, 86, 190) if mode == "dark" else (196, 220, 238, 220)
    d.arc(box, 0, 360, fill=track_c, width=6 * s)

    # Progress arc (clockwise from top 270 deg in PIL coordinates!)
    pct_clamped = max(0, min(100, float(pct if pct is not None else 0)))
    if pct_clamped > 0:
        sweep = 3.6 * pct_clamped
        arc_glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        ad = ImageDraw.Draw(arc_glow)
        # Draw segmented bright teal->cyan sweep
        segs = max(1, int(sweep / 4))
        for k in range(segs):
            a0 = -90 + (sweep * k / segs)
            a1 = -90 + (sweep * (k + 1) / segs) + 0.5
            t = k / max(1, segs - 1)
            col = (
                int(45 + (39 - 45) * t),
                int(232 + (215 - 232) * t),
                int(162 + (255 - 162) * t),
                255,
            )
            ad.arc(box, a0, a1, fill=col, width=6 * s)
        halo = arc_glow.filter(ImageFilter.GaussianBlur(2.5 * s))
        img = Image.alpha_composite(img, halo)
        img = Image.alpha_composite(img, arc_glow)

    d = ImageDraw.Draw(img)
    txt = "--" if pct is None else f"{int(round(pct_clamped))}%"
    f_val = load_font("display", int(size * 0.25) * s)
    f_sub = load_font("display", max(8, int(size * 0.095)) * s)

    vb = d.textbbox((0, 0), txt, font=f_val)
    vw, vh = vb[2] - vb[0], vb[3] - vb[1]
    val_c = (240, 252, 255, 255) if mode == "dark" else (12, 34, 58, 255)
    d.text((cx - vw / 2 - vb[0], cy - vh * 0.72 - vb[1]), txt, font=f_val, fill=val_c)

    sb = d.textbbox((0, 0), label, font=f_sub)
    sw, sh = sb[2] - sb[0], sb[3] - sb[1]
    sub_c = (118, 224, 198, 230) if mode == "dark" else (18, 125, 110, 230)
    d.text((cx - sw / 2 - sb[0], cy + vh * 0.28 - sb[1]), label, font=f_sub, fill=sub_c)

    return img.resize((size, size), Image.Resampling.LANCZOS)


@functools.lru_cache(maxsize=24)
def render_arc_reactor(size, active=False, mode="dark"):
    """Render glowing Iron Man triangular Arc Reactor emblem."""
    size = max(24, int(size))
    s = 2
    S = size * s
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    cx, cy = S / 2, S / 2

    glow_alpha = 145 if active else 95
    img = Image.alpha_composite(img, _radial_glow(S, S, cx, cy, S * 0.42, S * 0.42, (39, 211, 255, glow_alpha)))

    d = ImageDraw.Draw(img)
    r1 = S * 0.43
    r2 = S * 0.35
    d.ellipse([cx - r1, cy - r1, cx + r1, cy + r1], fill=(5, 18, 36, 245), outline=(65, 226, 255, 245), width=2 * s)
    d.ellipse([cx - r2, cy - r2, cx + r2, cy + r2], fill=(7, 26, 48, 235), outline=(28, 130, 195, 200), width=s)

    # Outer segmented coils
    for i in range(10):
        a0 = i * 36 + 6
        a1 = i * 36 + 26
        rb = S * 0.39
        d.arc([cx - rb, cy - rb, cx + rb, cy + rb], a0, a1, fill=(130, 240, 255, 220), width=2 * s)

    # Inverted rounded reactor triangle
    rt = S * 0.25
    tri = [
        (cx - rt * 0.92, cy - rt * 0.52),
        (cx + rt * 0.92, cy - rt * 0.52),
        (cx, cy + rt * 0.98),
    ]
    tri_glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    td = ImageDraw.Draw(tri_glow)
    td.polygon(tri, fill=(45, 215, 255, 170), outline=(210, 252, 255, 255), width=2 * s)
    img = Image.alpha_composite(img, tri_glow.filter(ImageFilter.GaussianBlur(2 * s)))
    img = Image.alpha_composite(img, tri_glow)

    d = ImageDraw.Draw(img)
    # Inner dark triangle core + bright core dot
    rt_in = S * 0.13
    tri_in = [
        (cx - rt_in * 0.92, cy - rt_in * 0.52),
        (cx + rt_in * 0.92, cy - rt_in * 0.52),
        (cx, cy + rt_in * 0.98),
    ]
    d.polygon(tri_in, fill=(10, 42, 74, 240), outline=(180, 248, 255, 255), width=s)
    d.ellipse([cx - 3 * s, cy - 3 * s, cx + 3 * s, cy + 3 * s], fill=(235, 252, 255, 255))
    return img.resize((size, size), Image.Resampling.LANCZOS)


@functools.lru_cache(maxsize=8)
def render_commander_avatar(size, mode="dark"):
    """Render sleek circular cyan-ringed Commander badge avatar."""
    size = max(24, int(size))
    s = 2
    S = size * s
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    cx, cy = S / 2, S / 2
    img = Image.alpha_composite(img, _radial_glow(S, S, cx, cy, S * 0.44, S * 0.44, (39, 211, 255, 110)))

    mask = Image.new("L", (S, S), 0)
    r = S * 0.42
    ImageDraw.Draw(mask).ellipse([cx - r, cy - r, cx + r, cy + r], fill=255)
    avatar = _vertical_gradient(S, S, (16, 62, 108, 255), (6, 24, 48, 255))
    ad = ImageDraw.Draw(avatar)
    # Stylized commander silhouette (shoulders + head + collar glow)
    ad.ellipse([cx - S * 0.28, cy + S * 0.08, cx + S * 0.28, cy + S * 0.56], fill=(26, 94, 152, 255), outline=(92, 224, 255, 210), width=s)
    ad.ellipse([cx - S * 0.13, cy - S * 0.22, cx + S * 0.13, cy + S * 0.06], fill=(168, 226, 255, 235), outline=(230, 250, 255, 240), width=s)
    # Hair/visor accent
    ad.arc([cx - S * 0.13, cy - S * 0.23, cx + S * 0.13, cy - S * 0.04], 180, 360, fill=(24, 62, 105, 255), width=4 * s)

    clipped = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    clipped.paste(avatar, (0, 0), mask)
    img = Image.alpha_composite(img, clipped)
    d = ImageDraw.Draw(img)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(80, 228, 255, 255), width=2 * s)
    return img.resize((size, size), Image.Resampling.LANCZOS)


@functools.lru_cache(maxsize=16)
def render_globe_stage_bg(w, h, mode="dark"):
    """Render static Mark 85 holographic stage backdrop: subtle cityscape + pedestal concentric rings."""
    w, h = max(120, int(w)), max(120, int(h))
    s = 2
    W, H = w * s, h * s
    cx = W * 0.58
    cy = H * 0.45

    if mode == "light":
        bg = _vertical_gradient(W, H, (230, 241, 251, 255), (214, 230, 245, 255))
        return bg.resize((w, h), Image.Resampling.LANCZOS)

    bg = _vertical_gradient(W, H, (4, 15, 32, 255), (3, 12, 27, 255))
    # Deep radiant cobalt-cyan core spotlight + plasma sphere halo
    bg = Image.alpha_composite(bg, _radial_glow(W, H, cx, cy, W * 0.38, H * 0.38, (14, 96, 198, 155)))
    bg = Image.alpha_composite(bg, _radial_glow(W, H, cx, cy, W * 0.20, H * 0.26, (39, 211, 255, 115)))
    bg = Image.alpha_composite(bg, _radial_glow(W, H, cx, H * 0.80, W * 0.32, H * 0.15, (28, 185, 245, 145)))

    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)

    # Subtle futuristic architectural skyline/telemetry bars in background
    horizon_y = int(H * 0.78)
    for idx in range(28):
        bx = int(W * (0.04 + idx * 0.034))
        dist = abs(bx - cx) / max(1.0, W * 0.5)
        bh = int(H * (0.08 + 0.22 * ((idx * 37) % 11) / 10.0) * min(1.0, dist + 0.25))
        bw = max(8 * s, int(W * 0.018))
        alpha = int(26 * min(1.0, dist + 0.2))
        d.rectangle([bx, horizon_y - bh, bx + bw, horizon_y], fill=(18, 78, 145, alpha), outline=(38, 165, 235, alpha // 2))

    # Perspective concentric holographic floor pedestal rings
    ped_y = H * 0.81
    for i, (rx_frac, ry_frac, col, width) in enumerate([
        (0.32, 0.095, (28, 145, 220, 115), 1 * s),
        (0.27, 0.078, (55, 215, 255, 175), 2 * s),
        (0.22, 0.062, (39, 195, 255, 140), 1 * s),
        (0.165, 0.046, (105, 238, 255, 210), 2 * s),
        (0.105, 0.029, (185, 250, 255, 225), 2 * s),
    ]):
        rx = W * rx_frac
        ry = H * ry_frac
        d.ellipse([cx - rx, ped_y - ry, cx + rx, ped_y + ry], outline=col, width=width)

    # Radial pedestal ticks
    rx_t, ry_t = W * 0.295, H * 0.087
    for k in range(36):
        ang = math.radians(k * 10)
        x1 = cx + rx_t * 0.92 * math.cos(ang)
        y1 = ped_y + ry_t * 0.92 * math.sin(ang)
        x2 = cx + rx_t * 1.04 * math.cos(ang)
        y2 = ped_y + ry_t * 1.04 * math.sin(ang)
        d.line([(x1, y1), (x2, y2)], fill=(70, 220, 255, 130), width=s)

    # Rising light beams from pedestal
    for dx_f in (-0.11, -0.05, 0.0, 0.05, 0.11):
        bx = cx + W * dx_f
        d.line([(bx, ped_y), (bx * 0.92 + cx * 0.08, cy + H * 0.08)], fill=(64, 225, 255, 38), width=2 * s)

    # Subtle circuit/HUD reticle frame corner marks around stage
    for i in range(0, W, 28 * s):
        d.line([(i, int(H * 0.04)), (i, int(H * 0.06))], fill=(35, 150, 220, 35), width=s)

    out = Image.alpha_composite(bg, ov)
    return out.resize((w, h), Image.Resampling.LANCZOS)


@functools.lru_cache(maxsize=16)
def render_sphere_aura(size, mode="dark"):
    """Render soft radial cyan-cobalt sphere aura sprite for Mark 85 globe center."""
    size = max(60, int(size))
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    cx, cy = size / 2, size / 2
    if mode == "light":
        img = Image.alpha_composite(img, _radial_glow(size, size, cx, cy, size * 0.44, size * 0.44, (0, 140, 220, 65)))
    else:
        img = Image.alpha_composite(img, _radial_glow(size, size, cx, cy, size * 0.46, size * 0.46, (30, 195, 255, 130)))
        img = Image.alpha_composite(img, _radial_glow(size, size, cx, cy, size * 0.31, size * 0.31, (8, 42, 92, 210)))
        img = Image.alpha_composite(img, _radial_glow(size, size, cx, cy, size * 0.22, size * 0.18, (4, 22, 54, 215)))
    return img


@functools.lru_cache(maxsize=256)
def render_vector_icon(kind, size=18, color="#27d3ff", badge_bg=None):
    """Render crisp 2x-supersampled HUD vector icon."""
    size = max(12, int(size))
    s = 2
    S = size * s
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    col = hex_to_rgba(color, 255)
    pad = int(S * 0.16)

    if badge_bg:
        bg_c = hex_to_rgba(badge_bg, 220)
        d.rounded_rectangle([1, 1, S - 2, S - 2], radius=int(S * 0.24), fill=bg_c, outline=(col[0], col[1], col[2], 140), width=s)
        pad = int(S * 0.24)

    x0, y0, x1, y1 = pad, pad, S - pad - 1, S - pad - 1
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    w = x1 - x0

    if kind == "cpu":
        in_p = w * 0.2
        d.rectangle([x0 + in_p, y0 + in_p, x1 - in_p, y1 - in_p], outline=col, width=s)
        d.rectangle([cx - w * 0.13, cy - w * 0.13, cx + w * 0.13, cy + w * 0.13], fill=col)
        for t in (0.32, 0.5, 0.68):
            px = x0 + w * t
            py = y0 + w * t
            d.line([(px, y0), (px, y0 + in_p)], fill=col, width=s)
            d.line([(px, y1 - in_p), (px, y1)], fill=col, width=s)
            d.line([(x0, py), (x0 + in_p, py)], fill=col, width=s)
            d.line([(x1 - in_p, py), (x1, py)], fill=col, width=s)
    elif kind in ("ram", "memory"):
        d.rounded_rectangle([x0, cy - w * 0.26, x1, cy + w * 0.26], radius=2 * s, outline=col, width=s)
        for t in (0.25, 0.5, 0.75):
            px = x0 + w * t
            d.rectangle([px - 1.5 * s, cy - w * 0.12, px + 1.5 * s, cy + w * 0.12], fill=col)
        d.line([(x0 + w * 0.15, cy + w * 0.36), (x1 - w * 0.15, cy + w * 0.36)], fill=col, width=s)
    elif kind in ("disk", "storage"):
        d.rounded_rectangle([x0 + w * 0.08, y0, x1 - w * 0.08, y1], radius=2 * s, outline=col, width=s)
        d.ellipse([cx - w * 0.2, y0 + w * 0.15, cx + w * 0.2, y0 + w * 0.55], outline=col, width=s)
        d.line([(x0 + w * 0.2, y1 - w * 0.2), (x1 - w * 0.2, y1 - w * 0.2)], fill=col, width=s)
    elif kind in ("net", "network"):
        for idx, frac in enumerate((0.25, 0.5, 0.78)):
            bx = x0 + w * (0.14 + idx * 0.30)
            bh = w * frac
            d.rectangle([bx, y1 - bh, bx + w * 0.18, y1], fill=col)
    elif kind in ("power", "shield"):
        pts = [(cx, y0), (x1, y0 + w * 0.22), (x1 - w * 0.08, y0 + w * 0.68), (cx, y1), (x0 + w * 0.08, y0 + w * 0.68), (x0, y0 + w * 0.22)]
        d.polygon(pts, outline=col, width=s)
        d.line([(cx, y0 + w * 0.25), (cx, y0 + w * 0.68)], fill=col, width=s)
    elif kind == "clock":
        d.ellipse([x0, y0, x1, y1], outline=col, width=s)
        d.line([(cx, cy), (cx, y0 + w * 0.24)], fill=col, width=s)
        d.line([(cx, cy), (x1 - w * 0.22, cy + w * 0.1)], fill=col, width=s)
    elif kind == "calendar":
        d.rounded_rectangle([x0, y0 + w * 0.14, x1, y1], radius=2 * s, outline=col, width=s)
        d.line([(x0, y0 + w * 0.38), (x1, y0 + w * 0.38)], fill=col, width=s)
        d.line([(x0 + w * 0.28, y0), (x0 + w * 0.28, y0 + w * 0.22)], fill=col, width=s)
        d.line([(x1 - w * 0.28, y0), (x1 - w * 0.28, y0 + w * 0.22)], fill=col, width=s)
    elif kind in ("mail", "gmail"):
        d.rounded_rectangle([x0, y0 + w * 0.15, x1, y1 - w * 0.15], radius=2 * s, outline=col, width=s)
        d.line([(x0 + s, y0 + w * 0.2), (cx, cy + w * 0.05), (x1 - s, y0 + w * 0.2)], fill=col, width=s)
    elif kind == "whatsapp":
        d.ellipse([x0, y0, x1, y1 - w * 0.08], outline=col, width=s)
        d.polygon([(x0 + w * 0.15, y1 - w * 0.25), (x0, y1), (x0 + w * 0.36, y1 - w * 0.12)], fill=col)
    elif kind == "telegram":
        d.polygon([(x1, y0 + w * 0.1), (x0, cy), (cx - w * 0.05, cy + w * 0.12), (cx + w * 0.15, y1 - w * 0.05)], outline=col, width=s)
        d.line([(x0 + w * 0.3, cy + w * 0.05), (x1, y0 + w * 0.1)], fill=col, width=s)
    elif kind == "phone":
        d.rounded_rectangle([cx - w * 0.28, y0, cx + w * 0.28, y1], radius=2 * s, outline=col, width=s)
        d.line([(cx - w * 0.1, y1 - w * 0.14), (cx + w * 0.1, y1 - w * 0.14)], fill=col, width=s)
    elif kind in ("mcp", "github", "apps", "brain"):
        d.ellipse([cx - w * 0.22, cy - w * 0.22, cx + w * 0.22, cy + w * 0.22], outline=col, width=s)
        for ang_deg in (0, 72, 144, 216, 288):
            a = math.radians(ang_deg)
            px = cx + w * 0.42 * math.cos(a)
            py = cy + w * 0.42 * math.sin(a)
            d.line([(cx + w * 0.22 * math.cos(a), cy + w * 0.22 * math.sin(a)), (px, py)], fill=col, width=s)
            d.ellipse([px - 1.8 * s, py - 1.8 * s, px + 1.8 * s, py + 1.8 * s], fill=col)
    elif kind == "warn":
        d.polygon([(cx, y0), (x1, y1), (x0, y1)], outline=col, width=s)
        d.line([(cx, y0 + w * 0.34), (cx, y1 - w * 0.32)], fill=col, width=s)
        d.ellipse([cx - s, y1 - w * 0.22, cx + s, y1 - w * 0.12], fill=col)
    elif kind == "check":
        d.ellipse([x0, y0, x1, y1], outline=col, width=s)
        d.line([(x0 + w * 0.26, cy + w * 0.02), (cx - w * 0.04, y1 - w * 0.26), (x1 - w * 0.24, y0 + w * 0.30)], fill=col, width=int(1.6 * s))
    elif kind == "bell":
        d.arc([x0 + w * 0.15, y0 + w * 0.1, x1 - w * 0.15, y1 - w * 0.2], 180, 360, fill=col, width=s)
        d.line([(x0 + w * 0.15, cy), (x0 + w * 0.08, y1 - w * 0.22), (x1 - w * 0.08, y1 - w * 0.22), (x1 - w * 0.15, cy)], fill=col, width=s)
        d.ellipse([cx - 2 * s, y1 - w * 0.18, cx + 2 * s, y1 - w * 0.04], fill=col)
    elif kind == "user":
        d.ellipse([cx - w * 0.2, y0 + w * 0.08, cx + w * 0.2, y0 + w * 0.48], outline=col, width=s)
        d.arc([x0 + w * 0.1, cy + w * 0.05, x1 - w * 0.1, y1 + w * 0.25], 180, 360, fill=col, width=s)
    elif kind == "gear":
        d.ellipse([cx - w * 0.22, cy - w * 0.22, cx + w * 0.22, cy + w * 0.22], outline=col, width=s)
        for k in range(8):
            a = math.radians(k * 45)
            d.line([(cx + w * 0.28 * math.cos(a), cy + w * 0.28 * math.sin(a)),
                    (cx + w * 0.44 * math.cos(a), cy + w * 0.44 * math.sin(a))], fill=col, width=int(1.6 * s))
    elif kind == "power_btn":
        d.arc([x0 + w * 0.06, y0 + w * 0.08, x1 - w * 0.06, y1 - w * 0.04], -55, 235, fill=col, width=int(1.5 * s))
        d.line([(cx, y0), (cx, cy)], fill=col, width=int(1.5 * s))
    elif kind == "mic":
        d.rounded_rectangle([cx - w * 0.18, y0, cx + w * 0.18, cy + w * 0.16], radius=int(w * 0.16), outline=col, width=s)
        d.arc([cx - w * 0.32, cy - w * 0.1, cx + w * 0.32, cy + w * 0.35], 0, 180, fill=col, width=s)
        d.line([(cx, cy + w * 0.35), (cx, y1)], fill=col, width=s)
        d.line([(cx - w * 0.2, y1), (cx + w * 0.2, y1)], fill=col, width=s)
    elif kind == "scan":
        ln = w * 0.28
        for sx, sy, dx, dy in ((x0, y0, 1, 1), (x1, y0, -1, 1), (x0, y1, 1, -1), (x1, y1, -1, -1)):
            d.line([(sx, sy + dy * ln), (sx, sy), (sx + dx * ln, sy)], fill=col, width=s)
    elif kind in ("spark", "ai"):
        d.polygon([(cx, y0), (cx + w * 0.14, cy - w * 0.14), (x1, cy), (cx + w * 0.14, cy + w * 0.14),
                   (cx, y1), (cx - w * 0.14, cy + w * 0.14), (x0, cy), (cx - w * 0.14, cy - w * 0.14)], outline=col, width=s)
    elif kind == "list":
        d.rounded_rectangle([x0 + w * 0.08, y0, x1 - w * 0.08, y1], radius=2 * s, outline=col, width=s)
        for t in (0.34, 0.54, 0.74):
            d.line([(x0 + w * 0.24, y0 + w * t), (x1 - w * 0.24, y0 + w * t)], fill=col, width=s)
    elif kind == "pulse":
        d.ellipse([x0, y0, x1, y1], outline=col, width=s)
        d.line([(x0 + w * 0.18, cy), (cx - w * 0.12, cy), (cx - w * 0.02, y0 + w * 0.28),
                (cx + w * 0.08, y1 - w * 0.28), (cx + w * 0.18, cy), (x1 - w * 0.18, cy)], fill=col, width=s)
    elif kind == "speaker":
        d.polygon([(x0 + w * 0.1, cy - w * 0.16), (cx - w * 0.06, cy - w * 0.16), (cx + w * 0.14, y0 + w * 0.15),
                   (cx + w * 0.14, y1 - w * 0.15), (cx - w * 0.06, cy + w * 0.16), (x0 + w * 0.1, cy + w * 0.16)], fill=col)
        d.arc([cx, cy - w * 0.24, x1 - w * 0.08, cy + w * 0.24], -60, 60, fill=col, width=s)
    elif kind == "hand":
        d.rounded_rectangle([cx - w * 0.24, cy - w * 0.1, cx + w * 0.24, y1 - w * 0.06], radius=2 * s, outline=col, width=s)
        for fx in (-0.18, -0.06, 0.06, 0.18):
            d.line([(cx + w * fx, cy - w * 0.1), (cx + w * fx, y0 + w * 0.14)], fill=col, width=s)
    elif kind == "weather":
        d.ellipse([x0 + w * 0.12, y0 + w * 0.08, cx + w * 0.1, cy + w * 0.06], outline=(245, 196, 66, 255), width=s)
        d.rounded_rectangle([cx - w * 0.18, cy - w * 0.05, x1 - w * 0.04, y1 - w * 0.14], radius=int(w * 0.16), fill=(210, 236, 255, 220))
    elif kind == "lock":
        d.arc([cx - w * 0.22, y0, cx + w * 0.22, cy], 180, 360, fill=col, width=s)
        d.rounded_rectangle([x0 + w * 0.14, cy - w * 0.08, x1 - w * 0.14, y1], radius=2 * s, outline=col, width=s)
    elif kind == "target":
        d.ellipse([x0, y0, x1, y1], outline=col, width=s)
        d.ellipse([cx - w * 0.15, cy - w * 0.15, cx + w * 0.15, cy + w * 0.15], fill=col)
        for px, py, qx, qy in ((cx, y0 - s, cx, y0 + w * 0.22), (cx, y1 - w * 0.22, cx, y1 + s),
                               (x0 - s, cy, x0 + w * 0.22, cy), (x1 - w * 0.22, cy, x1 + s, cy)):
            d.line([(px, py), (qx, qy)], fill=col, width=s)
    else:
        d.ellipse([x0 + w * 0.15, y0 + w * 0.15, x1 - w * 0.15, y1 - w * 0.15], outline=col, width=s)

    return img.resize((size, size), Image.Resampling.LANCZOS)


class PhotoCache:
    """Keep Tk PhotoImage references alive while cleanly caching by key."""

    def __init__(self):
        self._refs = {}

    def get(self, key, pil_builder):
        if key not in self._refs:
            pil_img = pil_builder()
            self._refs[key] = ImageTk.PhotoImage(pil_img)
            if len(self._refs) > 512:
                # Evict oldest half safely
                keys = list(self._refs.keys())[:256]
                for k in keys:
                    self._refs.pop(k, None)
        return self._refs[key]

    def clear(self):
        self._refs.clear()
