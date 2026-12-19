"""Fast pure-stdlib search, ranking, and highlighting engine for McSkill rules."""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from rules_catalog import RuleEntry, RulesCatalog

_RE_PREFIX_CLEAN = re.compile(
    r"(?:^|\s)(?:п\.?\s*п\.?|п\.|пункт[а-яё]*|правил[а-яё]*)\s*",
    re.IGNORECASE,
)
_RE_CODE_COMMA = re.compile(r"(?<=\d),(?=\d)")
_RE_TOKEN = re.compile(r"[а-яёa-z0-9]+(?:[.\-][а-яёa-z0-9]+)*", re.IGNORECASE)
_RE_WORD_SPAN = re.compile(r"[а-яёa-z0-9]+", re.IGNORECASE)
_RE_EXACT_CODE = re.compile(r"^\d{1,2}\.\d{1,2}(?:\.\d{1,2})?$")
_RE_SECTION_PREFIX = re.compile(r"^(\d{1,2})\.?$")
_RE_ALNUM = re.compile(r"[^a-zа-яё0-9]+")

# Lightweight Russian suffix stemmer (Snowball-inspired ordering, longest first).
_RU_ENDINGS: Tuple[str, ...] = (
    "иями", "ями", "ами", "ией", "ого", "его", "ому", "ему", "ыми", "ими",
    "ость", "ение", "ание", "овать", "евать", "ивать", "ывать", "ться", "тся",
    "ешь", "ишь", "ете", "ите", "уют", "ают", "яют", "иял", "или", "ыли",
    "ать", "ять", "ить", "еть", "уть", "ыть", "оть", "ный", "ная", "ное",
    "ные", "ных", "ным", "нию", "нии", "ния", "ние", "ой", "ей", "ий", "ый",
    "ая", "яя", "ое", "ее", "ые", "ие", "ов", "ев", "ам", "ям", "ах", "ях",
    "ом", "ем", "ым", "им", "ию", "ью", "ия", "ья", "у", "ю", "а", "я", "ы",
    "и", "о", "е", "ь", "й",
)

_STOP_WORDS: Set[str] = {
    "и", "в", "во", "не", "что", "он", "на", "я", "с", "со", "как", "а", "то",
    "все", "она", "так", "его", "но", "да", "ты", "к", "у", "же", "вы", "за",
    "бы", "по", "только", "ее", "мне", "было", "вот", "от", "меня", "еще",
    "нет", "о", "из", "ему", "теперь", "когда", "даже", "ну", "ли", "если",
    "или", "для", "про", "при", "до", "без", "под", "над", "это", "этот",
}

_TAG_RULES_MAP: Dict[str, Set[str]] = {
    "чат": {"policy", "4.1", "4.2", "4.3", "4.4", "4.5", "4.6", "4.7", "6.3", "11.2"},
    "мат и оск": {"policy", "4.2", "1.3", "1.4", "5.3", "11.1", "11.2", "20.1", "22.1"},
    "реклама": {"policy", "4.2", "4.4", "4.5", "1.4", "22.3"},
    "варп": {"4.4", "5.6", "11.1", "2.4"},
    "экономика": {"9.1", "9.2", "9.3", "9.4", "9.5", "4.4", "2.1", "6.6"},
    "гриферство": {"5.1", "5.2", "5.3", "5.4", "5.7", "5.8", "9.4", "3.4"},
    "баги и читы": {"4.3", "7.1", "7.2", "7.3", "7.4", "7.5", "7.6", "5.5"},
    "pvp": {"6.1", "6.2", "6.3", "6.4", "6.5", "6.6", "5.6", "18.3"},
    "rmt": {"2.1", "1.2"},
    "привилегии": {"12", "13", "14", "15", "16"},
    "жалобы": {"4.7", "16.4", "17.5", "21.1", "21.2", "21.3", "21.4", "21.5", "21.6", "21.7", "22.4", "22.5"},
}


def normalize_text(text: str) -> str:
    """Lowercase, map ё->е, unify 4,2->4.2, and keep exact 1-to-1 length for highlight safety."""
    return _RE_CODE_COMMA.sub(".", (text or "").lower().replace("ё", "е"))


def normalize_query(query: str) -> str:
    """Normalize search query string and strip Russian rule-number prefixes like 'п.п.'."""
    q = normalize_text(query).strip()
    q = _RE_PREFIX_CLEAN.sub(" ", q)
    return " ".join(q.split())


def stem_ru(word: str) -> str:
    """Lightweight Russian/ASCII stemmer preserving at least 3 chars for short roots."""
    w = (word or "").lower().replace("ё", "е").strip()
    if len(w) <= 3 or w.isdigit():
        return w
    for ending in _RU_ENDINGS:
        if w.endswith(ending) and (len(w) - len(ending)) >= 3:
            w = w[: -len(ending)]
            break
    # Also collapse trailing double consonants occasionally introduced by slang ("гриферр")
    if len(w) >= 4 and w[-1] == w[-2] and not w[-1].isdigit():
        w = w[:-1]
    return w


def _merge_spans(spans: Sequence[Tuple[int, int]]) -> List[Tuple[int, int]]:
    if not spans:
        return []
    ordered = sorted((s, e) for s, e in spans if e > s)
    if not ordered:
        return []
    merged: List[Tuple[int, int]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e:
            if end > prev_e:
                merged[-1] = (prev_s, end)
        else:
            merged.append((start, end))
    return merged


def _find_highlight_spans(original: str, exact_tokens: Set[str], stem_tokens: Set[str]) -> List[Tuple[int, int]]:
    if not original or (not exact_tokens and not stem_tokens):
        return []
    norm = normalize_text(original)
    spans: List[Tuple[int, int]] = []
    for m in _RE_WORD_SPAN.finditer(norm):
        tok = m.group(0)
        if tok in exact_tokens:
            spans.append((m.start(), m.end()))
            continue
        if len(tok) >= 3 and stem_tokens:
            st = stem_ru(tok)
            if st in stem_tokens:
                spans.append((m.start(), m.end()))
                continue
        # Substring prefix match for stems >= 4 chars (e.g. "грифер" in "гриферства")
        for st in stem_tokens:
            if len(st) >= 4 and tok.startswith(st):
                spans.append((m.start(), m.end()))
                break
    return _merge_spans(spans)


def _client_key(name: str) -> str:
    return _RE_ALNUM.sub("", (name or "").lower().replace("ё", "е"))


def _matches_active_client(server_name: str, active_client: str) -> bool:
    if not server_name or not active_client:
        return False
    sn = _client_key(server_name)
    ac = _client_key(active_client)
    if not sn or not ac:
        return False
    if sn == ac or sn in ac or ac in sn:
        return True
    # Match family prefix ignoring version digits (e.g. "hitech1211" vs "hitech1710")
    sn_fam = re.sub(r"\d+$", "", sn)
    ac_fam = re.sub(r"\d+$", "", ac)
    return bool(sn_fam and ac_fam and sn_fam == ac_fam)


@dataclass
class SearchHit:
    """Single ranked search result with non-overlapping highlight spans."""

    rule: RuleEntry
    score: float = 0.0
    match_reason: str = ""
    legacy_matched: str = ""
    title_spans: List[Tuple[int, int]] = field(default_factory=list)
    text_spans: List[Tuple[int, int]] = field(default_factory=list)


@dataclass
class _IndexedRule:
    rule: RuleEntry
    code_norm: str
    section_norm: str
    legacy_set: Set[str]
    title_norm: str
    text_norm: str
    title_words: Set[str]
    title_stems: Set[str]
    kw_words: Set[str]
    kw_stems: Set[str]
    slang_words: Set[str]
    slang_stems: Set[str]
    text_words: Set[str]
    text_stems: Set[str]
    vocab_fuzzy: Tuple[str, ...]
    server_key: str
    server_family: str


class RulesSearchEngine:
    """In-memory indexed search engine over a RulesCatalog."""

    def __init__(self, catalog: RulesCatalog) -> None:
        self.catalog = catalog
        self._index: List[_IndexedRule] = []
        self._syn_by_key: Dict[str, Set[str]] = {}
        self._syn_by_stem: Dict[str, Set[str]] = {}
        self.rebuild()

    @staticmethod
    def _tokenize_field(text: str) -> Tuple[Set[str], Set[str]]:
        norm = normalize_text(text)
        words: Set[str] = set()
        stems: Set[str] = set()
        for m in _RE_WORD_SPAN.finditer(norm):
            w = m.group(0)
            if len(w) >= 2:
                words.add(w)
                stems.add(stem_ru(w))
        return words, stems

    def rebuild(self) -> None:
        """Rebuild pre-tokenized search index from current catalog contents."""
        self._index = []
        self._syn_by_key = {}
        self._syn_by_stem = {}

        # Build bidirectional-light synonym lookup table
        for key, targets in self.catalog.synonyms.items():
            k_norm = normalize_text(key).strip()
            k_stem = stem_ru(k_norm)
            expanded: Set[str] = set()
            for t in targets:
                tn = normalize_text(t).strip()
                if tn:
                    expanded.add(tn)
                    for m in _RE_WORD_SPAN.finditer(tn):
                        w = m.group(0)
                        if len(w) >= 2:
                            expanded.add(w)
            self._syn_by_key.setdefault(k_norm, set()).update(expanded)
            if len(k_stem) >= 3:
                self._syn_by_stem.setdefault(k_stem, set()).update(expanded)
            # Also map single-word synonyms back to the key for recall
            for t in targets:
                tn = normalize_text(t).strip()
                if tn and " " not in tn and len(tn) >= 3 and not _RE_EXACT_CODE.match(tn):
                    self._syn_by_key.setdefault(tn, set()).add(k_norm)
                    self._syn_by_stem.setdefault(stem_ru(tn), set()).add(k_norm)

        for r in self.catalog.rules:
            title_src = f"{r.title} {r.section_title}"
            kw_src = " ".join(r.keywords)
            slang_src = " ".join(r.slang)
            text_src = " ".join([r.text, " ".join(r.examples), r.notes, r.sanction_hint])

            t_w, t_s = self._tokenize_field(title_src)
            k_w, k_s = self._tokenize_field(kw_src)
            s_w, s_s = self._tokenize_field(slang_src)
            tx_w, tx_s = self._tokenize_field(text_src)

            # Compact vocabulary for typo fallback (tokens >= 4 chars, title/keywords/slang prioritized)
            vocab = sorted({w for w in (t_w | k_w | s_w | tx_w) if len(w) >= 4 and not w.isdigit()})
            s_key = _client_key(r.server_name)
            s_fam = re.sub(r"\d+$", "", s_key)

            self._index.append(
                _IndexedRule(
                    rule=r,
                    code_norm=normalize_text(r.code).strip(),
                    section_norm=normalize_text(r.section_id).strip(),
                    legacy_set={normalize_text(lc).strip() for lc in r.legacy_codes if lc.strip()},
                    title_norm=normalize_text(r.title),
                    text_norm=normalize_text(r.text),
                    title_words=t_w,
                    title_stems=t_s,
                    kw_words=k_w,
                    kw_stems=k_s,
                    slang_words=s_w,
                    slang_stems=s_s,
                    text_words=tx_w,
                    text_stems=tx_s,
                    vocab_fuzzy=tuple(vocab),
                    server_key=s_key,
                    server_family=s_fam,
                )
            )

    @staticmethod
    def _matches_tag(rule: RuleEntry, tag_low: str) -> bool:
        if not tag_low:
            return True
        if tag_low == "привилегии":
            return rule.group == "privileges" or rule.section_id in _TAG_RULES_MAP["привилегии"]
        allowed = _TAG_RULES_MAP.get(tag_low)
        if allowed is not None:
            if rule.id in allowed or rule.code in allowed or rule.section_id in allowed:
                return True
            if tag_low == "чат" and rule.section_id == "4":
                return True
            if tag_low == "экономика" and rule.section_id == "9":
                return True
        # Fallback keyword/section match for custom tags
        blob = normalize_text(
            f"{rule.title} {rule.section_title} {' '.join(rule.keywords)} {' '.join(rule.slang)}"
        )
        return tag_low in blob

    def _expand_query_tokens(self, tokens: List[str]) -> Tuple[Set[str], Set[str], Set[str]]:
        """Return (syn_exact_words, syn_stems, syn_codes) from synonym dictionary."""
        syn_words: Set[str] = set()
        syn_stems: Set[str] = set()
        syn_codes: Set[str] = set()

        for tok in tokens:
            st = stem_ru(tok)
            candidates: Set[str] = set()
            if tok in self._syn_by_key:
                candidates.update(self._syn_by_key[tok])
            if st in self._syn_by_stem:
                candidates.update(self._syn_by_stem[st])
            for cand in candidates:
                if _RE_EXACT_CODE.match(cand) or cand == "policy":
                    syn_codes.add(cand)
                else:
                    for m in _RE_WORD_SPAN.finditer(cand):
                        w = m.group(0)
                        if len(w) >= 2:
                            syn_words.add(w)
                            syn_stems.add(stem_ru(w))
        return syn_words, syn_stems, syn_codes

    def search(
        self,
        query: str = "",
        *,
        group: str = "all",
        tag: str = "",
        pinned_ids: Optional[Set[str]] = None,
        active_client: str = "",
        limit: int = 200,
    ) -> List[SearchHit]:
        """Search rules by number, legacy number, Russian keywords, slang, or typos."""
        norm_group = (group or "all").strip().lower()
        tag_low = normalize_text(tag).strip()
        pinned = pinned_ids or set()
        q_norm = normalize_query(query)
        ac_key = _client_key(active_client)
        ac_fam = re.sub(r"\d+$", "", ac_key)

        # Pre-filter candidate pool by group / favorites / tag
        candidates: List[_IndexedRule] = []
        for idx_r in self._index:
            r = idx_r.rule
            if norm_group == "favorites":
                if r.id not in pinned and r.code not in pinned:
                    continue
            elif norm_group != "all":
                if r.group != norm_group:
                    continue
            if tag_low and not self._matches_tag(r, tag_low):
                continue
            candidates.append(idx_r)

        # Empty query -> return catalog order with slight boost for active_client server_extra
        if not q_norm:
            hits: List[SearchHit] = []
            for idx_r in candidates:
                r = idx_r.rule
                score = 0.0
                reason = ""
                if r.server_extra and ac_key and (
                    idx_r.server_key == ac_key
                    or ac_key in idx_r.server_key
                    or idx_r.server_key in ac_key
                    or (ac_fam and idx_r.server_family == ac_fam)
                ):
                    score = 15.0
                    reason = f"Сервер {r.server_name}"
                hits.append(SearchHit(rule=r, score=score, match_reason=reason))
            if ac_key:
                hits.sort(key=lambda h: (-h.score, 1 if h.rule.server_extra else 0))
            return hits[:limit] if limit > 0 else hits

        raw_tokens = [t for t in _RE_TOKEN.findall(q_norm) if t]
        # Keep short numeric/code tokens; filter pure stop words if other tokens exist
        meaningful = [t for t in raw_tokens if t not in _STOP_WORDS or t.isdigit() or "." in t]
        if not meaningful:
            meaningful = raw_tokens

        q_stems = {stem_ru(t) for t in meaningful if len(t) >= 2}
        exact_code_q = q_norm if _RE_EXACT_CODE.match(q_norm) else ""
        sec_m = _RE_SECTION_PREFIX.match(q_norm)
        section_prefix_q = sec_m.group(1) if sec_m else ""

        # Also catch phrase-level synonym keys (e.g. "7 дней")
        phrase_tokens = list(meaningful)
        if q_norm in self._syn_by_key and q_norm not in phrase_tokens:
            phrase_tokens.append(q_norm)
        syn_words, syn_stems, syn_codes = self._expand_query_tokens(phrase_tokens)

        def _score_candidate(idx_r: _IndexedRule, use_fuzzy: bool) -> Optional[SearchHit]:
            r = idx_r.rule
            score = 0.0
            reasons: List[str] = []
            legacy_matched = ""
            matched_tokens = 0
            exact_hl: Set[str] = set()
            stem_hl: Set[str] = set()

            # 1. Exact code / id match (+1000)
            if exact_code_q:
                if idx_r.code_norm == exact_code_q or normalize_text(r.id) == exact_code_q:
                    score += 1000.0
                    reasons.append(f"Точный пункт {r.code}")
                elif idx_r.code_norm.startswith(exact_code_q + "."):
                    score += 420.0
                    reasons.append(f"Подпункт {r.code}")

            # Exact policy lookup
            if q_norm == "политика" and r.id == "policy":
                score += 1000.0
                reasons.append("Политика проекта")

            # 2. Section prefix (+400)
            if section_prefix_q:
                if idx_r.section_norm == section_prefix_q or idx_r.code_norm.startswith(section_prefix_q + "."):
                    score += 400.0
                    reasons.append(f"Раздел {section_prefix_q}")

            # 3. Legacy code match (+350)
            for tok in meaningful:
                if tok in idx_r.legacy_set:
                    score += 350.0
                    legacy_matched = tok
                    reasons.append(f"Старый п. {tok} → {r.code}")
                    break

            # 4. Synonym direct code target boost
            if syn_codes and (r.code.lower() in syn_codes or r.id.lower() in syn_codes):
                score += 55.0
                reasons.append("Синоним")

            # 5. Token scoring across fields
            for tok in meaningful:
                tok_hit = False
                tok_stem = stem_ru(tok)

                # Code token inside multi-word query
                if _RE_EXACT_CODE.match(tok) and idx_r.code_norm == tok and not exact_code_q:
                    score += 1000.0
                    reasons.append(f"Пункт {r.code}")
                    tok_hit = True

                # Title / keyword exact or stem (+120 / +85)
                if tok in idx_r.title_words or tok in idx_r.kw_words:
                    score += 120.0
                    exact_hl.add(tok)
                    if "Заголовок/тег" not in reasons:
                        reasons.append("Заголовок/тег")
                    tok_hit = True
                elif len(tok_stem) >= 3 and (
                    tok_stem in idx_r.title_stems
                    or tok_stem in idx_r.kw_stems
                    or (len(tok_stem) >= 4 and any(w.startswith(tok_stem) for w in idx_r.title_words))
                    or (len(tok_stem) >= 4 and any(w.startswith(tok_stem) for w in idx_r.kw_words))
                ):
                    score += 85.0
                    stem_hl.add(tok_stem)
                    if "Заголовок/тег" not in reasons:
                        reasons.append("Заголовок/тег")
                    tok_hit = True

                # Slang exact or stem (+75 / +55)
                if tok in idx_r.slang_words:
                    score += 75.0
                    exact_hl.add(tok)
                    if "Сленг" not in reasons:
                        reasons.append("Сленг")
                    tok_hit = True
                elif len(tok_stem) >= 3 and (tok_stem in idx_r.slang_stems):
                    score += 55.0
                    stem_hl.add(tok_stem)
                    if "Сленг" not in reasons:
                        reasons.append("Сленг")
                    tok_hit = True

                # Text / examples exact or stem (+40 / +25)
                if tok in idx_r.text_words:
                    score += 40.0
                    exact_hl.add(tok)
                    if "Текст" not in reasons:
                        reasons.append("Текст")
                    tok_hit = True
                elif len(tok_stem) >= 3 and (
                    tok_stem in idx_r.text_stems
                    or (len(tok_stem) >= 4 and any(w.startswith(tok_stem) for w in idx_r.text_words))
                ):
                    score += 25.0
                    stem_hl.add(tok_stem)
                    if "Текст" not in reasons:
                        reasons.append("Текст")
                    tok_hit = True

                # Typo fallback (SequenceMatcher >= 0.78, only when no exact/stem hits)
                if use_fuzzy and not tok_hit and len(tok) >= 4 and not tok.isdigit():
                    best_ratio = 0.0
                    best_word = ""
                    for vw in idx_r.vocab_fuzzy:
                        if abs(len(vw) - len(tok)) > 3:
                            continue
                        ratio = difflib.SequenceMatcher(None, tok, vw).ratio()
                        if ratio >= 0.78 and ratio > best_ratio:
                            best_ratio = ratio
                            best_word = vw
                    if best_word:
                        score += 20.0
                        exact_hl.add(best_word)
                        if "Похоже на запрос" not in reasons:
                            reasons.append(f"Опечатка: {best_word}")
                        tok_hit = True

                if tok_hit:
                    matched_tokens += 1

            # 6. Synonym expansion hits (+75 exact in title/kw/slang, +55 stem/text)
            if syn_words or syn_stems:
                syn_hit_strong = bool(syn_words & (idx_r.title_words | idx_r.kw_words | idx_r.slang_words))
                syn_hit_stem = bool(
                    syn_stems & (idx_r.title_stems | idx_r.kw_stems | idx_r.slang_stems | idx_r.text_stems)
                )
                syn_hit_text = bool(syn_words & idx_r.text_words)
                if syn_hit_strong:
                    score += 75.0
                    exact_hl.update(syn_words & (idx_r.title_words | idx_r.kw_words | idx_r.slang_words))
                    if "Синоним" not in reasons:
                        reasons.append("Синоним")
                elif syn_hit_text or syn_hit_stem:
                    score += 55.0
                    stem_hl.update(syn_stems)
                    if "Синоним" not in reasons:
                        reasons.append("Синоним")

            if score <= 0.0:
                return None

            # Multi-token full coverage multiplier
            if len(meaningful) >= 2 and matched_tokens == len(meaningful):
                score *= 1.35

            # Slight preference for general/policy over privileges/staff on ties
            if r.group == "general":
                score += 2.0
            elif r.group == "policy":
                score += 1.5

            # Boost server_extra matching active client
            if r.server_extra and ac_key and (
                idx_r.server_key == ac_key
                or ac_key in idx_r.server_key
                or idx_r.server_key in ac_key
                or (ac_fam and idx_r.server_family == ac_fam)
            ):
                score += 15.0
                if f"Сервер {r.server_name}" not in reasons:
                    reasons.append(f"Сервер {r.server_name}")

            # Store minimal highlight sets lazily; spans computed only for final top results
            return SearchHit(
                rule=r,
                score=round(score, 2),
                match_reason=" · ".join(reasons[:2]),
                legacy_matched=legacy_matched,
                title_spans=[],
                text_spans=[],
            ), (exact_hl | set(meaningful), stem_hl | q_stems)  # type: ignore[return-value]

        # Pass 1: exact + stem + synonym (fast path)
        results: List[Tuple[SearchHit, Tuple[Set[str], Set[str]]]] = []
        for idx_r in candidates:
            scored = _score_candidate(idx_r, use_fuzzy=False)
            if scored is not None:
                results.append(scored)  # type: ignore[arg-type]

        # Pass 2: typo fallback ONLY when Pass 1 returned no hits and query has >= 4-char tokens
        if not results and any(len(t) >= 4 and not t.isdigit() for t in meaningful):
            for idx_r in candidates:
                scored = _score_candidate(idx_r, use_fuzzy=True)
                if scored is not None:
                    results.append(scored)  # type: ignore[arg-type]

        group_tie = {"policy": 0, "general": 1, "server_extra": 2, "privileges": 3, "staff": 4}
        results.sort(key=lambda pair: (-pair[0].score, group_tie.get(pair[0].rule.group, 5), pair[0].rule.code))
        sliced = results[:limit] if limit > 0 else results
        final_hits: List[SearchHit] = []
        for hit, (hl_exact, hl_stems) in sliced:
            hit.title_spans = _find_highlight_spans(hit.rule.title, hl_exact, hl_stems)
            hit.text_spans = _find_highlight_spans(hit.rule.text, hl_exact, hl_stems)
            final_hits.append(hit)
        return final_hits
