"""McSkill rule 4.2, veiled profanity, ban-words, and project violation detector."""

from __future__ import annotations

import re
import time
from typing import Dict, List, Optional, Pattern, Tuple

_WB_L = r"(?<![а-яёa-z0-9])"
_WB_R = r"(?![а-яёa-z0-9])"


def _wb(patterns: List[str]) -> Pattern[str]:
    joined = "|".join(patterns)
    return re.compile(f"{_WB_L}(?:{joined}){_WB_R}", re.IGNORECASE | re.UNICODE)


def _sub(patterns: List[str]) -> Pattern[str]:
    joined = "|".join(patterns)
    return re.compile(f"(?:{joined})", re.IGNORECASE | re.UNICODE)


# Homoglyph & common leetspeak map for veiled Russian profanity / ban-words
_HOMOGLYPHS = str.maketrans({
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
})

# Collapse 3+ consecutive single-letter tokens (e.g. "х у й" -> "хуй", "б л я т ь" -> "блять")
_RE_SPACED_LETTERS = re.compile(
    r"(?<![а-яёa-z0-9])(?:[а-яёa-z0-9*]\s+){2,}[а-яёa-z0-9*](?![а-яёa-z0-9])",
    re.IGNORECASE | re.UNICODE,
)
# Strip punctuation/masking symbols inside tokens (e.g. "х.у.й", "п*з*д*ц")
_RE_INWORD_MASK = re.compile(r"(?<=[а-яёa-z0-9])[*._\-!#|/\\~]+(?=[а-яёa-z0-9])", re.IGNORECASE | re.UNICODE)
_RE_REPEAT_CHARS = re.compile(r"([а-яёa-z])\1{2,}", re.IGNORECASE | re.UNICODE)


def _build_norm_variants(raw: str) -> Tuple[str, str]:
    """
    Build normalized copies for anti-bypass checks:
    1. homoglyph_norm: lowercase + homoglyphs + repeat collapse ("бллляять" -> "блять")
    2. deobfuscated: homoglyph_norm + spaced single letters + in-word symbol removal
    """
    low = raw.lower()
    homo = _RE_REPEAT_CHARS.sub(r"\1", low.translate(_HOMOGLYPHS))

    deobf = _RE_SPACED_LETTERS.sub(lambda m: re.sub(r"\s+", "", m.group(0)), homo)
    deobf = _RE_INWORD_MASK.sub("", deobf)
    deobf = _RE_REPEAT_CHARS.sub(r"\1", deobf)
    return homo, deobf


# 4.2 Profanity, veiled profanity & translit
_RE_PROFANITY = _wb([
    # Direct & morphological Russian profanity
    r"бля(?:т|ть|д|дь|дств|дин|дун|ха|тск|дск)?[а-яё]*",
    r"бл[яеэ]т?[ьъ]?",
    r"мля(?:ть|д)?",
    r"лять",
    r"б[*_.\-]?я(?:ть|дь)?",
    r"(?:на|по|за|от|до|с|ни|о|а|рас|в)?ху[йяеюийл][а-яё]*",
    r"хули",
    r"х[*_.\-]?[йяею]",
    r"нах(?:уй|ер|рен)?",
    r"пох(?:уй|ер)?",
    r"(?:о|а|до|за|при|про|рас|с|под)?пизд[а-яё]*",
    r"п[*_.\-]?зд(?:ец|ц|а|юк|абол)?",
    r"пздц?",
    r"(?:за|от|у|до|вы|по|про|на|с|вз|долбо|раз|об)?[еёи]б(?:а|ал|ан|ат|ать|ут|уч|лан|ну|ош|ыш|ень|у|ись)[а-яё]*",
    r"(?:с|вы|до|за|от)?ъ?ебис[ья]",
    r"[её]пт[ау]?",
    r"збс",
    r"заеб[а-яё]*",
    r"оху[еи][а-яё]*",
    r"аху[еи][а-яё]*",
    r"длб",
    r"сцк",
    r"суч?(?:ка|ки|ку|кой|ара|ар[аы]|ь[ея])[а-яё]*",
    r"сук[аиу]",
    r"с[*_.\-]?к[аиу]",
    r"муд(?:ак|ил|ло|ачь[её]|озвон)[а-яё]*",
    r"мраз[ьи][а-яё]*",
    r"выбляд[оа]?к[а-яё]*",
    r"ублюд[оа]?к[а-яё]*",
    r"залуп[а-яё]*",
    r"дроч[иуа][а-яё]*",
    r"манд[ауые][а-яё]*",
    r"елд[ауы]",
    r"шмар[ауы]",
    r"шалав[ауы]",
    r"шлюх[а-яё]*",
    r"г[ао]ндон[а-яё]*",
    r"конч[ае][нл][а-яё]*",
    r"пиздабол[а-яё]*",
    # Translit & English profanity
    r"blya(?:t|d)?[a-z]*",
    r"pizd(?:ec|a|yuk)?[a-z]*",
    r"nahu[iy][a-z]*",
    r"pohu[iy][a-z]*",
    r"eb(?:lan|al|at|an|uch)[a-z]*",
    r"dolbo[e]?b[a-z]*",
    r"cyka",
    r"suka",
    r"f[*_.\-]?c?k[a-z]*",
    r"bitch[a-z]*",
    r"sh[i1]t[a-z]*",
    r"whore[a-z]*",
    r"stfu",
])

# 4.2 Ban-words / Slurs (RU + EN + veiled forms)
_RE_BANWORDS = _wb([
    r"пид[оа]?р(?:ас|асы|асина|ок|ик|ня)?[а-яё]*",
    r"п[*_.\-]?д[оа]?р[а-яё]*",
    r"педик[а-яё]*",
    r"гомик[а-яё]*",
    r"p[i1]d[oa]r[a-z]*",
    r"fagg?(?:ot|s)?",
    r"нигг?ер[а-яё]*",
    r"ниг[ауе][а-яё]*",
    r"негр[а-яё]*",
    r"н[*_.\-]?г(?:р|ер|га)[а-яё]*",
    r"n[i1]gg?(?:er|a|as|ers)",
    r"даун[а-яё]*",
    r"аутист[а-яё]*",
    r"retar[dt][a-z]*",
    r"хох[оа]?л[а-яё]*",
    r"х[*_.\-]?х[оа]?л[а-яё]*",
    r"кацап[а-яё]*",
    r"москал[ьи][а-яё]*",
    r"чурк[аиу][а-яё]*",
    r"чурбан[а-яё]*",
    r"ч[*_.\-]?рк[аиу]",
    r"хач[аиу]?",
    r"жид[ауыов]*",
    r"рашист[а-яё]*",
    r"укроп[а-яё]*",
    r"черножоп[а-яё]*",
    r"узкоглаз[а-яё]*",
    r"спидозн[а-яё]*",
    r"куколд[а-яё]*",
    r"инцел[а-яё]*",
    r"симп[а-яё]*",
])

# 4.2 Direct insults & family insults
_RE_INSULT = _wb([
    r"мамк[уеаой][а-яё]*",
    r"мать\s+(?:твою|сдохла|еб[а-яё]*|шлюх[а-яё]*)",
    r"мамашу",
    r"сын\s+(?:шлюхи|собаки|дерьма|бляди|твари|шалавы)",
    r"дебил[а-яё]*",
    r"долб[ао][её]б[а-яё]*",
    r"чмо(?:шник[а-яё]*)?",
    r"твар[ьи][а-яё]*",
    r"урод[а-яё]*",
    r"дегенерат[а-яё]*",
    r"кончен[ыао][йяе][а-яё]*",
    r"придур[оа]?к[а-яё]*",
    r"идиот[а-яё]*",
    r"туп(?:ой|ая|ое|ица|ые)",
    r"лох[ауи]?",
    r"клоун[а-яё]*",
    r"опущенн[ыао][йяе][а-яё]*",
    r"петух[а-яё]*",
    r"животн(?:ое|ые)",
    r"обмуд[оа]?к[а-яё]*",
    r"бездар[ьн][а-яё]*",
    r"выродок[а-яё]*",
    r"скотин[ауы]",
])

# 4.2 Real-life threats, doxxing, suicide encouragement
_RE_THREATS = _wb([
    r"убью\s+в\s+реале",
    r"найду\s+(?:тебя|по\s+ip|по\s+айпи)",
    r"вычислю\s+по\s+(?:ip|айпи)",
    r"сватн[уы][а-яё]*",
    r"сваттинг[а-яё]*",
    r"докс[инг]*",
    r"вскройся",
    r"убейся",
    r"сдохни",
    r"выпрыгни\s+(?:из|в)\s+окн[оа]",
    r"повесься",
    r"kys",
])

# 4.2 Politics & extremism
_RE_POLITICS_HATE = _wb([
    r"гитлер[а-яё]*",
    r"зиг\s*хайль",
    r"нацист[а-яё]*",
    r"фашист[а-яё]*",
    r"свастик[а-яё]*",
    r"1488",
    r"путин[а-яё]*",
    r"зеленск[а-яё]*",
    r"слава\s+украин[еи]",
    r"zov",
    r"сво",
])

# 4.2 Drugs & 18+
_RE_DRUGS_NSFW = _wb([
    r"мефедрон[а-яё]*",
    r"меф[ау]?",
    r"героин[а-яё]*",
    r"кокаин[а-яё]*",
    r"амфетамин[а-яё]*",
    r"спайс[а-яё]*",
    r"гашиш[а-яё]*",
    r"марихуан[а-яё]*",
    r"анаш[аиу]",
    r"закладк[аиу]",
    r"наркот[аиу][а-яё]*",
    r"порно[а-яё]*",
    r"хента[йя][а-яё]*",
])

# Project-wide RMT (real-money trading)
_RE_RMT = _wb([
    r"за\s+реал",
    r"за\s+рубл[ией]+",
    r"на\s+карт[уы]",
    r"сбер(?:банк)?",
    r"тинькофф?",
    r"киви",
    r"qiwi",
    r"funpay",
    r"фанпе[йя]",
    r"playerok",
    r"плеерок",
    r"продам\s+акк(?:аунт)?",
    r"куплю\s+акк(?:аунт)?",
])

# Project-wide cheats / dupes / bug abuse
_RE_CHEATS_DUPES = _wb([
    r"дюп[а-яё]*",
    r"чит(?:ы|ер|ерить|ерский|ом)[а-яё]*",
    r"x-?ray",
    r"икс-?ре[йя]",
    r"килл\s*аур[ауы]",
    r"killaura",
    r"багоюз[а-яё]*",
    r"крашн[уть]+",
])

# Third-party links/advertising (ignoring official mcskill domains)
_RE_URL = _sub([
    r"https?://[^\s]+",
    r"www\.[^\s]+",
    r"discord\.gg/[^\s]+",
    r"t\.me/[^\s]+",
    r"vk\.com/[^\s]+",
])
_RE_ALLOWED_DOMAIN = re.compile(r"mcskill\.(?:net|ru)", re.IGNORECASE)

_RULE_CHECKS: List[Tuple[str, Pattern[str], bool]] = [
    ("4.2 Мат", _RE_PROFANITY, True),
    ("4.2 Банворд", _RE_BANWORDS, True),
    ("4.2 Оскорбление", _RE_INSULT, True),
    ("4.2 Угрозы", _RE_THREATS, False),
    ("4.2 Политика/Розжиг", _RE_POLITICS_HATE, False),
    ("4.2 Нарко/18+", _RE_DRUGS_NSFW, False),
    ("RMT / Реал", _RE_RMT, False),
    ("Читы / Дюп", _RE_CHEATS_DUPES, False),
]


_SAFE_CAPS_ACRONYMS = {
    "AFK", "PVP", "PVE", "TPS", "FPS", "PING", "VIP", "PRO", "MOD", "GM", "GD",
    "AE2", "IC2", "RF", "EU", "ME", "XP", "HP", "MP", "ID", "IP", "PC", "GPU",
    "CPU", "RAM", "SSD", "RTX", "GTX", "AMD", "RGB", "GG", "GL", "HF", "OK",
    "XD", "LOL", "KEK", "WTF", "OMG", "LMAO", "ROFL", "ASAP", "FAQ", "URL",
    "HTTP", "HTTPS", "HTML", "JSON", "JAVA", "UUID",
    "МЭ", "ИК", "РФ", "ЕУ", "ТПС", "ФПС", "АФК", "ПВП", "ПВЕ", "ГГ", "ХЗ",
    "СПС", "ПЖ", "КД", "ХП", "ЛС", "ЧК", "БП", "ВТФ", "ЛОЛ", "КЕК", "СССР",
    "ВИП", "ПРО",
}
_RE_CAPS_STRIP = re.compile(r"https?://\S+|/warp\s+(?:tp\s+)?\S+|/\S+", re.IGNORECASE)
_RE_CAPS_TOKENS = re.compile(r"[А-ЯЁа-яёA-Za-z0-9]+")


def has_excessive_caps(text: str) -> bool:
    """Detect McSkill 4.1 excessive caps while ignoring URLs, commands, and safe acronyms."""
    if not text:
        return False
    cleaned = _RE_CAPS_STRIP.sub("", text)
    tokens = _RE_CAPS_TOKENS.findall(cleaned)
    filtered = [tok for tok in tokens if tok.upper() not in _SAFE_CAPS_ACRONYMS]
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
    and project-wide rule violations.
    """
    if not text or not text.strip():
        return []

    raw = text.strip()
    homo, deobf = _build_norm_variants(raw)
    violations: List[str] = []

    for label, pattern, check_veiled in _RULE_CHECKS:
        if pattern.search(raw):
            violations.append(label)
        elif check_veiled and (pattern.search(homo) or pattern.search(deobf)):
            violations.append(label)

    # Check third-party links (4.2 advertising)
    for m in _RE_URL.finditer(raw):
        url = m.group(0)
        if not _RE_ALLOWED_DOMAIN.search(url):
            violations.append("4.2 Реклама/Ссылка")
            break

    if check_caps and has_excessive_caps(raw):
        violations.append("4.1 Капс")

    return violations


_RE_WARP_AD = re.compile(
    r"(?<![а-яёa-z0-9])(?:/?warp\s+(?:tp\s+)?([a-z0-9_-]{2,32})|варп\s+(?:тп\s+)?([a-z0-9а-яё_-]{2,32}))(?![а-яёa-z0-9])",
    re.IGNORECASE | re.UNICODE,
)
_IGNORED_WARPS = {
    "mining",
    "end",
    "nether",
    "spawn",
    "pvp",
    "arena",
    "list",
    "info",
    "help",
    "create",
    "delete",
    "set",
}


def extract_warp_ad(text: str) -> Optional[str]:
    """Extract warp name from chat warp advertisement, or None if not a player warp ad."""
    if not text:
        return None
    m = _RE_WARP_AD.search(text)
    if not m:
        return None
    warp_name = (m.group(1) or m.group(2) or "").strip()
    if not warp_name or warp_name.lower() in _IGNORED_WARPS:
        return None
    return warp_name


class WarpAdTracker:
    """Tracks per-player warp advertisements and flags repeats faster than cooldown_sec."""

    def __init__(self) -> None:
        self._last_ad_time: Dict[str, float] = {}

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

        key = sender.strip().lower()
        if not key:
            return None

        ts = time.monotonic() if now is None else now
        prev = self._last_ad_time.get(key)
        if prev is None or (ts - prev) >= cooldown_sec:
            self._last_ad_time[key] = ts
            return None

        elapsed = max(0, int(round(ts - prev)))
        mins, secs = divmod(elapsed, 60)
        elapsed_str = f"{mins}м{secs:02d}с" if mins else f"{secs}с"
        limit_min = max(1, int(round(cooldown_sec / 60.0)))
        return f"4.4 Варп {warp_name} ({elapsed_str} < {limit_min}м)"
