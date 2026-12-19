"""Headless application controller and pywebview JSON API bridge for McSkillTrigger."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import queue
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import win32api
import win32clipboard
import win32con
import win32gui

import config
from chat_parser import (
    ChatMessage,
    LogTailer,
    evaluate_alert,
    find_invalid_regex_triggers,
    parse_chat_line,
)
from config import APP_VERSION, DEFAULT_RULES_DB_URL, SOUND_PRESETS, NotifierConfig
from hud_popup import PopupPayload
from process_watcher import ProcessState, inspect_runtime, launch_mcskill
from rules_catalog import RulesCatalog, resolve_bundled_rules_db_path
from rules_detector import WarpAdTracker, get_active_pack, load_initial_pack
from rules_search import RulesSearchEngine
from rules_sync import (
    fetch_mcskill_rules_from_web,
    merge_rules_db,
    sync_rules_db_from_github,
)
from sound_player import compute_effective_volume, play_alert_sound, play_preset
from ui.hud_host import ThreadedHudHost
from ui.theme import APP_NAME, THEME_BG_HEX, THEME_TEXT_HEX
from ui.tray import Win32TrayController, _create_app_icon_ico
from updater import (
    TriggersPackSyncResult,
    UpdateInfo,
    check_for_update,
    download_and_launch_updater,
    sync_triggers_pack,
)

log = logging.getLogger("mcskill_notifier")

FLOOD_DEDUP_SEC = 12.0
TAIL_INTERVAL_SEC = 0.25
PROC_POLL_INTERVAL_SEC = 2.5
WARP_CD_INTERVAL_SEC = 2.0
PACK_SYNC_INTERVAL_SEC = 30 * 60.0
RULES_SYNC_INTERVAL_SEC = 60 * 60.0
SAVE_DEBOUNCE_SEC = 0.25
MAX_HISTORY_ENTRIES = 300

_RULE_PREFIXES = ("4.1", "4.2", "4.4", "rmt", "читы", "дюп")

# DWM window attributes for native titlebar theming (Windows 10 20H1+ / Windows 11)
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36


def _host_attr(name: str, default: Any) -> Any:
    """Resolve monkeypatchable attributes from `main` when loaded."""
    mod = sys.modules.get("main")
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return default


def _hex_to_colorref(hex_color: str) -> int:
    s = hex_color.lstrip("#")
    if len(s) != 6:
        return 0
    r = int(s[0:2], 16)
    g = int(s[2:4], 16)
    b = int(s[4:6], 16)
    return (b << 16) | (g << 8) | r


def _read_json_dict(path: Path) -> Optional[dict]:
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _is_auto_rule_trigger(matched: List[str], rule_codes: List[str]) -> bool:
    if not rule_codes:
        return False
    for label in matched:
        low = (label or "").strip().lower()
        if low.startswith(_RULE_PREFIXES):
            return True
    return False


def _set_clipboard_unicode(text: str) -> bool:
    opened = False
    for _ in range(5):
        try:
            win32clipboard.OpenClipboard()
            opened = True
            break
        except Exception:
            time.sleep(0.02)
    if not opened:
        return False
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        return True
    except Exception as exc:
        log.warning("Clipboard write failed: %s", exc)
        return False
    finally:
        try:
            win32clipboard.CloseClipboard()
        except Exception:
            pass


def _fallback_tk_dialog(kind: str, initial_dir: str = "") -> Optional[str]:
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        try:
            if kind == "clients":
                res = filedialog.askdirectory(
                    initialdir=initial_dir or None,
                    title="Выберите папку клиентов (clients)",
                )
            elif kind == "wav":
                res = filedialog.askopenfilename(
                    title="Выберите WAV-файл оповещения",
                    filetypes=[("WAV Audio", "*.wav"), ("Все файлы", "*.*")],
                )
            elif kind == "launcher":
                res = filedialog.askopenfilename(
                    title="Выберите McSkill.exe",
                    filetypes=[("McSkill Launcher", "*.exe"), ("Все файлы", "*.*")],
                )
            else:
                res = filedialog.askopenfilename(
                    title="Выберите latest.log",
                    filetypes=[("Minecraft Log", "*.log"), ("Все файлы", "*.*")],
                )
            return res or None
        finally:
            root.destroy()
    except Exception as exc:
        log.warning("Fallback file dialog failed: %s", exc)
        return None


@dataclass
class HistoryEntry:
    timestamp: str
    kind: str  # "PM" | "MOD" | "RULE" | "TRIGGER" | "SYS"
    server: str
    sender: str
    text: str
    triggers: List[str] = field(default_factory=list)
    rule_codes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class AppBackend:
    """Headless McSkillTrigger controller coordinating tailing, rules, HUD, tray, and sync."""

    def __init__(
        self,
        app_dir: Optional[Path] = None,
        log_path: Optional[Path] = None,
    ) -> None:
        self._explicit_app_dir = Path(app_dir) if app_dir is not None else None
        self._explicit_log_path = Path(log_path) if log_path is not None else None

        if self._explicit_app_dir is not None:
            self.app_dir = self._explicit_app_dir
            self.app_dir.mkdir(parents=True, exist_ok=True)
        else:
            self.app_dir = Path(_host_attr("APP_DIR", config.APP_DIR))

        self.config_path = self.app_dir / "config.json"
        if self._explicit_log_path is not None:
            self.log_path = self._explicit_log_path
        elif self._explicit_app_dir is not None:
            self.log_path = self.app_dir / "notifier.log"
        else:
            self.log_path = Path(_host_attr("LOG_PATH", config.LOG_PATH))

        self.cfg: NotifierConfig = self._load_cfg()
        load_initial_pack()

        self.rules_catalog = RulesCatalog(app_dir=self.app_dir)
        self.rules_search = RulesSearchEngine(self.rules_catalog)

        self.tailer = LogTailer()
        self.warp_tracker = WarpAdTracker(cooldown_min=self.cfg.warp_ad_cooldown_min)
        self.proc_state: Optional[ProcessState] = None
        self.paused = False

        self._lock = threading.RLock()
        self._closing = False
        self._quitting = False
        self._js_ready = False
        self._window: Any = None
        self._hicon_small: int = 0
        self._hicon_big: int = 0

        self._save_due_at: Optional[float] = None
        self._pending_update: Optional[UpdateInfo] = None
        self._updating = False
        self._syncing_pack = False
        self._syncing_rules = False
        self._poll_inflight = False
        self._last_active_client = ""
        self._last_cooldowns_sig: str = ""

        self._ui_queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._stop_event = threading.Event()
        self._loop_thread: Optional[threading.Thread] = None
        self._recent_alerts: Dict[Tuple[str, str, str], float] = {}

        self._history: List[HistoryEntry] = []
        self._session_count = 0
        self._violation_count = 0

        self.ico_path = _create_app_icon_ico(self.app_dir / "app_icon.ico")
        self.hud = ThreadedHudHost(get_cfg=lambda: self.cfg)
        self.tray: Optional[Win32TrayController] = None

        self._pack_status: Dict[str, Any] = self._build_pack_status(busy=False)
        self._rules_sync_status: Dict[str, Any] = {
            "busy": False,
            "state": "idle",
            "label": self._format_rules_label(),
            "error": "",
        }
        self._update_status: Dict[str, Any] = {
            "state": "idle",
            "current_version": APP_VERSION,
            "latest_version": APP_VERSION,
            "has_update": False,
            "label": f"Версия {APP_VERSION} · актуальна",
            "btn_text": "Проверить обновления",
            "progress": 0,
            "error": "",
        }

    # ------------------------------------------------------------------
    # Config I/O helpers (preserving `main` monkeypatch compatibility)
    # ------------------------------------------------------------------
    def _load_cfg(self) -> NotifierConfig:
        if self._explicit_app_dir is not None:
            return config.load_config(self.config_path)
        load_cfg_fn = _host_attr("load_config", config.load_config)
        return load_cfg_fn()

    def _save_cfg_now(self) -> None:
        if self._explicit_app_dir is not None:
            config.save_config(self.cfg, self.config_path)
            return
        save_cfg_fn = _host_attr("save_config", config.save_config)
        save_cfg_fn(self.cfg)

    def schedule_save(self, immediate: bool = False) -> None:
        with self._lock:
            self.warp_tracker.cooldown_min = self.cfg.warp_ad_cooldown_min
            if immediate:
                self._save_due_at = None
            else:
                self._save_due_at = time.monotonic() + SAVE_DEBOUNCE_SEC
        if immediate:
            self._save_cfg_now()

    def flush_save(self) -> None:
        with self._lock:
            due = self._save_due_at
            self._save_due_at = None
        if due is not None:
            self._save_cfg_now()

    # ------------------------------------------------------------------
    # Window / Native Win32 integration
    # ------------------------------------------------------------------
    def attach_window(self, window: Any) -> None:
        self._window = window

    def mark_ready(self) -> None:
        self._js_ready = True
        self.apply_native_theme(self.cfg.ui_theme)
        self.apply_window_icon()

    def reset_js_ready(self) -> None:
        self._js_ready = False

    @property
    def is_quitting(self) -> bool:
        return self._quitting

    def _get_hwnd(self) -> int:
        if self._window is not None:
            native = getattr(self._window, "native", None)
            if native is not None:
                handle = getattr(native, "Handle", None)
                if handle is not None:
                    try:
                        if hasattr(handle, "ToInt64"):
                            return int(handle.ToInt64())
                        return int(handle)
                    except Exception:
                        pass
        try:
            return int(win32gui.FindWindow(None, APP_NAME) or 0)
        except Exception:
            return 0

    def apply_native_theme(self, theme: str) -> None:
        norm = "light" if str(theme).strip().lower() == "light" else "dark"
        hwnd = self._get_hwnd()
        if not hwnd:
            return
        try:
            dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
            dark_val = ctypes.c_int(0 if norm == "light" else 1)
            dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(hwnd),
                _DWMWA_USE_IMMERSIVE_DARK_MODE,
                ctypes.byref(dark_val),
                ctypes.sizeof(dark_val),
            )
            caption_color = wintypes.DWORD(_hex_to_colorref(THEME_BG_HEX[norm]))
            dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(hwnd),
                _DWMWA_CAPTION_COLOR,
                ctypes.byref(caption_color),
                ctypes.sizeof(caption_color),
            )
            text_color = wintypes.DWORD(_hex_to_colorref(THEME_TEXT_HEX[norm]))
            dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(hwnd),
                _DWMWA_TEXT_COLOR,
                ctypes.byref(text_color),
                ctypes.sizeof(text_color),
            )
        except Exception as exc:
            log.debug("DWM titlebar theming skipped: %s", exc)

    def apply_window_icon(self) -> None:
        if not self.ico_path or not self.ico_path.is_file():
            return
        hwnd = self._get_hwnd()
        if not hwnd:
            return
        try:
            cx_sm = win32api.GetSystemMetrics(win32con.SM_CXSMICON) or 16
            cy_sm = win32api.GetSystemMetrics(win32con.SM_CYSMICON) or 16
            cx_lg = win32api.GetSystemMetrics(win32con.SM_CXICON) or 32
            cy_lg = win32api.GetSystemMetrics(win32con.SM_CYICON) or 32
            if not self._hicon_small:
                self._hicon_small = int(
                    win32gui.LoadImage(
                        0, str(self.ico_path), win32con.IMAGE_ICON, cx_sm, cy_sm, win32con.LR_LOADFROMFILE
                    )
                    or 0
                )
            if not self._hicon_big:
                self._hicon_big = int(
                    win32gui.LoadImage(
                        0, str(self.ico_path), win32con.IMAGE_ICON, cx_lg, cy_lg, win32con.LR_LOADFROMFILE
                    )
                    or 0
                )
            if self._hicon_small:
                win32gui.SendMessage(hwnd, win32con.WM_SETICON, 0, self._hicon_small)
            if self._hicon_big:
                win32gui.SendMessage(hwnd, win32con.WM_SETICON, 1, self._hicon_big)
        except Exception as exc:
            log.debug("WM_SETICON skipped: %s", exc)

    def push_event(self, event: Dict[str, Any]) -> None:
        if self._closing or not self._js_ready or self._window is None:
            return
        try:
            payload = json.dumps(event, ensure_ascii=False)
            self._window.evaluate_js(f"window.__mcskillPush && window.__mcskillPush({payload})")
        except Exception as exc:
            log.debug("push_event skipped: %s", exc)

    def post_ui(self, fn: Callable[[], None]) -> None:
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
                log.warning("Backend callback error: %s", exc)

    # ------------------------------------------------------------------
    # Tray & Lifecycle
    # ------------------------------------------------------------------
    def start_tray(self) -> bool:
        tray_cls = _host_attr("Win32TrayController", Win32TrayController)
        self.tray = tray_cls(self, self.ico_path)
        return bool(self.tray.start())

    def start_background(self) -> None:
        if self._loop_thread is not None and self._loop_thread.is_alive():
            return
        self._stop_event.clear()
        self._poll_processes(initial=True)
        self._loop_thread = threading.Thread(
            target=self._run_scheduler,
            name="McSkillBackendLoop",
            daemon=True,
        )
        self._loop_thread.start()

    def _run_scheduler(self) -> None:
        now = time.monotonic()
        next_tail = now + TAIL_INTERVAL_SEC
        next_proc = now + PROC_POLL_INTERVAL_SEC
        next_cd = now + WARP_CD_INTERVAL_SEC
        next_pack = (now + 2.5) if self.cfg.auto_update_triggers_pack else (now + PACK_SYNC_INTERVAL_SEC)
        next_rules = (now + 5.5) if self.cfg.auto_update_rules_db else (now + RULES_SYNC_INTERVAL_SEC)
        next_update = now + 4.0

        while not self._stop_event.is_set() and not self._closing:
            self._drain_ui_queue()
            now = time.monotonic()

            with self._lock:
                due = self._save_due_at
            if due is not None and now >= due:
                self.flush_save()

            if now >= next_tail:
                next_tail = now + TAIL_INTERVAL_SEC
                self._tick_tail_once()

            if now >= next_cd:
                next_cd = now + WARP_CD_INTERVAL_SEC
                self._tick_warp_cooldowns_once()

            if now >= next_proc:
                next_proc = now + PROC_POLL_INTERVAL_SEC
                self._poll_processes(initial=False)

            if now >= next_pack:
                next_pack = now + PACK_SYNC_INTERVAL_SEC
                if self.cfg.auto_update_triggers_pack:
                    self.start_pack_sync(manual=False)

            if now >= next_rules:
                next_rules = now + RULES_SYNC_INTERVAL_SEC
                if self.cfg.auto_update_rules_db:
                    self.start_rules_sync(manual=False)

            if next_update is not None and now >= next_update:
                next_update = None
                self.start_update_check(silent=True)

            self._stop_event.wait(0.05)

    def hide_to_tray(self) -> bool:
        self.schedule_save(immediate=True)
        if self._window is None:
            return False
        try:
            if getattr(self.tray, "active", False):
                self._window.hide()
                return True
            self._window.minimize()
            return False
        except Exception as exc:
            log.debug("hide_to_tray failed: %s", exc)
            return False

    def restore_from_tray(self) -> None:
        if self._window is None:
            return
        try:
            self._window.show()
            try:
                self._window.restore()
            except Exception:
                pass
            hwnd = self._get_hwnd()
            if hwnd:
                try:
                    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                    win32gui.SetForegroundWindow(hwnd)
                except Exception:
                    pass
        except Exception as exc:
            log.debug("restore_from_tray failed: %s", exc)

    def request_quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        win = self._window
        self.shutdown()
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    def quit_app(self) -> None:
        self.request_quit()

    def on_window_resized(self, width: int, height: int) -> None:
        w = int(width or 0)
        h = int(height or 0)
        if w >= 900 and h >= 660:
            self.cfg.window_width = max(900, min(3840, w))
            self.cfg.window_height = max(660, min(2160, h))
            self.schedule_save(immediate=False)

    def shutdown(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._quitting = True
        self._js_ready = False
        self._stop_event.set()
        try:
            self.flush_save()
            self._save_cfg_now()
        except Exception:
            pass
        if self._loop_thread is not None and self._loop_thread.is_alive():
            if threading.current_thread() is not self._loop_thread:
                self._loop_thread.join(timeout=1.5)
        try:
            self.hud.shutdown(timeout=2.0)
        except Exception:
            pass
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass
        for attr in ("_hicon_small", "_hicon_big"):
            h = getattr(self, attr, 0)
            if h:
                try:
                    win32gui.DestroyIcon(h)
                except Exception:
                    pass
                setattr(self, attr, 0)

    # ------------------------------------------------------------------
    # Status / Snapshot Serialization
    # ------------------------------------------------------------------
    def _format_rules_label(self) -> str:
        ver = self.rules_catalog.version or "0.0.0"
        count = len(self.rules_catalog.rules)
        return f"v{ver} · {count} правил"

    def _build_pack_status(
        self,
        busy: bool = False,
        state: str = "idle",
        error: str = "",
        updated: bool = False,
    ) -> Dict[str, Any]:
        pack = get_active_pack()
        groups: List[str] = []
        seen = set()
        for label, _pat, _veiled in pack.rule_checks:
            if label and label not in seen:
                seen.add(label)
                groups.append(label)
        base = f"v{pack.version} · {pack.pattern_count} правил"
        if busy:
            label_text = "Загрузка с GitHub…"
        elif error:
            label_text = f"{base} · ошибка сети"
        elif updated:
            label_text = f"{base} · обновлён"
        elif state == "up_to_date":
            label_text = f"{base} · актуален"
        else:
            label_text = base
        return {
            "version": pack.version,
            "source": pack.source,
            "rule_count": pack.rule_count,
            "pattern_count": pack.pattern_count,
            "groups": groups,
            "notes": pack.notes,
            "busy": busy,
            "state": state,
            "updated": updated,
            "error": error,
            "label": label_text,
        }

    def get_rules_meta(self) -> Dict[str, Any]:
        return {
            "version": self.rules_catalog.version or "0.0.0",
            "source": self.rules_catalog.source,
            "updated_at": self.rules_catalog.updated_at,
            "count": len(self.rules_catalog.rules),
            "active_client": self._last_active_client,
            "sync_busy": self._rules_sync_status["busy"],
            "sync_state": self._rules_sync_status["state"],
            "sync_label": self._rules_sync_status["label"],
            "sync_error": self._rules_sync_status["error"],
            "quick_tags": self.rules_catalog.list_quick_tags(),
            "sections": self.rules_catalog.list_sections("all"),
            "servers": self.rules_catalog.list_servers(),
        }

    def get_runtime_snapshot(self) -> Dict[str, Any]:
        st = self.proc_state
        nick = self.cfg.player_nick or (st.detected_nick if st else "") or ""
        return {
            "launcher_running": bool(st.launcher_running) if st else False,
            "java_running": bool(st.java_running) if st else False,
            "java_pids": list(st.java_pids) if st else [],
            "client_name": (st.client_name if st else "") or "",
            "detected_nick": (st.detected_nick if st else "") or "",
            "effective_nick": nick,
            "active_log_path": str(st.active_log_path) if (st and st.active_log_path) else "",
        }

    def get_stats_snapshot(self) -> Dict[str, int]:
        return {
            "total": self._session_count,
            "violations": self._violation_count,
        }

    def get_bootstrap(self) -> Dict[str, Any]:
        return {
            "app_name": APP_NAME,
            "app_version": APP_VERSION,
            "config": self.cfg.to_dict(),
            "invalid_regex": find_invalid_regex_triggers(self.cfg.triggers),
            "runtime": self.get_runtime_snapshot(),
            "stats": self.get_stats_snapshot(),
            "history": [e.to_dict() for e in self._history],
            "pack_status": dict(self._pack_status),
            "rules_meta": self.get_rules_meta(),
            "active_cooldowns": self.get_active_warp_cooldowns(),
            "sound_presets": [
                {"id": k, "label": v} for k, v in SOUND_PRESETS.items()
            ],
            "paused": self.paused,
            "update_status": dict(self._update_status),
        }

    # ------------------------------------------------------------------
    # Config / History / Core Actions
    # ------------------------------------------------------------------
    def apply_config_patch(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(patch, dict):
            return {"ok": False, "error": "Некорректный формат настроек", "config": self.cfg.to_dict()}
        prev_theme = self.cfg.ui_theme
        prev_clients = self.cfg.clients_dir
        prev_log = self.cfg.custom_log_path

        merged = self.cfg.to_dict()
        merged.update(patch)
        self.cfg = NotifierConfig.from_dict(merged)
        self.warp_tracker.cooldown_min = self.cfg.warp_ad_cooldown_min
        self.schedule_save(immediate=False)

        if self.cfg.ui_theme != prev_theme:
            self.apply_native_theme(self.cfg.ui_theme)
        if self.cfg.clients_dir != prev_clients or self.cfg.custom_log_path != prev_log:
            self._poll_processes(initial=True)

        return {
            "ok": True,
            "config": self.cfg.to_dict(),
            "invalid_regex": find_invalid_regex_triggers(self.cfg.triggers),
        }

    def _append_history_entry(self, entry: HistoryEntry) -> None:
        with self._lock:
            self._history.append(entry)
            if len(self._history) > MAX_HISTORY_ENTRIES:
                self._history = self._history[-MAX_HISTORY_ENTRIES:]
            if entry.kind != "SYS":
                self._session_count += 1
            if entry.kind == "RULE" or _is_auto_rule_trigger(entry.triggers, entry.rule_codes):
                self._violation_count += 1
            stats = self.get_stats_snapshot()
        self.push_event({"type": "history_entry", "entry": entry.to_dict(), "stats": stats})

    def clear_history(self) -> Dict[str, Any]:
        with self._lock:
            self._history.clear()
            self._session_count = 0
            self._violation_count = 0
            stats = self.get_stats_snapshot()
        self.push_event({"type": "history_cleared", "stats": stats})
        return {"ok": True, "stats": stats}

    def toggle_pause(self) -> Dict[str, Any]:
        self.paused = not self.paused
        self.push_event({"type": "paused", "paused": self.paused})
        return {"paused": self.paused}

    def trigger_test_alert(self) -> Dict[str, Any]:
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
        self.hud.show(test_pm, self.cfg)
        entry = HistoryEntry(
            timestamp=now_str,
            kind="PM",
            server="s13",
            sender="andre28",
            text=test_pm.text,
            triggers=["Тест"],
            rule_codes=[],
        )
        self._append_history_entry(entry)
        return {"ok": True, "entry": entry.to_dict(), "stats": self.get_stats_snapshot()}

    def play_test_sound(self, kind: str = "PM") -> Dict[str, Any]:
        k = (kind or "PM").strip().upper()
        if k == "MOD":
            preset, ch_vol = self.cfg.mod_sound_preset, self.cfg.mod_volume
        elif k == "TRIGGER":
            preset, ch_vol = self.cfg.trigger_sound_preset, self.cfg.trigger_volume
        else:
            preset, ch_vol = self.cfg.pm_sound_preset, self.cfg.pm_volume
        eff = compute_effective_volume(self.cfg.sound_volume, ch_vol)
        ok = bool(play_preset(preset, eff, self.cfg.custom_wav_path))
        return {"ok": ok}

    def get_active_warp_cooldowns(self) -> List[Dict[str, Any]]:
        return self.warp_tracker.get_active_cooldowns()

    def _tick_warp_cooldowns_once(self) -> None:
        cds = self.get_active_warp_cooldowns()
        sig = json.dumps(cds, ensure_ascii=False)
        if sig != self._last_cooldowns_sig:
            self._last_cooldowns_sig = sig
            self.push_event({"type": "warp_cooldowns", "cooldowns": cds})

    # ------------------------------------------------------------------
    # Rules Search & Custom Rules CRUD
    # ------------------------------------------------------------------
    def search_rules(self, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        p = params if isinstance(params, dict) else {}
        query = str(p.get("query", "") or "")
        group = str(p.get("group", "all") or "all")
        tag = str(p.get("tag", "") or "")
        try:
            limit = int(p.get("limit", 120) or 120)
        except (TypeError, ValueError):
            limit = 120
        limit = max(1, min(500, limit))
        pinned_set = set(self.cfg.pinned_rules or [])
        all_hits = self.rules_search.search(
            query=query,
            group=group,
            tag=tag,
            pinned_ids=pinned_set,
            active_client=self._last_active_client,
            limit=500,
        )
        total = len(all_hits)
        sliced = all_hits[:limit]
        hits_json = [
            {
                "rule": h.rule.to_dict(),
                "score": h.score,
                "match_reason": h.match_reason,
                "legacy_matched": h.legacy_matched,
                "title_spans": [[s, e] for s, e in h.title_spans],
                "text_spans": [[s, e] for s, e in h.text_spans],
            }
            for h in sliced
        ]
        return {
            "total": total,
            "version": self.rules_catalog.version or "0.0.0",
            "active_client": self._last_active_client,
            "hits": hits_json,
            "project_policy": list(self.rules_catalog.project_policy),
            "principles": list(self.rules_catalog.principles),
            "sections": self.rules_catalog.list_sections("all"),
            "quick_tags": self.rules_catalog.list_quick_tags(),
        }

    def get_rule(self, code_or_id: str) -> Dict[str, Any]:
        entry = self.rules_catalog.get_rule(code_or_id)
        if entry is None:
            return {
                "rule": None,
                "detector_active": False,
                "project_policy": list(self.rules_catalog.project_policy),
                "principles": list(self.rules_catalog.principles),
            }
        detector_active = False
        if entry.detector_labels:
            if any("4.1" in lbl for lbl in entry.detector_labels):
                detector_active = bool(self.cfg.mcskill_caps_enabled)
            elif any("4.4" in lbl for lbl in entry.detector_labels):
                detector_active = bool(self.cfg.warp_ad_enabled)
            else:
                detector_active = bool(self.cfg.mcskill_rules_enabled)
        return {
            "rule": entry.to_dict(),
            "detector_active": detector_active,
            "project_policy": list(self.rules_catalog.project_policy),
            "principles": list(self.rules_catalog.principles),
        }

    def toggle_pin_rule(self, rule_id: str) -> Dict[str, Any]:
        rid = (rule_id or "").strip()
        if not rid:
            return {"pinned_rules": list(self.cfg.pinned_rules)}
        current = list(self.cfg.pinned_rules or [])
        if rid in current:
            current = [x for x in current if x != rid]
        else:
            current.append(rid)
        self.cfg.pinned_rules = current
        self.schedule_save(immediate=False)
        return {"pinned_rules": list(current)}

    def add_custom_rule(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        try:
            created = self.rules_catalog.add_custom_rule(entry)
            self.rules_search.rebuild()
            self._rules_sync_status["label"] = self._format_rules_label()
            return {"ok": True, "rule": created.to_dict(), "rules_meta": self.get_rules_meta()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def update_custom_rule(self, rule_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        try:
            updated = self.rules_catalog.update_custom_rule(rule_id, updates)
            if updated is None:
                return {"ok": False, "error": "Пользовательское правило не найдено"}
            self.rules_search.rebuild()
            return {"ok": True, "rule": updated.to_dict(), "rules_meta": self.get_rules_meta()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def delete_custom_rule(self, rule_id: str) -> Dict[str, Any]:
        try:
            removed = self.rules_catalog.delete_custom_rule(rule_id)
            if not removed:
                return {"ok": False, "error": "Пользовательское правило не найдено"}
            self.rules_search.rebuild()
            self._rules_sync_status["label"] = self._format_rules_label()
            if rule_id in self.cfg.pinned_rules:
                self.cfg.pinned_rules = [x for x in self.cfg.pinned_rules if x != rule_id]
                self.schedule_save(immediate=False)
            return {"ok": True, "rules_meta": self.get_rules_meta(), "pinned_rules": list(self.cfg.pinned_rules)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ------------------------------------------------------------------
    # Paths / Launcher / Files
    # ------------------------------------------------------------------
    def pick_file(self, kind: str) -> Dict[str, Any]:
        norm = (kind or "").strip().lower()
        chosen: Optional[str] = None

        if self._window is not None:
            try:
                import webview

                if norm == "clients":
                    res = self._window.create_file_dialog(
                        webview.FileDialog.FOLDER,
                        directory=self.cfg.clients_dir or "",
                    )
                elif norm == "wav":
                    res = self._window.create_file_dialog(
                        webview.FileDialog.OPEN,
                        file_types=("WAV Audio (*.wav)", "All files (*.*)"),
                    )
                elif norm == "launcher":
                    res = self._window.create_file_dialog(
                        webview.FileDialog.OPEN,
                        file_types=("McSkill Launcher (*.exe)", "All files (*.*)"),
                    )
                else:
                    res = self._window.create_file_dialog(
                        webview.FileDialog.OPEN,
                        file_types=("Minecraft Log (*.log)", "All files (*.*)"),
                    )
                if res and len(res) > 0:
                    chosen = str(res[0])
            except Exception as exc:
                log.warning("pywebview file dialog failed, falling back: %s", exc)
                chosen = _fallback_tk_dialog(norm, initial_dir=self.cfg.clients_dir)
        else:
            chosen = _fallback_tk_dialog(norm, initial_dir=self.cfg.clients_dir)

        if not chosen:
            return {"ok": True, "path": "", "cancelled": True}

        if norm == "wav":
            self.cfg.custom_wav_path = chosen
        elif norm == "launcher":
            self.cfg.mcskill_exe_path = chosen
        elif norm == "clients":
            self.cfg.clients_dir = chosen
            self._poll_processes(initial=True)
        elif norm == "log":
            self.cfg.custom_log_path = chosen
            self._poll_processes(initial=True)
        self.schedule_save(immediate=False)
        return {"ok": True, "path": chosen, "cancelled": False}

    def auto_detect_path(self, kind: str) -> Dict[str, Any]:
        norm = (kind or "").strip().lower()
        if norm == "launcher":
            path = config._detect_default_mcskill_exe()
            self.cfg.mcskill_exe_path = path
            self.schedule_save(immediate=False)
            return {"ok": True, "path": path}
        if norm == "clients":
            path = config._detect_default_clients_dir()
            self.cfg.clients_dir = path
            self.schedule_save(immediate=False)
            self._poll_processes(initial=True)
            return {"ok": True, "path": path}
        if norm == "log":
            self.cfg.custom_log_path = ""
            self.schedule_save(immediate=False)
            self._poll_processes(initial=True)
            return {"ok": True, "path": ""}
        return {"ok": False, "path": ""}

    def launch_mcskill(self) -> Dict[str, Any]:
        self.schedule_save(immediate=True)
        ok, msg = launch_mcskill(self.cfg.mcskill_exe_path)
        self._append_history_entry(
            HistoryEntry(
                timestamp=time.strftime("%H:%M:%S"),
                kind="SYS",
                server="",
                sender="",
                text=msg,
                triggers=[],
                rule_codes=[],
            )
        )
        return {"ok": ok, "message": msg}

    def open_data_dir(self) -> Dict[str, Any]:
        try:
            self.app_dir.mkdir(parents=True, exist_ok=True)
            os.startfile(str(self.app_dir))
            return {"ok": True, "path": str(self.app_dir)}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "path": str(self.app_dir)}

    def open_log_file(self) -> Dict[str, Any]:
        try:
            if not self.log_path.is_file():
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                self.log_path.touch(exist_ok=True)
            os.startfile(str(self.log_path))
            return {"ok": True, "path": str(self.log_path)}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "path": str(self.log_path)}

    def copy_text(self, text: str) -> Dict[str, Any]:
        ok = _set_clipboard_unicode(str(text or ""))
        return {"ok": ok}

    # ------------------------------------------------------------------
    # GitHub App Updater
    # ------------------------------------------------------------------
    def check_or_install_update(self) -> Dict[str, Any]:
        if self._updating:
            return {"started": False, "mode": "busy"}
        if self._pending_update and self._pending_update.has_update:
            self._start_update_install(self._pending_update)
            return {"started": True, "mode": "install"}
        self.start_update_check(silent=False)
        return {"started": True, "mode": "check"}

    def start_update_check(self, silent: bool = False) -> None:
        if self._closing or self._updating:
            return
        if not silent:
            self._update_status = {
                **self._update_status,
                "state": "checking",
                "label": "Проверка GitHub…",
                "btn_text": "Проверка…",
                "error": "",
            }
            self.push_event({"type": "update_status", "update_status": dict(self._update_status)})

        def _worker() -> None:
            info = check_for_update(APP_VERSION)
            if not self._closing:
                self.post_ui(lambda: self._on_update_checked(info, silent))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_checked(self, info: UpdateInfo, silent: bool) -> None:
        if self._closing or self._updating:
            return
        if info.error:
            self._update_status = {
                "state": "error" if not silent else "idle",
                "current_version": APP_VERSION,
                "latest_version": APP_VERSION,
                "has_update": False,
                "label": f"Версия {APP_VERSION} · ошибка сети" if not silent else f"Версия {APP_VERSION} · актуальна",
                "btn_text": "Проверить обновления",
                "progress": 0,
                "error": info.error if not silent else "",
            }
            self.push_event({"type": "update_status", "update_status": dict(self._update_status)})
            return

        if info.has_update:
            self._pending_update = info
            self._update_status = {
                "state": "available",
                "current_version": info.current_version,
                "latest_version": info.latest_version,
                "has_update": True,
                "label": f"Доступна v{info.latest_version} (текущая {info.current_version})",
                "btn_text": f"Установить v{info.latest_version}",
                "progress": 0,
                "error": "",
            }
            self.push_event({"type": "update_status", "update_status": dict(self._update_status)})
            self._append_history_entry(
                HistoryEntry(
                    timestamp=time.strftime("%H:%M:%S"),
                    kind="SYS",
                    server="",
                    sender="",
                    text=f"Доступно обновление v{info.latest_version} на GitHub (раздел «Пути и обновления»)",
                    triggers=[],
                    rule_codes=[],
                )
            )
            return

        self._pending_update = None
        self._update_status = {
            "state": "up_to_date" if not silent else "idle",
            "current_version": APP_VERSION,
            "latest_version": APP_VERSION,
            "has_update": False,
            "label": (
                f"Версия {APP_VERSION} · установлена последняя"
                if not silent
                else f"Версия {APP_VERSION} · актуальна"
            ),
            "btn_text": "Проверить обновления",
            "progress": 0,
            "error": "",
        }
        self.push_event({"type": "update_status", "update_status": dict(self._update_status)})

    def _start_update_install(self, info: UpdateInfo) -> None:
        if self._updating or not info.download_url:
            return
        self.schedule_save(immediate=True)
        self._updating = True
        self._update_status = {
            **self._update_status,
            "state": "downloading",
            "label": "Скачивание с GitHub… 0%",
            "btn_text": "Загрузка…",
            "progress": 0,
            "error": "",
        }
        self.push_event({"type": "update_status", "update_status": dict(self._update_status)})

        def _progress(pct: int) -> None:
            if self._closing:
                return

            def _apply(p: int = pct) -> None:
                self._update_status = {
                    **self._update_status,
                    "state": "downloading",
                    "label": f"Скачивание с GitHub… {p}%",
                    "progress": int(p),
                }
                self.push_event({"type": "update_status", "update_status": dict(self._update_status)})

            self.post_ui(_apply)

        def _worker() -> None:
            try:
                download_and_launch_updater(info.download_url, progress_cb=_progress)
                if not self._closing:
                    self.post_ui(self.request_quit)
            except Exception as exc:
                if not self._closing:
                    err = str(exc)
                    self.post_ui(lambda: self._on_update_failed(err))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_failed(self, err: str) -> None:
        self._updating = False
        self._update_status = {
            **self._update_status,
            "state": "error",
            "label": f"Ошибка: {err[:42]}",
            "btn_text": "Повторить",
            "error": err,
        }
        self.push_event({"type": "update_status", "update_status": dict(self._update_status)})

    # ------------------------------------------------------------------
    # Triggers Pack Sync
    # ------------------------------------------------------------------
    def start_pack_sync(self, manual: bool = True) -> Dict[str, Any]:
        if self._closing or self._syncing_pack:
            return {"started": False}
        self._syncing_pack = True
        if manual:
            self._pack_status = self._build_pack_status(busy=True, state="syncing")
            self.push_event({"type": "pack_status", "pack_status": dict(self._pack_status)})

        pack_url = self.cfg.triggers_pack_url
        cache_path = (
            (self.app_dir / "triggers_pack.json")
            if self._explicit_app_dir is not None
            else config.TRIGGERS_PACK_CACHE_PATH
        )

        def _worker() -> None:
            res = sync_triggers_pack(cache_path=cache_path, url=pack_url, force=manual)
            if not self._closing:
                self.post_ui(lambda: self._on_pack_synced(res, manual))

        threading.Thread(target=_worker, daemon=True).start()
        return {"started": True}

    def _on_pack_synced(self, res: TriggersPackSyncResult, manual: bool) -> None:
        self._syncing_pack = False
        if self._closing:
            return
        if res.error:
            log.warning("Triggers pack sync failed: %s", res.error)
            self._pack_status = self._build_pack_status(
                busy=False,
                state="error" if manual else "idle",
                error=res.error if manual else "",
            )
            self.push_event({"type": "pack_status", "pack_status": dict(self._pack_status)})
            return

        if res.updated:
            self._pack_status = self._build_pack_status(busy=False, state="updated", updated=True)
            self.push_event({"type": "pack_status", "pack_status": dict(self._pack_status)})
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
                    rule_codes=[],
                )
            )
        elif manual:
            self._pack_status = self._build_pack_status(busy=False, state="up_to_date")
            self.push_event({"type": "pack_status", "pack_status": dict(self._pack_status)})
        else:
            self._pack_status = self._build_pack_status(busy=False, state="idle")
            self.push_event({"type": "pack_status", "pack_status": dict(self._pack_status)})

    # ------------------------------------------------------------------
    # Rules DB Sync (GitHub -> mcskill.net web fallback on manual)
    # ------------------------------------------------------------------
    def start_rules_sync(self, manual: bool = True) -> Dict[str, Any]:
        if self._closing or self._syncing_rules:
            return {"started": False}
        self._syncing_rules = True
        if manual:
            self._rules_sync_status = {
                "busy": True,
                "state": "syncing",
                "label": "Синхронизация…",
                "error": "",
            }
            self.push_event({"type": "rules_status", "rules_meta": self.get_rules_meta()})

        db_url = (self.cfg.rules_db_url or "").strip() or DEFAULT_RULES_DB_URL
        dest_path = self.rules_catalog.cache_db_path
        bundled_path = resolve_bundled_rules_db_path()
        cur_ver = self.rules_catalog.version
        cur_sha = self.rules_catalog.sha256

        def _worker() -> None:
            result = sync_rules_db_from_github(
                url=db_url,
                dest_path=dest_path,
                current_version=cur_ver,
                current_sha256=cur_sha,
                timeout=10,
                force=manual,
            )
            merged_db: Optional[dict] = None
            web_stats: Optional[dict] = None

            if result.get("status") == "error" and manual:
                try:
                    fetched = fetch_mcskill_rules_from_web(timeout=12)
                    base_db = _read_json_dict(dest_path) or _read_json_dict(bundled_path) or {}
                    merged_db, web_stats = merge_rules_db(base_db, fetched)
                    result = {
                        "updated": True,
                        "status": "updated",
                        "version": str(merged_db.get("version", cur_ver)),
                        "rule_count": int(web_stats.get("total", len(merged_db.get("rules", [])))),
                        "source": "mcskill.net",
                        "error": "",
                    }
                except Exception as exc:
                    result["error"] = f"{result.get('error', '')}; web: {exc}".strip("; ")

            if not self._closing:
                self.post_ui(lambda: self._on_rules_synced(result, merged_db, web_stats, manual))

        threading.Thread(target=_worker, daemon=True).start()
        return {"started": True}

    def _on_rules_synced(
        self,
        result: dict,
        merged_db: Optional[dict],
        web_stats: Optional[dict],
        manual: bool,
    ) -> None:
        self._syncing_rules = False
        if self._closing:
            return
        status = str(result.get("status", "error"))
        err = str(result.get("error", ""))

        if status == "updated":
            try:
                if merged_db is not None:
                    self.rules_catalog.replace_synced_db(merged_db)
                else:
                    self.rules_catalog.reload()
                self.rules_search.rebuild()
            except Exception as exc:
                log.warning("Rules DB reload error: %s", exc)
                self._rules_sync_status = {
                    "busy": False,
                    "state": "error",
                    "label": "Ошибка применения базы",
                    "error": str(exc),
                }
                self.push_event({"type": "rules_status", "rules_meta": self.get_rules_meta()})
                return

            ver = self.rules_catalog.version
            total = len(self.rules_catalog.rules)
            src = result.get("source", self.rules_catalog.source)
            self._rules_sync_status = {
                "busy": False,
                "state": "updated",
                "label": f"v{ver} · {total} правил · обновл. ({src})",
                "error": "",
            }
            self.push_event({"type": "rules_status", "rules_meta": self.get_rules_meta()})
            extra = (
                f" (+{web_stats.get('added', 0)}, изм. {web_stats.get('updated', 0)})"
                if web_stats
                else ""
            )
            self._append_history_entry(
                HistoryEntry(
                    timestamp=time.strftime("%H:%M:%S"),
                    kind="SYS",
                    server="",
                    sender="",
                    text=f"База правил обновлена ({src}): v{ver}, {total} правил{extra}",
                    triggers=[],
                    rule_codes=[],
                )
            )
            return

        if status == "up_to_date":
            label = f"{self._format_rules_label()} · актуальна" if manual else self._format_rules_label()
            self._rules_sync_status = {
                "busy": False,
                "state": "up_to_date" if manual else "idle",
                "label": label,
                "error": "",
            }
            self.push_event({"type": "rules_status", "rules_meta": self.get_rules_meta()})
            return

        log.warning("Rules DB sync failed: %s", err)
        if manual:
            ver = self.rules_catalog.version or "0.0.0"
            self._rules_sync_status = {
                "busy": False,
                "state": "error",
                "label": f"v{ver} · ошибка сети",
                "error": err,
            }
            self.push_event({"type": "rules_status", "rules_meta": self.get_rules_meta()})

    # ------------------------------------------------------------------
    # Process Polling & Log Tailing
    # ------------------------------------------------------------------
    def _poll_processes(self, initial: bool = False) -> None:
        if self._closing or self._poll_inflight:
            return
        self._poll_inflight = True
        clients_dir = self.cfg.clients_dir
        custom_log = self.cfg.custom_log_path

        def _worker() -> None:
            state: Optional[ProcessState] = None
            try:
                state = inspect_runtime(clients_dir, custom_log)
            except Exception as exc:
                log.warning("inspect_runtime error: %s", exc)
            finally:
                if not self._closing:
                    self.post_ui(lambda: self._apply_process_state(state, initial))
                else:
                    self._poll_inflight = False

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_process_state(self, state: Optional[ProcessState], initial: bool) -> None:
        self._poll_inflight = False
        if self._closing or state is None:
            return
        self.proc_state = state

        self.push_event(
            {
                "type": "runtime",
                "runtime": self.get_runtime_snapshot(),
                "stats": self.get_stats_snapshot(),
            }
        )

        if state.client_name != self._last_active_client:
            self._last_active_client = state.client_name
            self.push_event({"type": "rules_status", "rules_meta": self.get_rules_meta()})

        if state.active_log_path and self.tailer.current_path != state.active_log_path:
            self.tailer.attach(state.active_log_path, from_end=True)
            if not initial:
                client = state.client_name or "не найден"
                self._append_history_entry(
                    HistoryEntry(
                        timestamp=time.strftime("%H:%M:%S"),
                        kind="SYS",
                        server="",
                        sender="",
                        text=f"Подключён лог {state.active_log_path.name} ({client})",
                        triggers=[],
                        rule_codes=[],
                    )
                )

    def _tick_tail_once(self) -> None:
        if self._closing or self.paused or self.proc_state is None:
            return
        should_read = (not self.cfg.only_when_java_running) or self.proc_state.java_running
        if not should_read:
            return
        lines = self.tailer.read_new_lines()
        for raw in lines:
            msg = parse_chat_line(raw)
            if msg is not None:
                self._handle_chat_message(msg)

    def _handle_chat_message(self, msg: ChatMessage) -> None:
        active_nick = self.proc_state.detected_nick if self.proc_state else ""
        should_notify, matched, alert_kind = evaluate_alert(
            msg, self.cfg, active_nick, warp_tracker=self.warp_tracker
        )
        if not should_notify:
            return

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

        rule_codes: List[str] = []
        for lbl in matched:
            for code in self.rules_catalog.resolve_rule_codes_for_trigger(lbl):
                if code not in rule_codes:
                    rule_codes.append(code)

        entry_kind = alert_kind
        if alert_kind == "TRIGGER" and _is_auto_rule_trigger(matched, rule_codes):
            entry_kind = "RULE"

        ts = msg.timestamp or time.strftime("%H:%M:%S")
        self._append_history_entry(
            HistoryEntry(
                timestamp=ts,
                kind=entry_kind,
                server=msg.server,
                sender=msg.sender,
                text=msg.text,
                triggers=matched,
                rule_codes=rule_codes,
            )
        )

        play_alert_sound(alert_kind, self.cfg, force=False)
        self.hud.show(
            PopupPayload(
                alert_kind=entry_kind,
                sender=msg.sender,
                server=msg.server,
                timestamp=ts,
                text=msg.text,
                matched_triggers=matched,
            ),
            self.cfg,
        )


class WebApi:
    """Thin JSON-serializable RPC surface exposed to pywebview `js_api`."""

    def __init__(self, backend: AppBackend) -> None:
        self._backend = backend

    def get_bootstrap(self) -> Dict[str, Any]:
        return self._backend.get_bootstrap()

    def save_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        return self._backend.apply_config_patch(patch)

    def toggle_pause(self) -> Dict[str, Any]:
        return self._backend.toggle_pause()

    def trigger_test_alert(self) -> Dict[str, Any]:
        return self._backend.trigger_test_alert()

    def clear_history(self) -> Dict[str, Any]:
        return self._backend.clear_history()

    def search_rules(self, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self._backend.search_rules(params)

    def get_rule(self, code_or_id: str) -> Dict[str, Any]:
        return self._backend.get_rule(code_or_id)

    def toggle_pin_rule(self, rule_id: str) -> Dict[str, Any]:
        return self._backend.toggle_pin_rule(rule_id)

    def add_custom_rule(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        return self._backend.add_custom_rule(entry)

    def update_custom_rule(self, rule_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        return self._backend.update_custom_rule(rule_id, updates)

    def delete_custom_rule(self, rule_id: str) -> Dict[str, Any]:
        return self._backend.delete_custom_rule(rule_id)

    def sync_rules_db(self, manual: bool = True) -> Dict[str, Any]:
        return self._backend.start_rules_sync(manual=bool(manual))

    def sync_triggers_pack(self, manual: bool = True) -> Dict[str, Any]:
        return self._backend.start_pack_sync(manual=bool(manual))

    def get_active_warp_cooldowns(self) -> List[Dict[str, Any]]:
        return self._backend.get_active_warp_cooldowns()

    def play_test_sound(self, kind: str = "PM") -> Dict[str, Any]:
        return self._backend.play_test_sound(kind)

    def pick_file(self, kind: str) -> Dict[str, Any]:
        return self._backend.pick_file(kind)

    def auto_detect_path(self, kind: str) -> Dict[str, Any]:
        return self._backend.auto_detect_path(kind)

    def launch_mcskill(self) -> Dict[str, Any]:
        return self._backend.launch_mcskill()

    def open_data_dir(self) -> Dict[str, Any]:
        return self._backend.open_data_dir()

    def open_log_file(self) -> Dict[str, Any]:
        return self._backend.open_log_file()

    def copy_text(self, text: str) -> Dict[str, Any]:
        return self._backend.copy_text(text)

    def check_or_install_update(self) -> Dict[str, Any]:
        return self._backend.check_or_install_update()

    def hide_to_tray(self) -> Dict[str, Any]:
        hidden = self._backend.hide_to_tray()
        return {"ok": True, "hidden": hidden}

    def quit_app(self) -> Dict[str, Any]:
        self._backend.request_quit()
        return {"ok": True}

    def mark_ready(self) -> Dict[str, Any]:
        self._backend.mark_ready()
        return {"ok": True}
