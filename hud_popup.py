"""Non-focus-stealing topmost HUD mini-window alerts for McSkill chat events."""

from __future__ import annotations

import ctypes
import tkinter as tk
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

import win32con
import win32gui
from PIL import Image, ImageDraw, ImageTk

from config import NotifierConfig

_user32 = ctypes.WinDLL("user32", use_last_error=True)

_GET_WINDOW_LONG = getattr(_user32, "GetWindowLongPtrW", _user32.GetWindowLongW)
_SET_WINDOW_LONG = getattr(_user32, "SetWindowLongPtrW", _user32.SetWindowLongW)
_GET_WINDOW_LONG.argtypes = [wintypes.HWND, ctypes.c_int]
_GET_WINDOW_LONG.restype = ctypes.c_ssize_t
_SET_WINDOW_LONG.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
_SET_WINDOW_LONG.restype = ctypes.c_ssize_t

_user32.SetLayeredWindowAttributes.argtypes = [
    wintypes.HWND,
    wintypes.COLORREF,
    ctypes.c_ubyte,
    wintypes.DWORD,
]
_user32.SetLayeredWindowAttributes.restype = wintypes.BOOL

_user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
_user32.SetWindowPos.restype = wintypes.BOOL

_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.ShowWindow.restype = wintypes.BOOL

_user32.SystemParametersInfoW.argtypes = [
    wintypes.UINT,
    wintypes.UINT,
    ctypes.c_void_p,
    wintypes.UINT,
]
_user32.SystemParametersInfoW.restype = wintypes.BOOL

SPI_GETWORKAREA = 48
LWA_COLORKEY = 0x00000001
LWA_ALPHA = 0x00000002
HWND_TOPMOST = ctypes.c_void_p(-1)
SW_SHOWNOACTIVATE = 4
SWP_NOMOVE = 0x0001
SWP_NOSIZE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

CHROMA_KEY = "#010101"
CHROMA_COLORREF = 0x00010101  # BGR for #010101

# Graphite neutral palette (unslop)
BG_CARD = "#141416"
BORDER_CARD = "#27272A"
TEXT_PRIMARY = "#EDEDED"
TEXT_BODY = "#A1A1A6"
TEXT_MUTED = "#71717A"

KIND_STYLE = {
    "PM": ("ЛС", "#E5A93C", "#261F13"),
    "MOD": ("Модер-чат", "#60A5FA", "#162030"),
    "TRIGGER": ("Триггер", "#4CC38A", "#14261E"),
}

CARD_W = 360
CARD_H = 88
CARD_GAP = 8
MAX_VISIBLE_CARDS = 5


def _get_work_area() -> Tuple[int, int, int, int]:
    rect = wintypes.RECT()
    if _user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return rect.left, rect.top, rect.right, rect.bottom
    return 0, 0, _user32.GetSystemMetrics(0), _user32.GetSystemMetrics(1)


@dataclass
class PopupPayload:
    alert_kind: str
    sender: str
    server: str
    timestamp: str
    text: str
    matched_triggers: List[str]


class _ToastCard:
    def __init__(
        self,
        parent: tk.Misc,
        payload: PopupPayload,
        dpi_scale: float,
        popup_scale: float,
        font_size: int,
        opacity: float,
        click_through: bool,
        on_close: Callable[["_ToastCard"], None],
    ) -> None:
        self.parent = parent
        self.payload = payload
        self.dpi_scale = dpi_scale
        self.popup_scale = max(0.75, min(1.50, popup_scale))
        self.font_size = max(8, min(16, int(font_size)))
        self.scale = dpi_scale * self.popup_scale
        self.on_close = on_close
        self.closed = False
        self._after_id: Optional[str] = None
        self._hwnd: Optional[int] = None

        # Base height floor; actual height grows dynamically if text wraps at large font sizes
        min_h = max(CARD_H * self.popup_scale, 42 + self.font_size * 3.5)

        self.w = max(1, int(round(CARD_W * self.scale)))
        self.h = max(1, int(round(min_h * dpi_scale)))

        self.win = tk.Toplevel(parent)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.configure(bg=CHROMA_KEY)

        self.canvas = tk.Canvas(
            self.win,
            width=self.w,
            height=self.h,
            bg=CHROMA_KEY,
            highlightthickness=0,
            bd=0,
            cursor="hand2" if not click_through else "arrow",
        )
        self.canvas.pack(fill="both", expand=True)

        self._badge_geom = self._compute_badge_geom(payload.alert_kind)
        self._draw_contents(min_h=self.h)
        self.canvas.configure(width=self.w, height=self.h)
        self._bg_photo = self._build_card_bg(payload.alert_kind)
        bg_id = self.canvas.create_image(0, 0, anchor="nw", image=self._bg_photo)
        self.canvas.tag_lower(bg_id)

        if not click_through:
            self.canvas.bind("<Button-1>", lambda _e: self.dismiss())
            self.canvas.bind("<Button-3>", lambda _e: self.dismiss())

        self.win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(self.win.winfo_id())
        if not hwnd:
            hwnd = self.win.winfo_id()
        self._hwnd = int(hwnd)
        self._apply_win32_styles(opacity, click_through)

    def _s(self, px: float) -> int:
        return max(1, int(round(px * self.scale)))

    def _compute_badge_geom(self, alert_kind: str) -> Tuple[int, int, int, int]:
        label, _, _ = KIND_STYLE.get(alert_kind, KIND_STYLE["PM"])
        font_ratio = max(1.0, self.font_size / 9.0)
        x0 = self._s(16)
        y0 = self._s(10)
        base_bw = 34 if len(label) <= 3 else (74 if len(label) > 7 else 58)
        bw = max(self._s(base_bw), int(round(base_bw * self.dpi_scale * font_ratio)))
        bh = max(self._s(20), int(round((self.font_size + 11) * self.dpi_scale)))
        return x0, y0, bw, bh

    def _build_card_bg(self, alert_kind: str) -> ImageTk.PhotoImage:
        _, accent, badge_bg = KIND_STYLE.get(alert_kind, KIND_STYLE["PM"])
        img = Image.new("RGB", (self.w, self.h), CHROMA_KEY)
        draw = ImageDraw.Draw(img)

        draw.rounded_rectangle(
            (0, 0, self.w - 1, self.h - 1),
            radius=self._s(12),
            fill=BG_CARD,
            outline=BORDER_CARD,
            width=1,
        )

        # Quiet 3px vertical channel stripe
        draw.rounded_rectangle(
            (self._s(6), self._s(10), self._s(9), self.h - self._s(10)),
            radius=self._s(2),
            fill=accent,
        )

        # Rounded badge pill drawn smoothly on PIL surface
        bx, by, bw, bh = self._badge_geom
        draw.rounded_rectangle(
            (bx, by, bx + bw, by + bh),
            radius=self._s(6),
            fill=badge_bg,
        )

        return ImageTk.PhotoImage(img)

    def _fit_text_to_width(self, item_id: int, raw: str, max_x2: int) -> None:
        text = raw
        while len(text) > 3:
            bb = self.canvas.bbox(item_id)
            if not bb or bb[2] <= max_x2:
                break
            trimmed = text[:-2].rstrip()
            if not trimmed:
                break
            text = trimmed + "…"
            self.canvas.itemconfigure(item_id, text=text)

    def _draw_contents(self, min_h: int) -> None:
        label, accent, _ = KIND_STYLE.get(self.payload.alert_kind, KIND_STYLE["PM"])
        bx, by, bw, bh = self._badge_geom

        meta_pt = max(7, self.font_size - 1)
        title_pt = self.font_size + 1
        body_pt = self.font_size

        self.canvas.create_text(
            bx + bw // 2,
            by + bh // 2,
            text=label,
            fill=accent,
            font=("Segoe UI", meta_pt, "bold"),
        )

        # Tabular timestamp right (measure first so title never overlaps it)
        ts_text = self.payload.timestamp or ""
        ts_id = self.canvas.create_text(
            self.w - self._s(12),
            by + bh // 2,
            anchor="e",
            text=ts_text,
            fill=TEXT_MUTED,
            font=("Consolas", meta_pt),
        )
        ts_bb = self.canvas.bbox(ts_id)
        max_title_x2 = (ts_bb[0] - self._s(8)) if ts_bb else (self.w - self._s(64))

        # Sender + server tag trimmed by actual pixel bounding box
        sender_text = self.payload.sender or "Система"
        title = f"{sender_text} · {self.payload.server}" if self.payload.server else sender_text
        title_id = self.canvas.create_text(
            bx + bw + self._s(8),
            by + bh // 2,
            anchor="w",
            text=title,
            fill=TEXT_PRIMARY,
            font=("Segoe UI", title_pt, "bold"),
        )
        self._fit_text_to_width(title_id, title, max_title_x2)

        # Message text (wrapped cleanly, card height expands to prevent overlap)
        msg = self.payload.text.strip() or "(пустое сообщение)"
        body_id = self.canvas.create_text(
            bx,
            by + bh + self._s(6),
            anchor="nw",
            width=max(40, self.w - bx - self._s(12)),
            text=msg[:140] + ("…" if len(msg) > 140 else ""),
            fill=TEXT_BODY,
            font=("Segoe UI", body_pt),
        )
        body_bb = self.canvas.bbox(body_id)
        body_bottom = body_bb[3] if body_bb else (by + bh + self._s(26))

        if self.payload.matched_triggers:
            trig_str = "Триггер: " + ", ".join(self.payload.matched_triggers[:3])
            trig_id = self.canvas.create_text(
                bx,
                body_bottom + self._s(6),
                anchor="nw",
                text=trig_str,
                fill=accent,
                font=("Segoe UI", meta_pt),
            )
            self._fit_text_to_width(trig_id, trig_str, self.w - self._s(12))
            trig_bb = self.canvas.bbox(trig_id)
            trig_h = (trig_bb[3] - trig_bb[1]) if trig_bb else self._s(16)
            self.h = max(min_h, body_bottom + self._s(6) + trig_h + self._s(10))
            self.canvas.coords(trig_id, bx, self.h - self._s(8))
            self.canvas.itemconfigure(trig_id, anchor="sw")
        else:
            self.h = max(min_h, body_bottom + self._s(10))

    def _apply_win32_styles(self, opacity: float, click_through: bool) -> None:
        if not self._hwnd:
            return
        try:
            ex = int(_GET_WINDOW_LONG(self._hwnd, win32con.GWL_EXSTYLE))
            ex |= (
                win32con.WS_EX_LAYERED
                | win32con.WS_EX_TOOLWINDOW
                | win32con.WS_EX_TOPMOST
                | win32con.WS_EX_NOACTIVATE
            )
            ex &= ~win32con.WS_EX_APPWINDOW
            if click_through:
                ex |= win32con.WS_EX_TRANSPARENT
            else:
                ex &= ~win32con.WS_EX_TRANSPARENT
            _SET_WINDOW_LONG(self._hwnd, win32con.GWL_EXSTYLE, ex)

            alpha_byte = max(90, min(255, int(round(255 * opacity))))
            _user32.SetLayeredWindowAttributes(
                self._hwnd,
                CHROMA_COLORREF,
                alpha_byte,
                LWA_COLORKEY | LWA_ALPHA,
            )
        except Exception:
            pass

    def show_at(self, x: int, y: int, duration_ms: int) -> None:
        if self.closed:
            return
        self.win.geometry(f"{self.w}x{self.h}+{x}+{y}")
        if self._hwnd:
            _user32.ShowWindow(self._hwnd, SW_SHOWNOACTIVATE)
            _user32.SetWindowPos(
                self._hwnd,
                HWND_TOPMOST,
                x,
                y,
                self.w,
                self.h,
                SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )
        else:
            self.win.deiconify()

        if self._after_id is None:
            self._after_id = self.win.after(duration_ms, self.dismiss)

    def move_to(self, x: int, y: int) -> None:
        if self.closed:
            return
        self.win.geometry(f"{self.w}x{self.h}+{x}+{y}")
        if self._hwnd:
            _user32.SetWindowPos(
                self._hwnd,
                HWND_TOPMOST,
                x,
                y,
                self.w,
                self.h,
                SWP_NOSIZE | SWP_NOACTIVATE,
            )

    def dismiss(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self._after_id is not None:
            try:
                self.win.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        try:
            self.win.destroy()
        except Exception:
            pass
        self.on_close(self)


class HudPopupManager:
    """Manages stacked no-focus HUD toast windows in a chosen screen corner."""

    def __init__(self, root: tk.Misc) -> None:
        self.root = root
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96.0)
        self.cards: List[_ToastCard] = []
        self._current_corner = "bottom-right"

    def show_alert(self, payload: PopupPayload, cfg: NotifierConfig) -> None:
        if not cfg.popup_enabled:
            return

        self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self._current_corner = cfg.popup_corner

        while len(self.cards) >= MAX_VISIBLE_CARDS:
            oldest = self.cards[0]
            oldest.dismiss()

        card = _ToastCard(
            parent=self.root,
            payload=payload,
            dpi_scale=self.scale,
            popup_scale=cfg.popup_scale,
            font_size=cfg.popup_font_size,
            opacity=cfg.popup_opacity,
            click_through=cfg.popup_click_through,
            on_close=self._on_card_closed,
        )
        self.cards.append(card)
        self._relayout(new_card=card, duration_ms=int(round(cfg.popup_duration_sec * 1000)))

    def _on_card_closed(self, card: _ToastCard) -> None:
        if card in self.cards:
            self.cards.remove(card)
        self._relayout()

    def _relayout(self, new_card: Optional[_ToastCard] = None, duration_ms: int = 6000) -> None:
        if not self.cards:
            return

        wl, wt, wr, wb = _get_work_area()
        margin = max(8, int(round(16 * self.scale)))
        gap = max(4, int(round(CARD_GAP * self.scale)))
        is_right = "right" in self._current_corner
        is_bottom = "bottom" in self._current_corner

        if is_bottom:
            # Older alerts stay anchored at the bottom; newer alerts stack upward above them
            cursor_bottom = wb - margin
            for card in self.cards:
                x = (wr - card.w - margin) if is_right else (wl + margin)
                y = max(wt + margin, cursor_bottom - card.h)
                cursor_bottom = y - gap
                if card is new_card:
                    card.show_at(x, y, duration_ms)
                else:
                    card.move_to(x, y)
        else:
            cursor_top = wt + margin
            for card in self.cards:
                x = (wr - card.w - margin) if is_right else (wl + margin)
                y = min(wb - margin - card.h, cursor_top)
                cursor_top = y + card.h + gap
                if card is new_card:
                    card.show_at(x, y, duration_ms)
                else:
                    card.move_to(x, y)

    def clear_all(self) -> None:
        for card in list(self.cards):
            card.dismiss()
