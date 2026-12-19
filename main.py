"""McSkillTrigger — Edge WebView2 Desktop Control UI & Log Monitor entrypoint."""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path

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

import win32api
import win32con
import win32event
import win32gui
import winerror

from config import APP_DIR, LOG_PATH, load_config, save_config
from ui.bridge import AppBackend, HistoryEntry, WebApi
from ui.theme import APP_NAME
from ui.tray import (
    WM_TRAY_CALLBACK,
    WM_TRAY_RESTORE,
    Win32TrayController,
    _create_app_icon_ico,
)
from ui.webview_app import run_webview_app

MUTEX_NAME = "Local\\McSkillChatNotifierMutex"

log = logging.getLogger("mcskill_notifier")


def _setup_logging() -> None:
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    if any(isinstance(h, logging.handlers.RotatingFileHandler) for h in root_logger.handlers):
        return
    try:
        log_path = Path(LOG_PATH)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            str(log_path),
            maxBytes=512 * 1024,
            backupCount=2,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        root_logger.addHandler(handler)
    except Exception:
        pass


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
        for title in (APP_NAME, "McSkill Chat Trigger"):
            hwnd = win32gui.FindWindow(None, title)
            if hwnd:
                try:
                    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                    win32gui.SetForegroundWindow(hwnd)
                except Exception:
                    pass
                return 0
        return 0

    try:
        return run_webview_app()
    finally:
        if mutex:
            try:
                win32api.CloseHandle(mutex)
            except Exception:
                pass


__all__ = [
    "APP_DIR",
    "LOG_PATH",
    "MUTEX_NAME",
    "WM_TRAY_CALLBACK",
    "WM_TRAY_RESTORE",
    "AppBackend",
    "HistoryEntry",
    "WebApi",
    "Win32TrayController",
    "_create_app_icon_ico",
    "load_config",
    "main",
    "save_config",
]


if __name__ == "__main__":
    raise SystemExit(main())
