"""GPU-accelerated Edge WebView2 desktop shell for McSkillTrigger."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Optional

import webview

from ui.bridge import AppBackend, WebApi
from ui.theme import APP_NAME, THEME_BG_HEX

log = logging.getLogger("mcskill_notifier")


def resolve_web_index_path() -> Path:
    """Resolve ui/web/index.html for both PyInstaller frozen builds and source runs."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            return Path(meipass) / "ui" / "web" / "index.html"
        return Path(sys.executable).resolve().parent / "ui" / "web" / "index.html"
    return Path(__file__).resolve().parent / "web" / "index.html"


def run_webview_app(
    app_dir: Optional[Path] = None,
    log_path: Optional[Path] = None,
    debug: bool = False,
) -> int:
    """Launch the Edge WebView2 window bound to AppBackend + WebApi."""
    index_path = resolve_web_index_path()
    if not index_path.is_file():
        log.error("Web UI entry file not found: %s", index_path)
        return 1

    backend = AppBackend(app_dir=app_dir, log_path=log_path)
    api = WebApi(backend)
    bg_hex = THEME_BG_HEX.get(backend.cfg.ui_theme, THEME_BG_HEX["dark"])

    window = webview.create_window(
        APP_NAME,
        url=index_path.as_uri(),
        js_api=api,
        width=max(900, int(backend.cfg.window_width or 1040)),
        height=max(660, int(backend.cfg.window_height or 720)),
        min_size=(900, 660),
        background_color=bg_hex,
        text_select=True,
    )
    backend.attach_window(window)

    def _on_loaded() -> None:
        backend.apply_native_theme(backend.cfg.ui_theme)
        backend.apply_window_icon()

    def _on_shown() -> None:
        backend.apply_native_theme(backend.cfg.ui_theme)
        backend.apply_window_icon()

    def _on_resized(width: int, height: int) -> None:
        backend.on_window_resized(width, height)

    def _on_closing() -> bool:
        if backend.is_quitting:
            return True
        if backend.cfg.minimize_to_tray:
            backend.hide_to_tray()
            return False
        backend.shutdown()
        return True

    window.events.loaded += _on_loaded
    window.events.shown += _on_shown
    window.events.resized += _on_resized
    window.events.closing += _on_closing

    backend.start_tray()
    backend.start_background()

    icon_arg = (
        str(backend.ico_path)
        if backend.ico_path and backend.ico_path.is_file()
        else None
    )

    try:
        webview.start(gui="edgechromium", debug=debug, icon=icon_arg)
    finally:
        backend.shutdown()
    return 0
