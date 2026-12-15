"""McSkill chat log parser, trigger matcher, and incremental log tailer."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import List, Optional, Pattern, Tuple

from config import (
    GLYPH_GLOBAL,
    GLYPH_LOCAL,
    GLYPH_MOD,
    GLYPH_PM,
    NotifierConfig,
    RANK_GLYPHS,
)
from rules_detector import WarpAdTracker, detect_mcskill_violations, has_excessive_caps

_TIME_RE = re.compile(r"^\[(?:\d{2}[^\s\]]+\s+)?(\d{2}:\d{2}:\d{2})(?:\.\d+)?\]")
_CHAT_SPLIT = "[CHAT] "
_MC_COLOR_RE = re.compile(r"§[0-9a-fk-orx]", re.IGNORECASE)
_PUA_GLYPH_RE = re.compile(r"[\uA000-\uA4FF\uE000-\uF8FF]")
_SERVER_TAG_RE = re.compile(r"^\[(s\d+)\]\s*(.*)$")

# Fallback legacy patterns
_LEGACY_PM_ARROW_RE = re.compile(
    r"^(?:\[(?P<srv>s\d+)\]\s*)?(?P<from>[^»:\n]+?)\s*->\s*(?P<to>[^»:\n]+?)\s*(?:»|:)\s*(?P<body>.+)$"
)
_LEGACY_PM_BRACKET_RE = re.compile(
    r"^\[(?P<from>[A-Za-zА-Яа-яЁё0-9_-]+)\s*->\s*(?P<to>Я|Вы|Me|You|[A-Za-zА-Яа-яЁё0-9_-]+)\]\s*(?P<body>.+)$"
)
_LEGACY_WHISPER_RE = re.compile(
    r"^(?P<from>[A-Za-zА-Яа-яЁё0-9_-]+)\s+(?:шепчет вам|whispers to you):\s*(?P<body>.+)$",
    re.IGNORECASE,
)
_LEGACY_MOD_RE = re.compile(
    r"^\[(?:M|Mod|MOD|Мод(?:-чат)?|М|Staff|Helper)\]\s*(?:\[(?P<rank>[^\]]+)\]\s*)?(?:\[[^\]]+\]\s*)*(?P<sender>[A-Za-zА-Яа-яЁё0-9_-]+)\s*[:»]\s*(?P<body>.+)$",
    re.IGNORECASE,
)
_LEGACY_GLOBAL_LOCAL_RE = re.compile(
    r"^\[(?P<chan>G|L|\$|T|Т|Г|Л)\]\s*(?:\[(?P<rank>[^\]]+)\]\s*)?(?:\[[^\]]+\]\s*)*(?P<sender>[A-Za-zА-Яа-яЁё0-9_-]+)\s*[:»]\s*(?P<body>.+)$",
    re.IGNORECASE,
)


def _decode_log_bytes(raw: bytes) -> str:
    """Decode log bytes as UTF-8 with Windows-1251 fallback for older Minecraft clients."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1251", errors="replace")


@dataclass
class ChatMessage:
    timestamp: str
    channel: str          # "PM" | "MOD" | "GLOBAL" | "LOCAL"
    server: str           # e.g. "s13" or ""
    sender: str
    recipient: str        # e.g. "Вы" or other nick for PM
    rank: str             # e.g. "Moder", "Pro", ""
    text: str
    is_outgoing: bool
    raw_chat: str


def strip_mc_formatting(text: str) -> str:
    return _MC_COLOR_RE.sub("", text)


def _extract_rank_and_clean(text: str) -> Tuple[str, str]:
    rank = ""
    for ch in text:
        if ch in RANK_GLYPHS and not rank:
            rank = RANK_GLYPHS[ch]
    cleaned = _PUA_GLYPH_RE.sub("", text)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return rank, cleaned


def parse_chat_line(raw_line: str) -> Optional[ChatMessage]:
    """Parse a single Minecraft log line into a structured ChatMessage if relevant."""
    if _CHAT_SPLIT not in raw_line:
        return None

    ts_match = _TIME_RE.match(raw_line)
    timestamp = ts_match.group(1) if ts_match else ""

    payload = raw_line.split(_CHAT_SPLIT, 1)[1].strip()
    payload = strip_mc_formatting(payload)
    if not payload:
        return None

    first = payload[0]
    if first in (GLYPH_PM, GLYPH_MOD, GLYPH_GLOBAL, GLYPH_LOCAL):
        channel_map = {
            GLYPH_PM: "PM",
            GLYPH_MOD: "MOD",
            GLYPH_GLOBAL: "GLOBAL",
            GLYPH_LOCAL: "LOCAL",
        }
        channel = channel_map[first]
        rest = payload[1:].strip()

        server = ""
        srv_m = _SERVER_TAG_RE.match(rest)
        if srv_m:
            server = srv_m.group(1)
            rest = srv_m.group(2).strip()

        if "»" not in rest:
            return None

        head_raw, body_raw = rest.split("»", 1)
        body_rank, body = _extract_rank_and_clean(body_raw)
        head_rank, head_clean = _extract_rank_and_clean(head_raw)
        rank = head_rank or body_rank

        if channel == "PM" and "->" in head_clean:
            left, right = [part.strip() for part in head_clean.split("->", 1)]
            is_outgoing = left.lower() in ("вы", "you", "я", "me")
            sender = left
            recipient = right
            return ChatMessage(
                timestamp=timestamp,
                channel="PM",
                server=server,
                sender=sender,
                recipient=recipient,
                rank=rank,
                text=body,
                is_outgoing=is_outgoing,
                raw_chat=payload,
            )

        sender = head_clean
        return ChatMessage(
            timestamp=timestamp,
            channel=channel,
            server=server,
            sender=sender,
            recipient="",
            rank=rank,
            text=body,
            is_outgoing=False,
            raw_chat=payload,
        )

    # Legacy / non-glyph McSkill servers (e.g. BunkerTech)
    clean_payload = _PUA_GLYPH_RE.sub("", payload).strip()

    m_mod = _LEGACY_MOD_RE.match(clean_payload)
    if m_mod:
        return ChatMessage(
            timestamp=timestamp,
            channel="MOD",
            server="",
            sender=m_mod.group("sender").strip(),
            recipient="",
            rank=(m_mod.group("rank") or "").strip(),
            text=m_mod.group("body").strip(),
            is_outgoing=False,
            raw_chat=payload,
        )

    m_pm_br = _LEGACY_PM_BRACKET_RE.match(clean_payload)
    if m_pm_br:
        frm = m_pm_br.group("from").strip()
        to = m_pm_br.group("to").strip()
        return ChatMessage(
            timestamp=timestamp,
            channel="PM",
            server="",
            sender=frm,
            recipient=to,
            rank="",
            text=m_pm_br.group("body").strip(),
            is_outgoing=frm.lower() in ("вы", "you", "я", "me"),
            raw_chat=payload,
        )

    m_wh = _LEGACY_WHISPER_RE.match(clean_payload)
    if m_wh:
        return ChatMessage(
            timestamp=timestamp,
            channel="PM",
            server="",
            sender=m_wh.group("from").strip(),
            recipient="Вы",
            rank="",
            text=m_wh.group("body").strip(),
            is_outgoing=False,
            raw_chat=payload,
        )

    m_pm_arr = _LEGACY_PM_ARROW_RE.match(clean_payload)
    if m_pm_arr:
        frm = m_pm_arr.group("from").strip()
        to = m_pm_arr.group("to").strip()
        if to.lower() in ("вы", "я", "you", "me") or frm.lower() in ("вы", "я", "you", "me"):
            return ChatMessage(
                timestamp=timestamp,
                channel="PM",
                server=(m_pm_arr.group("srv") or "").strip(),
                sender=frm,
                recipient=to,
                rank="",
                text=m_pm_arr.group("body").strip(),
                is_outgoing=frm.lower() in ("вы", "я", "you", "me"),
                raw_chat=payload,
            )

    m_gl = _LEGACY_GLOBAL_LOCAL_RE.match(clean_payload)
    if m_gl:
        chan_tok = m_gl.group("chan").upper()
        chan = "GLOBAL" if chan_tok in ("G", "$", "T", "Т", "Г") else "LOCAL"
        return ChatMessage(
            timestamp=timestamp,
            channel=chan,
            server="",
            sender=m_gl.group("sender").strip(),
            recipient="",
            rank=(m_gl.group("rank") or "").strip(),
            text=m_gl.group("body").strip(),
            is_outgoing=False,
            raw_chat=payload,
        )

    return None


@lru_cache(maxsize=256)
def _compile_regex(pattern: str) -> Optional[Pattern[str]]:
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error:
        return None


def find_invalid_regex_triggers(triggers: List[str]) -> List[str]:
    """Return trigger strings that fail regex compilation."""
    invalid: List[str] = []
    for trig in triggers:
        if trig and _compile_regex(trig) is None:
            invalid.append(trig)
    return invalid


def find_trigger_matches(msg: ChatMessage, cfg: NotifierConfig) -> List[str]:
    """Return list of configured trigger patterns matched in msg."""
    haystack = f"{msg.sender} {msg.text}".strip()
    if not haystack or not cfg.triggers:
        return []

    hay_low = haystack.lower()
    matched: List[str] = []
    for trig in cfg.triggers:
        if not trig:
            continue
        if cfg.use_regex:
            compiled = _compile_regex(trig)
            if compiled is not None:
                if compiled.search(haystack):
                    matched.append(trig)
            elif trig.lower() in hay_low:
                matched.append(trig)
        else:
            if trig.lower() in hay_low:
                matched.append(trig)
    return matched


def evaluate_alert(
    msg: ChatMessage,
    cfg: NotifierConfig,
    active_nick: str = "",
    warp_tracker: Optional[WarpAdTracker] = None,
) -> Tuple[bool, List[str], str]:
    """
    Decide whether msg triggers an alert.
    Returns (should_notify, matched_triggers, alert_kind).
    alert_kind is one of: "PM", "MOD", "TRIGGER".
    """
    nick = (cfg.player_nick or active_nick or "").strip().lower()

    if cfg.ignore_own_messages:
        if msg.is_outgoing:
            return False, [], ""
        if nick and msg.sender.strip().lower() == nick:
            return False, [], ""

    matched = find_trigger_matches(msg, cfg)
    rule_hits: List[str] = []
    # Keep 4.1 / 4.2 auto-rules active in PM, GLOBAL, and LOCAL; skip them in MOD chat
    if msg.channel != "MOD":
        if cfg.mcskill_rules_enabled:
            rule_hits.extend(detect_mcskill_violations(msg.text, check_caps=False))
        if cfg.mcskill_caps_enabled and has_excessive_caps(msg.text):
            rule_hits.append("4.1 Капс")

    if cfg.warp_ad_enabled and warp_tracker is not None and msg.channel in ("GLOBAL", "LOCAL"):
        warp_hit = warp_tracker.check_message(
            msg.sender,
            msg.text,
            cooldown_sec=float(cfg.warp_ad_cooldown_min * 60),
        )
        if warp_hit:
            rule_hits.append(warp_hit)

    combined = list(dict.fromkeys(matched + rule_hits))

    if msg.channel == "PM":
        if not cfg.pm_enabled:
            return False, [], ""
        if cfg.pm_mode == "all":
            return True, combined, "PM"
        if combined:
            return True, combined, "PM"
        return False, [], ""

    if msg.channel == "MOD":
        if not cfg.mod_enabled:
            return False, [], ""
        if cfg.mod_mode == "all":
            return True, matched, "MOD"
        if matched:
            return True, matched, "MOD"
        return False, [], ""

    if msg.channel in ("GLOBAL", "LOCAL"):
        if (cfg.global_local_triggers_enabled and matched) or rule_hits:
            return True, combined, "TRIGGER"

    return False, [], ""


class LogTailer:
    """Non-blocking incremental tailer for Minecraft latest.log."""

    def __init__(self) -> None:
        self.current_path: Optional[Path] = None
        self._offset: int = 0
        self._partial_bytes: bytes = b""
        self._file_sig: Optional[Tuple[int, int]] = None

    def attach(self, log_path: Optional[Path], from_end: bool = True) -> None:
        if log_path is None:
            self.current_path = None
            self._offset = 0
            self._partial_bytes = b""
            self._file_sig = None
            return

        if self.current_path == log_path:
            return

        self.current_path = log_path
        self._partial_bytes = b""
        self._file_sig = None
        if log_path.is_file():
            try:
                st = log_path.stat()
                self._file_sig = (st.st_ino, st.st_ctime_ns)
                self._offset = st.st_size if from_end else 0
            except OSError:
                self._offset = 0
        else:
            self._offset = 0

    def read_new_lines(self) -> List[str]:
        if not self.current_path or not self.current_path.is_file():
            return []

        try:
            st = self.current_path.stat()
        except OSError:
            return []

        size = st.st_size
        sig = (st.st_ino, st.st_ctime_ns)

        # Handle game restart / log replacement / log truncation
        if (self._file_sig is not None and sig != self._file_sig) or size < self._offset:
            self._offset = 0
            self._partial_bytes = b""
        self._file_sig = sig

        if size == self._offset:
            return []

        try:
            with open(self.current_path, "rb") as f:
                f.seek(self._offset)
                chunk = f.read()
                self._offset = f.tell()
        except OSError:
            return []

        if not chunk:
            return []

        buf = self._partial_bytes + chunk
        parts = buf.split(b"\n")
        tail = parts.pop()
        # Guard against unbounded growth if file has no newlines
        self._partial_bytes = tail if len(tail) <= 262_144 else b""

        complete: List[str] = []
        for raw_line in parts:
            line = _decode_log_bytes(raw_line.rstrip(b"\r"))
            if line:
                complete.append(line)
        return complete
