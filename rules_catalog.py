"""Offline-first catalog manager for McSkill project rules and custom server rules."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from rules_sync import _is_newer_version, _parse_ver_tuple, validate_rules_db_payload

_log = logging.getLogger("mcskill_notifier")

_RE_LEADING_CODE = re.compile(r"^\s*(\d{1,2}\.\d{1,2}(?:\.\d{1,2})?)")

QUICK_TAGS: Tuple[str, ...] = (
    "Чат",
    "Мат и оск",
    "Реклама",
    "Варп",
    "Экономика",
    "Гриферство",
    "Баги и читы",
    "PvP",
    "RMT",
    "Привилегии",
    "Жалобы",
)

# Static safety fallback mapping so resolve_rule_codes_for_trigger works even with minimal data.
_BUILTIN_TRIGGER_MAP: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("4.2 Реклама/Ссылка", ("4.2", "4.5", "policy")),
    ("4.2 Мат", ("4.2", "policy")),
    ("4.2 Банворд", ("4.2", "policy")),
    ("4.2 Оскорбление", ("4.2", "policy")),
    ("4.2 Угрозы", ("4.2", "policy")),
    ("4.2 Политика/Розжиг", ("4.2", "policy")),
    ("4.2 Нарко/18+", ("4.2", "policy")),
    ("4.1 Капс", ("4.1",)),
    ("4.4 Варп", ("4.4",)),
    ("RMT / Реал", ("2.1", "1.2")),
    ("Читы / Дюп", ("4.3", "7.1", "7.3")),
)


def resolve_bundled_rules_db_path() -> Path:
    """Resolve rules_db.json shipped inside PyInstaller bundle or source directory."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            return Path(meipass) / "rules_db.json"
        return Path(sys.executable).resolve().parent / "rules_db.json"
    return Path(__file__).resolve().parent / "rules_db.json"


def _default_app_dir() -> Path:
    try:
        import config  # type: ignore

        app_dir = getattr(config, "APP_DIR", None)
        if app_dir is not None:
            return Path(app_dir)
    except Exception:
        pass
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app) / "McSkillChatTrigger"


def _as_str_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    out: List[str] = []
    for item in value:
        if isinstance(item, str):
            s = item.strip()
            if s:
                out.append(s)
    return out


def _atomic_write_json(path: Path, payload: Any) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp_path, path)


@dataclass
class RuleEntry:
    """Structured representation of a single McSkill or custom server rule."""

    id: str
    code: str
    group: str = "general"
    section_id: str = ""
    section_title: str = ""
    title: str = ""
    text: str = ""
    policy_ref: bool = False
    sanction_hint: str = ""
    command_templates: List[str] = field(default_factory=list)
    keywords: List[str] = field(default_factory=list)
    slang: List[str] = field(default_factory=list)
    legacy_codes: List[str] = field(default_factory=list)
    examples: List[str] = field(default_factory=list)
    detector_labels: List[str] = field(default_factory=list)
    server_extra: bool = False
    server_name: str = ""
    notes: str = ""
    is_custom: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "code": self.code,
            "group": self.group,
            "section_id": self.section_id,
            "section_title": self.section_title,
            "title": self.title,
            "text": self.text,
            "policy_ref": self.policy_ref,
            "sanction_hint": self.sanction_hint,
            "command_templates": list(self.command_templates),
            "keywords": list(self.keywords),
            "slang": list(self.slang),
            "legacy_codes": list(self.legacy_codes),
            "examples": list(self.examples),
            "detector_labels": list(self.detector_labels),
            "server_extra": self.server_extra,
            "server_name": self.server_name,
            "notes": self.notes,
            "is_custom": self.is_custom,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RuleEntry":
        rid = str(data.get("id", "")).strip()
        code = str(data.get("code", "")).strip() or rid
        if not rid:
            rid = f"custom:{code}" if data.get("is_custom") else code
        group = str(data.get("group", "general")).strip() or "general"
        if group not in ("policy", "general", "privileges", "staff", "server_extra"):
            group = "server_extra" if data.get("server_extra") else "general"
        return cls(
            id=rid,
            code=code,
            group=group,
            section_id=str(data.get("section_id", "")).strip(),
            section_title=str(data.get("section_title", "")).strip(),
            title=str(data.get("title", "")).strip(),
            text=str(data.get("text", "")).strip(),
            policy_ref=bool(data.get("policy_ref", False)),
            sanction_hint=str(data.get("sanction_hint", "")).strip(),
            command_templates=_as_str_list(data.get("command_templates")),
            keywords=_as_str_list(data.get("keywords")),
            slang=_as_str_list(data.get("slang")),
            legacy_codes=_as_str_list(data.get("legacy_codes")),
            examples=_as_str_list(data.get("examples")),
            detector_labels=_as_str_list(data.get("detector_labels")),
            server_extra=bool(data.get("server_extra", group == "server_extra")),
            server_name=str(data.get("server_name", "")).strip(),
            notes=str(data.get("notes", "")).strip(),
            is_custom=bool(data.get("is_custom", False)),
        )


def _canonical_sha256(data: dict) -> str:
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


class RulesCatalog:
    """
    Loads and merges three rule layers:
    1. Bundled offline `rules_db.json`
    2. Cached synced `app_dir / "rules_db.json"` (when valid & version >= bundled)
    3. User custom rules `app_dir / "custom_rules.json"` (overrides by id or appends)
    """

    def __init__(
        self,
        app_dir: Optional[Path] = None,
        bundled_path: Optional[Path] = None,
    ) -> None:
        self.app_dir: Path = Path(app_dir) if app_dir is not None else _default_app_dir()
        self.bundled_path: Path = (
            Path(bundled_path) if bundled_path is not None else resolve_bundled_rules_db_path()
        )
        self.cache_db_path: Path = self.app_dir / "rules_db.json"
        self.custom_rules_path: Path = self.app_dir / "custom_rules.json"

        self.version: str = "0.0.0"
        self.updated_at: str = ""
        self.source_url: str = "https://mcskill.net/rules"
        self.source: str = "empty"
        self.sha256: str = ""
        self.project_policy: List[str] = []
        self.principles: List[str] = []
        self.sections: List[Dict[str, Any]] = []
        self.synonyms: Dict[str, List[str]] = {}
        self.rules: List[RuleEntry] = []

        self._by_id: Dict[str, RuleEntry] = {}
        self._by_code: Dict[str, List[RuleEntry]] = {}
        self._detector_map: Dict[str, List[str]] = {}
        self._custom_raw: List[Dict[str, Any]] = []

        self.reload()

    def _read_db_file(self, path: Path) -> Optional[dict]:
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            ok, err = validate_rules_db_payload(data)
            if not ok:
                _log.warning("Invalid rules_db %s: %s", path, err)
                return None
            return data
        except Exception as exc:
            _log.warning("Failed to read rules_db %s: %s", path, exc)
            return None

    def _read_custom_rules_file(self) -> List[Dict[str, Any]]:
        if not self.custom_rules_path.is_file():
            return []
        try:
            raw = json.loads(self.custom_rules_path.read_text(encoding="utf-8"))
            items = raw.get("rules", []) if isinstance(raw, dict) else raw
            if not isinstance(items, list):
                return []
            valid: List[Dict[str, Any]] = []
            for item in items:
                if isinstance(item, dict) and str(item.get("code", "")).strip():
                    entry = dict(item)
                    entry["is_custom"] = True
                    valid.append(entry)
            return valid
        except Exception as exc:
            _log.warning("Failed to read custom_rules %s: %s", self.custom_rules_path, exc)
            return []

    def _save_custom_rules_file(self) -> None:
        payload = {
            "schema_version": 1,
            "rules": self._custom_raw,
        }
        _atomic_write_json(self.custom_rules_path, payload)

    def _choose_base_db(self) -> Tuple[Optional[dict], str]:
        bundled = self._read_db_file(self.bundled_path)
        cached = self._read_db_file(self.cache_db_path)

        if bundled is not None and cached is not None:
            b_ver = str(bundled.get("version", "0.0.0"))
            c_ver = str(cached.get("version", "0.0.0"))
            if _is_newer_version(c_ver, b_ver) or _parse_ver_tuple(c_ver) == _parse_ver_tuple(b_ver):
                return cached, "cache"
            return bundled, "bundled"
        if cached is not None:
            return cached, "cache"
        if bundled is not None:
            return bundled, "bundled"
        return None, "empty"

    def _rebuild_indexes(self) -> None:
        self._by_id = {}
        self._by_code = {}
        self._detector_map = {}

        for entry in self.rules:
            self._by_id[entry.id.lower()] = entry
            code_key = entry.code.lower()
            self._by_code.setdefault(code_key, []).append(entry)
            for lbl in entry.detector_labels:
                lbl_key = lbl.strip().lower()
                if not lbl_key:
                    continue
                bucket = self._detector_map.setdefault(lbl_key, [])
                if entry.id not in bucket:
                    bucket.append(entry.id)

        # Prefer policy/general over server_extra when resolving duplicate codes like "4.2"
        group_order = {"policy": 0, "general": 1, "privileges": 2, "staff": 3, "server_extra": 4}
        for bucket in self._by_code.values():
            bucket.sort(key=lambda r: (1 if r.server_extra else 0, group_order.get(r.group, 5)))

    def reload(self) -> None:
        """Reload bundled, cached synced, and custom rule layers."""
        base_db, source = self._choose_base_db()
        if base_db is None:
            self.version = "0.0.0"
            self.updated_at = ""
            self.source_url = "https://mcskill.net/rules"
            self.source = "empty"
            self.sha256 = ""
            self.project_policy = []
            self.principles = []
            self.sections = []
            self.synonyms = {}
            self.rules = []
        else:
            self.version = str(base_db.get("version", "0.0.0")).strip() or "0.0.0"
            self.updated_at = str(base_db.get("updated_at", "")).strip()
            self.source_url = str(base_db.get("source_url", "https://mcskill.net/rules")).strip()
            self.source = source
            self.sha256 = _canonical_sha256(base_db)
            self.project_policy = _as_str_list(base_db.get("project_policy"))
            self.principles = _as_str_list(base_db.get("principles"))
            self.sections = [
                dict(s) for s in (base_db.get("sections") or []) if isinstance(s, dict)
            ]
            raw_syn = base_db.get("synonyms")
            self.synonyms = {}
            if isinstance(raw_syn, dict):
                for k, v in raw_syn.items():
                    if isinstance(k, str) and isinstance(v, list):
                        self.synonyms[k.strip().lower()] = _as_str_list(v)
            self.rules = [
                RuleEntry.from_dict(r)
                for r in (base_db.get("rules") or [])
                if isinstance(r, dict) and (r.get("id") or r.get("code"))
            ]

        self._custom_raw = self._read_custom_rules_file()
        if self._custom_raw:
            idx_by_id = {r.id: i for i, r in enumerate(self.rules)}
            for raw_c in self._custom_raw:
                entry = RuleEntry.from_dict(raw_c)
                if entry.id in idx_by_id:
                    self.rules[idx_by_id[entry.id]] = entry
                else:
                    idx_by_id[entry.id] = len(self.rules)
                    self.rules.append(entry)

        self._rebuild_indexes()

    def get_rule(self, code_or_id: str) -> Optional[RuleEntry]:
        """Look up a rule by exact id, code, or normalized code (prefers core rules over server_extra)."""
        key = (code_or_id or "").strip().lower()
        if not key:
            return None
        if key in self._by_id:
            return self._by_id[key]
        if key in self._by_code:
            return self._by_code[key][0]
        # Allow "п.п. 4.2" / "4,2"
        norm = re.sub(r"^(?:п\.?\s*п\.?\s*|правило\s+|пункт\s+)", "", key).replace(",", ".").strip()
        if norm in self._by_id:
            return self._by_id[norm]
        if norm in self._by_code:
            return self._by_code[norm][0]
        return None

    def list_sections(self, group: str = "all") -> List[Dict[str, Any]]:
        """Return section metadata dicts filtered by group if provided."""
        if not group or group == "all":
            return [dict(s) for s in self.sections]
        return [dict(s) for s in self.sections if s.get("group") == group]

    def list_quick_tags(self) -> List[str]:
        """Return curated quick-filter tags for the Rules Search UI."""
        return list(QUICK_TAGS)

    def list_servers(self) -> List[str]:
        """Return sorted unique server names present in server_extra rules."""
        servers = {r.server_name for r in self.rules if r.server_extra and r.server_name}
        return sorted(servers)

    def add_custom_rule(self, entry: Dict[str, Any]) -> RuleEntry:
        """Create and persist a custom rule in app_dir/custom_rules.json."""
        if not isinstance(entry, dict):
            raise ValueError("Правило должно быть словарём")
        code = str(entry.get("code", "")).strip()
        if not code:
            raise ValueError("Укажите номер/код правила")

        payload = dict(entry)
        rid = str(payload.get("id", "")).strip()
        if not rid:
            slug = re.sub(r"[^a-zа-яё0-9]+", "_", code.lower()).strip("_") or "rule"
            rid = f"custom:{slug}:{uuid.uuid4().hex[:6]}"
        payload["id"] = rid
        payload["code"] = code
        payload["is_custom"] = True
        if not payload.get("group"):
            payload["group"] = "server_extra" if payload.get("server_name") else "general"
        if payload["group"] == "server_extra":
            payload["server_extra"] = True
        if not payload.get("section_title"):
            srv = str(payload.get("server_name", "")).strip()
            payload["section_title"] = f"{srv} — Пользовательские правила" if srv else "Пользовательские правила"

        new_entry = RuleEntry.from_dict(payload)
        self._custom_raw = [r for r in self._custom_raw if str(r.get("id", "")) != new_entry.id]
        self._custom_raw.append(new_entry.to_dict())
        self._save_custom_rules_file()
        self.reload()
        return self.get_rule(new_entry.id) or new_entry

    def update_custom_rule(self, rule_id: str, updates: Dict[str, Any]) -> Optional[RuleEntry]:
        """Update an existing custom rule by id and persist changes."""
        target_id = (rule_id or "").strip()
        if not target_id or not isinstance(updates, dict):
            return None
        for idx, raw in enumerate(self._custom_raw):
            if str(raw.get("id", "")).strip() == target_id:
                merged = dict(raw)
                merged.update(updates)
                merged["id"] = target_id
                merged["is_custom"] = True
                if merged.get("group") == "server_extra":
                    merged["server_extra"] = True
                validated = RuleEntry.from_dict(merged)
                self._custom_raw[idx] = validated.to_dict()
                self._save_custom_rules_file()
                self.reload()
                return self.get_rule(target_id)
        return None

    def delete_custom_rule(self, rule_id: str) -> bool:
        """Delete a custom rule by id. Returns True if removed."""
        target_id = (rule_id or "").strip()
        if not target_id:
            return False
        before = len(self._custom_raw)
        self._custom_raw = [r for r in self._custom_raw if str(r.get("id", "")).strip() != target_id]
        if len(self._custom_raw) == before:
            return False
        self._save_custom_rules_file()
        self.reload()
        return True

    def replace_synced_db(self, db_dict: Dict[str, Any]) -> None:
        """Validate, atomically write synced rules_db.json to app_dir, and reload."""
        ok, err = validate_rules_db_payload(db_dict)
        if not ok:
            raise ValueError(err)
        _atomic_write_json(self.cache_db_path, db_dict)
        self.reload()

    def resolve_rule_codes_for_trigger(self, label: str) -> List[str]:
        """
        Map a rules_detector violation label (e.g. '4.2 Реклама/Ссылка', 'RMT / Реал',
        '4.4 Варп shop (1м20с < 10м)') to ordered unique rule ids/codes.
        """
        raw = (label or "").strip()
        if not raw:
            return []
        low = raw.lower()
        found: List[str] = []

        def _add(code: str) -> None:
            c = code.strip()
            if c and c not in found:
                found.append(c)

        # 1. Exact detector_labels match from built-in canonical order first (for stable primary code),
        #    then catalog detector_labels (handles custom/extra mappings).
        for prefix, codes in _BUILTIN_TRIGGER_MAP:
            p_low = prefix.lower()
            if low == p_low or low.startswith(p_low):
                for code in codes:
                    _add(code)

        if low in self._detector_map:
            for code in self._detector_map[low]:
                _add(code)

        # 2. Prefix/keyword match against catalog detector_labels (handles "4.4 Варп <name> (...)")
        for lbl_key, codes in self._detector_map.items():
            if lbl_key and (low.startswith(lbl_key) or lbl_key in low):
                for code in codes:
                    _add(code)

        # 3. Leading rule code (e.g. "4.1 Капс", "4.2 Мат", "4.4 Варп ...")
        m = _RE_LEADING_CODE.match(raw)
        if m:
            _add(m.group(1))

        # 4. Built-in substring fallbacks
        for prefix, codes in _BUILTIN_TRIGGER_MAP:
            p_low = prefix.lower()
            if p_low in low:
                for code in codes:
                    _add(code)

        # 5. Semantic keyword fallbacks
        if "rmt" in low or "реал" in low or "фанпей" in low or "funpay" in low:
            _add("2.1")
            _add("1.2")
        if "чит" in low or "дюп" in low or "багоюз" in low:
            _add("4.3")
            _add("7.1")
            _add("7.3")
        if "реклам" in low or "ссылк" in low:
            _add("4.2")
            _add("4.5")
            _add("policy")
        if "варп" in low:
            _add("4.4")
        if "капс" in low or "флуд" in low or "спам" in low:
            _add("4.1")

        # Keep core code order logical (leading numeric code first, then insertion order, policy last)
        if len(found) > 1:
            def _rank(item: str) -> int:
                if item == "policy":
                    return 2
                if m and item == m.group(1):
                    return 0
                return 1

            found.sort(key=_rank)
        return found


_DEFAULT_CATALOG: Optional[RulesCatalog] = None


def get_default_catalog() -> RulesCatalog:
    global _DEFAULT_CATALOG
    if _DEFAULT_CATALOG is None:
        _DEFAULT_CATALOG = RulesCatalog()
    return _DEFAULT_CATALOG


def resolve_rule_codes_for_trigger(label: str, catalog: Optional[RulesCatalog] = None) -> List[str]:
    """Module-level helper delegating to the provided or default RulesCatalog."""
    cat = catalog if catalog is not None else get_default_catalog()
    return cat.resolve_rule_codes_for_trigger(label)
