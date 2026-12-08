"""McSkill rule 4.2 & project-wide chat violation detector."""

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


# Homoglyph normalization for veiled Russian profanity (e.g. xуй, 6ля, п*зда)
_HOMOGLYPHS = str.maketrans({
    "a": "а",
    "e": "е",
    "o": "о",
    "p": "р",
    "c": "с",
    "y": "у",
    "x": "х",
    "k": "к",
    "m": "м",
    "t": "т",
    "6": "б",
    "3": "з",
    "@": "а",
})

# 4.2 Profanity / veiled profanity (carefully bounded to prevent false positives)
_RE_PROFANITY = _wb([
    r"бля(?:т|ть|д|дь|дств|дин|дун|ха)[а-яё]*",
    r"б[*_.\-\s]+л[*_.\-\s]*я[а-яё]*",
    r"х[*_.\-\s]*у[*_.\-\s]*[йяеюи][а-яё]*",
    r"(?:на|по|за|от|до|с|ни|о|а|рас)?ху[йяеюи][а-яё]*",
    r"нах",
    r"пох",
    r"п[*_.\-\s]*[иi1*]+[*_.\-\s]*з[*_.\-\s]*д[а-яё]*",
    r"(?:о|до|за|при|про|рас|с|под)?пизд[а-яё]*",
    r"пздц?",
    r"(?:за|от|у|до|вы|по|про|на|с|вз|долбо)?еб(?:а|ал|ан|ат|ать|ут|уч|лан|ну|ош|ыш|ень)[а-яё]*",
    r"е[*_.\-\s]*б[*_.\-\s]*[аиуео][а-яё]*",
    r"(?:с|вы|до|за|от)?ъ?ебис[ья]",
    r"пид[оа]?р[а-яё]*",
    r"педик[а-яё]*",
    r"г[ао]ндон[а-яё]*",
    r"шлюх[а-яё]*",
    r"суч?(?:ка|ки|ку|кой|ара|ар[аы]|ь[ея])[а-яё]*",
    r"муд(?:ак|ил|ло|ачь[её])[а-яё]*",
    r"мраз[ьи][а-яё]*",
    r"выбляд[оа]?к[а-яё]*",
    r"ублюд[оа]?к[а-яё]*",
    r"залуп[а-яё]*",
    r"дроч[иуа][а-яё]*",
    r"конч[ае][нл][а-яё]*",
    r"fuck[a-z]*",
    r"bitch[a-z]*",
    r"shit[a-z]*",
    r"whore[a-z]*",
    r"faggot[a-z]*",
])

# 4.2 Direct insults & family insults
_RE_INSULT = _wb([
    r"мамк[уеаой][а-яё]*",
    r"мать\s+(?:твою|сдохла|еб[а-яё]*|шлюх[а-яё]*)",
    r"мамашу",
    r"сын\s+(?:шлюхи|собаки|дерьма|бляди|твари)",
    r"дебил[а-яё]*",
    r"даун[а-яё]*",
    r"аутист[а-яё]*",
    r"долб[ао][её]б[а-яё]*",
    r"чмо(?:шник)?[а-яё]*",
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

# 4.2 Politics, extremism, Nazism, slurs
_RE_POLITICS_HATE = _wb([
    r"гитлер[а-яё]*",
    r"зиг\s*хайль",
    r"нацист[а-яё]*",
    r"фашист[а-яё]*",
    r"свастик[а-яё]*",
    r"1488",
    r"хох[о]?л[а-яё]*",
    r"кацап[а-яё]*",
    r"чурк[аиу][а-яё]*",
    r"хач[аиу]?",
    r"нигг?ер[а-яё]*",
    r"негр[а-яё]*",
    r"жид[ауыов]*",
    r"рашист[а-яё]*",
    r"укроп[а-яё]*",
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
    ("4.2 Оскорбление", _RE_INSULT, True),
    ("4.2 Угрозы", _RE_THREATS, False),
    ("4.2 Политика/Розжиг", _RE_POLITICS_HATE, False),
    ("4.2 Нарко/18+", _RE_DRUGS_NSFW, False),
    ("RMT / Реал", _RE_RMT, False),
    ("Читы / Дюп", _RE_CHEATS_DUPES, False),
]


def _has_excessive_caps(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    if len(letters) < 8:
        return False
    upper_count = sum(1 for ch in letters if ch.isupper())
    return (upper_count / len(letters)) >= 0.75


def detect_mcskill_violations(text: str, check_caps: bool = False) -> List[str]:
    """
    Scan chat message text for McSkill 4.2 and project-wide rule violations.
    Returns a deduplicated list of violated rule tags.
    """
    if not text or not text.strip():
        return []

    raw = text.strip()
    normalized = raw.lower().translate(_HOMOGLYPHS)
    violations: List[str] = []

    for label, pattern, check_homoglyphs in _RULE_CHECKS:
        if pattern.search(raw):
            violations.append(label)
        elif check_homoglyphs and pattern.search(normalized):
            violations.append(label)

    # Check third-party links (4.2 advertising)
    for m in _RE_URL.finditer(raw):
        url = m.group(0)
        if not _RE_ALLOWED_DOMAIN.search(url):
            violations.append("4.2 Реклама/Ссылка")
            break

    if check_caps and _has_excessive_caps(raw):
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

