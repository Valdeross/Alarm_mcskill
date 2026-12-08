"""Configuration management and McSkill glyph constants."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List

APP_VERSION = "1.0.3"
GITHUB_REPO = "Valdeross/Alarm_mcskill"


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

DEFAULT_MCSKILL_EXE = _detect_default_mcskill_exe()
DEFAULT_CLIENTS_DIR = _detect_default_clients_dir()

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

    # App behavior
    minimize_to_tray: bool = True

    @classmethod
    def from_dict(cls, raw: dict) -> "NotifierConfig":
        defaults = cls()
        data = asdict(defaults)
        if isinstance(raw, dict):
            for key in data:
                if key in raw:
                    data[key] = raw[key]

        data["pm_mode"] = data["pm_mode"] if data["pm_mode"] in ("all", "triggers") else "all"
        data["mod_mode"] = data["mod_mode"] if data["mod_mode"] in ("all", "triggers") else "all"
        if not isinstance(data["triggers"], list):
            data["triggers"] = list(defaults.triggers)
        else:
            data["triggers"] = [str(t).strip() for t in data["triggers"] if str(t).strip()]

        for vol_key in ("sound_volume", "pm_volume", "mod_volume", "trigger_volume"):
            data[vol_key] = max(0, min(100, int(data[vol_key])))

        data["sound_cooldown_sec"] = max(0.0, min(10.0, float(data["sound_cooldown_sec"])))
        data["warp_ad_cooldown_min"] = max(1, min(60, int(data["warp_ad_cooldown_min"])))
        data["popup_duration_sec"] = max(2.0, min(15.0, float(data["popup_duration_sec"])))
        data["popup_opacity"] = max(0.65, min(1.0, float(data["popup_opacity"])))
        data["popup_scale"] = max(0.75, min(1.50, round(float(data["popup_scale"]), 2)))
        data["popup_font_size"] = max(8, min(16, int(data["popup_font_size"])))
        if data["popup_corner"] not in CORNER_LABELS:
            data["popup_corner"] = "bottom-right"

        for k in ("pm_sound_preset", "mod_sound_preset", "trigger_sound_preset"):
            val = str(data[k])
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
    try:
        path.write_text(
            json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass
