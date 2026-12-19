"""McSkill rule 4.2, veiled profanity, ban-words, and hot-reloadable trigger pack detector."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Pattern, Tuple

import config

_log = logging.getLogger("mcskill_notifier")

_WB_L = r"(?<![а-яёa-z0-9])"
_WB_R = r"(?![а-яёa-z0-9])"

_DEFAULT_HOMOGLYPHS: Dict[str, str] = {
    "a": "а",
    "b": "б",
    "e": "е",
    "k": "к",
    "m": "м",
    "h": "н",
    "o": "о",
    "p": "р",
    "c": "с",
    "t": "т",
    "y": "у",
    "x": "х",
    "u": "у",
    "n": "п",
    "r": "г",
    "6": "б",
    "3": "з",
    "0": "о",
    "@": "а",
    "$": "с",
}

_BUILTIN_FALLBACK_DATA: Dict[str, Any] = {
    "version": "1.0.0-fallback",
    "notes": "Minimal built-in fallback rules",
    "homoglyphs": _DEFAULT_HOMOGLYPHS,
    "rules": [
        {
            "label": "4.2 Мат",
            "check_veiled": True,
            "patterns": [
                r"бля(?:т|ть|д|дь)[а-яё]*",
                r"(?:на|по|за|ни|не)?ху[йяеюийл][а-яё]*",
                r"(?:о|а|до|за|при|про|рас|с|под)?пизд[а-яё]*",
                r"(?:за|от|у|до|вы|по|про|на|с|раз|об)?[еёи]б(?:а|ал|ан|ат|ать|ут|уч)[а-яё]*",
            ],
            "words": [],
        }
    ],
    "extra_triggers": [],
    "url_patterns": [r"https?://[^\s]+", r"www\.[^\s]+", r"discord\.gg/[^\s]+", r"t\.me/[^\s]+"],
    "allowed_domains": ["mcskill.net", "mcskill.ru"],
    "contact_ad_patterns": [],
    "safe_caps_acronyms": ["AFK", "PVP", "PVE", "TPS", "FPS", "VIP", "PRO", "MOD", "AE2", "IC2", "GG"],
    "ignored_warps": ["mining", "end", "nether", "spawn", "pvp", "arena", "list", "info", "help"],
}

# Collapse 3+ consecutive single-letter tokens (e.g. "х у й" -> "хуй", "б л я т ь" -> "блять")
_RE_SPACED_LETTERS = re.compile(
    r"(?<![а-яёa-z0-9])(?:[а-яёa-z0-9*]\s+){2,}[а-яёa-z0-9*](?![а-яёa-z0-9])",
    re.IGNORECASE | re.UNICODE,
)
# Strip punctuation/masking symbols inside tokens (e.g. "х.у.й", "п*з*д*ц")
_RE_INWORD_MASK = re.compile(r"(?<=[а-яёa-z0-9])[*._\-!#|/\\~]+(?=[а-яёa-z0-9])", re.IGNORECASE | re.UNICODE)
_RE_REPEAT_CHARS = re.compile(r"([а-яёa-z])\1{2,}", re.IGNORECASE | re.UNICODE)

_RE_CAPS_STRIP = re.compile(r"https?://\S+|/warp\s+(?:tp\s+)?\S+|/\S+", re.IGNORECASE)
_RE_CAPS_EMOTE = re.compile(
    r"(?::|;|=)-?[DPpOo3()]+|(?<![А-ЯЁа-яёA-Za-z0-9])[xX]+[dD]+(?![А-ЯЁа-яёA-Za-z0-9])"
)
_RE_CAPS_TOKENS = re.compile(r"[А-ЯЁа-яёA-Za-z0-9]+")

_RE_WARP_AD = re.compile(
    r"(?<![а-яёa-z0-9])(?:/?warp\s+(?:tp\s+)?([a-z0-9_-]{2,32})|варп\s+(?:тп\s+)?([a-z0-9а-яё_-]{2,32}))(?![а-яёa-z0-9])",
    re.IGNORECASE | re.UNICODE,
)


@dataclass(frozen=True)
class CompiledRulesPack:
    version: str
    notes: str
    source: str
    sha256: str
    rule_count: int
    pattern_count: int
    homoglyphs: Dict[int, str]
    rule_checks: Tuple[Tuple[str, Pattern[str], bool], ...]
    re_url: Optional[Pattern[str]]
    re_allowed_domain: Optional[Pattern[str]]
    re_contact_ad: Optional[Pattern[str]]
    safe_caps_acronyms: FrozenSet[str]
    ignored_warps: FrozenSet[str]


def _parse_ver_tuple(ver: str) -> Tuple[int, ...]:
    cleaned = ver.strip().lstrip("vV")
    nums = [int(x) for x in re.findall(r"\d+", cleaned)]
    return tuple(nums) if nums else (0,)


def _compile_safe_group(
    patterns: List[Any],
    words: List[Any],
    match_mode: str = "word",
) -> Tuple[Optional[Pattern[str]], int]:
    """Compile regex patterns and plain words, safely skipping any malformed pattern."""
    valid_pieces: List[str] = []

    for raw_p in patterns or []:
        if not isinstance(raw_p, str):
            continue
        p = raw_p.strip()
        if not p:
            continue
        try:
            re.compile(p, re.IGNORECASE | re.UNICODE)
            valid_pieces.append(p)
        except re.error as exc:
            _log.warning("Skipping invalid regex in triggers_pack (%r): %s", p, exc)

    for raw_w in words or []:
        if not isinstance(raw_w, str):
            continue
        w = raw_w.strip()
        if not w:
            continue
        escaped = re.sub(r"\s+", r"\\s+", re.escape(w))
        valid_pieces.append(escaped)

    if not valid_pieces:
        return None, 0

    joined = "|".join(valid_pieces)
    expr = f"{_WB_L}(?:{joined}){_WB_R}" if match_mode == "word" else f"(?:{joined})"
    try:
        return re.compile(expr, re.IGNORECASE | re.UNICODE), len(valid_pieces)
    except re.error as exc:
        _log.warning("Failed to compile combined pattern group (%s): %s", match_mode, exc)
        return None, 0


def compile_rules_pack(
    data: dict,
    source: str = "bundled",
    sha256: str = "",
) -> CompiledRulesPack:
    """Validate and compile a triggers_pack.json dictionary into an immutable rules snapshot."""
    if not isinstance(data, dict):
        raise ValueError("Корневой объект пака триггеров должен быть JSON-объектом")
    raw_rules = data.get("rules")
    if not isinstance(raw_rules, list):
        raise ValueError("В паке триггеров отсутствует массив 'rules'")

    raw_homo = data.get("homoglyphs")
    homo_dict: Dict[str, str] = {}
    if isinstance(raw_homo, dict):
        for k, v in raw_homo.items():
            if isinstance(k, str) and len(k) == 1 and isinstance(v, str):
                homo_dict[k] = v
    if not homo_dict:
        homo_dict = dict(_DEFAULT_HOMOGLYPHS)
    homoglyphs_table = str.maketrans(homo_dict)

    rule_checks: List[Tuple[str, Pattern[str], bool]] = []
    total_patterns = 0

    for item in raw_rules:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label", "")).strip()
        if not label:
            continue
        check_veiled = bool(item.get("check_veiled", False))
        match_mode = "substring" if item.get("match_mode") == "substring" else "word"
        patterns = item.get("patterns") if isinstance(item.get("patterns"), list) else []
        words = item.get("words") if isinstance(item.get("words"), list) else []
        compiled, cnt = _compile_safe_group(patterns, words, match_mode=match_mode)
        if compiled is not None:
            rule_checks.append((label, compiled, check_veiled))
            total_patterns += cnt

    raw_extra = data.get("extra_triggers")
    if isinstance(raw_extra, list) and raw_extra:
        extra_pat, extra_cnt = _compile_safe_group([], raw_extra, match_mode="word")
        if extra_pat is not None:
            rule_checks.append(("Пак триггеров", extra_pat, True))
            total_patterns += extra_cnt

    if not rule_checks:
        raise ValueError("В паке триггеров нет ни одного корректного правила")

    url_patterns = data.get("url_patterns") if isinstance(data.get("url_patterns"), list) else []
    re_url, url_cnt = _compile_safe_group(url_patterns, [], match_mode="substring")
    total_patterns += url_cnt

    allowed_raw = data.get("allowed_domains") if isinstance(data.get("allowed_domains"), list) else []
    allowed_escaped = [re.escape(str(d).strip()) for d in allowed_raw if isinstance(d, str) and d.strip()]
    re_allowed_domain, _ = _compile_safe_group(allowed_escaped, [], match_mode="substring")

    contact_patterns = data.get("contact_ad_patterns") if isinstance(data.get("contact_ad_patterns"), list) else []
    re_contact_ad, contact_cnt = _compile_safe_group(contact_patterns, [], match_mode="substring")
    total_patterns += contact_cnt

    raw_acronyms = data.get("safe_caps_acronyms") if isinstance(data.get("safe_caps_acronyms"), list) else []
    safe_caps_acronyms = frozenset(
        str(x).strip().upper() for x in raw_acronyms if isinstance(x, str) and x.strip()
    )

    raw_warps = data.get("ignored_warps") if isinstance(data.get("ignored_warps"), list) else []
    ignored_warps = frozenset(
        str(x).strip().lower() for x in raw_warps if isinstance(x, str) and x.strip()
    )

    canonical_sha = sha256 or hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    version = str(data.get("version", "0.0.0")).strip() or "0.0.0"
    notes = str(data.get("notes", "")).strip()

    return CompiledRulesPack(
        version=version,
        notes=notes,
        source=source,
        sha256=canonical_sha,
        rule_count=len(rule_checks),
        pattern_count=total_patterns,
        homoglyphs=homoglyphs_table,
        rule_checks=tuple(rule_checks),
        re_url=re_url,
        re_allowed_domain=re_allowed_domain,
        re_contact_ad=re_contact_ad,
        safe_caps_acronyms=safe_caps_acronyms,
        ignored_warps=ignored_warps,
    )


def resolve_bundled_pack_path() -> Path:
    """Resolve triggers_pack.json shipped inside the app bundle or source repo."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            cand = Path(meipass) / "triggers_pack.json"
            if cand.is_file():
                return cand
        return Path(sys.executable).resolve().parent / "triggers_pack.json"
    return Path(__file__).resolve().parent / "triggers_pack.json"


def _load_pack_file(path: Optional[Path], source: str) -> Optional[CompiledRulesPack]:
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return compile_rules_pack(data, source=source)
    except Exception as exc:
        _log.warning("Failed to load triggers pack from %s (%s): %s", path, source, exc)
        return None


_ACTIVE_PACK: CompiledRulesPack = compile_rules_pack(_BUILTIN_FALLBACK_DATA, source="fallback")


def get_active_pack() -> CompiledRulesPack:
    return _ACTIVE_PACK


def set_active_pack(pack: CompiledRulesPack) -> None:
    global _ACTIVE_PACK
    _ACTIVE_PACK = pack


def load_initial_pack(
    cache_path: Optional[Path] = None,
    bundled_path: Optional[Path] = None,
) -> CompiledRulesPack:
    """
    Load the newest valid triggers pack between local GitHub cache and bundled pack,
    falling back to minimal built-in rules if neither is readable.
    """
    c_path = cache_path if cache_path is not None else config.TRIGGERS_PACK_CACHE_PATH
    b_path = bundled_path if bundled_path is not None else resolve_bundled_pack_path()

    bundled = _load_pack_file(b_path, "bundled")
    cached = _load_pack_file(c_path, "cache")

    chosen: Optional[CompiledRulesPack] = None
    if cached is not None and bundled is not None:
        if _parse_ver_tuple(cached.version) >= _parse_ver_tuple(bundled.version):
            chosen = cached
        else:
            chosen = bundled
    elif cached is not None:
        chosen = cached
    elif bundled is not None:
        chosen = bundled
    else:
        chosen = compile_rules_pack(_BUILTIN_FALLBACK_DATA, source="fallback")

    set_active_pack(chosen)
    return chosen


def _build_norm_variants(raw: str, pack: CompiledRulesPack) -> Tuple[str, str]:
    """
    Build normalized copies for anti-bypass checks:
    1. homoglyph_norm: lowercase + homoglyphs + repeat collapse ("бллляять" -> "блять")
    2. deobfuscated: homoglyph_norm + spaced single letters + in-word symbol removal
    """
    low = raw.lower()
    homo = _RE_REPEAT_CHARS.sub(r"\1", low.translate(pack.homoglyphs))

    deobf = _RE_SPACED_LETTERS.sub(lambda m: re.sub(r"\s+", "", m.group(0)), homo)
    deobf = _RE_INWORD_MASK.sub("", deobf)
    deobf = _RE_REPEAT_CHARS.sub(r"\1", deobf)
    return homo, deobf


def has_excessive_caps(text: str) -> bool:
    """Detect McSkill 4.1 excessive caps while ignoring URLs, commands, emotes, and safe acronyms."""
    if not text:
        return False
    pack = _ACTIVE_PACK
    cleaned = _RE_CAPS_STRIP.sub("", text)
    cleaned = _RE_CAPS_EMOTE.sub("", cleaned)
    tokens = _RE_CAPS_TOKENS.findall(cleaned)
    filtered = [tok for tok in tokens if tok.upper() not in pack.safe_caps_acronyms]
    letters = [ch for ch in "".join(filtered) if ch.isalpha()]
    if len(letters) < 4:
        return False
    upper_count = sum(1 for ch in letters if ch.isupper())
    ratio = upper_count / len(letters)
    if len(letters) < 8:
        return upper_count >= 4 and ratio >= 0.75
    return ratio >= 0.60


_has_excessive_caps = has_excessive_caps


def detect_mcskill_violations(text: str, check_caps: bool = False) -> List[str]:
    """
    Scan chat message text for McSkill 4.2, veiled profanity, ban-words,
    and project-wide rule violations using the active compiled rules pack.
    """
    if not text or not text.strip():
        return []

    pack = _ACTIVE_PACK
    raw = text.strip()
    homo, deobf = _build_norm_variants(raw, pack)
    violations: List[str] = []

    for label, pattern, check_veiled in pack.rule_checks:
        if pattern.search(raw):
            violations.append(label)
        elif check_veiled and (pattern.search(homo) or pattern.search(deobf)):
            violations.append(label)

    # Check third-party links & off-platform contact advertising (4.2 advertising)
    has_ad = False
    if pack.re_url is not None:
        for m in pack.re_url.finditer(raw):
            url = m.group(0)
            if pack.re_allowed_domain is None or not pack.re_allowed_domain.search(url):
                has_ad = True
                break
    if not has_ad and pack.re_contact_ad is not None and pack.re_contact_ad.search(raw):
        has_ad = True
    if has_ad:
        violations.append("4.2 Реклама/Ссылка")

    if check_caps and has_excessive_caps(raw):
        violations.append("4.1 Капс")

    return violations


def extract_warp_ad(text: str) -> Optional[str]:
    """Extract warp name from chat warp advertisement, or None if not a player warp ad."""
    if not text:
        return None
    m = _RE_WARP_AD.search(text)
    if not m:
        return None
    warp_name = (m.group(1) or m.group(2) or "").strip()
    if not warp_name or warp_name.lower() in _ACTIVE_PACK.ignored_warps:
        return None
    return warp_name


class WarpAdTracker:
    """Tracks per-player warp advertisements and flags repeats faster than cooldown_sec."""

    def __init__(self, cooldown_min: int = 10) -> None:
        self._last_ad_time: Dict[str, float] = {}
        self._last_ad_meta: Dict[str, Tuple[str, str]] = {}
        self.cooldown_min: int = max(1, int(cooldown_min))

    def _effective_cooldown_sec(self, cooldown_sec: Optional[float] = None) -> float:
        if cooldown_sec is not None:
            return max(1.0, float(cooldown_sec))
        return max(1.0, float(self.cooldown_min) * 60.0)

    def check_message(
        self,
        sender: str,
        text: str,
        cooldown_sec: float = 600.0,
        now: Optional[float] = None,
    ) -> Optional[str]:
        warp_name = extract_warp_ad(text)
        if not warp_name:
            return None

        display_sender = sender.strip()
        key = display_sender.lower()
        if not key:
            return None

        eff_cd = max(1.0, float(cooldown_sec))
        self.cooldown_min = max(1, int(round(eff_cd / 60.0)))
        ts = time.monotonic() if now is None else now
        if len(self._last_ad_time) > 64:
            stale_after = max(eff_cd * 2.0, 1200.0)
            self._last_ad_time = {
                k: v for k, v in self._last_ad_time.items() if (ts - v) < stale_after
            }
            self._last_ad_meta = {
                k: m for k, m in self._last_ad_meta.items() if k in self._last_ad_time
            }

        prev = self._last_ad_time.get(key)
        if prev is None or (ts - prev) >= eff_cd:
            self._last_ad_time[key] = ts
            self._last_ad_meta[key] = (display_sender, warp_name)
            return None

        elapsed = max(0, int(round(ts - prev)))
        mins, secs = divmod(elapsed, 60)
        elapsed_str = f"{mins}м{secs:02d}с" if mins else f"{secs}с"
        limit_min = max(1, int(round(eff_cd / 60.0)))
        return f"4.4 Варп {warp_name} ({elapsed_str} < {limit_min}м)"

    def get_active_cooldowns(self, now: Optional[float] = None) -> List[dict]:
        """Return active warp ad cooldowns sorted by remaining_sec descending (most recent first).

        Prunes expired entries using the tracker's current ``cooldown_min``.
        """
        ts = time.monotonic() if now is None else now
        eff_cd = self._effective_cooldown_sec()
        limit_min = max(1, int(round(eff_cd / 60.0)))

        expired_keys: List[str] = []
        active: List[dict] = []

        for key, prev in self._last_ad_time.items():
            elapsed = ts - prev
            if elapsed >= eff_cd:
                expired_keys.append(key)
                continue
            remaining = max(1, int(round(eff_cd - elapsed))) if (eff_cd - elapsed) > 0 else 0
            if remaining <= 0:
                expired_keys.append(key)
                continue
            meta = self._last_ad_meta.get(key)
            if meta is not None:
                display_sender, warp_name = meta
            else:
                display_sender, warp_name = key, ""
            active.append(
                {
                    "sender": display_sender,
                    "warp": warp_name,
                    "remaining_sec": remaining,
                    "cooldown_min": limit_min,
                }
            )

        for key in expired_keys:
            self._last_ad_time.pop(key, None)
            self._last_ad_meta.pop(key, None)

        active.sort(key=lambda item: (-item["remaining_sec"], item["sender"].lower()))
        return active


load_initial_pack()
