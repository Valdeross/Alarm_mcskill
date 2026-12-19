"""Pure-stdlib parser, merger, and GitHub updater for McSkill project rules."""

from __future__ import annotations

import datetime as _dt
import hashlib
import html as _html
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_RULES_URL = "https://mcskill.net/rules"
DEFAULT_ADDITIONAL_RULES_URL = "https://mcskill.net/rules/additional"
SCHEMA_VERSION = 1

_USER_AGENT = "McSkillChatTrigger/1.1 (rules-sync)"

_RE_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', re.DOTALL)
_RE_HEX_ID = re.compile(r"^[0-9a-f]+$")
_RE_T_PREFIX = re.compile(rb"T([0-9a-f]+),")
_RE_RULE_CODE_START = re.compile(
    r"^\s*(?:п\.?\s*п\.?\s*)?(\d{1,2}\.\d{1,2}(?:\.\d{1,2})?)(?:\s*\((дополнение)\))?\.?(?:\s+|[-–—:]+|$)(.*)$",
    re.DOTALL | re.IGNORECASE,
)
_RE_SECTION_HEADER = re.compile(r"^\s*(\d{1,2})\.\s*(.+?)\s*$")
_RE_TAG = re.compile(r"<[^>]+>")
_RE_SCRIPT_STYLE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_RE_POLICY_REF = re.compile(r"политик[а-яё]*\s+проекта", re.IGNORECASE)
_RE_SPACES = re.compile(r"[ \t\r\f\v]+")
_RE_MULTI_NL = re.compile(r"\n{3,}")
_RE_SERVER_PREFIX = re.compile(r"^\s*Дополнительные\s+правила\s*", re.IGNORECASE)


def _parse_ver_tuple(ver: str) -> Tuple[int, ...]:
    cleaned = str(ver or "").strip().lstrip("vV")
    nums = [int(x) for x in re.findall(r"\d+", cleaned)]
    return tuple(nums) if nums else (0,)


def _is_newer_version(latest: str, current: str) -> bool:
    a = _parse_ver_tuple(latest)
    b = _parse_ver_tuple(current)
    max_len = max(len(a), len(b))
    return (a + (0,) * (max_len - len(a))) > (b + (0,) * (max_len - len(b)))


def _canonical_sha256(data: dict) -> str:
    encoded = json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _http_get_text(url: str, timeout: int = 12, accept: str = "text/html,*/*") -> str:
    headers = {
        "User-Agent": _USER_AGENT,
        "Accept": accept,
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _slugify(text: str) -> str:
    low = text.lower().strip()
    low = re.sub(r"[^a-zа-яё0-9]+", "_", low)
    return low.strip("_") or "item"


def _html_to_text(raw_html: str) -> str:
    """Convert small HTML fragments into clean UTF-8 plain text preserving bullet lines."""
    if not raw_html:
        return ""
    s = _RE_SCRIPT_STYLE.sub("", raw_html)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.IGNORECASE)
    s = re.sub(r"<li[^>]*>", "\n- ", s, flags=re.IGNORECASE)
    s = re.sub(r"</li>", "", s, flags=re.IGNORECASE)
    s = re.sub(r"</?(?:p|div|h[1-6]|tr|ul|ol|blockquote)[^>]*>", "\n", s, flags=re.IGNORECASE)
    s = _RE_TAG.sub("", s)
    s = _html.unescape(s)
    s = s.replace("\xa0", " ").replace("\u200b", "").replace("\ufeff", "")
    lines: List[str] = []
    for raw_line in s.splitlines():
        line = _RE_SPACES.sub(" ", raw_line).strip()
        if line:
            lines.append(line)
    text = "\n".join(lines)
    text = _RE_MULTI_NL.sub("\n\n", text)
    return text.strip()


def _parse_rsc_records(page_html: str) -> Dict[str, Tuple[str, Any]]:
    """Decode Next.js App Router self.__next_f.push RSC stream into id -> (kind, value)."""
    parts: List[str] = []
    for m in _RE_RSC_PUSH.finditer(page_html):
        chunk = m.group(1)
        try:
            parts.append(json.loads(f'"{chunk}"'))
        except Exception:
            continue
    raw = "".join(parts)
    if not raw:
        return {}

    raw_bytes = raw.encode("utf-8")
    n = len(raw_bytes)
    pos = 0
    records: Dict[str, Tuple[str, Any]] = {}
    while pos < n:
        nl = raw_bytes.find(b"\n", pos)
        colon = raw_bytes.find(b":", pos)
        if colon == -1:
            break
        rec_id = raw_bytes[pos:colon].decode("ascii", errors="ignore")
        if not _RE_HEX_ID.match(rec_id):
            if nl == -1:
                break
            pos = nl + 1
            continue
        val_start = colon + 1
        t_match = _RE_T_PREFIX.match(raw_bytes[val_start:val_start + 16])
        if t_match:
            byte_len = int(t_match.group(1), 16)
            data_start = val_start + t_match.end()
            text = raw_bytes[data_start:data_start + byte_len].decode("utf-8", errors="replace")
            records[rec_id] = ("T", text)
            pos = data_start + byte_len
            if pos < n and raw_bytes[pos:pos + 1] == b"\n":
                pos += 1
        else:
            line_end = n if nl == -1 else nl
            body = raw_bytes[val_start:line_end].decode("utf-8", errors="replace")
            if body[:1] in ("{", "[", '"'):
                try:
                    records[rec_id] = ("J", json.loads(body))
                except Exception:
                    records[rec_id] = ("R", body)
            else:
                records[rec_id] = ("R", body)
            pos = line_end + 1
    return records


def _resolve_rsc_ref(val: Any, records: Dict[str, Tuple[str, Any]]) -> Any:
    seen = set()
    cur = val
    while isinstance(cur, str) and len(cur) >= 2 and cur[0] == "$":
        key = cur[2:] if cur.startswith("$L") else cur[1:]
        if key in seen or key not in records:
            break
        seen.add(key)
        kind, payload = records[key]
        if kind in ("T", "J"):
            cur = payload
        else:
            break
    return cur


def _find_main_node(records: Dict[str, Tuple[str, Any]]) -> Any:
    for kind, val in records.values():
        if kind == "J" and isinstance(val, list) and len(val) == 4 and val[0] == "$" and val[1] == "main":
            return val
    return None


def _collect_accordion_items(
    node: Any,
    records: Dict[str, Tuple[str, Any]],
    out: List[Tuple[str, Any]],
    value_prefix: str = "",
) -> None:
    node = _resolve_rsc_ref(node, records)
    if isinstance(node, list):
        if len(node) == 4 and node[0] == "$" and isinstance(node[3], dict):
            props = node[3]
            val = props.get("value")
            if val is not None:
                val_str = str(val)
                if not value_prefix or val_str.startswith(value_prefix):
                    out.append((val_str, props.get("children")))
                    return
            if "children" in props:
                _collect_accordion_items(props["children"], records, out, value_prefix)
            return
        for item in node:
            _collect_accordion_items(item, records, out, value_prefix)
    elif isinstance(node, dict):
        if "children" in node:
            _collect_accordion_items(node["children"], records, out, value_prefix)


def _extract_texts_and_htmls(
    node: Any,
    records: Dict[str, Tuple[str, Any]],
    texts: List[str],
    htmls: List[str],
) -> None:
    node = _resolve_rsc_ref(node, records)
    if isinstance(node, str):
        s = node.strip()
        if s:
            texts.append(s)
        return
    if isinstance(node, list):
        if len(node) == 4 and node[0] == "$" and isinstance(node[3], dict):
            props = node[3]
            if "dangerouslySetInnerHTML" in props:
                inner = props["dangerouslySetInnerHTML"]
                if isinstance(inner, dict):
                    h = _resolve_rsc_ref(inner.get("__html", ""), records)
                    if isinstance(h, str) and h.strip():
                        htmls.append(h)
                return
            if "children" in props:
                _extract_texts_and_htmls(props["children"], records, texts, htmls)
            return
        for item in node:
            _extract_texts_and_htmls(item, records, texts, htmls)


def _group_for_section(section_num: int) -> str:
    if 1 <= section_num <= 11:
        return "general"
    if 12 <= section_num <= 16:
        return "privileges"
    return "staff"


def _make_empty_rule(
    *,
    rule_id: str,
    code: str,
    group: str,
    section_id: str,
    section_title: str,
    title: str,
    text: str,
    policy_ref: bool = False,
    server_extra: bool = False,
    server_name: str = "",
    notes: str = "",
) -> Dict[str, Any]:
    return {
        "id": rule_id,
        "code": code,
        "group": group,
        "section_id": section_id,
        "section_title": section_title,
        "title": title,
        "text": text,
        "policy_ref": bool(policy_ref),
        "sanction_hint": "Индивидуально (п. 3.1). Определяется модерацией по степени нарушения."
        if group in ("general", "policy", "server_extra")
        else "В соответствии с регламентом привилегий/персонала.",
        "command_templates": [],
        "keywords": [],
        "slang": [],
        "legacy_codes": [],
        "examples": [],
        "detector_labels": [],
        "server_extra": bool(server_extra),
        "server_name": server_name,
        "notes": notes,
        "is_custom": False,
    }


def _short_title_from_text(code: str, text: str, max_len: int = 72) -> str:
    first_line = text.splitlines()[0].strip() if text else ""
    first_sent = re.split(r"(?<=[.!?])\s+", first_line, maxsplit=1)[0].strip()
    candidate = first_sent or first_line or f"Пункт {code}"
    if len(candidate) > max_len:
        cut = candidate[:max_len].rsplit(" ", 1)[0].rstrip(",;:-")
        candidate = (cut or candidate[:max_len]) + "…"
    return candidate


def _parse_main_rules_html(rules_html: str) -> Tuple[List[str], List[str], List[Dict[str, Any]], List[Dict[str, Any]]]:
    records = _parse_rsc_records(rules_html)
    main_node = _find_main_node(records)
    if main_node is None:
        raise ValueError("Не удалось найти основной блок правил (<main>) в RSC-ответе mcskill.net/rules")

    top_items: List[Tuple[str, Any]] = []
    _collect_accordion_items(main_node, records, top_items, value_prefix="item-")
    if not top_items:
        raise ValueError("Не удалось извлечь разделы правил из mcskill.net/rules")

    project_policy: List[str] = []
    principles: List[str] = []
    sections: List[Dict[str, Any]] = []
    rules: List[Dict[str, Any]] = []
    seen_ids = set()

    for _, ch in top_items:
        texts: List[str] = []
        htmls: List[str] = []
        _extract_texts_and_htmls(ch, records, texts, htmls)

        current_section_num = 0
        current_section_id = ""
        current_section_title = ""
        current_group = "general"
        pending_section_notes: List[str] = []
        in_policy = False

        for raw_h in htmls:
            plain = _html_to_text(raw_h)
            if not plain:
                continue

            if "Политика проекта" in plain and len(plain) < 40:
                in_policy = True
                continue

            if in_policy:
                if "<li" in raw_h.lower() and not project_policy:
                    li_items = re.findall(r"<li[^>]*>(.*?)</li>", raw_h, flags=re.IGNORECASE | re.DOTALL)
                    for li in li_items:
                        cleaned = _html_to_text(li).lstrip("- ").rstrip(";.").strip()
                        if cleaned:
                            project_policy.append(cleaned)
                    continue
                if plain.startswith("*") and not principles:
                    for ln in plain.splitlines():
                        p_text = ln.lstrip("* ").strip()
                        if p_text:
                            principles.append(p_text)
                    in_policy = False
                    continue
                if "запрещены в любой форме" in plain.lower():
                    continue
                # Safety exit if next section starts immediately
                if re.match(r"^\d{1,2}\.\s+\S", plain) and "<strong>" in raw_h.lower():
                    in_policy = False
                else:
                    continue

            # Check if this HTML block is a section header (e.g. "<strong><span>4.</span> Игровой чат</strong>")
            if ("text-[#444eff]" in raw_h.lower() or raw_h.lstrip().startswith("<p><strong>")) and not re.match(
                r"^\d{1,2}\.\d{1,2}", plain
            ):
                lines = plain.splitlines()
                first_ln = lines[0].strip() if lines else ""
                rest_lines = "\n".join(lines[1:]).strip()
                sec_m = _RE_SECTION_HEADER.match(first_ln)
                if sec_m and len(first_ln) < 120:
                    current_section_num = int(sec_m.group(1))
                    sec_name = sec_m.group(2).strip()
                    current_section_id = str(current_section_num)
                    current_section_title = sec_name
                    current_group = _group_for_section(current_section_num)
                    pending_section_notes = []
                    if not any(s["id"] == current_section_id for s in sections):
                        sections.append(
                            {
                                "id": current_section_id,
                                "number": current_section_num,
                                "title": sec_name,
                                "group": current_group,
                                "description": rest_lines,
                                "notes": "",
                            }
                        )
                    continue

            # Check if this block is a numbered sub-rule (e.g. "<strong>4.2</strong> ...")
            rule_m = _RE_RULE_CODE_START.match(plain)
            if rule_m:
                code = rule_m.group(1).strip()
                is_supp = bool(rule_m.group(2))
                body = rule_m.group(3).strip()
                if not body:
                    continue
                # Keep section aligned with code prefix
                major = int(code.split(".", 1)[0])
                if major != current_section_num:
                    current_section_num = major
                    current_section_id = str(major)
                    current_group = _group_for_section(major)
                sec_title = current_section_title or f"Раздел {current_section_id}"
                policy_ref = bool(
                    _RE_POLICY_REF.search(body) or ("mcskill.net/rules" in raw_h and "политик" in raw_h.lower())
                )
                rule_id = code
                if rule_id in seen_ids:
                    suffix = 2
                    while f"{code}_{suffix}" in seen_ids:
                        suffix += 1
                    rule_id = f"{code}_{suffix}"
                seen_ids.add(rule_id)

                note_str = " ".join(pending_section_notes).strip()
                if is_supp:
                    note_str = (note_str + " Дополнение.").strip()
                pending_section_notes = []

                rules.append(
                    _make_empty_rule(
                        rule_id=rule_id,
                        code=code,
                        group=current_group,
                        section_id=current_section_id,
                        section_title=sec_title,
                        title=_short_title_from_text(code, body),
                        text=body,
                        policy_ref=policy_ref,
                        notes=note_str,
                    )
                )
                continue

            # Otherwise attach descriptive text / disclaimer to current section or previous rule
            if current_section_id:
                for sec in sections:
                    if sec["id"] == current_section_id:
                        if plain.startswith("*"):
                            sec["notes"] = (sec["notes"] + "\n" + plain).strip()
                            pending_section_notes.append(plain)
                        elif not sec["description"]:
                            sec["description"] = plain
                        else:
                            sec["notes"] = (sec["notes"] + "\n" + plain).strip()
                        break

    # Prepend searchable Policy entry and register policy section
    if project_policy:
        policy_section = {
            "id": "policy",
            "number": 0,
            "title": "Политика проекта",
            "group": "policy",
            "description": "Фундаментальные запреты проекта McSkill и общие принципы модерации.",
            "notes": "\n".join(f"* {p}" for p in principles),
        }
        sections.insert(0, policy_section)
        policy_lines = ["На проекте запрещены в любой форме:"]
        policy_lines.extend(f"- {item};" for item in project_policy)
        if principles:
            policy_lines.append("")
            policy_lines.append("Общие принципы:")
            policy_lines.extend(f"* {p}" for p in principles)
        policy_entry = _make_empty_rule(
            rule_id="policy",
            code="Политика",
            group="policy",
            section_id="policy",
            section_title="Политика проекта",
            title="Абсолютные запреты проекта и принципы модерации",
            text="\n".join(policy_lines),
            policy_ref=True,
            notes="Применяется совместно с п.п. 1.3, 1.4, 3.5, 4.2, 4.5, 5.3, 11.1, 11.2, 20.1.",
        )
        rules.insert(0, policy_entry)

    return project_policy, principles, sections, rules


def _parse_additional_html_block(server_name: str, raw_html: str, seen_ids: set) -> List[Dict[str, Any]]:
    """Parse one server's HTML fragment from /rules/additional into structured server_extra rules."""
    cleaned = _RE_SCRIPT_STYLE.sub("", raw_html)
    cleaned = re.sub(r"<!DOCTYPE[^>]*>|</?(?:html|head|body)[^>]*>", "", cleaned, flags=re.IGNORECASE)
    # Split into block-level chunks preserving headings and paragraphs/list items
    blocks = re.split(r"(?=<(?:h[1-6]|p|li|tr)\b)", cleaned, flags=re.IGNORECASE)

    server_slug = _slugify(server_name)
    cur_sec_title = f"Доп. правила ({server_name})"
    cur_sec_num = ""
    entries: List[Dict[str, Any]] = []
    cur_rule: Optional[Dict[str, Any]] = None
    unnumbered_idx = 0

    def _flush_rule() -> None:
        nonlocal cur_rule
        if cur_rule and cur_rule["text"].strip():
            body = cur_rule["text"].strip()
            cur_rule["title"] = _short_title_from_text(cur_rule["code"], body)
            cur_rule["policy_ref"] = bool(_RE_POLICY_REF.search(body))
            entries.append(cur_rule)
        cur_rule = None

    for blk in blocks:
        blk_strip = blk.strip()
        if not blk_strip:
            continue
        is_heading = bool(re.match(r"^<h[1-6]\b", blk_strip, flags=re.IGNORECASE))
        plain = _html_to_text(blk_strip)
        if not plain:
            continue

        if is_heading:
            _flush_rule()
            h_m = _RE_SECTION_HEADER.match(plain.replace("\n", " "))
            if h_m:
                cur_sec_num = h_m.group(1)
                cur_sec_title = f"{cur_sec_num}. {h_m.group(2).strip()}"
            else:
                cur_sec_title = plain.replace("\n", " ").strip()
            continue

        # A paragraph may contain multiple numbered rules separated by newlines
        for ln in plain.splitlines():
            line = ln.strip()
            if not line:
                continue
            rm = _RE_RULE_CODE_START.match(line)
            if rm:
                _flush_rule()
                code = rm.group(1).strip()
                is_supp = bool(rm.group(2))
                body = rm.group(3).strip()
                base_id = f"extra:{server_slug}:{code}"
                rule_id = base_id
                idx = 2
                while rule_id in seen_ids:
                    rule_id = f"{base_id}_{idx}"
                    idx += 1
                seen_ids.add(rule_id)
                sec_id = f"extra:{server_slug}"
                cur_rule = _make_empty_rule(
                    rule_id=rule_id,
                    code=code,
                    group="server_extra",
                    section_id=sec_id,
                    section_title=f"{server_name} — {cur_sec_title}",
                    title="",
                    text=body,
                    server_extra=True,
                    server_name=server_name,
                    notes="Дополнение к общему правилу для этого сервера." if is_supp else "",
                )
            elif cur_rule is not None:
                cur_rule["text"] = (cur_rule["text"] + "\n" + line).strip()
            else:
                # Standalone unnumbered note/table line under heading
                if len(line) >= 12:
                    unnumbered_idx += 1
                    code = f"{cur_sec_num or 'Доп'}.{unnumbered_idx}"
                    base_id = f"extra:{server_slug}:note_{unnumbered_idx}"
                    rule_id = base_id
                    while rule_id in seen_ids:
                        unnumbered_idx += 1
                        rule_id = f"extra:{server_slug}:note_{unnumbered_idx}"
                    seen_ids.add(rule_id)
                    cur_rule = _make_empty_rule(
                        rule_id=rule_id,
                        code=code,
                        group="server_extra",
                        section_id=f"extra:{server_slug}",
                        section_title=f"{server_name} — {cur_sec_title}",
                        title="",
                        text=line,
                        server_extra=True,
                        server_name=server_name,
                    )

    _flush_rule()
    return entries


def _parse_additional_rules_html(additional_html: str) -> List[Dict[str, Any]]:
    records = _parse_rsc_records(additional_html)
    main_node = _find_main_node(records)
    if main_node is None:
        return []

    acc_items: List[Tuple[str, Any]] = []
    _collect_accordion_items(main_node, records, acc_items, value_prefix="")
    extra_rules: List[Dict[str, Any]] = []
    seen_ids: set = set()

    for _, ch in acc_items:
        texts: List[str] = []
        htmls: List[str] = []
        _extract_texts_and_htmls(ch, records, texts, htmls)
        if not htmls:
            continue
        raw_title = " ".join(texts[:3]).strip()
        server_name = _RE_SERVER_PREFIX.sub("", raw_title).strip()
        if not server_name:
            continue
        raw_html = "\n".join(htmls)
        extra_rules.extend(_parse_additional_html_block(server_name, raw_html, seen_ids))

    return extra_rules


def parse_mcskill_rules_html(rules_html: str, additional_html: str = "") -> Dict[str, Any]:
    """Parse SSR HTML pages from mcskill.net/rules and /rules/additional into rules_db schema."""
    project_policy, principles, sections, rules = _parse_main_rules_html(rules_html)
    extra_rules = _parse_additional_rules_html(additional_html) if additional_html else []
    rules.extend(extra_rules)

    now_date = _dt.date.today().strftime("%Y.%m.%d")
    now_iso = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "schema_version": SCHEMA_VERSION,
        "version": now_date,
        "updated_at": now_iso,
        "source_url": DEFAULT_RULES_URL,
        "additional_source_url": DEFAULT_ADDITIONAL_RULES_URL,
        "project_policy": project_policy,
        "principles": principles,
        "sections": sections,
        "synonyms": {},
        "rules": rules,
    }


def fetch_mcskill_rules_from_web(
    timeout: int = 12,
    rules_url: str = DEFAULT_RULES_URL,
    additional_url: str = DEFAULT_ADDITIONAL_RULES_URL,
) -> Dict[str, Any]:
    """Fetch and parse live McSkill project rules + server additional rules via pure stdlib."""
    rules_html = _http_get_text(rules_url, timeout=timeout)
    additional_html = ""
    if additional_url:
        additional_html = _http_get_text(additional_url, timeout=timeout)
    return parse_mcskill_rules_html(rules_html, additional_html=additional_html)


_CURATED_FIELDS = (
    "keywords",
    "slang",
    "legacy_codes",
    "examples",
    "detector_labels",
    "sanction_hint",
    "command_templates",
    "notes",
    "is_custom",
)


def _match_key(entry: Dict[str, Any]) -> Tuple[str, str]:
    return (
        str(entry.get("code", "")).strip().lower(),
        str(entry.get("server_name", "")).strip().lower(),
    )


def merge_rules_db(base_db: dict, fetched_db: dict) -> Tuple[dict, dict]:
    """
    Merge freshly fetched official rules into base_db while preserving curated metadata
    (keywords, slang, legacy_codes, examples, detector_labels, sanction_hint,
    command_templates, notes, is_custom) and keeping custom rules intact.
    """
    base_rules = base_db.get("rules") if isinstance(base_db.get("rules"), list) else []
    fetched_rules = fetched_db.get("rules") if isinstance(fetched_db.get("rules"), list) else []

    by_id: Dict[str, Dict[str, Any]] = {}
    by_code_srv: Dict[Tuple[str, str], Dict[str, Any]] = {}
    custom_rules: List[Dict[str, Any]] = []

    for r in base_rules:
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id", "")).strip()
        if rid:
            by_id[rid] = r
        by_code_srv[_match_key(r)] = r
        if r.get("is_custom"):
            custom_rules.append(dict(r))

    updated_cnt = 0
    added_cnt = 0
    unchanged_cnt = 0
    merged_rules: List[Dict[str, Any]] = []
    seen_ids: set = set()
    servers_set: set = set()

    for fr in fetched_rules:
        if not isinstance(fr, dict):
            continue
        rid = str(fr.get("id", "")).strip()
        if not rid or rid in seen_ids:
            continue
        seen_ids.add(rid)

        existing = by_id.get(rid) or by_code_srv.get(_match_key(fr))
        new_entry = dict(fr)

        if existing is not None:
            text_changed = (
                str(existing.get("text", "")).strip() != str(fr.get("text", "")).strip()
                or str(existing.get("title", "")).strip() != str(fr.get("title", "")).strip()
                or bool(existing.get("policy_ref", False)) != bool(fr.get("policy_ref", False))
            )
            for field in _CURATED_FIELDS:
                if field in existing:
                    val = existing[field]
                    # Preserve non-empty curated values, or boolean is_custom
                    if field == "is_custom":
                        new_entry[field] = bool(val)
                    elif field == "notes":
                        if isinstance(val, str) and val.strip():
                            new_entry[field] = val
                    elif field == "sanction_hint":
                        if isinstance(val, str) and val.strip():
                            new_entry[field] = val
                    elif isinstance(val, list) and val:
                        new_entry[field] = list(val)
            if text_changed:
                updated_cnt += 1
            else:
                unchanged_cnt += 1
        else:
            added_cnt += 1

        if new_entry.get("server_extra") and new_entry.get("server_name"):
            servers_set.add(str(new_entry["server_name"]).strip())
        merged_rules.append(new_entry)

    # Re-append custom rules that were not replaced by fetched ids
    preserved_custom = 0
    for cr in custom_rules:
        cid = str(cr.get("id", "")).strip()
        if cid and cid not in seen_ids:
            merged_rules.append(cr)
            seen_ids.add(cid)
            preserved_custom += 1
        elif cid and cid in seen_ids:
            # Keep user custom override explicitly
            for i, item in enumerate(merged_rules):
                if item.get("id") == cid:
                    merged_rules[i] = cr
                    preserved_custom += 1
                    break

    merged_synonyms = dict(base_db.get("synonyms") or {})
    for k, v in (fetched_db.get("synonyms") or {}).items():
        if isinstance(k, str) and isinstance(v, list):
            if k not in merged_synonyms:
                merged_synonyms[k] = list(v)
            else:
                existing_list = list(merged_synonyms[k])
                existing_set = {str(x).lower() for x in existing_list}
                for item in v:
                    if str(item).lower() not in existing_set:
                        existing_list.append(item)
                        existing_set.add(str(item).lower())
                merged_synonyms[k] = existing_list

    sections = fetched_db.get("sections") or base_db.get("sections") or []
    merged_db = {
        "schema_version": int(base_db.get("schema_version") or fetched_db.get("schema_version") or SCHEMA_VERSION),
        "version": str(fetched_db.get("version") or base_db.get("version") or "1.0.0"),
        "updated_at": str(
            fetched_db.get("updated_at")
            or _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ),
        "source_url": str(fetched_db.get("source_url") or base_db.get("source_url") or DEFAULT_RULES_URL),
        "additional_source_url": str(
            fetched_db.get("additional_source_url")
            or base_db.get("additional_source_url")
            or DEFAULT_ADDITIONAL_RULES_URL
        ),
        "project_policy": list(fetched_db.get("project_policy") or base_db.get("project_policy") or []),
        "principles": list(fetched_db.get("principles") or base_db.get("principles") or []),
        "sections": list(sections),
        "synonyms": merged_synonyms,
        "rules": merged_rules,
    }

    stats = {
        "updated": updated_cnt,
        "added": added_cnt,
        "unchanged": unchanged_cnt,
        "preserved_custom": preserved_custom,
        "total": len(merged_rules),
        "sections_count": len(sections),
        "servers_count": len(servers_set),
    }
    return merged_db, stats


def validate_rules_db_payload(payload: Any) -> Tuple[bool, str]:
    """Validate minimal schema integrity for a rules_db.json payload."""
    if not isinstance(payload, dict):
        return False, "Корневой объект базы правил должен быть JSON-объектом"
    rules = payload.get("rules")
    if not isinstance(rules, list) or not rules:
        return False, "В базе правил отсутствует или пуст массив 'rules'"
    valid_count = 0
    for item in rules:
        if isinstance(item, dict) and str(item.get("id", "")).strip() and str(item.get("code", "")).strip():
            valid_count += 1
    if valid_count == 0:
        return False, "В базе правил нет ни одной корректной записи"
    return True, ""


def sync_rules_db_from_github(
    url: str,
    dest_path: Path,
    current_version: str = "",
    timeout: int = 10,
    current_sha256: str = "",
    force: bool = False,
) -> Dict[str, Any]:
    """
    Download rules_db.json from GitHub, validate schema & version/sha256,
    and atomically replace dest_path via .tmp + os.replace.
    Mirrors updater.sync_triggers_pack return semantics.
    """
    target_url = (url or "").strip()
    target_path = Path(dest_path)
    if not target_url:
        return {
            "updated": False,
            "status": "error",
            "version": current_version,
            "rule_count": 0,
            "sha256": current_sha256,
            "source": "local",
            "notes": "",
            "error": "Не указан URL для синхронизации базы правил",
        }

    try:
        raw_text = _http_get_text(target_url, timeout=timeout, accept="application/json")
        payload = json.loads(raw_text)
        ok, err = validate_rules_db_payload(payload)
        if not ok:
            raise ValueError(err)
    except Exception as exc:
        return {
            "updated": False,
            "status": "error",
            "version": current_version,
            "rule_count": 0,
            "sha256": current_sha256,
            "source": "local",
            "notes": "",
            "error": str(exc) or "Не удалось загрузить базу правил",
        }

    new_version = str(payload.get("version", "")).strip() or "0.0.0"
    new_sha = _canonical_sha256(payload)
    rule_count = len(payload.get("rules", []))

    existing_sha = current_sha256
    if not existing_sha and target_path.is_file():
        try:
            existing_data = json.loads(target_path.read_text(encoding="utf-8"))
            existing_sha = _canonical_sha256(existing_data)
        except Exception:
            existing_sha = ""

    if not force:
        if new_sha == existing_sha and target_path.is_file():
            return {
                "updated": False,
                "status": "up_to_date",
                "version": new_version,
                "rule_count": rule_count,
                "sha256": new_sha,
                "source": "github",
                "notes": "",
                "error": "",
            }
        if current_version and _is_newer_version(current_version, new_version):
            return {
                "updated": False,
                "status": "up_to_date",
                "version": current_version,
                "rule_count": rule_count,
                "sha256": existing_sha,
                "source": "local",
                "notes": "",
                "error": "",
            }

    tmp_path = target_path.with_suffix(".json.tmp")
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_path, target_path)
    except Exception as exc:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return {
            "updated": False,
            "status": "error",
            "version": current_version,
            "rule_count": 0,
            "sha256": current_sha256,
            "source": "local",
            "notes": "",
            "error": f"Ошибка сохранения базы правил: {exc}",
        }

    return {
        "updated": True,
        "status": "updated",
        "version": new_version,
        "rule_count": rule_count,
        "sha256": new_sha,
        "source": "github",
        "notes": f"Загружено {rule_count} правил (v{new_version})",
        "error": "",
    }
