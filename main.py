"""McSkill Chat Trigger — Calm Graphite Desktop Control UI & Log Monitor."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

# Tcl/Tk bootstrap for Windows virtual environments before importing tkinter/customtkinter
if not getattr(sys, "frozen", False):
    _base_tcl = Path(sys.base_prefix) / "tcl"
    if (_base_tcl / "tcl8.6").is_dir():
        os.environ.setdefault("TCL_LIBRARY", str(_base_tcl / "tcl8.6"))
    if (_base_tcl / "tk8.6").is_dir():
        os.environ.setdefault("TK_LIBRARY", str(_base_tcl / "tk8.6"))

# Per-Monitor DPI awareness v2
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

if not getattr(sys, "frozen", False):
    _src_dir = Path(__file__).resolve().parent
    if str(_src_dir) not in sys.path:
        sys.path.insert(0, str(_src_dir))

import logging
import logging.handlers
import queue
import threading
import time
import tkinter as tk
from dataclasses import dataclass
from tkinter import filedialog
from typing import Callable, Dict, List, Optional, Tuple

import customtkinter as ctk
import win32api
import win32con
import win32event
import win32gui
import winerror
from PIL import Image, ImageDraw

from chat_parser import (
    ChatMessage,
    LogTailer,
    evaluate_alert,
    find_invalid_regex_triggers,
    parse_chat_line,
)
from config import (
    APP_DIR,
    APP_VERSION,
    CORNER_LABELS,
    LOG_PATH,
    NotifierConfig,
    SOUND_PRESETS,
    load_config,
    save_config,
)
from hud_popup import HudPopupManager, PopupPayload
from process_watcher import ProcessState, inspect_runtime, launch_mcskill
from rules_detector import WarpAdTracker, get_active_pack, load_initial_pack
from sound_player import compute_effective_volume, play_alert_sound, play_preset
from updater import (
    TriggersPackSyncResult,
    UpdateInfo,
    check_for_update,
    download_and_launch_updater,
    sync_triggers_pack,
)

MUTEX_NAME = "Local\\McSkillChatNotifierMutex"
WM_TRAY_CALLBACK = win32con.WM_USER + 20
WM_TRAY_RESTORE = win32con.WM_USER + 21
FLOOD_DEDUP_SEC = 12.0
PACK_SYNC_INTERVAL_MS = 30 * 60 * 1000

# Graphite neutral ramp (unslop)
CLR_SIDEBAR = "#0F0F10"
CLR_BG = "#141415"
CLR_CARD = "#19191B"
CLR_RAISED = "#232325"
CLR_HOVER = "#2B2B2E"
CLR_BORDER = "#27272A"
CLR_BORDER_STRONG = "#343438"

CLR_TEXT = "#EDEDED"
CLR_SEC = "#A1A1A6"
CLR_MUTED = "#71717A"

CLR_ACCENT = "#E5A93C"      # Warm amber (PM / primary accent)
CLR_MOD = "#60A5FA"         # Calm cobalt (Mod chat)
CLR_OK = "#4CC38A"          # Muted semantic green
CLR_ERR = "#E5484D"         # Muted semantic red

FONT_UI = "Segoe UI"
FONT_MONO = "Consolas"

log = logging.getLogger("mcskill_notifier")


def _setup_logging() -> None:
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    if any(isinstance(h, logging.handlers.RotatingFileHandler) for h in root_logger.handlers):
        return
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            str(LOG_PATH),
            maxBytes=512 * 1024,
            backupCount=2,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        root_logger.addHandler(handler)
    except Exception:
        pass


def _create_app_icon_ico(target_ico: Path, overwrite: bool = False) -> Optional[Path]:
    """Generate a flat graphite + amber 32x32 ICO file without neon glows."""
    try:
        if not overwrite and target_ico.is_file() and target_ico.stat().st_size > 0:
            return target_ico
        target_ico.parent.mkdir(parents=True, exist_ok=True)
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle((4, 4, 60, 60), radius=14, fill="#19191B", outline="#343438", width=3)
        draw.rounded_rectangle((15, 19, 49, 41), radius=7, fill="#EDEDED")
        draw.polygon([(22, 41), (18, 49), (30, 41)], fill="#EDEDED")
        draw.ellipse((41, 13, 53, 25), fill="#E5A93C", outline="#19191B", width=2)
        img.save(str(target_ico), format="ICO", sizes=[(16, 16), (32, 32), (48, 48)])
        return target_ico
    except Exception:
        return None


class StatusDot(tk.Canvas):
    """Crisp 6px live status indicator dot (replaces Unicode bullet chars)."""

    def __init__(self, master: tk.Misc, bg: str, color: str = CLR_MUTED, size: int = 8) -> None:
        super().__init__(
            master,
            width=size,
            height=size,
            bg=bg,
            highlightthickness=0,
            bd=0,
        )
        self._size = size
        self._oval = self.create_oval(1, 1, size - 1, size - 1, fill=color, outline="")

    def set_color(self, color: str) -> None:
        self.itemconfigure(self._oval, fill=color)


class Win32TrayController:
    """Native Win32 system tray icon running on a lightweight message thread."""

    def __init__(self, app: "McSkillNotifierApp", ico_path: Optional[Path]) -> None:
        self.app = app
        self.ico_path = ico_path
        self.active = False
        self._hwnd: Optional[int] = None
        self._hicon: int = 0
        self._owns_hicon = False
        self._msg_taskbar_created: int = 0
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()

    def start(self) -> bool:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)
        return self.active

    def _register_notify_icon(self, retries: int = 3) -> bool:
        if not self._hwnd or not self._hicon:
            return False
        nid = (
            self._hwnd,
            1,
            win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP,
            WM_TRAY_CALLBACK,
            self._hicon,
            "McSkill Chat Trigger",
        )
        last_exc: Optional[Exception] = None
        for attempt in range(max(1, retries)):
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
                self.active = True
                return True
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < retries:
                    time.sleep(0.35)
        self.active = False
        if last_exc is not None:
            log.info("Tray icon unavailable, using taskbar minimize: %s", last_exc)
        return False

    def _run(self) -> None:
        pump_needed = False
        try:
            self._msg_taskbar_created = win32gui.RegisterWindowMessage("TaskbarCreated")
            wc = win32gui.WNDCLASS()
            hinst = win32api.GetModuleHandle(None)
            wc.hInstance = hinst
            wc.lpszClassName = "McSkillNotifierTrayClass"
            wc.lpfnWndProc = self._wndproc
            try:
                atom = win32gui.RegisterClass(wc)
            except Exception:
                atom = wc.lpszClassName

            hwnd = win32gui.CreateWindow(
                atom,
                "McSkillNotifierTray",
                0,
                0,
                0,
                0,
                0,
                0,
                0,
                hinst,
                None,
            )
            self._hwnd = hwnd
            pump_needed = bool(hwnd)

            hicon = 0
            if self.ico_path and self.ico_path.is_file():
                try:
                    cx = win32api.GetSystemMetrics(win32con.SM_CXSMICON) or 16
                    cy = win32api.GetSystemMetrics(win32con.SM_CYSMICON) or 16
                    hicon = win32gui.LoadImage(
                        0,
                        str(self.ico_path),
                        win32con.IMAGE_ICON,
                        cx,
                        cy,
                        win32con.LR_LOADFROMFILE,
                    )
                    if hicon:
                        self._owns_hicon = True
                except Exception:
                    hicon = 0
            if not hicon:
                hicon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
                self._owns_hicon = False
            self._hicon = hicon

            self._register_notify_icon(retries=3)
        except Exception as exc:
            log.info("Tray controller init error: %s", exc)
            self.active = False
        finally:
            self._ready.set()

        if pump_needed:
            win32gui.PumpMessages()

    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if self._msg_taskbar_created and msg == self._msg_taskbar_created:
            self._register_notify_icon(retries=2)
            return 0
        if msg == WM_TRAY_RESTORE:
            self.app.post_ui(self.app.restore_from_tray)
            return 0
        if msg == WM_TRAY_CALLBACK:
            if lparam in (win32con.WM_LBUTTONDBLCLK, win32con.WM_LBUTTONUP):
                self.app.post_ui(self.app.restore_from_tray)
            elif lparam == win32con.WM_RBUTTONUP:
                self._show_menu(hwnd)
            return 0
        if msg == win32con.WM_COMMAND:
            cmd = win32api.LOWORD(wparam)
            if cmd == 1001:
                self.app.post_ui(self.app.restore_from_tray)
            elif cmd == 1002:
                self.app.post_ui(self.app.trigger_test_alert)
            elif cmd == 1003:
                self.app.post_ui(self.app.toggle_pause)
            elif cmd == 1004:
                self.app.post_ui(self.app.quit_app)
            return 0
        if msg == win32con.WM_DESTROY:
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _show_menu(self, hwnd: int) -> None:
        menu = win32gui.CreatePopupMenu()
        try:
            pause_label = "Возобновить мониторинг" if self.app.paused else "Пауза мониторинга"
            win32gui.AppendMenu(menu, win32con.MF_STRING, 1001, "Открыть окно")
            win32gui.AppendMenu(menu, win32con.MF_STRING, 1002, "Проверить оповещение")
            win32gui.AppendMenu(menu, win32con.MF_STRING, 1003, pause_label)
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
            win32gui.AppendMenu(menu, win32con.MF_STRING, 1004, "Выход")
            pos = win32gui.GetCursorPos()
            win32gui.SetForegroundWindow(hwnd)
            win32gui.TrackPopupMenu(
                menu,
                win32con.TPM_LEFTALIGN | win32con.TPM_BOTTOMALIGN,
                pos[0],
                pos[1],
                0,
                hwnd,
                None,
            )
            win32gui.PostMessage(hwnd, win32con.WM_NULL, 0, 0)
        finally:
            try:
                win32gui.DestroyMenu(menu)
            except Exception:
                pass

    def stop(self) -> None:
        if self.active and self._hwnd:
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self._hwnd, 1))
            except Exception:
                pass
            self.active = False
        if self._hwnd:
            try:
                win32gui.PostMessage(self._hwnd, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass
            self._hwnd = None
        if self._owns_hicon and self._hicon:
            try:
                win32gui.DestroyIcon(self._hicon)
            except Exception:
                pass
            self._hicon = 0
            self._owns_hicon = False


@dataclass
class HistoryEntry:
    timestamp: str
    kind: str       # "PM" | "MOD" | "TRIGGER" | "SYS"
    server: str
    sender: str
    text: str
    triggers: List[str]


class McSkillNotifierApp:
    def __init__(self) -> None:
        self.cfg: NotifierConfig = load_config()
        load_initial_pack()
        self.tailer = LogTailer()
        self.warp_tracker = WarpAdTracker()
        self.proc_state: Optional[ProcessState] = None
        self.paused = False
        self._closing = False
        self._saving_suppressed = False
        self._save_after_id: Optional[str] = None
        self._preview_after_id: Optional[str] = None
        self._pending_update: Optional[UpdateInfo] = None
        self._updating = False
        self._syncing_pack = False
        self._ui_queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._recent_alerts: Dict[Tuple[str, str, str], float] = {}
        self._history_has_placeholder = True

        self._history: List[HistoryEntry] = []
        self._history_filter = "Все"
        self._active_page = "journal"

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.root = ctk.CTk()
        self.root.title("McSkill Chat Trigger")
        sh = self.root.winfo_screenheight()
        init_h = min(700, max(620, sh - 60))
        self.root.geometry(f"980x{init_h}")
        self.root.minsize(900, 660)
        self.root.configure(fg_color=CLR_BG)

        self.ico_path = _create_app_icon_ico(APP_DIR / "app_icon.ico")
        if self.ico_path and self.ico_path.is_file():
            try:
                self.root.iconbitmap(str(self.ico_path))
            except Exception:
                pass

        self.hud = HudPopupManager(self.root)
        self.tray = Win32TrayController(self, self.ico_path)
        self.tray.start()

        self._preset_label_to_key: Dict[str, str] = {v: k for k, v in SOUND_PRESETS.items()}
        self._corner_label_to_key: Dict[str, str] = {v: k for k, v in CORNER_LABELS.items()}
        self._nav_buttons: Dict[str, ctk.CTkButton] = {}
        self._pages: Dict[str, ctk.CTkFrame] = {}

        self._build_shell()
        self._load_cfg_into_ui()
        self._select_page("journal")

        self.root.protocol("WM_DELETE_WINDOW", self._on_close_requested)

        self._poll_processes(initial=True)
        self.root.after(120, self._tick_ui_queue)
        self.root.after(250, self._tick_tail)
        self.root.after(2500, self._tick_processes)
        if self.cfg.auto_update_triggers_pack:
            self.root.after(2500, lambda: self._start_pack_sync(silent=True))
        self.root.after(PACK_SYNC_INTERVAL_MS, self._tick_pack_sync)
        self.root.after(4000, lambda: self._start_update_check(silent=True))

    def post_ui(self, fn: Callable[[], None]) -> None:
        """Thread-safe handoff from background threads into Tk mainloop."""
        if not self._closing:
            self._ui_queue.put(fn)

    def _drain_ui_queue(self) -> None:
        while not self._closing:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception as exc:
                log.warning("UI callback error: %s", exc)

    def _tick_ui_queue(self) -> None:
        if self._closing:
            return
        self._drain_ui_queue()
        self.root.after(120, self._tick_ui_queue)

    # ------------------------------------------------------------------
    # Shell Layout (Left Navigation Rail + Main Content Workspace)
    # ------------------------------------------------------------------
    def _build_shell(self) -> None:
        self.root.grid_columnconfigure(0, weight=0, minsize=232)
        self.root.grid_columnconfigure(1, weight=0)
        self.root.grid_columnconfigure(2, weight=1)
        self.root.grid_rowconfigure(0, weight=1)

        # Left sidebar (#0F0F10)
        self.sidebar = ctk.CTkFrame(
            self.root,
            width=232,
            fg_color=CLR_SIDEBAR,
            corner_radius=0,
        )
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)

        # Hairline vertical separator
        ctk.CTkFrame(self.root, width=1, fg_color=CLR_BORDER, corner_radius=0).grid(
            row=0, column=1, sticky="ns"
        )

        # Main workspace (#141415)
        self.workspace = ctk.CTkFrame(self.root, fg_color=CLR_BG, corner_radius=0)
        self.workspace.grid(row=0, column=2, sticky="nsew")
        self.workspace.grid_columnconfigure(0, weight=1)
        self.workspace.grid_rowconfigure(0, weight=1)

        self._build_sidebar()
        self._build_pages()

    def _build_sidebar(self) -> None:
        # Wordmark
        brand = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        brand.pack(side="top", fill="x", padx=16, pady=(16, 12))

        ctk.CTkLabel(
            brand,
            text="McSkill Trigger",
            font=ctk.CTkFont(family=FONT_UI, size=16, weight="bold"),
            text_color=CLR_TEXT,
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            brand,
            text="Мониторинг ЛС и модер-чата",
            font=ctk.CTkFont(family=FONT_UI, size=12),
            text_color=CLR_MUTED,
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        # Nav items (36px height, 4px gap)
        nav_group = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        nav_group.pack(side="top", fill="x", padx=12)

        nav_items = [
            ("journal", "Обзор и журнал"),
            ("channels", "Каналы и триггеры"),
            ("sound", "Звук"),
            ("window", "Окно и система"),
        ]
        for key, label in nav_items:
            btn = ctk.CTkButton(
                nav_group,
                text=label,
                height=36,
                corner_radius=8,
                anchor="w",
                font=ctk.CTkFont(family=FONT_UI, size=13, weight="normal"),
                fg_color="transparent",
                hover_color=CLR_RAISED,
                text_color=CLR_SEC,
                command=lambda k=key: self._select_page(k),
            )
            btn.pack(fill="x", pady=2)
            self._nav_buttons[key] = btn

        # Bottom controls packed with side="bottom" first so they are ALWAYS visible
        self.btn_exit_side = ctk.CTkButton(
            self.sidebar,
            text="Выход из программы",
            height=28,
            corner_radius=8,
            fg_color="transparent",
            hover_color=CLR_RAISED,
            text_color=CLR_MUTED,
            font=ctk.CTkFont(family=FONT_UI, size=12),
            command=self.quit_app,
        )
        self.btn_exit_side.pack(side="bottom", fill="x", padx=12, pady=(0, 10))

        self.btn_tray_hide = ctk.CTkButton(
            self.sidebar,
            text="Свернуть в трей",
            height=30,
            corner_radius=8,
            fg_color=CLR_RAISED,
            hover_color=CLR_HOVER,
            border_width=1,
            border_color=CLR_BORDER_STRONG,
            text_color=CLR_SEC,
            font=ctk.CTkFont(family=FONT_UI, size=12),
            command=self.hide_to_tray,
        )
        self.btn_tray_hide.pack(side="bottom", fill="x", padx=12, pady=(0, 6))

        # Runtime Status Footer Card in Sidebar
        rt_card = ctk.CTkFrame(
            self.sidebar,
            fg_color=CLR_CARD,
            corner_radius=10,
            border_width=1,
            border_color=CLR_BORDER,
        )
        rt_card.pack(side="bottom", fill="x", padx=12, pady=(8, 8))

        r1 = ctk.CTkFrame(rt_card, fg_color="transparent")
        r1.pack(fill="x", padx=12, pady=(8, 3))
        self.dot_launcher = StatusDot(r1, bg=CLR_CARD, color=CLR_MUTED)
        self.dot_launcher.pack(side="left", padx=(0, 8))
        self.lbl_launcher_side = ctk.CTkLabel(
            r1,
            text="Лаунчер: поиск",
            font=ctk.CTkFont(family=FONT_UI, size=12),
            text_color=CLR_SEC,
            anchor="w",
        )
        self.lbl_launcher_side.pack(side="left", fill="x", expand=True)

        r2 = ctk.CTkFrame(rt_card, fg_color="transparent")
        r2.pack(fill="x", padx=12, pady=3)
        self.dot_java = StatusDot(r2, bg=CLR_CARD, color=CLR_MUTED)
        self.dot_java.pack(side="left", padx=(0, 8))
        self.lbl_java_side = ctk.CTkLabel(
            r2,
            text="OpenJDK: ожидание",
            font=ctk.CTkFont(family=FONT_UI, size=12),
            text_color=CLR_SEC,
            anchor="w",
        )
        self.lbl_java_side.pack(side="left", fill="x", expand=True)

        self.lbl_client_side = ctk.CTkLabel(
            rt_card,
            text="Клиент не выбран",
            font=ctk.CTkFont(family=FONT_MONO, size=11),
            text_color=CLR_MUTED,
            anchor="w",
        )
        self.lbl_client_side.pack(fill="x", padx=12, pady=(2, 8))

        self.btn_launch = ctk.CTkButton(
            rt_card,
            text="Запустить McSkill",
            height=30,
            corner_radius=8,
            fg_color=CLR_RAISED,
            hover_color=CLR_HOVER,
            border_width=1,
            border_color=CLR_BORDER_STRONG,
            text_color=CLR_TEXT,
            font=ctk.CTkFont(family=FONT_UI, size=12),
            command=self._on_launch_mcskill,
        )
        self.btn_launch.pack(fill="x", padx=10, pady=(0, 8))

    def _select_page(self, key: str) -> None:
        self._active_page = key
        for k, btn in self._nav_buttons.items():
            if k == key:
                btn.configure(fg_color=CLR_RAISED, text_color=CLR_TEXT)
            else:
                btn.configure(fg_color="transparent", text_color=CLR_SEC)

        for k, page in self._pages.items():
            if k == key:
                page.grid(row=0, column=0, sticky="nsew")
            else:
                page.grid_forget()

        if key == "window":
            self.root.after(20, self._draw_monitor_preview)

    def _build_pages(self) -> None:
        self._pages["journal"] = self._build_journal_page()
        self._pages["channels"] = self._build_channels_page()
        self._pages["sound"] = self._build_sound_page()
        self._pages["window"] = self._build_window_page()

    # ------------------------------------------------------------------
    # Page 1: Обзор и журнал
    # ------------------------------------------------------------------
    def _build_journal_page(self) -> ctk.CTkFrame:
        page = ctk.CTkFrame(self.workspace, fg_color="transparent")

        # Top header bar (grid keeps action buttons at full width)
        top = ctk.CTkFrame(page, fg_color="transparent")
        top.pack(fill="x", padx=24, pady=(20, 16))
        top.grid_columnconfigure(0, weight=1)
        top.grid_columnconfigure(1, weight=0)

        title_col = ctk.CTkFrame(top, fg_color="transparent")
        title_col.grid(row=0, column=0, sticky="ew", padx=(0, 12))
        ctk.CTkLabel(
            title_col,
            text="Обзор и журнал",
            font=ctk.CTkFont(family=FONT_UI, size=22, weight="normal"),
            text_color=CLR_TEXT,
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            title_col,
            text="ЛС, модер-чат и ключевые слова в реальном времени",
            font=ctk.CTkFont(family=FONT_UI, size=13),
            text_color=CLR_MUTED,
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        actions = ctk.CTkFrame(top, fg_color="transparent")
        actions.grid(row=0, column=1, sticky="e")

        self.btn_pause = ctk.CTkButton(
            actions,
            text="Пауза",
            width=96,
            height=34,
            corner_radius=8,
            fg_color=CLR_RAISED,
            hover_color=CLR_HOVER,
            border_width=1,
            border_color=CLR_BORDER_STRONG,
            text_color=CLR_TEXT,
            font=ctk.CTkFont(family=FONT_UI, size=13),
            command=self.toggle_pause,
        )
        self.btn_pause.pack(side="left", padx=(0, 8))

        self.btn_test = ctk.CTkButton(
            actions,
            text="Проверить оповещение",
            width=182,
            height=34,
            corner_radius=8,
            fg_color=CLR_TEXT,
            hover_color="#D4D4D8",
            text_color=CLR_BG,
            font=ctk.CTkFont(family=FONT_UI, size=13, weight="bold"),
            command=self.trigger_test_alert,
        )
        self.btn_test.pack(side="left")

        # 3 compact equal-height stat cards
        stats = ctk.CTkFrame(page, fg_color="transparent")
        stats.pack(fill="x", padx=24, pady=(0, 16))
        stats.grid_columnconfigure(0, weight=1)
        stats.grid_columnconfigure(1, weight=1)
        stats.grid_columnconfigure(2, weight=1)

        # Stat 1: OpenJDK
        c1 = ctk.CTkFrame(stats, fg_color=CLR_CARD, corner_radius=12, border_width=1, border_color=CLR_BORDER)
        c1.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        ctk.CTkLabel(c1, text="Процесс игры", font=ctk.CTkFont(size=12), text_color=CLR_MUTED).pack(
            anchor="w", padx=16, pady=(12, 4)
        )
        s1_row = ctk.CTkFrame(c1, fg_color="transparent")
        s1_row.pack(fill="x", padx=16, pady=(0, 12))
        self.dot_stat_java = StatusDot(s1_row, bg=CLR_CARD, color=CLR_MUTED)
        self.dot_stat_java.pack(side="left", padx=(0, 8))
        self.lbl_stat_java = ctk.CTkLabel(
            s1_row,
            text="Ожидание OpenJDK",
            font=ctk.CTkFont(family=FONT_UI, size=14, weight="bold"),
            text_color=CLR_TEXT,
        )
        self.lbl_stat_java.pack(side="left")

        # Stat 2: Active Client & Nick
        c2 = ctk.CTkFrame(stats, fg_color=CLR_CARD, corner_radius=12, border_width=1, border_color=CLR_BORDER)
        c2.grid(row=0, column=1, sticky="nsew", padx=6)
        ctk.CTkLabel(c2, text="Клиент и игрок", font=ctk.CTkFont(size=12), text_color=CLR_MUTED).pack(
            anchor="w", padx=16, pady=(12, 4)
        )
        self.lbl_stat_client = ctk.CTkLabel(
            c2,
            text="—",
            font=ctk.CTkFont(family=FONT_MONO, size=14),
            text_color=CLR_TEXT,
        )
        self.lbl_stat_client.pack(anchor="w", padx=16, pady=(0, 12))

        # Stat 3: Triggers Count
        c3 = ctk.CTkFrame(stats, fg_color=CLR_CARD, corner_radius=12, border_width=1, border_color=CLR_BORDER)
        c3.grid(row=0, column=2, sticky="nsew", padx=(6, 0))
        ctk.CTkLabel(c3, text="Срабатываний за сессию", font=ctk.CTkFont(size=12), text_color=CLR_MUTED).pack(
            anchor="w", padx=16, pady=(12, 4)
        )
        self.lbl_stat_count = ctk.CTkLabel(
            c3,
            text="0",
            font=ctk.CTkFont(family=FONT_MONO, size=18),
            text_color=CLR_ACCENT,
        )
        self.lbl_stat_count.pack(anchor="w", padx=16, pady=(0, 12))

        # Live Log Card
        log_card = ctk.CTkFrame(
            page,
            fg_color=CLR_CARD,
            corner_radius=12,
            border_width=1,
            border_color=CLR_BORDER,
        )
        log_card.pack(fill="both", expand=True, padx=24, pady=(0, 20))

        bar = ctk.CTkFrame(log_card, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(14, 10))

        ctk.CTkLabel(
            bar,
            text="Лента сообщений",
            font=ctk.CTkFont(family=FONT_UI, size=14, weight="bold"),
            text_color=CLR_TEXT,
        ).pack(side="left")

        ctk.CTkButton(
            bar,
            text="Очистить",
            width=80,
            height=28,
            corner_radius=6,
            fg_color=CLR_RAISED,
            hover_color=CLR_HOVER,
            text_color=CLR_SEC,
            font=ctk.CTkFont(size=12),
            command=self._clear_history,
        ).pack(side="right")

        self.seg_hist_filter = ctk.CTkSegmentedButton(
            bar,
            values=["Все", "ЛС", "Модер", "Триггеры"],
            height=28,
            corner_radius=6,
            fg_color=CLR_BG,
            selected_color=CLR_RAISED,
            selected_hover_color=CLR_HOVER,
            unselected_color=CLR_BG,
            unselected_hover_color=CLR_RAISED,
            text_color=CLR_TEXT,
            command=self._on_history_filter_changed,
        )
        self.seg_hist_filter.set("Все")
        self.seg_hist_filter.pack(side="right", padx=(0, 10))

        self.txt_history = ctk.CTkTextbox(
            log_card,
            fg_color=CLR_BG,
            corner_radius=8,
            border_width=1,
            border_color=CLR_BORDER,
            text_color=CLR_TEXT,
            font=ctk.CTkFont(family=FONT_MONO, size=12),
            wrap="word",
        )
        self.txt_history.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        self._render_history_box()
        return page

    # ------------------------------------------------------------------
    # Page 2: Каналы и триггеры
    # ------------------------------------------------------------------
    def _build_channels_page(self) -> ctk.CTkFrame:
        page = ctk.CTkFrame(self.workspace, fg_color="transparent")

        top = ctk.CTkFrame(page, fg_color="transparent")
        top.pack(fill="x", padx=24, pady=(20, 12))
        ctk.CTkLabel(
            top,
            text="Каналы и триггеры",
            font=ctk.CTkFont(family=FONT_UI, size=22, weight="normal"),
            text_color=CLR_TEXT,
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            top,
            text="Настройте, какие каналы вызывают оповещение и по каким словам срабатывать",
            font=ctk.CTkFont(family=FONT_UI, size=13),
            text_color=CLR_MUTED,
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        body = ctk.CTkFrame(page, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=24, pady=(0, 20))

        # Card 1: Channels (grid rows for fast resize and exact column alignment)
        ch_card = ctk.CTkFrame(body, fg_color=CLR_CARD, corner_radius=12, border_width=1, border_color=CLR_BORDER)
        ch_card.pack(fill="x", pady=(0, 10))

        ctk.CTkLabel(
            ch_card,
            text="Отслеживаемые каналы",
            font=ctk.CTkFont(family=FONT_UI, size=14, weight="bold"),
            text_color=CLR_TEXT,
        ).pack(anchor="w", padx=16, pady=(10, 6))

        # Row 1: PM
        r_pm = ctk.CTkFrame(ch_card, fg_color=CLR_RAISED, corner_radius=8, height=44)
        r_pm.pack(fill="x", padx=16, pady=(0, 8))
        r_pm.grid_propagate(False)
        r_pm.grid_columnconfigure(1, weight=1)
        r_pm.grid_rowconfigure(0, weight=1)
        StatusDot(r_pm, bg=CLR_RAISED, color=CLR_ACCENT).grid(row=0, column=0, padx=(12, 10))
        ctk.CTkLabel(
            r_pm,
            text="Личные сообщения (ЛС)",
            font=ctk.CTkFont(family=FONT_UI, size=13),
            text_color=CLR_TEXT,
            anchor="w",
        ).grid(row=0, column=1, sticky="ew")
        self.var_pm_mode = ctk.StringVar(value="Все входящие")
        ctk.CTkSegmentedButton(
            r_pm,
            values=["Все входящие", "По триггерам"],
            height=28,
            corner_radius=6,
            fg_color=CLR_BG,
            selected_color=CLR_HOVER,
            unselected_color=CLR_BG,
            text_color=CLR_TEXT,
            variable=self.var_pm_mode,
            command=lambda _v: self._save_ui_to_cfg(),
        ).grid(row=0, column=2, padx=8)
        self.var_pm_enabled = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            r_pm,
            text="",
            width=44,
            progress_color=CLR_ACCENT,
            variable=self.var_pm_enabled,
            command=self._save_ui_to_cfg,
        ).grid(row=0, column=3, padx=(4, 12))

        # Row 2: Mod chat
        r_mod = ctk.CTkFrame(ch_card, fg_color=CLR_RAISED, corner_radius=8, height=44)
        r_mod.pack(fill="x", padx=16, pady=(0, 8))
        r_mod.grid_propagate(False)
        r_mod.grid_columnconfigure(1, weight=1)
        r_mod.grid_rowconfigure(0, weight=1)
        StatusDot(r_mod, bg=CLR_RAISED, color=CLR_MOD).grid(row=0, column=0, padx=(12, 10))
        ctk.CTkLabel(
            r_mod,
            text="Модер-чат",
            font=ctk.CTkFont(family=FONT_UI, size=13),
            text_color=CLR_TEXT,
            anchor="w",
        ).grid(row=0, column=1, sticky="ew")
        self.var_mod_mode = ctk.StringVar(value="Все входящие")
        ctk.CTkSegmentedButton(
            r_mod,
            values=["Все входящие", "По триггерам"],
            height=28,
            corner_radius=6,
            fg_color=CLR_BG,
            selected_color=CLR_HOVER,
            unselected_color=CLR_BG,
            text_color=CLR_TEXT,
            variable=self.var_mod_mode,
            command=lambda _v: self._save_ui_to_cfg(),
        ).grid(row=0, column=2, padx=8)
        self.var_mod_enabled = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            r_mod,
            text="",
            width=44,
            progress_color=CLR_MOD,
            variable=self.var_mod_enabled,
            command=self._save_ui_to_cfg,
        ).grid(row=0, column=3, padx=(4, 12))

        # Row 3: Global/Local
        r_gl = ctk.CTkFrame(ch_card, fg_color=CLR_RAISED, corner_radius=8, height=44)
        r_gl.pack(fill="x", padx=16, pady=(0, 12))
        r_gl.grid_propagate(False)
        r_gl.grid_columnconfigure(1, weight=1)
        r_gl.grid_rowconfigure(0, weight=1)
        StatusDot(r_gl, bg=CLR_RAISED, color=CLR_OK).grid(row=0, column=0, padx=(12, 10))
        ctk.CTkLabel(
            r_gl,
            text="Общий и локальный чат",
            font=ctk.CTkFont(family=FONT_UI, size=13),
            text_color=CLR_TEXT,
            anchor="w",
        ).grid(row=0, column=1, sticky="ew")
        ctk.CTkLabel(
            r_gl,
            text="Только по триггерам",
            font=ctk.CTkFont(size=12),
            text_color=CLR_MUTED,
        ).grid(row=0, column=2, padx=12)
        self.var_global_local = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            r_gl,
            text="",
            width=44,
            progress_color=CLR_OK,
            variable=self.var_global_local,
            command=self._save_ui_to_cfg,
        ).grid(row=0, column=3, padx=(4, 12))

        # Card 2: Trigger Words (interactive chips)
        trig_card = ctk.CTkFrame(body, fg_color=CLR_CARD, corner_radius=12, border_width=1, border_color=CLR_BORDER)
        trig_card.pack(fill="x", pady=(0, 10))

        th = ctk.CTkFrame(trig_card, fg_color="transparent")
        th.pack(fill="x", padx=16, pady=(10, 6))
        ctk.CTkLabel(
            th,
            text="Триггер-слова и фразы",
            font=ctk.CTkFont(family=FONT_UI, size=14, weight="bold"),
            text_color=CLR_TEXT,
        ).pack(side="left")
        self.var_use_regex = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            th,
            text="Regex",
            variable=self.var_use_regex,
            command=self._on_regex_toggled,
            width=70,
            corner_radius=6,
            fg_color=CLR_ACCENT,
            checkmark_color=CLR_BG,
        ).pack(side="right")

        add_row = ctk.CTkFrame(trig_card, fg_color="transparent")
        add_row.pack(fill="x", padx=16, pady=(0, 8))
        self.entry_add_trig = ctk.CTkEntry(
            add_row,
            height=34,
            corner_radius=8,
            fg_color=CLR_BG,
            border_color=CLR_BORDER_STRONG,
            placeholder_text="Введите слово или ник и нажмите Enter",
        )
        self.entry_add_trig.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.entry_add_trig.bind("<Return>", lambda _e: self._on_add_trigger())
        ctk.CTkButton(
            add_row,
            text="Добавить",
            width=100,
            height=34,
            corner_radius=8,
            fg_color=CLR_TEXT,
            hover_color="#D4D4D8",
            text_color=CLR_BG,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_add_trigger,
        ).pack(side="left")

        self.chips_container = ctk.CTkFrame(trig_card, fg_color=CLR_BG, corner_radius=8, border_width=1, border_color=CLR_BORDER)
        self.chips_container.pack(fill="x", padx=16, pady=(0, 10))

        # Card 3: Rules Detector & Filtering
        flt_card = ctk.CTkFrame(body, fg_color=CLR_CARD, corner_radius=12, border_width=1, border_color=CLR_BORDER)
        flt_card.pack(fill="x")

        ctk.CTkLabel(
            flt_card,
            text="Правила McSkill и фильтрация",
            font=ctk.CTkFont(family=FONT_UI, size=14, weight="bold"),
            text_color=CLR_TEXT,
        ).pack(anchor="w", padx=16, pady=(10, 6))

        self.var_mcskill_rules = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            flt_card,
            text="Детектор 4.2 и нарушений McSkill (мат, оскорбления, политика, реклама, читы, RMT)",
            progress_color=CLR_ACCENT,
            variable=self.var_mcskill_rules,
            command=self._save_ui_to_cfg,
        ).pack(anchor="w", padx=16, pady=(0, 6))

        rules_row = ctk.CTkFrame(flt_card, fg_color="transparent")
        rules_row.pack(fill="x", padx=16, pady=(0, 6))

        self.var_mcskill_caps = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            rules_row,
            text="Капс в чате (4.1)",
            progress_color=CLR_ACCENT,
            variable=self.var_mcskill_caps,
            command=self._save_ui_to_cfg,
        ).pack(side="left", padx=(0, 18))

        self.var_warp_ad = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            rules_row,
            text="Реклама варпов чаще 10 мин (4.4)",
            progress_color=CLR_ACCENT,
            variable=self.var_warp_ad,
            command=self._save_ui_to_cfg,
        ).pack(side="left")

        self.var_ignore_own = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            flt_card,
            text="Игнорировать собственные сообщения и исходящие ЛС («Вы -> ...»)",
            progress_color=CLR_OK,
            variable=self.var_ignore_own,
            command=self._save_ui_to_cfg,
        ).pack(anchor="w", padx=16, pady=(0, 8))

        nick_row = ctk.CTkFrame(flt_card, fg_color="transparent")
        nick_row.pack(fill="x", padx=16, pady=(0, 10))
        ctk.CTkLabel(nick_row, text="Ваш игровой ник:", width=140, anchor="w", text_color=CLR_SEC).pack(side="left")
        self.entry_nick = ctk.CTkEntry(
            nick_row,
            width=220,
            height=32,
            corner_radius=8,
            fg_color=CLR_BG,
            border_color=CLR_BORDER_STRONG,
            placeholder_text="Автоопределение из лога",
        )
        self.entry_nick.pack(side="left", padx=(8, 0))
        self.entry_nick.bind("<FocusOut>", lambda _e: self._save_ui_to_cfg())
        self.entry_nick.bind("<Return>", lambda _e: self._save_ui_to_cfg())

        return page

    # ------------------------------------------------------------------
    # Page 3: Звук (Acoustic Mixer)
    # ------------------------------------------------------------------
    def _build_sound_page(self) -> ctk.CTkFrame:
        page = ctk.CTkFrame(self.workspace, fg_color="transparent")

        top = ctk.CTkFrame(page, fg_color="transparent")
        top.pack(fill="x", padx=24, pady=(20, 12))
        ctk.CTkLabel(
            top,
            text="Звуковые оповещения",
            font=ctk.CTkFont(family=FONT_UI, size=22, weight="normal"),
            text_color=CLR_TEXT,
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            top,
            text="Мягкие акустические сигналы и точная регулировка громкости по каждому каналу",
            font=ctk.CTkFont(family=FONT_UI, size=13),
            text_color=CLR_MUTED,
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        body = ctk.CTkFrame(page, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=24, pady=(0, 20))

        # Master Volume & Cooldown Card
        master_card = ctk.CTkFrame(body, fg_color=CLR_CARD, corner_radius=12, border_width=1, border_color=CLR_BORDER)
        master_card.pack(fill="x", pady=(0, 12))

        mh = ctk.CTkFrame(master_card, fg_color="transparent")
        mh.pack(fill="x", padx=16, pady=(12, 8))
        ctk.CTkLabel(
            mh,
            text="Общая громкость",
            font=ctk.CTkFont(family=FONT_UI, size=14, weight="bold"),
            text_color=CLR_TEXT,
        ).pack(side="left")
        self.var_sound_enabled = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            mh,
            text="Звук включён",
            progress_color=CLR_ACCENT,
            variable=self.var_sound_enabled,
            command=self._save_ui_to_cfg,
        ).pack(side="right")

        mv_row = ctk.CTkFrame(master_card, fg_color="transparent")
        mv_row.pack(fill="x", padx=16, pady=(0, 8))
        ctk.CTkLabel(mv_row, text="Мастер-уровень", width=136, anchor="w", text_color=CLR_SEC).pack(side="left")
        self.lbl_volume_val = ctk.CTkLabel(
            mv_row, text="65%", width=48, anchor="e", font=ctk.CTkFont(family=FONT_MONO, size=13), text_color=CLR_TEXT
        )
        self.lbl_volume_val.pack(side="right")
        self.slider_volume = ctk.CTkSlider(
            mv_row,
            from_=0,
            to=100,
            number_of_steps=100,
            progress_color=CLR_ACCENT,
            button_color=CLR_TEXT,
            button_hover_color="#FFFFFF",
            command=self._on_master_volume_slide,
        )
        self.slider_volume.pack(side="left", fill="x", expand=True, padx=12)

        cd_row = ctk.CTkFrame(master_card, fg_color="transparent")
        cd_row.pack(fill="x", padx=16, pady=(0, 12))
        ctk.CTkLabel(cd_row, text="Антиспам-пауза", width=136, anchor="w", text_color=CLR_SEC).pack(side="left")
        self.lbl_cooldown_val = ctk.CTkLabel(
            cd_row, text="1.5 с", width=48, anchor="e", font=ctk.CTkFont(family=FONT_MONO, size=13), text_color=CLR_SEC
        )
        self.lbl_cooldown_val.pack(side="right")
        self.slider_cooldown = ctk.CTkSlider(
            cd_row,
            from_=0.0,
            to=10.0,
            number_of_steps=20,
            progress_color=CLR_MUTED,
            button_color=CLR_TEXT,
            button_hover_color="#FFFFFF",
            command=self._on_cooldown_slide,
        )
        self.slider_cooldown.pack(side="left", fill="x", expand=True, padx=12)

        # Per-channel Sound Mixer Card
        mix_card = ctk.CTkFrame(body, fg_color=CLR_CARD, corner_radius=12, border_width=1, border_color=CLR_BORDER)
        mix_card.pack(fill="x", pady=(0, 12))

        ctk.CTkLabel(
            mix_card,
            text="Сигналы по каналам",
            font=ctk.CTkFont(family=FONT_UI, size=14, weight="bold"),
            text_color=CLR_TEXT,
        ).pack(anchor="w", padx=16, pady=(12, 8))

        preset_labels = list(SOUND_PRESETS.values())

        # Row: PM Sound
        self.var_pm_sound = ctk.StringVar(value=SOUND_PRESETS["marimba_warm"])
        self.slider_pm_vol, self.lbl_pm_vol = self._build_sound_mixer_row(
            mix_card,
            label="Личные сообщения",
            dot_color=CLR_ACCENT,
            preset_var=self.var_pm_sound,
            preset_labels=preset_labels,
            channel_kind="PM",
            vol_cmd=self._on_pm_vol_slide,
        )

        # Row: Mod Chat Sound
        self.var_mod_sound = ctk.StringVar(value=SOUND_PRESETS["wood_tap"])
        self.slider_mod_vol, self.lbl_mod_vol = self._build_sound_mixer_row(
            mix_card,
            label="Модер-чат",
            dot_color=CLR_MOD,
            preset_var=self.var_mod_sound,
            preset_labels=preset_labels,
            channel_kind="MOD",
            vol_cmd=self._on_mod_vol_slide,
        )

        # Row: Trigger Sound
        self.var_trig_sound = ctk.StringVar(value=SOUND_PRESETS["velvet_chord"])
        self.slider_trig_vol, self.lbl_trig_vol = self._build_sound_mixer_row(
            mix_card,
            label="Триггер в чате",
            dot_color=CLR_OK,
            preset_var=self.var_trig_sound,
            preset_labels=preset_labels,
            channel_kind="TRIGGER",
            vol_cmd=self._on_trig_vol_slide,
            bottom_pad=14,
        )

        # Custom WAV Card
        wav_card = ctk.CTkFrame(body, fg_color=CLR_CARD, corner_radius=12, border_width=1, border_color=CLR_BORDER)
        wav_card.pack(fill="x")

        ctk.CTkLabel(
            wav_card,
            text="Пользовательский аудиофайл (.wav)",
            font=ctk.CTkFont(family=FONT_UI, size=14, weight="bold"),
            text_color=CLR_TEXT,
        ).pack(anchor="w", padx=16, pady=(12, 2))
        ctk.CTkLabel(
            wav_card,
            text="Используется при выборе «Свой .wav файл». Громкость масштабируется ползунками.",
            font=ctk.CTkFont(size=12),
            text_color=CLR_MUTED,
        ).pack(anchor="w", padx=16, pady=(0, 8))

        w_row = ctk.CTkFrame(wav_card, fg_color="transparent")
        w_row.pack(fill="x", padx=16, pady=(0, 12))
        self.entry_wav = ctk.CTkEntry(
            w_row,
            height=34,
            corner_radius=8,
            fg_color=CLR_BG,
            border_color=CLR_BORDER_STRONG,
            placeholder_text="Файл не выбран",
        )
        self.entry_wav.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ctk.CTkButton(
            w_row,
            text="Выбрать",
            width=96,
            height=34,
            corner_radius=8,
            fg_color=CLR_RAISED,
            hover_color=CLR_HOVER,
            border_width=1,
            border_color=CLR_BORDER_STRONG,
            text_color=CLR_TEXT,
            command=self._choose_wav,
        ).pack(side="left")

        return page

    def _build_sound_mixer_row(
        self,
        parent: ctk.CTkFrame,
        label: str,
        dot_color: str,
        preset_var: ctk.StringVar,
        preset_labels: List[str],
        channel_kind: str,
        vol_cmd,
        bottom_pad: int = 8,
    ) -> Tuple[ctk.CTkSlider, ctk.CTkLabel]:
        row = ctk.CTkFrame(parent, fg_color=CLR_RAISED, corner_radius=8, height=48)
        row.pack(fill="x", padx=16, pady=(0, bottom_pad))
        row.grid_propagate(False)
        row.grid_rowconfigure(0, weight=1)
        row.grid_columnconfigure(3, weight=1)

        StatusDot(row, bg=CLR_RAISED, color=dot_color).grid(row=0, column=0, padx=(12, 8))
        ctk.CTkLabel(
            row,
            text=label,
            width=128,
            anchor="w",
            font=ctk.CTkFont(family=FONT_UI, size=13),
            text_color=CLR_TEXT,
        ).grid(row=0, column=1, sticky="w")

        ctk.CTkOptionMenu(
            row,
            values=preset_labels,
            variable=preset_var,
            width=168,
            height=30,
            corner_radius=6,
            fg_color=CLR_BG,
            button_color=CLR_HOVER,
            button_hover_color=CLR_BORDER_STRONG,
            text_color=CLR_TEXT,
            command=lambda _v: self._save_ui_to_cfg(),
        ).grid(row=0, column=2, padx=(6, 10))

        slider = ctk.CTkSlider(
            row,
            width=80,
            from_=0,
            to=100,
            number_of_steps=100,
            progress_color=dot_color,
            button_color=CLR_TEXT,
            button_hover_color="#FFFFFF",
            command=vol_cmd,
        )
        slider.grid(row=0, column=3, sticky="ew", padx=(0, 6))

        lbl_pct = ctk.CTkLabel(
            row,
            text="75%",
            width=40,
            anchor="e",
            font=ctk.CTkFont(family=FONT_MONO, size=12),
            text_color=CLR_SEC,
        )
        lbl_pct.grid(row=0, column=4, padx=(0, 8))

        ctk.CTkButton(
            row,
            text="Тест",
            width=66,
            height=30,
            corner_radius=6,
            fg_color=CLR_BG,
            hover_color=CLR_HOVER,
            border_width=1,
            border_color=CLR_BORDER_STRONG,
            text_color=CLR_TEXT,
            font=ctk.CTkFont(size=12),
            command=lambda k=channel_kind: self._preview_channel_sound(k),
        ).grid(row=0, column=5, padx=(0, 10))

        return slider, lbl_pct

    # ------------------------------------------------------------------
    # Page 4: Окно и система (+ Live Screen Preview Moment)
    # ------------------------------------------------------------------
    def _build_window_page(self) -> ctk.CTkFrame:
        page = ctk.CTkFrame(self.workspace, fg_color="transparent")

        top = ctk.CTkFrame(page, fg_color="transparent")
        top.pack(fill="x", padx=24, pady=(20, 12))
        ctk.CTkLabel(
            top,
            text="Окно и система",
            font=ctk.CTkFont(family=FONT_UI, size=22, weight="normal"),
            text_color=CLR_TEXT,
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            top,
            text="Настройка всплывающего мини-окна поверх игры, трея и путей запуска",
            font=ctk.CTkFont(family=FONT_UI, size=13),
            text_color=CLR_MUTED,
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        body = ctk.CTkFrame(page, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=24, pady=(0, 20))
        body.grid_columnconfigure(0, weight=3)
        body.grid_columnconfigure(1, weight=2)
        body.grid_rowconfigure(0, weight=1)

        # Left column: direct frame (zero scroll-canvas resize overhead)
        left = ctk.CTkFrame(body, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))

        hud_card = ctk.CTkFrame(left, fg_color=CLR_CARD, corner_radius=12, border_width=1, border_color=CLR_BORDER)
        hud_card.pack(fill="x", pady=(0, 10))

        hh = ctk.CTkFrame(hud_card, fg_color="transparent")
        hh.pack(fill="x", padx=16, pady=(10, 6))
        ctk.CTkLabel(
            hh,
            text="Мини-окно поверх игры",
            font=ctk.CTkFont(family=FONT_UI, size=14, weight="bold"),
            text_color=CLR_TEXT,
        ).pack(side="left")
        self.var_popup_enabled = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            hh,
            text="Включено",
            progress_color=CLR_ACCENT,
            variable=self.var_popup_enabled,
            command=self._on_hud_setting_changed,
        ).pack(side="right")

        c_row = ctk.CTkFrame(hud_card, fg_color="transparent")
        c_row.pack(fill="x", padx=16, pady=(0, 6))
        ctk.CTkLabel(c_row, text="Позиция", width=116, anchor="w", text_color=CLR_SEC).pack(side="left")
        self.var_corner = ctk.StringVar(value=CORNER_LABELS["bottom-right"])
        ctk.CTkOptionMenu(
            c_row,
            values=list(CORNER_LABELS.values()),
            variable=self.var_corner,
            height=28,
            corner_radius=6,
            fg_color=CLR_BG,
            button_color=CLR_HOVER,
            text_color=CLR_TEXT,
            command=lambda _v: self._on_hud_setting_changed(),
        ).pack(side="left", fill="x", expand=True)

        d_row = ctk.CTkFrame(hud_card, fg_color="transparent")
        d_row.pack(fill="x", padx=16, pady=(0, 6))
        ctk.CTkLabel(d_row, text="Длительность", width=116, anchor="w", text_color=CLR_SEC).pack(side="left")
        self.lbl_dur_val = ctk.CTkLabel(
            d_row, text="6.0 с", width=46, anchor="e", font=ctk.CTkFont(family=FONT_MONO, size=12), text_color=CLR_SEC
        )
        self.lbl_dur_val.pack(side="right")
        self.slider_dur = ctk.CTkSlider(
            d_row,
            from_=2,
            to=15,
            number_of_steps=26,
            progress_color=CLR_ACCENT,
            button_color=CLR_TEXT,
            command=self._on_dur_slide,
        )
        self.slider_dur.pack(side="left", fill="x", expand=True, padx=8)

        o_row = ctk.CTkFrame(hud_card, fg_color="transparent")
        o_row.pack(fill="x", padx=16, pady=(0, 6))
        ctk.CTkLabel(o_row, text="Непрозрачность", width=116, anchor="w", text_color=CLR_SEC).pack(side="left")
        self.lbl_op_val = ctk.CTkLabel(
            o_row, text="94%", width=46, anchor="e", font=ctk.CTkFont(family=FONT_MONO, size=12), text_color=CLR_SEC
        )
        self.lbl_op_val.pack(side="right")
        self.slider_op = ctk.CTkSlider(
            o_row,
            from_=65,
            to=100,
            number_of_steps=35,
            progress_color=CLR_ACCENT,
            button_color=CLR_TEXT,
            command=self._on_op_slide,
        )
        self.slider_op.pack(side="left", fill="x", expand=True, padx=8)

        sc_row = ctk.CTkFrame(hud_card, fg_color="transparent")
        sc_row.pack(fill="x", padx=16, pady=(0, 6))
        ctk.CTkLabel(sc_row, text="Размер блока", width=116, anchor="w", text_color=CLR_SEC).pack(side="left")
        self.lbl_popup_scale_val = ctk.CTkLabel(
            sc_row, text="100%", width=46, anchor="e", font=ctk.CTkFont(family=FONT_MONO, size=12), text_color=CLR_SEC
        )
        self.lbl_popup_scale_val.pack(side="right")
        self.slider_popup_scale = ctk.CTkSlider(
            sc_row,
            from_=75,
            to=150,
            number_of_steps=15,
            progress_color=CLR_ACCENT,
            button_color=CLR_TEXT,
            command=self._on_popup_scale_slide,
        )
        self.slider_popup_scale.pack(side="left", fill="x", expand=True, padx=8)

        fn_row = ctk.CTkFrame(hud_card, fg_color="transparent")
        fn_row.pack(fill="x", padx=16, pady=(0, 6))
        ctk.CTkLabel(fn_row, text="Размер текста", width=116, anchor="w", text_color=CLR_SEC).pack(side="left")
        self.lbl_popup_font_val = ctk.CTkLabel(
            fn_row, text="9 pt", width=46, anchor="e", font=ctk.CTkFont(family=FONT_MONO, size=12), text_color=CLR_SEC
        )
        self.lbl_popup_font_val.pack(side="right")
        self.slider_popup_font = ctk.CTkSlider(
            fn_row,
            from_=8,
            to=16,
            number_of_steps=8,
            progress_color=CLR_ACCENT,
            button_color=CLR_TEXT,
            command=self._on_popup_font_slide,
        )
        self.slider_popup_font.pack(side="left", fill="x", expand=True, padx=8)

        self.var_click_through = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            hud_card,
            text="Пропускать клики мыши сквозь окно",
            progress_color=CLR_ACCENT,
            variable=self.var_click_through,
            command=self._save_ui_to_cfg,
        ).pack(anchor="w", padx=16, pady=(0, 10))

        # System & Paths Card
        sys_card = ctk.CTkFrame(left, fg_color=CLR_CARD, corner_radius=12, border_width=1, border_color=CLR_BORDER)
        sys_card.pack(fill="x")

        ctk.CTkLabel(
            sys_card,
            text="Система и файлы",
            font=ctk.CTkFont(family=FONT_UI, size=14, weight="bold"),
            text_color=CLR_TEXT,
        ).pack(anchor="w", padx=16, pady=(10, 6))

        self.var_only_java = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            sys_card,
            text="Мониторить только при запущенном OpenJDK",
            progress_color=CLR_OK,
            variable=self.var_only_java,
            command=self._save_ui_to_cfg,
        ).pack(anchor="w", padx=16, pady=(0, 4))

        self.var_min_tray = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            sys_card,
            text="Сворачивать в трей при закрытии окна",
            progress_color=CLR_OK,
            variable=self.var_min_tray,
            command=self._save_ui_to_cfg,
        ).pack(anchor="w", padx=16, pady=(0, 6))

        e_row = ctk.CTkFrame(sys_card, fg_color="transparent")
        e_row.pack(fill="x", padx=16, pady=(0, 4))
        e_row.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(e_row, text="McSkill.exe", width=84, anchor="w", text_color=CLR_SEC).grid(row=0, column=0, sticky="w")
        self.entry_exe = ctk.CTkEntry(
            e_row, height=28, corner_radius=8, fg_color=CLR_BG, border_color=CLR_BORDER_STRONG
        )
        self.entry_exe.grid(row=0, column=1, sticky="ew", padx=(8, 8))
        self.entry_exe.bind("<FocusOut>", lambda _e: self._save_ui_to_cfg())
        ctk.CTkButton(
            e_row,
            text="Обзор",
            width=68,
            height=28,
            corner_radius=8,
            fg_color=CLR_RAISED,
            hover_color=CLR_HOVER,
            border_width=1,
            border_color=CLR_BORDER_STRONG,
            text_color=CLR_TEXT,
            command=self._choose_exe,
        ).grid(row=0, column=2, sticky="e")

        cl_row = ctk.CTkFrame(sys_card, fg_color="transparent")
        cl_row.pack(fill="x", padx=16, pady=(0, 4))
        cl_row.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(cl_row, text="clients", width=84, anchor="w", text_color=CLR_SEC).grid(row=0, column=0, sticky="w")
        self.entry_clients = ctk.CTkEntry(
            cl_row,
            height=28,
            corner_radius=8,
            fg_color=CLR_BG,
            border_color=CLR_BORDER_STRONG,
            placeholder_text="Папка клиентов McSkill",
        )
        self.entry_clients.grid(row=0, column=1, sticky="ew", padx=(8, 8))
        self.entry_clients.bind("<FocusOut>", lambda _e: self._on_clients_dir_changed())
        self.entry_clients.bind("<Return>", lambda _e: self._on_clients_dir_changed())
        ctk.CTkButton(
            cl_row,
            text="Обзор",
            width=68,
            height=28,
            corner_radius=8,
            fg_color=CLR_RAISED,
            hover_color=CLR_HOVER,
            border_width=1,
            border_color=CLR_BORDER_STRONG,
            text_color=CLR_TEXT,
            command=self._choose_clients_dir,
        ).grid(row=0, column=2, sticky="e")

        l_row = ctk.CTkFrame(sys_card, fg_color="transparent")
        l_row.pack(fill="x", padx=16, pady=(0, 8))
        l_row.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(l_row, text="latest.log", width=84, anchor="w", text_color=CLR_SEC).grid(row=0, column=0, sticky="w")
        self.entry_custom_log = ctk.CTkEntry(
            l_row,
            height=28,
            corner_radius=8,
            fg_color=CLR_BG,
            border_color=CLR_BORDER_STRONG,
            placeholder_text="Автопоиск активного клиента",
        )
        self.entry_custom_log.grid(row=0, column=1, sticky="ew", padx=(8, 6))
        self.entry_custom_log.bind("<FocusOut>", lambda _e: self._save_ui_to_cfg())
        ctk.CTkButton(
            l_row,
            text="Авто",
            width=54,
            height=28,
            corner_radius=8,
            fg_color=CLR_RAISED,
            hover_color=CLR_HOVER,
            border_width=1,
            border_color=CLR_BORDER_STRONG,
            text_color=CLR_SEC,
            command=self._clear_custom_log,
        ).grid(row=0, column=2, padx=(0, 6))
        ctk.CTkButton(
            l_row,
            text="Обзор",
            width=68,
            height=28,
            corner_radius=8,
            fg_color=CLR_RAISED,
            hover_color=CLR_HOVER,
            border_width=1,
            border_color=CLR_BORDER_STRONG,
            text_color=CLR_TEXT,
            command=self._choose_log,
        ).grid(row=0, column=3, sticky="e")

        # Right column: Live HUD Screen Preview Stage
        right = ctk.CTkFrame(body, fg_color=CLR_CARD, corner_radius=12, border_width=1, border_color=CLR_BORDER)
        right.grid(row=0, column=1, sticky="nsew")

        ctk.CTkLabel(
            right,
            text="Предпросмотр на экране",
            font=ctk.CTkFont(family=FONT_UI, size=14, weight="bold"),
            text_color=CLR_TEXT,
        ).pack(anchor="w", padx=16, pady=(10, 2))
        ctk.CTkLabel(
            right,
            text="Показывает позицию и вид мини-окна поверх клиента",
            font=ctk.CTkFont(size=12),
            text_color=CLR_MUTED,
        ).pack(anchor="w", padx=16, pady=(0, 8))

        self.preview_canvas = tk.Canvas(
            right,
            bg="#0C0C0D",
            height=148,
            highlightthickness=1,
            highlightbackground=CLR_BORDER,
            bd=0,
        )
        self.preview_canvas.pack(fill="x", padx=16, pady=(0, 8))
        self.preview_canvas.bind("<Configure>", lambda _e: self._schedule_preview_draw())

        ctk.CTkButton(
            right,
            text="Показать на экране",
            height=32,
            corner_radius=8,
            fg_color=CLR_TEXT,
            hover_color="#D4D4D8",
            text_color=CLR_BG,
            font=ctk.CTkFont(family=FONT_UI, size=13, weight="bold"),
            command=self.trigger_test_alert,
        ).pack(fill="x", padx=16, pady=(0, 10))

        # Hairline divider + GitHub Updater block
        ctk.CTkFrame(right, height=1, fg_color=CLR_BORDER, corner_radius=0).pack(
            fill="x", padx=16, pady=(0, 8)
        )

        ctk.CTkLabel(
            right,
            text="Обновление с GitHub",
            font=ctk.CTkFont(family=FONT_UI, size=13, weight="bold"),
            text_color=CLR_TEXT,
        ).pack(anchor="w", padx=16, pady=(0, 2))

        self.lbl_update_status = ctk.CTkLabel(
            right,
            text=f"Версия {APP_VERSION} · актуальна",
            font=ctk.CTkFont(family=FONT_MONO, size=11),
            text_color=CLR_SEC,
            anchor="w",
        )
        self.lbl_update_status.pack(fill="x", padx=16, pady=(0, 6))

        self.btn_update_action = ctk.CTkButton(
            right,
            text="Проверить обновления",
            height=30,
            corner_radius=8,
            fg_color=CLR_RAISED,
            hover_color=CLR_HOVER,
            border_width=1,
            border_color=CLR_BORDER_STRONG,
            text_color=CLR_TEXT,
            font=ctk.CTkFont(family=FONT_UI, size=12),
            command=self._on_update_button_clicked,
        )
        self.btn_update_action.pack(fill="x", padx=16, pady=(0, 10))

        # Hairline divider + Auto-updating Triggers Pack block
        ctk.CTkFrame(right, height=1, fg_color=CLR_BORDER, corner_radius=0).pack(
            fill="x", padx=16, pady=(0, 8)
        )

        pack_hdr = ctk.CTkFrame(right, fg_color="transparent")
        pack_hdr.pack(fill="x", padx=16, pady=(0, 2))
        ctk.CTkLabel(
            pack_hdr,
            text="Пак триггеров",
            font=ctk.CTkFont(family=FONT_UI, size=13, weight="bold"),
            text_color=CLR_TEXT,
        ).pack(side="left")
        self.var_auto_pack = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            pack_hdr,
            text="Авто",
            width=44,
            progress_color=CLR_OK,
            variable=self.var_auto_pack,
            command=self._save_ui_to_cfg,
        ).pack(side="right")

        pack_now = get_active_pack()
        self.lbl_pack_status = ctk.CTkLabel(
            right,
            text=f"v{pack_now.version} · {pack_now.pattern_count} правил",
            font=ctk.CTkFont(family=FONT_MONO, size=11),
            text_color=CLR_SEC,
            anchor="w",
        )
        self.lbl_pack_status.pack(fill="x", padx=16, pady=(0, 6))

        self.btn_pack_update = ctk.CTkButton(
            right,
            text="Обновить пак триггеров",
            height=30,
            corner_radius=8,
            fg_color=CLR_RAISED,
            hover_color=CLR_HOVER,
            border_width=1,
            border_color=CLR_BORDER_STRONG,
            text_color=CLR_TEXT,
            font=ctk.CTkFont(family=FONT_UI, size=12),
            command=lambda: self._start_pack_sync(silent=False, force=True),
        )
        self.btn_pack_update.pack(fill="x", padx=16, pady=(0, 10))

        return page

    # ------------------------------------------------------------------
    # Dynamic UI Helpers (Chips, Preview, History)
    # ------------------------------------------------------------------
    def _render_trigger_chips(self) -> None:
        for child in self.chips_container.winfo_children():
            child.destroy()

        if not self.cfg.triggers:
            ctk.CTkLabel(
                self.chips_container,
                text="Триггеры не добавлены — добавьте слово или ник выше",
                font=ctk.CTkFont(size=12),
                text_color=CLR_MUTED,
            ).pack(anchor="w", padx=12, pady=12)
            return

        invalid_regex = set(find_invalid_regex_triggers(self.cfg.triggers)) if self.cfg.use_regex else set()

        # Pack chips into wrapping rows cleanly
        row_frame = ctk.CTkFrame(self.chips_container, fg_color="transparent")
        row_frame.pack(fill="x", padx=8, pady=8)

        col_used = 0
        max_chars_per_row = 54
        for idx, word in enumerate(self.cfg.triggers):
            est_len = len(word) + 5
            if col_used > 0 and col_used + est_len > max_chars_per_row:
                row_frame = ctk.CTkFrame(self.chips_container, fg_color="transparent")
                row_frame.pack(fill="x", padx=8, pady=(0, 8))
                col_used = 0

            is_bad = word in invalid_regex
            chip = ctk.CTkFrame(
                row_frame,
                fg_color=CLR_RAISED,
                corner_radius=6,
                border_width=1,
                border_color=CLR_ERR if is_bad else CLR_BORDER_STRONG,
            )
            chip.pack(side="left", padx=(0, 6))
            ctk.CTkLabel(
                chip,
                text=word,
                font=ctk.CTkFont(family=FONT_UI, size=12),
                text_color=CLR_TEXT,
            ).pack(side="left", padx=(8, 4), pady=3)
            ctk.CTkButton(
                chip,
                text="×",
                width=20,
                height=20,
                corner_radius=4,
                fg_color="transparent",
                hover_color=CLR_HOVER,
                text_color=CLR_MUTED,
                font=ctk.CTkFont(size=13),
                command=lambda w=word: self._remove_trigger_chip(w),
            ).pack(side="left", padx=(0, 4), pady=2)
            col_used += est_len

    def _on_regex_toggled(self) -> None:
        self._save_ui_to_cfg()
        self._render_trigger_chips()

    def _remove_trigger_chip(self, word: str) -> None:
        self.cfg.triggers = [t for t in self.cfg.triggers if t != word]
        save_config(self.cfg)
        self._render_trigger_chips()

    def _on_add_trigger(self) -> None:
        raw = self.entry_add_trig.get().strip()
        if not raw:
            return
        self.entry_add_trig.delete(0, "end")
        added = False
        for part in raw.split(","):
            w = part.strip()
            if w and w not in self.cfg.triggers:
                self.cfg.triggers.append(w)
                added = True
        if added:
            save_config(self.cfg)
            self._render_trigger_chips()

    def _schedule_preview_draw(self) -> None:
        if self._preview_after_id is not None:
            try:
                self.root.after_cancel(self._preview_after_id)
            except Exception:
                pass
        self._preview_after_id = self.root.after(70, self._draw_monitor_preview)

    def _draw_monitor_preview(self) -> None:
        self._preview_after_id = None
        c = self.preview_canvas
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 40 or h < 40:
            return
        c.delete("all")

        # Subtle simulated Minecraft viewport grid lines
        c.create_rectangle(10, 10, w - 10, h - 10, fill="#111113", outline=CLR_BORDER)
        c.create_text(
            w // 2,
            h // 2 - 4,
            text="Экран клиента",
            fill="#323236",
            font=(FONT_UI, 9),
        )

        # Taskbar hint at bottom
        c.create_rectangle(11, h - 22, w - 11, h - 11, fill="#18181B", outline="")

        if not self.var_popup_enabled.get():
            c.create_text(
                w // 2,
                h // 2 + 14,
                text="Мини-окно выключено",
                fill=CLR_MUTED,
                font=(FONT_UI, 8),
            )
            return

        corner = self._corner_label_to_key.get(self.var_corner.get(), "bottom-right")
        scale_factor = float(self.slider_popup_scale.get()) / 100.0 if hasattr(self, "slider_popup_scale") else 1.0
        card_w = min(int(w * 0.62), max(84, int(round(118 * scale_factor))))
        card_h = min(56, max(28, int(round(36 * scale_factor))))
        pad = 18
        gap = 5
        is_right = "right" in corner
        is_bottom = "bottom" in corner

        samples = [
            (CLR_ACCENT, "ЛС · andre28", "привет, зайди на s13"),
            (CLR_MOD, "Модер-чат · Alex", "проверь жалобу"),
        ]
        for idx, (stripe, title, body) in enumerate(samples):
            x0 = (w - pad - card_w) if is_right else pad
            if is_bottom:
                y0 = h - 26 - card_h - idx * (card_h + gap)
            else:
                y0 = pad + idx * (card_h + gap)

            c.create_rectangle(x0, y0, x0 + card_w, y0 + card_h, fill=CLR_CARD, outline=CLR_BORDER_STRONG)
            c.create_rectangle(x0 + 3, y0 + 4, x0 + 6, y0 + card_h - 4, fill=stripe, outline="")
            c.create_text(
                x0 + 11,
                y0 + max(10, int(card_h * 0.32)),
                anchor="w",
                text=title,
                fill=CLR_TEXT,
                font=(FONT_UI, 8, "bold"),
            )
            c.create_text(
                x0 + 11,
                y0 + max(22, int(card_h * 0.68)),
                anchor="w",
                text=body,
                fill=CLR_SEC,
                font=(FONT_UI, 7),
            )

    def _format_history_line(self, e: HistoryEntry) -> str:
        kind_label = {"PM": "ЛС     ", "MOD": "МОДЕР  ", "TRIGGER": "ТРИГГЕР", "SYS": "СИСТЕМА"}
        srv = f"[{e.server}] " if e.server else ""
        trig = f"  [триггер: {', '.join(e.triggers)}]" if e.triggers else ""
        tag = kind_label.get(e.kind, e.kind)
        sender = f"{e.sender}: " if e.sender else ""
        return f"{e.timestamp}  {tag}  {srv}{sender}{e.text}{trig}\n"

    def _matches_history_filter(self, e: HistoryEntry) -> bool:
        flt_map = {"ЛС": "PM", "Модер": "MOD", "Триггеры": "TRIGGER"}
        wanted = flt_map.get(self._history_filter)
        return wanted is None or e.kind == wanted

    def _on_history_filter_changed(self, value: str) -> None:
        self._history_filter = value
        self._render_history_box()

    def _append_history_entry(self, entry: HistoryEntry) -> None:
        trimmed = len(self._history) >= 300
        self._history.append(entry)
        if trimmed:
            self._history = self._history[-300:]
        count = sum(1 for e in self._history if e.kind != "SYS")
        self.lbl_stat_count.configure(text=str(count))

        if not self._matches_history_filter(entry):
            return

        if trimmed or self._history_has_placeholder:
            self._render_history_box()
            return

        at_bottom = True
        try:
            at_bottom = self.txt_history.yview()[1] >= 0.97
        except Exception:
            pass
        self.txt_history.configure(state="normal")
        self.txt_history.insert("end", self._format_history_line(entry))
        if at_bottom:
            self.txt_history.see("end")
        self.txt_history.configure(state="disabled")

    def _render_history_box(self) -> None:
        items = [e for e in self._history if self._matches_history_filter(e)]

        self.txt_history.configure(state="normal")
        self.txt_history.delete("1.0", "end")
        if not items:
            self._history_has_placeholder = True
            self.txt_history.insert(
                "end",
                "Событий пока нет. Мониторинг ожидает входящие ЛС, сообщения модер-чата или триггер-слова.\n"
                "Нажмите «Проверить оповещение», чтобы оценить звук и мини-окно.",
            )
        else:
            self._history_has_placeholder = False
            self.txt_history.insert("end", "".join(self._format_history_line(e) for e in items))
            self.txt_history.see("end")
        self.txt_history.configure(state="disabled")

    def _clear_history(self) -> None:
        self._history.clear()
        self.lbl_stat_count.configure(text="0")
        self._render_history_box()

    # ------------------------------------------------------------------
    # Config Sync & Callbacks
    # ------------------------------------------------------------------
    def _load_cfg_into_ui(self) -> None:
        self._saving_suppressed = True
        try:
            c = self.cfg
            self.var_pm_enabled.set(c.pm_enabled)
            self.var_pm_mode.set("Все входящие" if c.pm_mode == "all" else "По триггерам")

            self.var_mod_enabled.set(c.mod_enabled)
            self.var_mod_mode.set("Все входящие" if c.mod_mode == "all" else "По триггерам")

            self.var_global_local.set(c.global_local_triggers_enabled)
            self.var_mcskill_rules.set(c.mcskill_rules_enabled)
            self.var_mcskill_caps.set(c.mcskill_caps_enabled)
            self.var_warp_ad.set(c.warp_ad_enabled)
            self.var_ignore_own.set(c.ignore_own_messages)
            self.var_only_java.set(c.only_when_java_running)
            self.var_use_regex.set(c.use_regex)

            self.entry_nick.delete(0, "end")
            if c.player_nick:
                self.entry_nick.insert(0, c.player_nick)
            self._render_trigger_chips()

            self.var_sound_enabled.set(c.sound_enabled)
            self.slider_volume.set(c.sound_volume)
            self.lbl_volume_val.configure(text=f"{c.sound_volume}%")

            self.slider_cooldown.set(c.sound_cooldown_sec)
            self.lbl_cooldown_val.configure(text=f"{c.sound_cooldown_sec:.1f} с")

            self.var_pm_sound.set(SOUND_PRESETS.get(c.pm_sound_preset, SOUND_PRESETS["marimba_warm"]))
            self.slider_pm_vol.set(c.pm_volume)
            self.lbl_pm_vol.configure(text=f"{c.pm_volume}%")

            self.var_mod_sound.set(SOUND_PRESETS.get(c.mod_sound_preset, SOUND_PRESETS["wood_tap"]))
            self.slider_mod_vol.set(c.mod_volume)
            self.lbl_mod_vol.configure(text=f"{c.mod_volume}%")

            self.var_trig_sound.set(SOUND_PRESETS.get(c.trigger_sound_preset, SOUND_PRESETS["velvet_chord"]))
            self.slider_trig_vol.set(c.trigger_volume)
            self.lbl_trig_vol.configure(text=f"{c.trigger_volume}%")

            self.entry_wav.delete(0, "end")
            if c.custom_wav_path:
                self.entry_wav.insert(0, c.custom_wav_path)

            self.var_popup_enabled.set(c.popup_enabled)
            self.var_corner.set(CORNER_LABELS.get(c.popup_corner, CORNER_LABELS["bottom-right"]))
            self.slider_dur.set(c.popup_duration_sec)
            self.lbl_dur_val.configure(text=f"{c.popup_duration_sec:.1f} с")
            op_pct = int(round(c.popup_opacity * 100))
            self.slider_op.set(op_pct)
            self.lbl_op_val.configure(text=f"{op_pct}%")
            sc_pct = int(round(c.popup_scale * 100))
            self.slider_popup_scale.set(sc_pct)
            self.lbl_popup_scale_val.configure(text=f"{sc_pct}%")
            self.slider_popup_font.set(c.popup_font_size)
            self.lbl_popup_font_val.configure(text=f"{c.popup_font_size} pt")
            self.var_click_through.set(c.popup_click_through)
            self.var_min_tray.set(c.minimize_to_tray)
            self.var_auto_pack.set(c.auto_update_triggers_pack)
            self._refresh_pack_status_label()

            self.entry_exe.delete(0, "end")
            self.entry_exe.insert(0, c.mcskill_exe_path)
            self.entry_clients.delete(0, "end")
            self.entry_clients.insert(0, c.clients_dir)
            self.entry_custom_log.delete(0, "end")
            if c.custom_log_path:
                self.entry_custom_log.insert(0, c.custom_log_path)
        finally:
            self._saving_suppressed = False

    def _save_ui_to_cfg(self, immediate: bool = False) -> None:
        if self._saving_suppressed:
            return
        c = self.cfg
        c.pm_enabled = bool(self.var_pm_enabled.get())
        c.pm_mode = "all" if self.var_pm_mode.get() == "Все входящие" else "triggers"

        c.mod_enabled = bool(self.var_mod_enabled.get())
        c.mod_mode = "all" if self.var_mod_mode.get() == "Все входящие" else "triggers"

        c.global_local_triggers_enabled = bool(self.var_global_local.get())
        c.mcskill_rules_enabled = bool(self.var_mcskill_rules.get())
        c.mcskill_caps_enabled = bool(self.var_mcskill_caps.get())
        c.warp_ad_enabled = bool(self.var_warp_ad.get())
        c.ignore_own_messages = bool(self.var_ignore_own.get())
        c.only_when_java_running = bool(self.var_only_java.get())
        c.use_regex = bool(self.var_use_regex.get())
        c.player_nick = self.entry_nick.get().strip()

        c.sound_enabled = bool(self.var_sound_enabled.get())
        c.sound_volume = int(round(self.slider_volume.get()))
        c.pm_volume = int(round(self.slider_pm_vol.get()))
        c.mod_volume = int(round(self.slider_mod_vol.get()))
        c.trigger_volume = int(round(self.slider_trig_vol.get()))
        c.sound_cooldown_sec = round(float(self.slider_cooldown.get()), 1)

        c.pm_sound_preset = self._preset_label_to_key.get(self.var_pm_sound.get(), "marimba_warm")
        c.mod_sound_preset = self._preset_label_to_key.get(self.var_mod_sound.get(), "wood_tap")
        c.trigger_sound_preset = self._preset_label_to_key.get(self.var_trig_sound.get(), "velvet_chord")
        c.custom_wav_path = self.entry_wav.get().strip()

        c.popup_enabled = bool(self.var_popup_enabled.get())
        c.popup_corner = self._corner_label_to_key.get(self.var_corner.get(), "bottom-right")
        c.popup_duration_sec = round(float(self.slider_dur.get()), 1)
        c.popup_opacity = round(float(self.slider_op.get()) / 100.0, 2)
        c.popup_scale = round(float(self.slider_popup_scale.get()) / 100.0, 2)
        c.popup_font_size = int(round(self.slider_popup_font.get()))
        c.popup_click_through = bool(self.var_click_through.get())
        c.minimize_to_tray = bool(self.var_min_tray.get())
        c.auto_update_triggers_pack = bool(self.var_auto_pack.get())

        c.mcskill_exe_path = self.entry_exe.get().strip()
        c.clients_dir = self.entry_clients.get().strip() or c.clients_dir
        c.custom_log_path = self.entry_custom_log.get().strip()

        if immediate:
            if self._save_after_id is not None:
                try:
                    self.root.after_cancel(self._save_after_id)
                except Exception:
                    pass
                self._save_after_id = None
            save_config(c)
        else:
            if self._save_after_id is not None:
                try:
                    self.root.after_cancel(self._save_after_id)
                except Exception:
                    pass
            self._save_after_id = self.root.after(250, self._flush_save)

    def _flush_save(self) -> None:
        self._save_after_id = None
        save_config(self.cfg)

    def _on_master_volume_slide(self, value: float) -> None:
        self.lbl_volume_val.configure(text=f"{int(round(value))}%")
        self._save_ui_to_cfg()

    def _on_cooldown_slide(self, value: float) -> None:
        self.lbl_cooldown_val.configure(text=f"{value:.1f} с")
        self._save_ui_to_cfg()

    def _on_pm_vol_slide(self, value: float) -> None:
        self.lbl_pm_vol.configure(text=f"{int(round(value))}%")
        self._save_ui_to_cfg()

    def _on_mod_vol_slide(self, value: float) -> None:
        self.lbl_mod_vol.configure(text=f"{int(round(value))}%")
        self._save_ui_to_cfg()

    def _on_trig_vol_slide(self, value: float) -> None:
        self.lbl_trig_vol.configure(text=f"{int(round(value))}%")
        self._save_ui_to_cfg()

    def _on_dur_slide(self, value: float) -> None:
        self.lbl_dur_val.configure(text=f"{value:.1f} с")
        self._save_ui_to_cfg()

    def _on_op_slide(self, value: float) -> None:
        self.lbl_op_val.configure(text=f"{int(round(value))}%")
        self._save_ui_to_cfg()

    def _on_popup_scale_slide(self, value: float) -> None:
        self.lbl_popup_scale_val.configure(text=f"{int(round(value))}%")
        self._save_ui_to_cfg()
        self._schedule_preview_draw()

    def _on_popup_font_slide(self, value: float) -> None:
        self.lbl_popup_font_val.configure(text=f"{int(round(value))} pt")
        self._save_ui_to_cfg()

    def _on_hud_setting_changed(self) -> None:
        self._save_ui_to_cfg()
        self._draw_monitor_preview()

    # ------------------------------------------------------------------
    # GitHub Updater
    # ------------------------------------------------------------------
    def _on_update_button_clicked(self) -> None:
        if self._updating:
            return
        if self._pending_update and self._pending_update.has_update:
            self._start_update_install(self._pending_update)
        else:
            self._start_update_check(silent=False)

    def _start_update_check(self, silent: bool = False) -> None:
        if self._closing or self._updating:
            return
        if not silent:
            self.lbl_update_status.configure(text="Проверка GitHub…", text_color=CLR_SEC)
            self.btn_update_action.configure(state="disabled")

        def _worker() -> None:
            info = check_for_update(APP_VERSION)
            if not self._closing:
                self.post_ui(lambda: self._on_update_checked(info, silent))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_checked(self, info: UpdateInfo, silent: bool) -> None:
        if self._closing or self._updating:
            return
        self.btn_update_action.configure(state="normal")
        if info.error:
            if not silent:
                self.lbl_update_status.configure(
                    text=f"Версия {APP_VERSION} · ошибка сети",
                    text_color=CLR_ERR,
                )
            return

        if info.has_update:
            self._pending_update = info
            self.lbl_update_status.configure(
                text=f"Доступна v{info.latest_version} (текущая {info.current_version})",
                text_color=CLR_ACCENT,
            )
            self.btn_update_action.configure(
                text=f"Установить v{info.latest_version}",
                fg_color=CLR_TEXT,
                hover_color="#D4D4D8",
                text_color=CLR_BG,
            )
            self._append_history_entry(
                HistoryEntry(
                    timestamp=time.strftime("%H:%M:%S"),
                    kind="SYS",
                    server="",
                    sender="",
                    text=f"Доступно обновление v{info.latest_version} на GitHub (вкладка «Окно и система»)",
                    triggers=[],
                )
            )
        else:
            self._pending_update = None
            if not silent:
                self.lbl_update_status.configure(
                    text=f"Версия {APP_VERSION} · установлена последняя",
                    text_color=CLR_OK,
                )

    def _start_update_install(self, info: UpdateInfo) -> None:
        if self._updating or not info.download_url:
            return
        self._save_ui_to_cfg(immediate=True)
        self._updating = True
        self.btn_update_action.configure(state="disabled", text="Загрузка…")
        self.lbl_update_status.configure(text="Скачивание с GitHub… 0%", text_color=CLR_SEC)

        def _progress(pct: int) -> None:
            if not self._closing:
                self.post_ui(
                    lambda p=pct: self.lbl_update_status.configure(
                        text=f"Скачивание с GitHub… {p}%"
                    )
                )

        def _worker() -> None:
            try:
                download_and_launch_updater(info.download_url, progress_cb=_progress)
                if not self._closing:
                    self.post_ui(self.quit_app)
            except Exception as exc:
                if not self._closing:
                    self.post_ui(lambda err=str(exc): self._on_update_failed(err))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_failed(self, err: str) -> None:
        self._updating = False
        self.btn_update_action.configure(state="normal", text="Повторить обновление")
        self.lbl_update_status.configure(text=f"Ошибка: {err[:42]}", text_color=CLR_ERR)

    # ------------------------------------------------------------------
    # Remote Triggers Pack Sync (Hot-Reload without App Restart)
    # ------------------------------------------------------------------
    def _refresh_pack_status_label(self, suffix: str = "", color: str = CLR_SEC) -> None:
        pack = get_active_pack()
        base = f"v{pack.version} · {pack.pattern_count} правил"
        text = f"{base} · {suffix}" if suffix else base
        self.lbl_pack_status.configure(text=text, text_color=color)

    def _tick_pack_sync(self) -> None:
        if self._closing:
            return
        if self.cfg.auto_update_triggers_pack:
            self._start_pack_sync(silent=True)
        self.root.after(PACK_SYNC_INTERVAL_MS, self._tick_pack_sync)

    def _start_pack_sync(self, silent: bool = False, force: bool = False) -> None:
        if self._closing or self._syncing_pack:
            return
        self._syncing_pack = True
        if not silent:
            self.lbl_pack_status.configure(text="Загрузка с GitHub…", text_color=CLR_SEC)
            self.btn_pack_update.configure(state="disabled")

        pack_url = self.cfg.triggers_pack_url

        def _worker() -> None:
            res = sync_triggers_pack(url=pack_url, force=force)
            if not self._closing:
                self.post_ui(lambda: self._on_pack_synced(res, silent))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_pack_synced(self, res: TriggersPackSyncResult, silent: bool) -> None:
        self._syncing_pack = False
        if self._closing:
            return
        self.btn_pack_update.configure(state="normal")
        if res.error:
            log.warning("Triggers pack sync failed: %s", res.error)
            if not silent:
                self._refresh_pack_status_label(suffix="ошибка сети", color=CLR_ERR)
            return

        if res.updated:
            self._refresh_pack_status_label(suffix="обновлён", color=CLR_OK)
            self._append_history_entry(
                HistoryEntry(
                    timestamp=time.strftime("%H:%M:%S"),
                    kind="SYS",
                    server="",
                    sender="",
                    text=(
                        f"Пак триггеров обновлён с GitHub: v{res.version} "
                        f"({res.rule_count} категорий, {res.pattern_count} правил)"
                    ),
                    triggers=[],
                )
            )
        elif not silent:
            self._refresh_pack_status_label(suffix="актуален", color=CLR_OK)

    def _choose_wav(self) -> None:
        path = filedialog.askopenfilename(
            title="Выберите звуковой файл (.wav)",
            filetypes=[("WAV Audio", "*.wav"), ("Все файлы", "*.*")],
        )
        if path:
            self.entry_wav.delete(0, "end")
            self.entry_wav.insert(0, path)
            self._save_ui_to_cfg()

    def _choose_exe(self) -> None:
        path = filedialog.askopenfilename(
            title="Выберите McSkill.exe",
            filetypes=[("McSkill Launcher", "*.exe"), ("Все файлы", "*.*")],
        )
        if path:
            self.entry_exe.delete(0, "end")
            self.entry_exe.insert(0, path)
            self._save_ui_to_cfg()

    def _choose_clients_dir(self) -> None:
        chosen = filedialog.askdirectory(
            initialdir=self.entry_clients.get().strip() or None,
            title="Выберите папку клиентов (clients)",
        )
        if chosen:
            self.entry_clients.delete(0, "end")
            self.entry_clients.insert(0, chosen)
            self._on_clients_dir_changed()

    def _on_clients_dir_changed(self) -> None:
        self._save_ui_to_cfg()
        self._poll_processes(initial=True)

    def _clear_custom_log(self) -> None:
        self.entry_custom_log.delete(0, "end")
        self._save_ui_to_cfg()
        self._poll_processes(initial=True)

    def _choose_log(self) -> None:
        path = filedialog.askopenfilename(
            title="Выберите latest.log",
            filetypes=[("Minecraft Log", "*.log"), ("Все файлы", "*.*")],
        )
        if path:
            self.entry_custom_log.delete(0, "end")
            self.entry_custom_log.insert(0, path)
            self._save_ui_to_cfg()
            self._poll_processes(initial=True)

    def _preview_channel_sound(self, channel_kind: str) -> None:
        self._save_ui_to_cfg()
        if channel_kind == "MOD":
            preset, ch_vol = self.cfg.mod_sound_preset, self.cfg.mod_volume
        elif channel_kind == "TRIGGER":
            preset, ch_vol = self.cfg.trigger_sound_preset, self.cfg.trigger_volume
        else:
            preset, ch_vol = self.cfg.pm_sound_preset, self.cfg.pm_volume

        eff = compute_effective_volume(self.cfg.sound_volume, ch_vol)
        play_preset(preset, eff, self.cfg.custom_wav_path)

    def _on_launch_mcskill(self) -> None:
        self._save_ui_to_cfg()
        ok, msg = launch_mcskill(self.cfg.mcskill_exe_path)
        self._append_history_entry(
            HistoryEntry(
                timestamp=time.strftime("%H:%M:%S"),
                kind="SYS",
                server="",
                sender="",
                text=msg,
                triggers=[],
            )
        )
        if not ok:
            self.dot_launcher.set_color(CLR_ERR)
            self.lbl_launcher_side.configure(text=msg, text_color=CLR_ERR)

    def trigger_test_alert(self) -> None:
        self._save_ui_to_cfg()
        now_str = time.strftime("%H:%M:%S")
        test_pm = PopupPayload(
            alert_kind="PM",
            sender="andre28",
            server="s13",
            timestamp=now_str,
            text="Тестовое входящее ЛС — звук мягкой маримбы и мини-окно.",
            matched_triggers=[],
        )
        play_alert_sound("PM", self.cfg, force=True)
        self.hud.show_alert(test_pm, self.cfg)
        self._append_history_entry(
            HistoryEntry(
                timestamp=now_str,
                kind="PM",
                server="s13",
                sender="andre28",
                text=test_pm.text,
                triggers=["Тест"],
            )
        )

    def toggle_pause(self) -> None:
        self.paused = not self.paused
        if self.paused:
            self.btn_pause.configure(text="Возобновить", text_color=CLR_ACCENT)
        else:
            self.btn_pause.configure(text="Пауза", text_color=CLR_TEXT)

    # ------------------------------------------------------------------
    # Background Poll & Log Tailing
    # ------------------------------------------------------------------
    def _poll_processes(self, initial: bool = False) -> None:
        state = inspect_runtime(self.cfg.clients_dir, self.cfg.custom_log_path)
        self.proc_state = state

        if state.launcher_running:
            self.dot_launcher.set_color(CLR_OK)
            self.lbl_launcher_side.configure(text="Лаунчер: активен", text_color=CLR_TEXT)
        else:
            self.dot_launcher.set_color(CLR_MUTED)
            self.lbl_launcher_side.configure(text="Лаунчер: не запущен", text_color=CLR_MUTED)

        if state.java_running:
            pid = state.java_pids[0] if state.java_pids else ""
            self.dot_java.set_color(CLR_OK)
            self.dot_stat_java.set_color(CLR_OK)
            self.lbl_java_side.configure(text=f"OpenJDK: PID {pid}", text_color=CLR_TEXT)
            self.lbl_stat_java.configure(text=f"Активен · {pid}", text_color=CLR_TEXT)
        else:
            self.dot_java.set_color(CLR_ACCENT)
            self.dot_stat_java.set_color(CLR_ACCENT)
            self.lbl_java_side.configure(text="OpenJDK: ожидание", text_color=CLR_SEC)
            self.lbl_stat_java.configure(text="Ожидание OpenJDK", text_color=CLR_SEC)

        nick = self.cfg.player_nick or state.detected_nick or "—"
        client = state.client_name or "не найден"
        self.lbl_client_side.configure(text=f"{client} · {nick}")
        self.lbl_stat_client.configure(text=f"{client} · {nick}")

        if state.active_log_path:
            if self.tailer.current_path != state.active_log_path:
                self.tailer.attach(state.active_log_path, from_end=True)
                if not initial:
                    self._append_history_entry(
                        HistoryEntry(
                            timestamp=time.strftime("%H:%M:%S"),
                            kind="SYS",
                            server="",
                            sender="",
                            text=f"Подключён лог {state.active_log_path.name} ({client})",
                            triggers=[],
                        )
                    )

    def _tick_processes(self) -> None:
        if self._closing:
            return
        self._poll_processes(initial=False)
        self.root.after(2500, self._tick_processes)

    def _tick_tail(self) -> None:
        if self._closing:
            return

        self._drain_ui_queue()
        if not self.paused and self.proc_state:
            should_read = (not self.cfg.only_when_java_running) or self.proc_state.java_running
            if should_read:
                lines = self.tailer.read_new_lines()
                for raw in lines:
                    msg = parse_chat_line(raw)
                    if msg is not None:
                        self._handle_chat_message(msg)

        self.root.after(250, self._tick_tail)

    def _handle_chat_message(self, msg: ChatMessage) -> None:
        active_nick = self.proc_state.detected_nick if self.proc_state else ""
        should_notify, matched, alert_kind = evaluate_alert(
            msg, self.cfg, active_nick, warp_tracker=self.warp_tracker
        )
        if not should_notify:
            return

        # Deduplicate identical flood/spam alerts inside a short window
        now = time.monotonic()
        if len(self._recent_alerts) > 64:
            self._recent_alerts = {
                k: v for k, v in self._recent_alerts.items() if (now - v) < 60.0
            }
        dedup_key = (alert_kind, msg.sender.strip().lower(), msg.text.strip().lower())
        prev_at = self._recent_alerts.get(dedup_key)
        if prev_at is not None and (now - prev_at) < FLOOD_DEDUP_SEC:
            return
        self._recent_alerts[dedup_key] = now

        ts = msg.timestamp or time.strftime("%H:%M:%S")
        self._append_history_entry(
            HistoryEntry(
                timestamp=ts,
                kind=alert_kind,
                server=msg.server,
                sender=msg.sender,
                text=msg.text,
                triggers=matched,
            )
        )

        play_alert_sound(alert_kind, self.cfg, force=False)
        self.hud.show_alert(
            PopupPayload(
                alert_kind=alert_kind,
                sender=msg.sender,
                server=msg.server,
                timestamp=ts,
                text=msg.text,
                matched_triggers=matched,
            ),
            self.cfg,
        )

    def hide_to_tray(self) -> None:
        self._save_ui_to_cfg(immediate=True)
        if self.tray.active:
            self.root.withdraw()
        else:
            self.root.iconify()

    def _on_close_requested(self) -> None:
        self._save_ui_to_cfg(immediate=True)
        if self.cfg.minimize_to_tray and self.tray.active:
            self.root.withdraw()
        elif self.cfg.minimize_to_tray:
            self.root.iconify()
        else:
            self.quit_app()

    def restore_from_tray(self) -> None:
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.focus_force()

    def quit_app(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._save_ui_to_cfg(immediate=True)
        self.hud.clear_all()
        self.tray.stop()
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self.root.mainloop()


def main() -> int:
    _setup_logging()
    mutex = win32event.CreateMutex(None, False, MUTEX_NAME)
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        tray_hwnd = win32gui.FindWindow("McSkillNotifierTrayClass", "McSkillNotifierTray")
        if tray_hwnd:
            try:
                win32gui.PostMessage(tray_hwnd, WM_TRAY_RESTORE, 0, 0)
                return 0
            except Exception:
                pass
        hwnd = win32gui.FindWindow(None, "McSkill Chat Trigger")
        if hwnd:
            try:
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass
        return 0

    try:
        app = McSkillNotifierApp()
        app.run()
    finally:
        if mutex:
            try:
                win32api.CloseHandle(mutex)
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
