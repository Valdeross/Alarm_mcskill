"""Lightweight Win32 process & active McSkill log detector."""

from __future__ import annotations

import ctypes
import gzip
import os
import re
import subprocess
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
MAX_PATH = 260

_SETTING_USER_RE = re.compile(r"Setting user:\s*([A-Za-z0-9_]{2,32})")

_NON_GAME_JVM_HINTS = (
    "\\jetbrains\\",
    "\\jbr\\",
    "\\gradle\\",
    "\\maven\\",
    "\\android studio\\",
    "\\eclipse\\",
)

# (st_ino, st_ctime_ns), scanned_size, resolved_nick
_NICK_SIG_CACHE: Dict[Path, Tuple[Tuple[int, int], int, str]] = {}
_LAST_KNOWN_NICK: Dict[Path, str] = {}


def clear_nick_cache() -> None:
    """Clear in-memory nick detection caches (used in tests)."""
    _NICK_SIG_CACHE.clear()
    _LAST_KNOWN_NICK.clear()


def _decode_line_bytes(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1251", errors="replace")


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * MAX_PATH),
    ]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE

_kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_kernel32.Process32FirstW.restype = wintypes.BOOL

_kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_kernel32.Process32NextW.restype = wintypes.BOOL

_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE

_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL


@dataclass
class ProcessState:
    launcher_running: bool
    launcher_pids: List[int]
    java_running: bool
    java_pids: List[int]
    java_paths: List[str]
    active_log_path: Optional[Path]
    client_name: str
    detected_nick: str


def _query_image_path(pid: int) -> str:
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf_len = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            return buf.value
        return ""
    finally:
        _kernel32.CloseHandle(handle)


def enumerate_processes() -> List[Tuple[int, str, str]]:
    """Return list of (pid, exe_name, full_image_path) for running processes."""
    snap = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return []

    results: List[Tuple[int, str, str]] = []
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)

    try:
        ok = _kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            exe_name = entry.szExeFile
            low = exe_name.lower()
            if low in ("mcskill.exe", "java.exe", "javaw.exe"):
                full_path = _query_image_path(entry.th32ProcessID)
                results.append((int(entry.th32ProcessID), exe_name, full_path))
            ok = _kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snap)

    return results


def find_active_log(clients_dir: str, custom_log_path: str = "") -> Tuple[Optional[Path], str]:
    """Locate the active latest.log file and infer the client name."""
    if custom_log_path:
        custom = Path(custom_log_path)
        if custom.is_file():
            client_name = custom.parent.parent.name if custom.parent.name.lower() == "logs" else custom.parent.name
            return custom, client_name

    base = Path(clients_dir)
    if not base.is_dir():
        return None, ""

    candidates: List[Tuple[float, Path, str]] = []
    try:
        for client_dir in base.iterdir():
            if not client_dir.is_dir():
                continue
            log_file = client_dir / "logs" / "latest.log"
            if log_file.is_file():
                try:
                    mtime = log_file.stat().st_mtime
                    candidates.append((mtime, log_file, client_dir.name))
                except OSError:
                    continue
    except OSError:
        return None, ""

    if not candidates:
        return None, ""

    candidates.sort(key=lambda item: item[0], reverse=True)
    _, best_log, best_client = candidates[0]
    return best_log, best_client


def _scan_stream_for_nick(stream, max_lines: int) -> str:
    for idx, raw_line in enumerate(stream):
        if idx >= max_lines:
            break
        if b"Setting user:" not in raw_line:
            continue
        line = _decode_line_bytes(raw_line)
        m = _SETTING_USER_RE.search(line)
        if m:
            return m.group(1)
    return ""


def detect_player_nick(log_path: Optional[Path]) -> str:
    """
    Extract 'Setting user: <Nick>' from latest.log with in-memory caching
    and midnight-rollover fallback to recent YYYY-MM-DD-*.log.gz archives.
    """
    if not log_path or not log_path.is_file():
        return ""

    try:
        key = log_path.resolve()
        st = key.stat()
    except OSError:
        return ""

    sig = (st.st_ino, st.st_ctime_ns)
    size = st.st_size
    cached = _NICK_SIG_CACHE.get(key)
    if cached is not None:
        c_sig, c_size, c_nick = cached
        if c_sig == sig:
            if c_nick:
                return c_nick
            if size == c_size or c_size > 262_144:
                return c_nick

    nick = ""
    try:
        with open(key, "rb") as f:
            nick = _scan_stream_for_nick(f, 2500)
    except OSError:
        return _LAST_KNOWN_NICK.get(key, "")

    tried_gz = False
    if not nick:
        nick = _LAST_KNOWN_NICK.get(key, "")

    if not nick:
        tried_gz = True
        try:
            gz_candidates = sorted(
                key.parent.glob("20*.log.gz"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for gz_path in gz_candidates[:5]:
                try:
                    with gzip.open(gz_path, "rb") as gf:
                        nick = _scan_stream_for_nick(gf, 1200)
                    if nick:
                        break
                except OSError:
                    continue
        except OSError:
            pass

    if nick:
        _LAST_KNOWN_NICK[key] = nick

    cached_size = max(size, 300_000) if tried_gz else size
    _NICK_SIG_CACHE[key] = (sig, cached_size, nick)
    return nick


def inspect_runtime(clients_dir: str, custom_log_path: str = "") -> ProcessState:
    """Inspect McSkill launcher, OpenJDK game processes, active log, and player nick."""
    procs = enumerate_processes()
    launcher_pids: List[int] = []
    java_pids: List[int] = []
    java_paths: List[str] = []

    for pid, exe_name, full_path in procs:
        low_exe = exe_name.lower()
        low_path = full_path.lower()

        if low_exe == "mcskill.exe":
            launcher_pids.append(pid)
        elif low_exe in ("java.exe", "javaw.exe"):
            if "\\appdata\\roaming\\mcskill\\" in low_path:
                launcher_pids.append(pid)
            elif "mcskill" not in low_path and any(hint in low_path for hint in _NON_GAME_JVM_HINTS):
                continue
            elif (
                "\\mcskill\\" in low_path
                or "temurin" in low_path
                or "openjdk" in low_path
                or "adoptium" in low_path
                or "liberica" in low_path
                or "zulu" in low_path
            ):
                java_pids.append(pid)
                java_paths.append(full_path)
            elif not full_path:
                # Fallback if path query failed due to permissions
                java_pids.append(pid)

    active_log, client_name = find_active_log(clients_dir, custom_log_path)
    detected_nick = detect_player_nick(active_log)

    return ProcessState(
        launcher_running=bool(launcher_pids),
        launcher_pids=launcher_pids,
        java_running=bool(java_pids),
        java_pids=java_pids,
        java_paths=java_paths,
        active_log_path=active_log,
        client_name=client_name,
        detected_nick=detected_nick,
    )


def launch_mcskill(exe_path: str) -> Tuple[bool, str]:
    """Start McSkill.exe launcher without blocking."""
    target = Path(exe_path)
    if not target.is_file():
        return False, f"Файл не найден: {exe_path}"
    try:
        os.startfile(str(target))
        return True, "Запуск McSkill.exe выполнен"
    except OSError:
        try:
            subprocess.Popen([str(target)], cwd=str(target.parent))
            return True, "Запуск McSkill.exe выполнен"
        except Exception as exc:
            return False, f"Ошибка запуска: {exc}"
