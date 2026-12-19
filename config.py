"""Configuration management and McSkill glyph constants."""

from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List

APP_VERSION = "1.0.6"
GITHUB_REPO = "Valdeross/Alarm_mcskill"

_log = logging.getLogger("mcskill_notifier")


def _resolve_app_dir() -> Path:
    """Resolve writable data directory (%LOCALAPPDATA% by default when frozen)."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if (exe_dir / "portable.txt").is_file():
            return exe_dir
        local_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "McSkillChatTrigger"
        local_dir.mkdir(parents=True, exist_ok=True)
        return local_dir
    return Path(__file__).resolve().parent


def _detect_default_mcskill_exe() -> str:
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA", ""))
    candidates = [
        home / "Desktop" / "McSkill.exe",
        home / "OneDrive" / "Desktop" / "McSkill.exe",
        appdata / "McSkill" / "McSkill.exe",
    ]
    for p in candidates:
        if p.is_file():
            return str(p)
    return str(home / "Desktop" / "McSkill.exe")


def _detect_default_clients_dir() -> str:
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA", ""))
    candidates = [
        home / "McSkill" / "clients",
        appdata / "McSkill" / "clients",
    ]
    for p in candidates:
        if p.is_dir():
            return str(p)
    return str(home / "McSkill" / "clients")


APP_DIR = _resolve_app_dir()
CONFIG_PATH = APP_DIR / "config.json"
SOUNDS_CACHE_DIR = APP_DIR / "sounds_cache"
LOG_PATH = APP_DIR / "notifier.log"
TRIGGERS_PACK_CACHE_PATH = APP_DIR / "triggers_pack.json"

DEFAULT_MCSKILL_EXE = _detect_default_mcskill_exe()
DEFAULT_CLIENTS_DIR = _detect_default_clients_dir()
DEFAULT_RULES_DB_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/rules_db.json"
ALLOWED_RULE_DURATIONS = ("30m", "1h", "2h", "6h", "1d", "7d")

# next_chat channel bitmap glyphs
GLYPH_LOCAL = "\ua401"   # ꐁ
GLYPH_GLOBAL = "\ua402"  # ꐂ
GLYPH_MOD = "\ua403"     # ꐃ
GLYPH_PM = "\ua404"      # ꐄ
GLYPH_INFO = "\ua431"    # ꐱ
GLYPH_ERROR = "\ua439"   # ꐹ

# next_essentials rank/group glyphs (from assets/next_essentials/font/default.json)
RANK_GLYPHS: Dict[str, str] = {
    "\ua446": "Игрок",
    "\ua406": "Pro",
    "\ua407": "Vip",
    "\ua450": "Gold",
    "\ua451": "Grand",
    "\ua452": "Deluxe",
    "\ua453": "Mod",
    "\ua454": "TrueMod",
    "\ua455": "Sponsor",
    "\ua316": "Helper1",
    "\ua315": "Helper2",
    "\ua314": "Moder",
    "\ua313": "StModer",
    "\ua312": "GM",
    "\ua311": "GD",
    "\ua310": "Curator",
    "\ua30e": "Admin",
    "\ua30f": "TechAdmin",
    "\ua430": "Novice",
    "\ua43a": "Media",
    "\ua443": "Girl",
    # Enthusiasm server badges
    "\ua459": "Ruby",
    "\ua45a": "Sapphire",
    "\ua45c": "Adamant",
    "\ua45e": "Titan",
    "\ua45d": "Chaos",
    "\ua45f": "Infinity",
    "\ua351": "Helper",
    "\ua350": "Moder",
    "\ua34e": "StModer",
    "\ua34d": "GM",
    "\ua34c": "GD",
    "\ua32d": "Curator",
    "\ua34a": "Admin",
    "\ua34b": "TechAdmin",
    "\ua355": "Newbie",
    "\ua353": "Media",
}

SOUND_PRESETS: Dict[str, str] = {
    "marimba_warm": "Тёплая маримба",
    "wood_tap": "Тихий стук по дереву",
    "water_drop": "Капля воды",
    "velvet_chord": "Бархатный аккорд",
    "glass_dew": "Стеклянная роса",
    "breath_pulse": "Ночной импульс",
    "custom": "Свой .wav файл",
    "none": "Без звука",
}

_LEGACY_PRESET_MAP: Dict[str, str] = {
    "pm_chime": "marimba_warm",
    "mod_pulse": "wood_tap",
    "trigger_bell": "velvet_chord",
    "soft_ping": "water_drop",
}

CORNER_LABELS: Dict[str, str] = {
    "bottom-right": "Правый нижний",
    "top-right": "Правый верхний",
    "bottom-left": "Левый нижний",
    "top-left": "Левый верхний",
}


def _safe_bool(val: Any, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off", ""):
            return False
    return default


def _safe_int(val: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(val, bool) or val is None:
        return default
    try:
        parsed = int(round(float(val)))
    except (TypeError, ValueError, OverflowError):
        return default
    return max(lo, min(hi, parsed))


def _safe_float(val: Any, default: float, lo: float, hi: float) -> float:
    if isinstance(val, bool) or val is None:
        return default
    try:
        parsed = float(val)
    except (TypeError, ValueError, OverflowError):
        return default
    if parsed != parsed:  # NaN guard
        return default
    return max(lo, min(hi, parsed))


def _safe_str(val: Any, default: str) -> str:
    return val if isinstance(val, str) else default


@dataclass
class NotifierConfig:
    mcskill_exe_path: str = DEFAULT_MCSKILL_EXE
    clients_dir: str = DEFAULT_CLIENTS_DIR
    custom_log_path: str = ""
    only_when_java_running: bool = True

    # Channels & trigger modes ("all" | "triggers")
    pm_enabled: bool = True
    pm_mode: str = "all"

    mod_enabled: bool = True
    mod_mode: str = "all"

    global_local_triggers_enabled: bool = False

    triggers: List[str] = field(default_factory=list)
    use_regex: bool = False
    mcskill_rules_enabled: bool = True
    mcskill_caps_enabled: bool = False
    warp_ad_enabled: bool = True
    warp_ad_cooldown_min: int = 10
    ignore_own_messages: bool = True
    player_nick: str = ""

    # Sound settings (gentle acoustic defaults)
    sound_enabled: bool = True
    sound_volume: int = 65
    pm_volume: int = 75
    mod_volume: int = 70
    trigger_volume: int = 80
    sound_cooldown_sec: float = 1.5
    pm_sound_preset: str = "marimba_warm"
    mod_sound_preset: str = "wood_tap"
    trigger_sound_preset: str = "velvet_chord"
    custom_wav_path: str = ""

    # HUD mini-window settings
    popup_enabled: bool = True
    popup_corner: str = "bottom-right"
    popup_duration_sec: float = 6.0
    popup_opacity: float = 0.94
    popup_click_through: bool = False
    popup_scale: float = 1.0
    popup_font_size: int = 9

    # App behavior & remote trigger pack / rules db sync
    minimize_to_tray: bool = True
    auto_update_triggers_pack: bool = True
    triggers_pack_url: str = ""
    auto_update_rules_db: bool = True
    rules_db_url: str = DEFAULT_RULES_DB_URL

    # UI preferences & workspace state
    pinned_rules: List[str] = field(default_factory=lambda: ["4.1", "4.2", "4.4"])
    collapsed_nav_groups: List[str] = field(default_factory=list)
    selected_rule_duration: str = "1h"
    window_width: int = 1040
    window_height: int = 720
    ui_theme: str = "dark"

    @classmethod
    def from_dict(cls, raw: dict) -> "NotifierConfig":
        defaults = cls()
        data = asdict(defaults)
        if not isinstance(raw, dict):
            return cls(**data)

        for str_key in (
            "mcskill_exe_path",
            "clients_dir",
            "custom_log_path",
            "player_nick",
            "custom_wav_path",
            "triggers_pack_url",
            "rules_db_url",
        ):
            if str_key in raw:
                data[str_key] = _safe_str(raw[str_key], data[str_key])

        for bool_key in (
            "only_when_java_running",
            "pm_enabled",
            "mod_enabled",
            "global_local_triggers_enabled",
            "use_regex",
            "mcskill_rules_enabled",
            "mcskill_caps_enabled",
            "warp_ad_enabled",
            "ignore_own_messages",
            "sound_enabled",
            "popup_enabled",
            "popup_click_through",
            "minimize_to_tray",
            "auto_update_triggers_pack",
            "auto_update_rules_db",
        ):
            if bool_key in raw:
                data[bool_key] = _safe_bool(raw[bool_key], data[bool_key])

        pm_mode = raw.get("pm_mode", data["pm_mode"])
        data["pm_mode"] = pm_mode if pm_mode in ("all", "triggers") else "all"
        mod_mode = raw.get("mod_mode", data["mod_mode"])
        data["mod_mode"] = mod_mode if mod_mode in ("all", "triggers") else "all"

        raw_triggers = raw.get("triggers")
        if isinstance(raw_triggers, list):
            data["triggers"] = [
                str(t).strip()
                for t in raw_triggers
                if t is not None and not isinstance(t, bool) and str(t).strip()
            ]
        else:
            data["triggers"] = list(defaults.triggers)

        for list_key in ("pinned_rules", "collapsed_nav_groups"):
            raw_list = raw.get(list_key)
            if isinstance(raw_list, list):
                deduped: List[str] = []
                seen = set()
                for item in raw_list:
                    if item is None or isinstance(item, bool):
                        continue
                    s = str(item).strip()
                    if s and s not in seen:
                        seen.add(s)
                        deduped.append(s)
                data[list_key] = deduped
            else:
                data[list_key] = list(getattr(defaults, list_key))

        sel_dur = raw.get("selected_rule_duration", data["selected_rule_duration"])
        if isinstance(sel_dur, str) and sel_dur.strip() in ALLOWED_RULE_DURATIONS:
            data["selected_rule_duration"] = sel_dur.strip()
        else:
            data["selected_rule_duration"] = defaults.selected_rule_duration

        if "window_width" in raw:
            data["window_width"] = _safe_int(raw["window_width"], data["window_width"], 900, 3840)
        if "window_height" in raw:
            data["window_height"] = _safe_int(raw["window_height"], data["window_height"], 660, 2160)

        ui_theme = str(raw.get("ui_theme", data["ui_theme"]) or "dark").strip().lower()
        data["ui_theme"] = ui_theme if ui_theme in ("dark", "light") else "dark"

        for vol_key in ("sound_volume", "pm_volume", "mod_volume", "trigger_volume"):
            if vol_key in raw:
                data[vol_key] = _safe_int(raw[vol_key], data[vol_key], 0, 100)

        if "sound_cooldown_sec" in raw:
            data["sound_cooldown_sec"] = _safe_float(raw["sound_cooldown_sec"], data["sound_cooldown_sec"], 0.0, 10.0)
        if "warp_ad_cooldown_min" in raw:
            data["warp_ad_cooldown_min"] = _safe_int(raw["warp_ad_cooldown_min"], data["warp_ad_cooldown_min"], 1, 60)
        if "popup_duration_sec" in raw:
            data["popup_duration_sec"] = _safe_float(raw["popup_duration_sec"], data["popup_duration_sec"], 2.0, 15.0)
        if "popup_opacity" in raw:
            data["popup_opacity"] = _safe_float(raw["popup_opacity"], data["popup_opacity"], 0.65, 1.0)
        if "popup_scale" in raw:
            data["popup_scale"] = round(_safe_float(raw["popup_scale"], data["popup_scale"], 0.75, 1.50), 2)
        if "popup_font_size" in raw:
            data["popup_font_size"] = _safe_int(raw["popup_font_size"], data["popup_font_size"], 8, 16)

        corner = raw.get("popup_corner", data["popup_corner"])
        data["popup_corner"] = corner if corner in CORNER_LABELS else "bottom-right"

        for k in ("pm_sound_preset", "mod_sound_preset", "trigger_sound_preset"):
            val = str(raw.get(k, data[k])) if raw.get(k) is not None else data[k]
            if val in _LEGACY_PRESET_MAP:
                val = _LEGACY_PRESET_MAP[val]
            if val not in SOUND_PRESETS:
                val = getattr(defaults, k)
            data[k] = val

        return cls(**data)

    def to_dict(self) -> dict:
        return asdict(self)


def load_config(path: Path = CONFIG_PATH) -> NotifierConfig:
    if not path.exists():
        cfg = NotifierConfig()
        save_config(cfg, path)
        return cfg
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return NotifierConfig.from_dict(raw)
    except Exception:
        return NotifierConfig()


def save_config(cfg: NotifierConfig, path: Path = CONFIG_PATH) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(
            json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, path)
    except Exception as exc:
        _log.warning("Failed to save config to %s: %s", path, exc)
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
