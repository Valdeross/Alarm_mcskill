"""GitHub update checker and clean self-updater for McSkill Chat Trigger."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Tuple

import config
from config import APP_VERSION, GITHUB_REPO
from rules_detector import compile_rules_pack, get_active_pack, set_active_pack

RAW_VERSION_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/version.json"
RAW_TRIGGERS_PACK_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/triggers_pack.json"
API_LATEST_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
FALLBACK_ZIP_URL = f"https://github.com/{GITHUB_REPO}/raw/main/release/McSkillChatTrigger_Release.zip"


@dataclass
class TriggersPackSyncResult:
    updated: bool
    version: str
    rule_count: int
    pattern_count: int
    source: str
    notes: str = ""
    error: str = ""


@dataclass
class UpdateInfo:
    current_version: str
    latest_version: str
    has_update: bool
    download_url: str
    notes: str = ""
    error: str = ""


def parse_version(ver: str) -> Tuple[int, ...]:
    cleaned = ver.strip().lstrip("vV")
    nums = [int(x) for x in re.findall(r"\d+", cleaned)]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    a = parse_version(latest)
    b = parse_version(current)
    max_len = max(len(a), len(b))
    a_pad = a + (0,) * (max_len - len(a))
    b_pad = b + (0,) * (max_len - len(b))
    return a_pad > b_pad


def _http_get_json(url: str, timeout: float = 6.0, no_cache: bool = False) -> dict:
    headers = {
        "User-Agent": f"McSkillChatTrigger/{APP_VERSION}",
        "Accept": "application/json",
    }
    if no_cache:
        headers["Cache-Control"] = "no-cache"
        headers["Pragma"] = "no-cache"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read().decode("utf-8", errors="replace")
    return json.loads(data)


def sync_triggers_pack(
    cache_path: Optional[Path] = None,
    url: str = "",
    force: bool = False,
    timeout: float = 6.0,
) -> TriggersPackSyncResult:
    """
    Download triggers_pack.json from GitHub, validate & compile it, atomically
    cache it locally, and hot-reload the active rules detector without restarting.
    """
    current = get_active_pack()
    target_cache = cache_path if cache_path is not None else config.TRIGGERS_PACK_CACHE_PATH
    target_url = (url or "").strip() or RAW_TRIGGERS_PACK_URL

    try:
        payload = _http_get_json(target_url, timeout=timeout, no_cache=True)
        new_pack = compile_rules_pack(payload, source="github")
    except Exception as exc:
        return TriggersPackSyncResult(
            updated=False,
            version=current.version,
            rule_count=current.rule_count,
            pattern_count=current.pattern_count,
            source=current.source,
            notes=current.notes,
            error=str(exc) or "Не удалось загрузить пак триггеров",
        )

    if new_pack.sha256 == current.sha256 and (target_cache.is_file() or current.source == "bundled"):
        return TriggersPackSyncResult(
            updated=False,
            version=current.version,
            rule_count=current.rule_count,
            pattern_count=current.pattern_count,
            source=current.source,
            notes=current.notes,
        )
    if not force and is_newer_version(current.version, new_pack.version):
        return TriggersPackSyncResult(
            updated=False,
            version=current.version,
            rule_count=current.rule_count,
            pattern_count=current.pattern_count,
            source=current.source,
            notes=current.notes,
        )

    tmp_path = target_cache.with_suffix(".json.tmp")
    try:
        target_cache.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_path, target_cache)
    except Exception as exc:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return TriggersPackSyncResult(
            updated=False,
            version=current.version,
            rule_count=current.rule_count,
            pattern_count=current.pattern_count,
            source=current.source,
            notes=current.notes,
            error=f"Ошибка сохранения кэша пака: {exc}",
        )

    set_active_pack(new_pack)
    return TriggersPackSyncResult(
        updated=True,
        version=new_pack.version,
        rule_count=new_pack.rule_count,
        pattern_count=new_pack.pattern_count,
        source="github",
        notes=new_pack.notes,
    )


def parse_update_payload(data: dict, current_version: str = APP_VERSION) -> UpdateInfo:
    if not isinstance(data, dict):
        return UpdateInfo(current_version, current_version, False, "", error="Некорректный ответ сервера")

    if "version" in data:
        latest = str(data.get("version", "")).strip()
        dl_url = str(data.get("download_url", "")).strip() or FALLBACK_ZIP_URL
        notes = str(data.get("notes", "")).strip()
    elif "tag_name" in data:
        latest = str(data.get("tag_name", "")).strip()
        dl_url = FALLBACK_ZIP_URL
        for asset in data.get("assets", []) or []:
            if isinstance(asset, dict) and str(asset.get("name", "")).lower().endswith(".zip"):
                dl_url = str(asset.get("browser_download_url", "")).strip() or dl_url
                break
        notes = str(data.get("name", "") or data.get("body", "")).strip()
    else:
        return UpdateInfo(current_version, current_version, False, "", error="Версия не найдена")

    if not latest:
        return UpdateInfo(current_version, current_version, False, "", error="Пустой номер версии")

    return UpdateInfo(
        current_version=current_version,
        latest_version=latest.lstrip("vV"),
        has_update=is_newer_version(latest, current_version),
        download_url=dl_url,
        notes=notes,
    )


def check_for_update(current_version: str = APP_VERSION, timeout: float = 6.0) -> UpdateInfo:
    """Check GitHub for a newer release via raw version.json with GitHub Releases fallback."""
    last_err = ""
    for url in (RAW_VERSION_URL, API_LATEST_URL):
        try:
            payload = _http_get_json(url, timeout=timeout)
            info = parse_update_payload(payload, current_version=current_version)
            if not info.error:
                return info
            last_err = info.error
        except Exception as exc:
            last_err = str(exc)

    return UpdateInfo(
        current_version=current_version,
        latest_version=current_version,
        has_update=False,
        download_url="",
        error=last_err or "Нет связи с GitHub",
    )


def resolve_install_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app) / "Programs" / "McSkillChatTrigger"


def prepare_update_from_zip(
    zip_path: Path,
    install_dir: Path,
    work_root: Optional[Path] = None,
) -> Path:
    """
    Extract release ZIP, validate McSkillChatTrigger.exe, and write apply_update.bat
    that cleanly swaps old _internal/ + binaries while keeping user config intact.
    """
    root = work_root or zip_path.parent
    extract_dir = root / "extracted"
    if extract_dir.exists():
        shutil.rmtree(extract_dir, ignore_errors=True)
    extract_dir.mkdir(parents=True, exist_ok=True)
    extract_root = extract_dir.resolve()

    with zipfile.ZipFile(zip_path, "r") as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            raise zipfile.BadZipFile(f"Повреждён файл в архиве: {bad_member}")
        for info in zf.infolist():
            dest = (extract_dir / info.filename).resolve()
            try:
                dest.relative_to(extract_root)
            except ValueError as exc:
                raise ValueError(f"Небезопасный путь в архиве обновления: {info.filename}") from exc
        zf.extractall(extract_dir)

    src_app_dir = extract_dir / "McSkillChatTrigger"
    if not (src_app_dir / "McSkillChatTrigger.exe").is_file():
        # Support flat ZIP layouts as fallback
        if (extract_dir / "McSkillChatTrigger.exe").is_file():
            src_app_dir = extract_dir
        else:
            raise FileNotFoundError("В архиве обновления отсутствует McSkillChatTrigger.exe")

    bat_path = root / "apply_update.bat"
    target_str = str(install_dir)
    src_str = str(src_app_dir)
    root_str = str(root)

    bat_content = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        'cd /d "%TEMP%"\r\n'
        "for /L %%i in (1,1,4) do (\r\n"
        '    tasklist /FI "IMAGENAME eq McSkillChatTrigger.exe" 2>nul | find /I "McSkillChatTrigger.exe" >nul || goto :proc_gone\r\n'
        "    ping -n 2 127.0.0.1 >nul\r\n"
        ")\r\n"
        "taskkill /F /IM McSkillChatTrigger.exe >nul 2>&1\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        ":proc_gone\r\n"
        "for /L %%i in (1,1,5) do (\r\n"
        f'    if not exist "{target_str}\\_internal" goto :clean_done\r\n'
        f'    rmdir /S /Q "{target_str}\\_internal" >nul 2>&1\r\n'
        "    if errorlevel 1 ping -n 2 127.0.0.1 >nul\r\n"
        ")\r\n"
        ":clean_done\r\n"
        f'if not exist "{target_str}" mkdir "{target_str}"\r\n'
        f'xcopy /E /I /Y "{src_str}\\*" "{target_str}\\" >nul\r\n'
        f'start "" "{target_str}\\McSkillChatTrigger.exe"\r\n'
        f'start "" cmd /c "cd /d ""%TEMP%"" & ping -n 3 127.0.0.1 >nul & rmdir /S /Q ""{root_str}"""\r\n'
    )
    bat_path.write_text(bat_content, encoding="utf-8")
    return bat_path


def download_and_launch_updater(
    download_url: str,
    install_dir: Optional[Path] = None,
    progress_cb: Optional[Callable[[int], None]] = None,
) -> Path:
    """Download release ZIP, create apply_update.bat, and spawn it detached."""
    target_dir = install_dir or resolve_install_dir()
    work_root = Path(tempfile.gettempdir()) / "mcskill_update"
    if work_root.exists():
        shutil.rmtree(work_root, ignore_errors=True)
    work_root.mkdir(parents=True, exist_ok=True)

    zip_path = work_root / "McSkillChatTrigger_Release.zip"
    req = urllib.request.Request(
        download_url,
        headers={"User-Agent": f"McSkillChatTrigger/{APP_VERSION}"},
    )
    with urllib.request.urlopen(req, timeout=30.0) as resp:
        total_hdr = resp.headers.get("Content-Length")
        total = int(total_hdr) if total_hdr and total_hdr.isdigit() else 0
        downloaded = 0
        with open(zip_path, "wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                if progress_cb and total > 0:
                    pct = max(0, min(100, int(round((downloaded * 100) / total))))
                    progress_cb(pct)

    if total > 0 and downloaded < total:
        raise IOError(f"Неполная загрузка архива ({downloaded}/{total} байт)")

    if progress_cb:
        progress_cb(100)

    bat_path = prepare_update_from_zip(zip_path, target_dir, work_root=work_root)
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
        subprocess, "DETACHED_PROCESS", 0x00000008
    )
    subprocess.Popen(["cmd", "/c", str(bat_path)], creationflags=creation_flags)
    return bat_path
