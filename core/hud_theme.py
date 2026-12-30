"""Design tokens, palettes, and DPI-safe typography helpers for the JARVIS Mark 85 HUD."""
import os

VERSION = "v1.0.68"
MARK_LABEL = "MARK 85"

# Exact palette extracted from the Figma HUD specification
DARK_PALETTE = {
    "mode": "dark",
    "abyss": "#020814",
    "bg": "#040e1f",
    "panel": "#061529",
    "panel_alt": "#081c36",
    "card": "#081d38",
    "card_hover": "#0c284b",
    "card_active": "#0e3a66",
    "entry": "#051224",
    "edge_dim": "#113a63",
    "edge": "#18578a",
    "divider": "#0e3154",
    "cyan": "#27d3ff",
    "cyan_bright": "#6be8ff",
    "cyan_deep": "#0b5296",
    "text_hi": "#eef8ff",
    "text": "#cfeaff",
    "dim": "#78a2c8",
    "muted": "#4d7398",
    "green": "#2de89d",
    "green_bg": "#072c2b",
    "amber": "#f5b041",
    "amber_bg": "#2b2110",
    "red": "#ff4455",
    "red_deep": "#8f1320",
    "red_bright": "#d92638",
    "red_bg": "#271019",
    "blue_top": "#1a79d1",
    "blue_bot": "#0c4685",
}

LIGHT_PALETTE = {
    "mode": "light",
    "abyss": "#dce8f5",
    "bg": "#eaf1f8",
    "panel": "#ffffff",
    "panel_alt": "#f3f8fd",
    "card": "#eef5fc",
    "card_hover": "#e0edf9",
    "card_active": "#d2e5f7",
    "entry": "#e1ebf5",
    "edge_dim": "#c5d7e8",
    "edge": "#9bb9d4",
    "divider": "#d5e3f0",
    "cyan": "#0078b8",
    "cyan_bright": "#0099e6",
    "cyan_deep": "#005587",
    "text_hi": "#091828",
    "text": "#0f2238",
    "dim": "#526a82",
    "muted": "#6e8499",
    "green": "#159f68",
    "green_bg": "#dff6ec",
    "amber": "#c77d10",
    "amber_bg": "#fdf2df",
    "red": "#d62d3d",
    "red_deep": "#a41826",
    "red_bright": "#e03444",
    "red_bg": "#fdeaea",
    "blue_top": "#1670c4",
    "blue_bot": "#0c4d8a",
}

THEMES = {
    "dark": DARK_PALETTE,
    "light": LIGHT_PALETTE,
}

# System TTF fonts on Windows 10/11
FONT_DISPLAY = "Bahnschrift"
FONT_UI = "Segoe UI"
FONT_MONO = "Consolas"

_WIN_FONTS = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
TTF_PATHS = {
    "display": os.path.join(_WIN_FONTS, "bahnschrift.ttf"),
    "ui": os.path.join(_WIN_FONTS, "segoeui.ttf"),
    "ui_bold": os.path.join(_WIN_FONTS, "segoeuib.ttf"),
    "ui_semi": os.path.join(_WIN_FONTS, "segoeuib.ttf"),
    "ui_light": os.path.join(_WIN_FONTS, "segoeuil.ttf"),
    "mono": os.path.join(_WIN_FONTS, "consola.ttf"),
    "mono_bold": os.path.join(_WIN_FONTS, "consolab.ttf"),
}


def hex_to_rgba(hex_color, alpha=255):
    """Convert '#rrggbb' to (r, g, b, a)."""
    h = (hex_color or "#000000").lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(alpha))


def px_font(family, px_size, weight="normal"):
    """Return a Tkinter font tuple using exact negative pixel sizing (DPI-independent)."""
    sz = -max(8, int(round(abs(px_size))))
    if weight and weight != "normal":
        return (family, sz, weight)
    return (family, sz)
