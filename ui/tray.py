"""Native Win32 system tray icon and generated application ICO for McSkillTrigger."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Optional

import win32api
import win32con
import win32gui
from PIL import Image, ImageDraw

from ui.theme import APP_NAME

WM_TRAY_CALLBACK = win32con.WM_USER + 20
WM_TRAY_RESTORE = win32con.WM_USER + 21

log = logging.getLogger("mcskill_notifier")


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


create_app_icon_ico = _create_app_icon_ico


class Win32TrayController:
    """Native Win32 system tray icon running on a lightweight message thread."""

    def __init__(self, app: Any, ico_path: Optional[Path]) -> None:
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
            APP_NAME,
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
            win32gui.AppendMenu(menu, win32con.MF_STRING | win32con.MF_GRAYED, 0, APP_NAME)
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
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
