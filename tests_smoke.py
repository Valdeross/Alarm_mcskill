"""Smoke tests for McSkill Chat Trigger Notifier (acoustic sounds + unslop UI)."""

from __future__ import annotations

import array
import gzip
import json
import os
import sys
import tempfile
import wave
import winsound
import zipfile
from pathlib import Path

_base_tcl = Path(sys.base_prefix) / "tcl"
if (_base_tcl / "tcl8.6").is_dir():
    os.environ.setdefault("TCL_LIBRARY", str(_base_tcl / "tcl8.6"))
if (_base_tcl / "tk8.6").is_dir():
    os.environ.setdefault("TK_LIBRARY", str(_base_tcl / "tk8.6"))

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

# Isolate tests from user %LOCALAPPDATA%/McSkillChatTrigger and real speaker output
_TEST_TMP_DIR = tempfile.TemporaryDirectory()
_ISOLATED_APP_DIR = Path(_TEST_TMP_DIR.name)
winsound.PlaySound = lambda *a, **kw: None  # type: ignore[assignment]

import tkinter as tk

import config
config.APP_DIR = _ISOLATED_APP_DIR
config.CONFIG_PATH = _ISOLATED_APP_DIR / "config.json"
config.SOUNDS_CACHE_DIR = _ISOLATED_APP_DIR / "sounds_cache"
config.LOG_PATH = _ISOLATED_APP_DIR / "notifier.log"
config.TRIGGERS_PACK_CACHE_PATH = _ISOLATED_APP_DIR / "triggers_pack.json"

import sound_player
sound_player.SOUNDS_CACHE_DIR = config.SOUNDS_CACHE_DIR

from chat_parser import LogTailer, evaluate_alert, find_invalid_regex_triggers, parse_chat_line
from config import APP_VERSION, NotifierConfig, SOUND_PRESETS, load_config, save_config
from hud_popup import HudPopupManager, PopupPayload
from process_watcher import clear_nick_cache, detect_player_nick, inspect_runtime
from rules_detector import (
    WarpAdTracker,
    compile_rules_pack,
    detect_mcskill_violations,
    extract_warp_ad,
    get_active_pack,
    load_initial_pack,
)
from sound_player import (
    _prepare_scaled_custom_wav,
    compute_effective_volume,
    ensure_preset_wav,
    play_alert_sound,
)
from updater import (
    is_newer_version,
    parse_update_payload,
    parse_version,
    prepare_update_from_zip,
    sync_triggers_pack,
)


def _peak_amplitude(wav_path: Path) -> int:
    with wave.open(str(wav_path), "rb") as wf:
        arr = array.array("h")
        arr.frombytes(wf.readframes(wf.getnframes()))
    return max((abs(x) for x in arr), default=0)


def test_chat_parsing_and_triggers() -> None:
    cfg = NotifierConfig(
        pm_enabled=True,
        pm_mode="all",
        mod_enabled=True,
        mod_mode="all",
        global_local_triggers_enabled=False,
        triggers=["Valderis", "помощь"],
        ignore_own_messages=True,
        player_nick="Valderis",
    )

    in_pm = "[06дек.2026 13:19:33.125] [Render thread/INFO] [net.minecraft.client.gui.components.ChatComponent/]: [System] [CHAT] \ua404 [s13] \ua446 andre28 -> Вы » привет, подскажешь?"
    m1 = parse_chat_line(in_pm)
    assert m1 is not None and m1.channel == "PM" and m1.sender == "andre28" and m1.server == "s13"
    ok, _, kind = evaluate_alert(m1, cfg)
    assert ok and kind == "PM"

    out_pm = "[06дек.2026 13:19:40.000] [Render thread/INFO] [net.minecraft.client.gui.components.ChatComponent/]: [System] [CHAT] \ua404 [s16] Вы -> \ua446 andre28 » отлично"
    m2 = parse_chat_line(out_pm)
    assert m2 is not None and m2.is_outgoing is True
    assert evaluate_alert(m2, cfg)[0] is False

    mod_line = "[06дек.2026 13:20:01.000] [Render thread/INFO] [net.minecraft.client.gui.components.ChatComponent/]: [System] [CHAT] \ua403 [s1] \ua314 ModerNick » нужна помощь на s4"
    m3 = parse_chat_line(mod_line)
    assert m3 is not None and m3.channel == "MOD" and m3.rank == "Moder"
    ok3, trigs3, kind3 = evaluate_alert(m3, cfg)
    assert ok3 and kind3 == "MOD" and "помощь" in trigs3

    # MOD channel ignores 4.1 / 4.2 auto-rules even in triggers mode; PM keeps them
    mod_triggers_cfg = NotifierConfig(
        pm_enabled=True,
        pm_mode="triggers",
        mod_enabled=True,
        mod_mode="triggers",
        triggers=["Valderis"],
        mcskill_rules_enabled=True,
        mcskill_caps_enabled=True,
        ignore_own_messages=True,
        player_nick="Valderis",
    )
    mod_profanity = parse_chat_line("[12дек.2026 01:00:00] [CHAT] \ua403 [s1] \ua314 ModerNick » игрок написал блять капсом КАПС")
    assert mod_profanity is not None
    assert evaluate_alert(mod_profanity, mod_triggers_cfg)[0] is False
    pm_profanity = parse_chat_line("[12дек.2026 01:00:01] [CHAT] \ua404 [s13] \ua446 Other -> Вы » ты блять")
    assert pm_profanity is not None
    ok_pm, trigs_pm, kind_pm = evaluate_alert(pm_profanity, mod_triggers_cfg)
    assert ok_pm and kind_pm == "PM" and "4.2 Мат" in trigs_pm

    # BunkerTech legacy [$] trade channel, multi-tag prefixes, and Cyrillic sender
    m_trade = parse_chat_line("[06дек.2026 15:10:00] [CHAT] [$] [Pro] [149] Solush: куплю землю")
    assert m_trade is not None and m_trade.channel == "GLOBAL" and m_trade.sender == "Solush"
    m_helper = parse_chat_line("[06дек.2026 15:10:01] [CHAT] [G] [Помощник] Помогатор: Привет всем")
    assert m_helper is not None and m_helper.channel == "GLOBAL" and m_helper.sender == "Помогатор"
    m_multi = parse_chat_line("[06дек.2026 15:10:02] [CHAT] [G] [Clan] [Mod] [486] pervuymay: 123 куплю")
    assert m_multi is not None and m_multi.channel == "GLOBAL" and m_multi.sender == "pervuymay"
    assert find_invalid_regex_triggers(["good", "[broken("]) == ["[broken("]

    print("test_chat_parsing_and_triggers: OK")


def test_mcskill_rules_detector() -> None:
    # Rule 4.2 direct, veiled profanity, translit, ban-words & project violations
    assert "4.2 Мат" in detect_mcskill_violations("ну ты и блять дурак")
    assert "4.2 Мат" in detect_mcskill_violations("пошел нах, xуйня полная")
    assert "4.2 Мат" in detect_mcskill_violations("х.у.й знает что там")
    assert "4.2 Мат" in detect_mcskill_violations("б л я т ь опять лаги")
    assert "4.2 Мат" in detect_mcskill_violations("п*з*д*ц что за дела")
    assert "4.2 Мат" in detect_mcskill_violations("бллляяять упал в лаву")
    assert "4.2 Мат" in detect_mcskill_violations("ну збс, епта, blyat pizdec")
    assert "4.2 Банворд" in detect_mcskill_violations("ты п*др и даун")
    assert "4.2 Банворд" in detect_mcskill_violations("nigger faggot ниггер чурка хохол")
    assert "4.2 Оскорбление" in detect_mcskill_violations("мамке привет передавай, дебил")
    assert "4.2 Угрозы" in detect_mcskill_violations("вычислю по айпи и убью в реале")
    assert "4.2 Политика/Розжиг" in detect_mcskill_violations("слава украине 1488")
    assert "4.2 Нарко/18+" in detect_mcskill_violations("куплю мефедрон закладка")
    assert "RMT / Реал" in detect_mcskill_violations("продам ресурсы за реал на фанпей")
    assert "Читы / Дюп" in detect_mcskill_violations("кто знает рабочий дюп и киллауру?")
    assert "4.2 Реклама/Ссылка" in detect_mcskill_violations("заходите все на discord.gg/abc123")
    assert "4.1 Капс" in detect_mcskill_violations("ПРОДАМ ПАНЕЛИ НА ВАРПЕ", check_caps=True)
    assert "4.1 Капс" in detect_mcskill_violations("ЖОПА", check_caps=True)
    su_hits = detect_mcskill_violations("СУЧАРА", check_caps=True)
    assert "4.2 Мат" in su_hits and "4.1 Капс" in su_hits
    assert "4.1 Капс" in detect_mcskill_violations("ВИАЙПИ", check_caps=True)
    assert "4.1 Капс" in detect_mcskill_violations("ПРИВЕТ ВСЕМ как дела РЕБЯТА", check_caps=True)
    # Closed 4.2 gaps
    assert "4.2 Мат" in detect_mcskill_violations("делать нехуй вообще")
    assert "4.2 Мат" in detect_mcskill_violations("нехуя себе новости")
    assert "4.2 Мат" in detect_mcskill_violations("нихера не работает")
    assert "4.2 Мат" in detect_mcskill_violations("уебок и уёбки")
    for hard_sign in ("съебался", "въебал", "разъебал", "отъебался", "подъебал"):
        assert "4.2 Мат" in detect_mcskill_violations(hard_sign), f"Missed {hard_sign}"
    assert "4.2 Реклама/Ссылка" in detect_mcskill_violations("Продам дюп, пиши в тг @w44do")
    assert "4.2 Реклама/Ссылка" in detect_mcskill_violations("ищу команду дс @seller_1")

    # Zero false positives on normal Minecraft / Russian chat
    clean_samples = [
        "куплю 64к предметную ячейку за эмы",
        "3 на рассол, 1 на литий — материя пойдёт быстро",
        "хлеб и небо тебе в помощь, построй корабль",
        "сабля, команда, книга, ребенок, руки чмокал — все слова нормальные",
        "бп, хз, блин, фиг — не должны триггерить 4.2",
        "правила читай на https://mcskill.net/rules",
        "сколько тепловых испарителей надо чтобы норм по литию было?",
        "симпатичный дом, симпатия, симптом, мандарин, мандала, мандат",
        ":DDDDDD",
        "XDDDDDD",
        "AFK",
        "PVP AE2 TPS",
        "KitKat332",
        "/warp SHOP",
        "https://MCSKILL.NET/TEST",
    ]
    for sample in clean_samples:
        hits = detect_mcskill_violations(sample, check_caps=True)
        assert hits == [], f"Unexpected false positive for '{sample}': {hits}"

    # Integration with evaluate_alert on global chat even when global_local_triggers_enabled=False
    cfg = NotifierConfig(
        global_local_triggers_enabled=False,
        mcskill_rules_enabled=True,
        mcskill_caps_enabled=False,
        ignore_own_messages=True,
        player_nick="Valderis",
    )
    bad_global = "[06дек.2026 13:21:38.942] [Render thread/INFO] [net.minecraft.client.gui.components.ChatComponent/]: [System] [CHAT] \ua402 [s1] \ua446 Violator » продам панель за реал на funpay"
    msg = parse_chat_line(bad_global)
    assert msg is not None
    ok, matched, kind = evaluate_alert(msg, cfg)
    assert ok and kind == "TRIGGER" and "RMT / Реал" in matched

    # Decoupled 4.1 caps toggle works even when mcskill_rules_enabled=False
    caps_cfg = NotifierConfig(
        global_local_triggers_enabled=False,
        mcskill_rules_enabled=False,
        mcskill_caps_enabled=True,
        ignore_own_messages=True,
        player_nick="Valderis",
    )
    caps_global = "[11дек.2026 20:36:15.299] [Render thread/INFO] [net.minecraft.client.gui.components.ChatComponent/]: [System] [CHAT] \ua402 [s1] \ua446 Violator » КУПЛЮ ПРОДАМ"
    caps_msg = parse_chat_line(caps_global)
    assert caps_msg is not None
    ok_caps, matched_caps, kind_caps = evaluate_alert(caps_msg, caps_cfg)
    assert ok_caps and kind_caps == "TRIGGER" and "4.1 Капс" in matched_caps
    print("test_mcskill_rules_detector: OK")


def test_warp_ad_tracker() -> None:
    line1 = "[08дек.2026 16:20:00.000] [Render thread/INFO] [net.minecraft.client.gui.components.ChatComponent/]: [System] [CHAT] \ua402 [s6] \ua454 selgame »  warp tp nip / предметы"
    line2 = "[08дек.2026 16:23:05.000] [Render thread/INFO] [net.minecraft.client.gui.components.ChatComponent/]: [System] [CHAT] \ua402 [s6] \ua454 selgame »  на /warp tp nip можешь"
    line3 = "[08дек.2026 16:23:20.000] [Render thread/INFO] [net.minecraft.client.gui.components.ChatComponent/]: [System] [CHAT] \ua402 [s7] \ua406 S0VA448 » /warp tp sova"

    m1 = parse_chat_line(line1)
    m2 = parse_chat_line(line2)
    m3 = parse_chat_line(line3)
    assert m1 is not None and m2 is not None and m3 is not None
    assert extract_warp_ad(m1.text) == "nip"
    assert extract_warp_ad(m2.text) == "nip"
    assert extract_warp_ad(m3.text) == "sova"
    assert extract_warp_ad("/warp tp mining") is None
    for subcmd in ("/warp invite friend", "/warp remove home", "/warp public shop", "/warp top"):
        assert extract_warp_ad(subcmd) is None, f"Unexpected warp ad for {subcmd}"

    tracker = WarpAdTracker()
    # t=0: first ad by selgame -> allowed
    assert tracker.check_message(m1.sender, m1.text, cooldown_sec=600.0, now=1000.0) is None
    # t=185s: repeat ad by selgame (< 10 min) -> triggers violation
    hit = tracker.check_message(m2.sender, m2.text, cooldown_sec=600.0, now=1185.0)
    assert hit is not None and "4.4 Варп nip" in hit and "3м05с" in hit
    # t=200s: first ad by S0VA448 -> allowed (separate player cooldown)
    assert tracker.check_message(m3.sender, m3.text, cooldown_sec=600.0, now=1200.0) is None
    # t=610s after first ad: selgame cooldown expired -> allowed
    assert tracker.check_message(m1.sender, m1.text, cooldown_sec=600.0, now=1610.0) is None

    # Full evaluate_alert integration
    cfg = NotifierConfig(warp_ad_enabled=True, warp_ad_cooldown_min=10, global_local_triggers_enabled=False)
    live_tracker = WarpAdTracker()
    assert evaluate_alert(m1, cfg, warp_tracker=live_tracker)[0] is False
    ok, matched, kind = evaluate_alert(m2, cfg, warp_tracker=live_tracker)
    assert ok and kind == "TRIGGER" and any("4.4 Варп nip" in t for t in matched)
    print("test_warp_ad_tracker: OK")


def test_updater() -> None:
    assert parse_version("v1.0.2") == (1, 0, 2)
    assert is_newer_version("1.0.10", "1.0.2") is True
    assert is_newer_version("1.0.5", "1.0.4") is True
    assert is_newer_version("v1.0.2", "1.0.2") is False
    assert is_newer_version("1.0.1", "1.0.2") is False

    ver_json = json.loads((APP_DIR / "version.json").read_text(encoding="utf-8"))
    assert ver_json["version"] == APP_VERSION
    assert ver_json["download_url"].endswith("/release/McSkillChatTrigger_Release.zip")

    info = parse_update_payload(
        {
            "version": "1.0.5",
            "download_url": "https://example.com/app.zip",
            "notes": "Test",
        },
        current_version="1.0.4",
    )
    assert info.has_update is True and info.latest_version == "1.0.5"

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        zip_path = tmp_path / "release.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("McSkillChatTrigger/McSkillChatTrigger.exe", b"MZ")
            zf.writestr("McSkillChatTrigger/_internal/dummy.dll", b"DLL")

        install_dir = tmp_path / "install"
        bat = prepare_update_from_zip(zip_path, install_dir, work_root=tmp_path / "work")
        assert bat.is_file()
        bat_txt = bat.read_text(encoding="utf-8")
        assert "_internal" in bat_txt and "McSkillChatTrigger.exe" in bat_txt

        # Verify actual release archive if present on disk
        rel_zip = APP_DIR / "release" / "McSkillChatTrigger_Release.zip"
        if rel_zip.is_file():
            with zipfile.ZipFile(rel_zip, "r") as zf:
                names = set(zf.namelist())
                assert "Install.bat" in names
                assert not any(n.endswith("config.json") or n.endswith("portable.txt") for n in names)
                pack_file = APP_DIR / "triggers_pack.json"
                if pack_file.is_file() and rel_zip.stat().st_mtime >= pack_file.stat().st_mtime:
                    assert any(n.endswith("triggers_pack.json") for n in names)
            rel_bat = prepare_update_from_zip(rel_zip, tmp_path / "rel_inst", work_root=tmp_path / "rel_work")
            assert rel_bat.is_file()

    print("test_updater: OK")


def test_triggers_pack_hot_reload() -> None:
    import io
    import urllib.request

    # 1. Canonical repo triggers_pack.json loads cleanly with all 8 rule groups
    repo_pack_path = APP_DIR / "triggers_pack.json"
    assert repo_pack_path.is_file()
    base_pack = load_initial_pack(
        cache_path=_ISOLATED_APP_DIR / "nonexistent_cache.json",
        bundled_path=repo_pack_path,
    )
    assert base_pack.source == "bundled" and base_pack.rule_count == 8 and base_pack.pattern_count >= 160

    # 2. Resilient compilation skips broken regex and turns plain words/extra_triggers into veiled checks
    resilient = compile_rules_pack(
        {
            "version": "1.0.6",
            "rules": [
                {
                    "label": "4.2 Банворд",
                    "check_veiled": True,
                    "patterns": ["[broken_regex("],
                    "words": ["тестбанворд"],
                }
            ],
            "extra_triggers": ["суперприкол"],
        },
        source="test",
    )
    from rules_detector import set_active_pack

    set_active_pack(resilient)
    assert "4.2 Банворд" in detect_mcskill_violations("обычный тестбанворд в чате")
    assert "4.2 Банворд" in detect_mcskill_violations("скрытый т*е*с*т*б*а*н*в*о*р*д тут")
    assert "Пак триггеров" in detect_mcskill_violations("ловите суперприкол ребята")

    # 3. Remote sync hot-reloads active detector without restart
    remote_payload = json.dumps(
        {
            "version": "2026.12.15.1",
            "notes": "Hot reload test",
            "rules": [
                {
                    "label": "4.2 ТестПак",
                    "check_veiled": True,
                    "patterns": [],
                    "words": ["кодовоеслово"],
                }
            ],
            "extra_triggers": ["приколпак"],
        },
        ensure_ascii=False,
    ).encode("utf-8")

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._bio = io.BytesIO(body)

        def read(self, n: int = -1) -> bytes:
            return self._bio.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    orig_urlopen = urllib.request.urlopen
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        cache_file = tmp_dir / "cache_triggers_pack.json"
        urllib.request.urlopen = lambda req, timeout=6.0: _FakeResp(remote_payload)  # type: ignore[assignment]
        try:
            res1 = sync_triggers_pack(cache_path=cache_file, url="https://example.com/triggers_pack.json")
            assert res1.updated is True and res1.version == "2026.12.15.1"
            assert cache_file.is_file()
            assert "4.2 ТестПак" in detect_mcskill_violations("скажи кодовоеслово прямо сейчас")
            assert "Пак триггеров" in detect_mcskill_violations("новый приколпак")

            # Identical payload -> updated=False
            res2 = sync_triggers_pack(cache_path=cache_file, url="https://example.com/triggers_pack.json")
            assert res2.updated is False and res2.error == ""

            # Corrupted remote JSON -> returns error and preserves active pack + cache file
            urllib.request.urlopen = lambda req, timeout=6.0: _FakeResp(b"{not valid json")  # type: ignore[assignment]
            res3 = sync_triggers_pack(cache_path=cache_file, url="https://example.com/triggers_pack.json")
            assert res3.updated is False and res3.error != ""
            assert "4.2 ТестПак" in detect_mcskill_violations("кодовоеслово")
        finally:
            urllib.request.urlopen = orig_urlopen

        # 4. Version precedence in load_initial_pack
        bundled_p = tmp_dir / "bundled.json"
        cached_p = tmp_dir / "cached.json"
        bundled_p.write_text(json.dumps({"version": "1.0.5", "rules": [{"label": "B", "words": ["б"]}]}), encoding="utf-8")
        cached_p.write_text(json.dumps({"version": "1.0.5", "rules": [{"label": "C", "words": ["ц"]}]}), encoding="utf-8")
        # Same version -> cache wins (supports GitHub hotfix edits without version bump)
        assert load_initial_pack(cache_path=cached_p, bundled_path=bundled_p).source == "cache"
        # Newer bundled version -> bundled wins over older cache
        bundled_p.write_text(json.dumps({"version": "1.0.6", "rules": [{"label": "B", "words": ["б"]}]}), encoding="utf-8")
        assert load_initial_pack(cache_path=cached_p, bundled_path=bundled_p).source == "bundled"
        # Newer cache version -> cache wins over bundled
        cached_p.write_text(json.dumps({"version": "1.0.7", "rules": [{"label": "C", "words": ["ц"]}]}), encoding="utf-8")
        assert load_initial_pack(cache_path=cached_p, bundled_path=bundled_p).source == "cache"

    # Restore standard bundled pack for subsequent tests
    load_initial_pack(
        cache_path=_ISOLATED_APP_DIR / "nonexistent_restore.json",
        bundled_path=repo_pack_path,
    )
    assert get_active_pack().version == base_pack.version
    print("test_triggers_pack_hot_reload: OK")


def test_real_log_lines() -> None:
    real_log = Path(r"C:\Users\John\McSkill\clients\HiTech1211\logs\latest.log")
    if not real_log.is_file():
        print("test_real_log_lines: SKIP")
        return

    parsed_count = 0
    with open(real_log, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            msg = parse_chat_line(line)
            if msg is not None:
                parsed_count += 1
                assert "\ua401" not in msg.sender and "\ua402" not in msg.sender
    assert parsed_count > 0
    print(f"test_real_log_lines: OK (parsed {parsed_count} chat lines)")


def test_config_migration_and_sounds() -> None:
    # Legacy preset migration
    migrated = NotifierConfig.from_dict(
        {
            "pm_sound_preset": "pm_chime",
            "mod_sound_preset": "mod_pulse",
            "trigger_sound_preset": "trigger_bell",
        }
    )
    assert migrated.pm_sound_preset == "marimba_warm"
    assert migrated.mod_sound_preset == "wood_tap"
    assert migrated.trigger_sound_preset == "velvet_chord"

    # Partial config corruption resilience + 1.0.4 backward compatibility
    corrupted = NotifierConfig.from_dict(
        {
            "sound_volume": "not_an_int",
            "popup_opacity": None,
            "only_when_java_running": "false",
            "triggers": ["Гойда", None, True, 123, "  "],
            "pm_volume": 88,
        }
    )
    assert corrupted.sound_volume == 65
    assert corrupted.popup_opacity == 0.94
    assert corrupted.only_when_java_running is False
    assert corrupted.triggers == ["Гойда", "123"]
    assert corrupted.pm_volume == 88

    # Atomic save + reload roundtrip in isolated temp dir
    with tempfile.TemporaryDirectory() as cfg_tmp:
        cfg_file = Path(cfg_tmp) / "config.json"
        save_config(corrupted, cfg_file)
        loaded = load_config(cfg_file)
        assert loaded.pm_volume == 88 and loaded.triggers == ["Гойда", "123"]

    # Every acoustic preset synthesizes cleanly and scales perceptually
    for key in SOUND_PRESETS:
        if key in ("custom", "none"):
            continue
        low_wav = ensure_preset_wav(key, 25)
        high_wav = ensure_preset_wav(key, 85)
        assert low_wav.is_file() and high_wav.is_file()
        p_low = _peak_amplitude(low_wav)
        p_high = _peak_amplitude(high_wav)
        assert 0 < p_low < p_high, f"{key}: expected 0 < {p_low} < {p_high}"

    # Custom WAV software volume scaling
    with tempfile.TemporaryDirectory() as tmp:
        src_wav = Path(tmp) / "test_custom.wav"
        samples = array.array("h", [12000, -12000] * 400)
        with wave.open(str(src_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(44100)
            wf.writeframes(samples.tobytes())
        scaled = _prepare_scaled_custom_wav(src_wav, 30)
        assert scaled.is_file()
        assert _peak_amplitude(scaled) < 4000

    # Effective volume math + cooldown suppression
    assert compute_effective_volume(60, 50) == 30
    cfg = NotifierConfig(sound_enabled=True, sound_volume=50, pm_volume=80, sound_cooldown_sec=5.0)
    assert play_alert_sound("PM", cfg, force=True) is True
    assert play_alert_sound("PM", cfg, force=False) is False

    print("test_config_migration_and_sounds: OK")


def test_process_watcher() -> None:
    clear_nick_cache()
    with tempfile.TemporaryDirectory() as tmp:
        logs_dir = Path(tmp) / "ClientA" / "logs"
        logs_dir.mkdir(parents=True)
        latest = logs_dir / "latest.log"
        latest.write_text("[00:01:00] [CHAT] hello\n", encoding="utf-8")
        gz_path = logs_dir / "2026-12-11-1.log.gz"
        with gzip.open(gz_path, "wt", encoding="utf-8") as gf:
            gf.write("[23:55:00] [Render thread/INFO]: Setting user: Valderis\n")
        assert detect_player_nick(latest) == "Valderis"
        # Cached hit even if gz archive removed
        gz_path.unlink()
        assert detect_player_nick(latest) == "Valderis"

    state = inspect_runtime(r"C:\Users\John\McSkill\clients")
    print(
        f"process_watcher: launcher={state.launcher_running}, "
        f"java={state.java_running} ({state.java_pids}), "
        f"client={state.client_name}, nick={state.detected_nick}"
    )
    assert state.active_log_path is not None


def test_tailer_and_hud() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "latest.log"
        p.write_text("old\n", encoding="utf-8")
        tailer = LogTailer()
        tailer.attach(p, from_end=True)
        assert tailer.read_new_lines() == []
        with open(p, "a", encoding="utf-8") as f:
            f.write("[13:30:00] [CHAT] line1\n")
        assert tailer.read_new_lines() == ["[13:30:00] [CHAT] line1"]

        # Split 3-byte UTF-8 glyph (\ua404 = EA 90 84) across two reads
        p2 = Path(tmp) / "utf8_split.log"
        p2.write_bytes(b"")
        t2 = LogTailer()
        t2.attach(p2, from_end=False)
        full_line = "[14:00:00] [CHAT] \ua404 [s13] \ua446 andre -> Вы » тест\n".encode("utf-8")
        split_at = full_line.index(b"\xea\x90\x84") + 2
        with open(p2, "ab") as f:
            f.write(full_line[:split_at])
        assert t2.read_new_lines() == []
        with open(p2, "ab") as f:
            f.write(full_line[split_at:])
        got = t2.read_new_lines()
        assert len(got) == 1 and "\ua404" in got[0] and "тест" in got[0]

        # Windows-1251 encoded client log fallback
        p3 = Path(tmp) / "cp1251.log"
        p3.write_bytes(b"")
        t3 = LogTailer()
        t3.attach(p3, from_end=False)
        cp_line = "[14:05:00] [CHAT] [G] [Pro] Alex: привет всем\n".encode("cp1251")
        with open(p3, "ab") as f:
            f.write(cp_line)
        got3 = t3.read_new_lines()
        assert len(got3) == 1 and "привет всем" in got3[0]
        parsed_cp = parse_chat_line(got3[0])
        assert parsed_cp is not None and parsed_cp.text == "привет всем"

    root = tk.Tk()
    root.withdraw()
    mgr = HudPopupManager(root)
    cfg = NotifierConfig(
        popup_enabled=True,
        popup_corner="bottom-right",
        popup_duration_sec=2.0,
        popup_opacity=0.92,
        popup_scale=1.15,
        popup_font_size=11,
    )
    mgr.show_alert(
        PopupPayload("PM", "andre28", "s13", "14:18:00", "Первое сообщение (снизу)", []),
        cfg,
    )
    mgr.show_alert(
        PopupPayload("MOD", "ModerNick", "s1", "14:18:01", "Второе сообщение (стек вверх)", ["помощь"]),
        cfg,
    )
    mgr.show_alert(
        PopupPayload("TRIGGER", "selgame", "s6", "14:18:02", "Третье сообщение (ещё выше)", ["4.4 Варп nip"]),
        cfg,
    )
    root.update()
    assert len(mgr.cards) == 3
    # Verify upward stacking in bottom-right corner: card[1] above card[0], card[2] above card[1]
    y0 = mgr.cards[0].win.winfo_y()
    y1 = mgr.cards[1].win.winfo_y()
    y2 = mgr.cards[2].win.winfo_y()
    assert y1 < y0 and y2 < y1, f"Expected upward stack, got y={[y0, y1, y2]}"

    # Verify popup_scale grows card size
    small_cfg = NotifierConfig(popup_enabled=True, popup_scale=0.80, popup_font_size=8)
    mgr.clear_all()
    mgr.show_alert(PopupPayload("PM", "a", "s1", "14:19:00", "small", []), small_cfg)
    root.update()
    small_w = mgr.cards[0].w
    mgr.clear_all()
    mgr.show_alert(PopupPayload("PM", "a", "s1", "14:19:01", "large", []), cfg)
    root.update()
    assert mgr.cards[0].w > small_w
    mgr.clear_all()

    # Large font + compact scale must not overlap or clip text inside HUD card
    stress_cfg = NotifierConfig(popup_enabled=True, popup_scale=0.80, popup_font_size=15)
    mgr.show_alert(
        PopupPayload(
            "MOD",
            "ModerVeryLongNickName",
            "s13",
            "03:35:12",
            "Очень длинное сообщение модератора в несколько строк для проверки отступов и отсутствия наложения на триггер",
            ["4.2 Оскорбление", "4.4 Варп shop"],
        ),
        stress_cfg,
    )
    root.update()
    sc = mgr.cards[0]
    cv = sc.canvas
    bbs = [cv.bbox(it) for it in cv.find_all() if cv.type(it) == "text"]
    for bb in bbs:
        assert bb is not None
        assert bb[0] >= 0 and bb[1] >= 0 and bb[2] <= sc.w and bb[3] <= sc.h, f"HUD overflow {bb} vs {sc.w}x{sc.h}"
    for i in range(len(bbs)):
        for j in range(i + 1, len(bbs)):
            a, b = bbs[i], bbs[j]
            if a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]:
                raise AssertionError(f"HUD text overlap: {a} vs {b}")

    mgr.clear_all()
    root.destroy()
    print("test_tailer_and_hud: OK")


def test_redesigned_ui() -> None:
    import main

    main.APP_DIR = _ISOLATED_APP_DIR
    main.LOG_PATH = _ISOLATED_APP_DIR / "notifier.log"
    main.load_config = lambda p=config.CONFIG_PATH: load_config(p)
    main.save_config = lambda cfg, p=config.CONFIG_PATH: save_config(cfg, p)
    orig_tray_start = main.Win32TrayController.start
    orig_tray_stop = main.Win32TrayController.stop
    orig_pack_sync = main.McSkillNotifierApp._start_pack_sync
    main.Win32TrayController.start = lambda self: False  # type: ignore[assignment]
    main.Win32TrayController.stop = lambda self: None  # type: ignore[assignment]
    main.McSkillNotifierApp._start_pack_sync = lambda self, silent=False, force=False: None  # type: ignore[assignment]

    try:
        app = main.McSkillNotifierApp()
    finally:
        main.Win32TrayController.start = orig_tray_start  # type: ignore[assignment]
        main.Win32TrayController.stop = orig_tray_stop  # type: ignore[assignment]
        main.McSkillNotifierApp._start_pack_sync = orig_pack_sync  # type: ignore[assignment]
    app.root.update()
    for page in ("journal", "channels", "sound", "window"):
        app._select_page(page)
        app.root.update()

    # Test chip add/remove without mutating real config permanently
    orig_trigs = list(app.cfg.triggers)
    app.entry_add_trig.insert(0, "тестслово")
    app._on_add_trigger()
    assert "тестслово" in app.cfg.triggers
    app._remove_trigger_chip("тестслово")
    assert "тестслово" not in app.cfg.triggers
    app.cfg.triggers = orig_trigs

    app.trigger_test_alert()
    app.root.update()
    assert len(app.hud.cards) == 1

    # Automated geometry, overlap & tray hide/restore audit
    import customtkinter as ctk

    def _audit_tree(widget: tk.Misc, page_name: str, size_label: str) -> None:
        pw = widget.winfo_width()
        ph = widget.winfo_height()
        children = [c for c in widget.winfo_children() if c.winfo_ismapped() and type(c).__name__ != "CTkCanvas"]
        for ch in children:
            x, y, w, h = ch.winfo_x(), ch.winfo_y(), ch.winfo_width(), ch.winfo_height()
            assert x >= -1 and y >= -1, f"[{page_name} {size_label}] negative pos {ch}: {x},{y}"
            assert x + w <= pw + 2, f"[{page_name} {size_label}] horiz overflow {type(ch).__name__}: {x}+{w}>{pw}"
            assert y + h <= ph + 2, f"[{page_name} {size_label}] vert overflow {type(ch).__name__}: {y}+{h}>{ph}"
            if isinstance(ch, ctk.CTkButton):
                txt = ch.cget("text")
                if txt and txt != "×":
                    assert w >= len(txt) * 6 + 10, f"[{page_name} {size_label}] narrow button '{txt}': w={w}"
            if isinstance(ch, ctk.CTkFrame):
                _audit_tree(ch, page_name, size_label)

        for i in range(len(children)):
            for j in range(i + 1, len(children)):
                a, b = children[i], children[j]
                ax1, ay1, ax2, ay2 = a.winfo_x(), a.winfo_y(), a.winfo_x() + a.winfo_width(), a.winfo_y() + a.winfo_height()
                bx1, by1, bx2, by2 = b.winfo_x(), b.winfo_y(), b.winfo_x() + b.winfo_width(), b.winfo_y() + b.winfo_height()
                if ax1 < bx2 - 1 and ax2 > bx1 + 1 and ay1 < by2 - 1 and ay2 > by1 + 1:
                    raise AssertionError(
                        f"[{page_name} {size_label}] overlap {type(a).__name__} vs {type(b).__name__}"
                    )

    for size_str in ("980x700", "900x660"):
        app.root.geometry(f"{size_str}+80+40")
        app.root.update()
        _audit_tree(app.sidebar, "sidebar", size_str)
        # Verify bottom tray & exit buttons are strictly visible inside sidebar
        sb_h = app.sidebar.winfo_height()
        assert app.btn_tray_hide.winfo_y() + app.btn_tray_hide.winfo_height() <= sb_h
        assert app.btn_exit_side.winfo_y() + app.btn_exit_side.winfo_height() <= sb_h
        for p in ("journal", "channels", "sound", "window"):
            app._select_page(p)
            app.root.update()
            _audit_tree(app._pages[p], p, size_str)

    app.hide_to_tray()
    app.root.update()
    app.restore_from_tray()
    app.root.update()

    app.quit_app()
    print("test_redesigned_ui: OK")


if __name__ == "__main__":
    test_chat_parsing_and_triggers()
    test_mcskill_rules_detector()
    test_triggers_pack_hot_reload()
    test_warp_ad_tracker()
    test_updater()
    test_real_log_lines()
    test_config_migration_and_sounds()
    test_process_watcher()
    test_tailer_and_hud()
    test_redesigned_ui()
    print("ALL SMOKE TESTS PASSED")
