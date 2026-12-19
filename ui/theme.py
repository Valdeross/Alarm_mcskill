"""Single source of truth for the Nothing OS x unslop design tokens in McSkillTrigger.

Zero top-level GUI framework imports so headless startup and WebView2 never load CustomTkinter.
"""

from __future__ import annotations

from typing import Dict, Tuple

APP_NAME = "McSkillTrigger"
APP_SUBTITLE = "Чат-триггер и справочник"

# Nothing OS x unslop dark OLED surface ramp (solid fallbacks for Tk HUD popups)
CLR_SIDEBAR = "#0A0A0B"
CLR_BG = "#0A0A0B"
CLR_CARD = "#111112"
CLR_RAISED = "#18181A"
CLR_HOVER = "#232326"
CLR_BORDER = "#242426"
CLR_BORDER_STRONG = "#343438"

# Text hierarchy
CLR_TEXT = "#EDEDED"
CLR_SEC = "#9E9EA4"
CLR_MUTED = "#76767D"

# One-Drop Red & restrained semantics
CLR_ACCENT = "#D71921"
CLR_ACCENT_BG = "#231214"
CLR_MOD = "#9E9EA4"
CLR_MOD_BG = "#18181A"
CLR_OK = "#4CC38A"
CLR_OK_BG = "#12211A"
CLR_ERR = "#D71921"
CLR_ERR_BG = "#231214"

# Channel / event kind badge styles: kind -> (label, fg, bg)
KIND_STYLE: Dict[str, Tuple[str, str, str]] = {
    "PM": ("ЛС", CLR_TEXT, CLR_RAISED),
    "MOD": ("Модер-чат", CLR_MOD, CLR_MOD_BG),
    "TRIGGER": ("Триггер", CLR_OK, CLR_OK_BG),
    "RULE": ("Правило", CLR_ERR, CLR_ERR_BG),
    "SYS": ("Система", CLR_MUTED, CLR_RAISED),
}

# Native titlebar colors per UI theme
THEME_BG_HEX: Dict[str, str] = {
    "dark": "#0A0A0B",
    "light": "#F2F2F0",
}
THEME_TEXT_HEX: Dict[str, str] = {
    "dark": "#EDEDED",
    "light": "#111112",
}

# Font families
FONT_UI = "Segoe UI"
FONT_MONO = "Consolas"

# Spacing & radii (4px base grid)
PAD_PAGE = 20
PAD_CARD = 16
GAP_CARD = 12
GAP_SM = 8
RADIUS_CARD = 16
RADIUS_CTL = 8
RADIUS_CHIP = 6
RADIUS_KEYCAP = 4
SIDEBAR_WIDTH = 240
NAV_ROW_HEIGHT = 32
