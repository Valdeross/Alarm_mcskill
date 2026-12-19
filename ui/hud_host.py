"""Dedicated background tkinter thread hosting non-focus-stealing HUD toast popups."""

from __future__ import annotations

import gc
import logging
import os
import queue
import sys
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from config import NotifierConfig
from hud_popup import HudPopupManager, PopupPayload

log = logging.getLogger("mcskill_notifier")

_DRAIN_INTERVAL_MS = 40


def _ensure_tk_env() -> None:
    if getattr(sys, "frozen", False):
        return
    base_tcl = Path(sys.base_prefix) / "tcl"
    if (base_tcl / "tcl8.6").is_dir():
        os.environ.setdefault("TCL_LIBRARY", str(base_tcl / "tcl8.6"))
    if (base_tcl / "tk8.6").is_dir():
        os.environ.setdefault("TK_LIBRARY", str(base_tcl / "tk8.6"))


class ThreadedHudHost:
    """Runs HudPopupManager on a lazy daemon thread so WebView2 never blocks on Tk."""

    def __init__(self, get_cfg: Callable[[], NotifierConfig]) -> None:
        self._get_cfg = get_cfg
        self._lock = threading.Lock()
        self._cmd_queue: queue.SimpleQueue[Tuple[str, object]] = queue.SimpleQueue()
        self._thread: Optional[threading.Thread] = None
        self._started = False
        self._stopping = False
        self._stopped_event = threading.Event()
        self._cards_snapshot: List[Dict[str, str]] = []

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    @property
    def cards(self) -> List[Dict[str, str]]:
        """Thread-safe snapshot of currently visible HUD cards (no live Tk refs leak across threads)."""
        with self._lock:
            return list(self._cards_snapshot)

    def start(self) -> None:
        with self._lock:
            if self._stopping:
                return
            if self._thread is not None and self._thread.is_alive():
                return
            self._stopped_event.clear()
            self._started = True
            self._thread = threading.Thread(
                target=self._run_loop,
                name="McSkillHudHost",
                daemon=True,
            )
            self._thread.start()

    def show(self, payload: PopupPayload, cfg: Optional[NotifierConfig] = None) -> None:
        with self._lock:
            if self._stopping:
                return
        self.start()
        self._cmd_queue.put(("show", (payload, cfg)))

    def show_alert(self, payload: PopupPayload, cfg: Optional[NotifierConfig] = None) -> None:
        self.show(payload, cfg=cfg)

    def close_all(self) -> None:
        with self._lock:
            if not self._started or self._stopping:
                return
        self._cmd_queue.put(("close_all", None))

    def shutdown(self, timeout: float = 2.0) -> None:
        with self._lock:
            if self._stopping:
                thread = self._thread
            else:
                self._stopping = True
                thread = self._thread
        if thread is None or not thread.is_alive():
            self._stopped_event.set()
            return
        self._cmd_queue.put(("shutdown", None))
        thread.join(timeout=max(0.1, float(timeout)))
        if thread.is_alive():
            log.warning("ThreadedHudHost did not exit within %.2fs", timeout)

    def _run_loop(self) -> None:
        root = None
        mgr: Optional[HudPopupManager] = None
        try:
            _ensure_tk_env()
            import tkinter as tk

            root = tk.Tk()
            root.withdraw()
            mgr = HudPopupManager(root)
            shutting_down = False

            def _sync_snapshot() -> None:
                if mgr is None:
                    return
                snap = [
                    {
                        "alert_kind": c.payload.alert_kind,
                        "sender": c.payload.sender,
                        "server": c.payload.server,
                        "timestamp": c.payload.timestamp,
                        "text": c.payload.text,
                    }
                    for c in mgr.cards
                ]
                with self._lock:
                    self._cards_snapshot = snap

            def _do_shutdown() -> None:
                nonlocal shutting_down
                if shutting_down:
                    return
                shutting_down = True
                if mgr is not None:
                    try:
                        mgr.clear_all()
                    except Exception as exc:
                        log.warning("HUD clear_all on shutdown failed: %s", exc)
                _sync_snapshot()
                try:
                    root.quit()
                except Exception:
                    pass

            def _drain() -> None:
                if shutting_down:
                    return
                while not shutting_down:
                    try:
                        cmd, arg = self._cmd_queue.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        if cmd == "show" and mgr is not None:
                            payload, cfg_override = arg  # type: ignore[misc]
                            eff_cfg = cfg_override if cfg_override is not None else self._get_cfg()
                            mgr.show_alert(payload, eff_cfg)
                        elif cmd == "close_all" and mgr is not None:
                            mgr.clear_all()
                        elif cmd == "shutdown":
                            _do_shutdown()
                            return
                    except Exception as exc:
                        log.warning("HUD command %s failed: %s", cmd, exc)
                _sync_snapshot()
                if not shutting_down:
                    root.after(_DRAIN_INTERVAL_MS, _drain)

            root.after(_DRAIN_INTERVAL_MS, _drain)
            root.mainloop()
        except Exception as exc:
            log.warning("ThreadedHudHost crashed: %s", exc)
        finally:
            with self._lock:
                self._cards_snapshot = []
            if mgr is not None:
                try:
                    mgr.clear_all()
                except Exception:
                    pass
                mgr = None
            if root is not None:
                try:
                    root.destroy()
                except Exception:
                    pass
                root = None
            gc.collect()
            self._stopped_event.set()
