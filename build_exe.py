"""Build antivirus-friendly --onedir McSkillChatTrigger and clean release package."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from main import _create_app_icon_ico

HIDDEN_IMPORTS = [
    "PIL._tkinter_finder",
    "webview.platforms.winforms",
    "webview.platforms.edgechromium",
    "pythonnet",
    "clr_loader",
    "clr",
    "bottle",
    "rules_catalog",
    "rules_search",
    "rules_sync",
    "ui",
    "ui.bridge",
    "ui.webview_app",
    "ui.hud_host",
    "ui.tray",
    "ui.theme",
]

COLLECT_ALL_PACKAGES = [
    "webview",
    "pythonnet",
    "clr_loader",
]

EXCLUDE_MODULES = [
    "customtkinter",
    "numpy",
    "yaml",
    "charset_normalizer",
    "unittest",
    "pydoc",
    "doctest",
    "asyncio",
    "multiprocessing",
    "decimal",
    "xmlrpc",
    "bz2",
    "lzma",
    "sqlite3",
    "wmi",
    "PIL.ImageQt",
    "PIL.ImageCms",
    "PIL.WebPImagePlugin",
    "PIL.AvifImagePlugin",
    "PIL.PdfParser",
    "PIL.MicImagePlugin",
    "PIL.FpxImagePlugin",
]

INSTALL_BAT_CONTENT = r'''@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion

set "SRC_DIR=%~dp0McSkillChatTrigger"
if not exist "%SRC_DIR%\McSkillChatTrigger.exe" (
    echo [ERROR] Folder "McSkillChatTrigger" not found next to Install.bat.
    pause
    exit /b 1
)

set "DEFAULT_DIR=%LOCALAPPDATA%\Programs\McSkillChatTrigger"
if /i "%~1"=="/silent" (
    set "TARGET_DIR=%DEFAULT_DIR%"
    if not "%~2"=="" set "TARGET_DIR=%~2"
    goto :do_install
)

echo ==================================================
echo   McSkill Chat Trigger - Installer
echo ==================================================
echo.
echo Default install folder:
echo   %DEFAULT_DIR%
echo.
set /p "USER_DIR=Press Enter for default, or paste custom path: "
if "%USER_DIR%"=="" (
    set "TARGET_DIR=%DEFAULT_DIR%"
) else (
    set "TARGET_DIR=%USER_DIR%"
)

:do_install
taskkill /F /IM McSkillChatTrigger.exe >nul 2>&1
ping -n 2 127.0.0.1 >nul
for /L %%i in (1,1,5) do (
    if not exist "%TARGET_DIR%\_internal" goto :clean_done
    rmdir /S /Q "%TARGET_DIR%\_internal" >nul 2>&1
    if errorlevel 1 ping -n 2 127.0.0.1 >nul
)
:clean_done
if not exist "%TARGET_DIR%" mkdir "%TARGET_DIR%"
xcopy /E /I /Y "%SRC_DIR%\*" "%TARGET_DIR%\" >nul

set "PS_LNK=%TEMP%\mcskill_create_lnk.ps1"
> "%PS_LNK%" (
    echo param^([string]$TargetDir^)
    echo $ws = New-Object -ComObject WScript.Shell
    echo $desk = $ws.SpecialFolders^('Desktop'^)
    echo $prog = $ws.SpecialFolders^('Programs'^)
    echo $exe = Join-Path $TargetDir 'McSkillChatTrigger.exe'
    echo $ico = Join-Path $TargetDir 'app_icon.ico'
    echo $deskLnk = Join-Path $desk 'McSkill Chat Trigger.lnk'
    echo $progDir = Join-Path $prog 'McSkill Chat Trigger'
    echo $progLnk = Join-Path $progDir 'McSkill Chat Trigger.lnk'
    echo foreach ^($dst in @^($deskLnk, $progLnk^)^) {
    echo     $dir = Split-Path $dst -Parent
    echo     if ^(-not ^(Test-Path $dir^)^) { New-Item -ItemType Directory -Path $dir -Force ^| Out-Null }
    echo     $s = $ws.CreateShortcut^($dst^)
    echo     $s.TargetPath = $exe
    echo     $s.WorkingDirectory = $TargetDir
    echo     if ^(Test-Path $ico^) { $s.IconLocation = "$ico,0" } else { $s.IconLocation = "$exe,0" }
    echo     $s.Description = 'McSkill Chat Trigger'
    echo     $s.Save^(^)
    echo }
    echo $uninst = @"
    echo @echo off
    echo chcp 65001 ^>nul
    echo cd /d "%%TEMP%%"
    echo taskkill /F /IM McSkillChatTrigger.exe ^>nul 2^>^&1
    echo del /Q "$deskLnk" ^>nul 2^>^&1
    echo rmdir /S /Q "$progDir" ^>nul 2^>^&1
    echo start "" cmd /c "cd /d ""%%TEMP%%"" ^& ping -n 2 127.0.0.1 ^>nul ^& rmdir /S /Q ""$TargetDir"""
    echo "@
    echo [System.IO.File]::WriteAllText^(^(Join-Path $TargetDir 'Uninstall.bat'^), $uninst, ^(New-Object System.Text.UTF8Encoding^($false^)^)^)
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%PS_LNK%" -TargetDir "%TARGET_DIR%"
del /Q "%PS_LNK%" >nul 2>&1

echo.
echo Installed to: %TARGET_DIR%
echo Desktop shortcut: McSkill Chat Trigger
if /i "%~1"=="/silent" exit /b 0
start "" "%TARGET_DIR%\McSkillChatTrigger.exe"
pause
'''


def main() -> int:
    base_tcl = Path(sys.base_prefix) / "tcl"
    if (base_tcl / "tcl8.6").is_dir():
        os.environ.setdefault("TCL_LIBRARY", str(base_tcl / "tcl8.6"))
    if (base_tcl / "tk8.6").is_dir():
        os.environ.setdefault("TK_LIBRARY", str(base_tcl / "tk8.6"))

    ico_path = APP_DIR / "app_icon.ico"
    _create_app_icon_ico(ico_path, overwrite=True)

    manifest_path = APP_DIR / "asInvoker.manifest"
    version_path = APP_DIR / "version_info.txt"
    pack_path = APP_DIR / "triggers_pack.json"
    rules_db_path = APP_DIR / "rules_db.json"
    web_ui_dir = APP_DIR / "ui" / "web"
    if not pack_path.is_file():
        print("ERROR: triggers_pack.json not found at", pack_path)
        return 1
    if not rules_db_path.is_file():
        print("ERROR: rules_db.json not found at", rules_db_path)
        return 1
    if not (web_ui_dir / "index.html").is_file():
        print("ERROR: ui/web/index.html not found at", web_ui_dir)
        return 1

    dist_dir = APP_DIR / "dist"
    build_dir = APP_DIR / "build"

    # Remove legacy --onefile dropper artifacts from dist/
    for legacy in (dist_dir / "McSkillChatTrigger.exe", dist_dir / "McSkillChatTrigger_Setup.exe"):
        if legacy.is_file():
            legacy.unlink()

    app_dir_out = dist_dir / "McSkillChatTrigger"
    if app_dir_out.is_dir():
        shutil.rmtree(app_dir_out, ignore_errors=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "McSkillChatTrigger",
        "--add-data",
        f"{web_ui_dir};ui/web",
        "--add-data",
        f"{pack_path};.",
        "--add-data",
        f"{rules_db_path};.",
        "--paths",
        str(APP_DIR),
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(build_dir),
        "--specpath",
        str(APP_DIR),
    ]
    for pkg in COLLECT_ALL_PACKAGES:
        cmd.extend(["--collect-all", pkg])
    for mod in HIDDEN_IMPORTS:
        cmd.extend(["--hidden-import", mod])
    for mod in EXCLUDE_MODULES:
        cmd.extend(["--exclude-module", mod])
    if manifest_path.is_file():
        cmd.extend(["--manifest", str(manifest_path)])
    if version_path.is_file():
        cmd.extend(["--version-file", str(version_path)])
    if ico_path.is_file():
        cmd.extend(["--icon", str(ico_path)])
    cmd.append(str(APP_DIR / "main.py"))

    print("Running:", " ".join(cmd))
    res = subprocess.run(cmd, cwd=str(APP_DIR))
    if res.returncode != 0:
        return res.returncode

    exe_path = app_dir_out / "McSkillChatTrigger.exe"
    if not exe_path.is_file():
        print("ERROR: EXE not found at", exe_path)
        return 1

    if ico_path.is_file():
        shutil.copy2(ico_path, app_dir_out / "app_icon.ico")

    # Never ship local runtime files inside the distribution folder
    for forbidden in ("config.json", "portable.txt", "notifier.log"):
        for candidate in (app_dir_out / forbidden, app_dir_out / "_internal" / forbidden):
            if candidate.is_file():
                candidate.unlink()

    install_bat = dist_dir / "Install.bat"
    install_bat.write_text(INSTALL_BAT_CONTENT, encoding="utf-8")

    zip_path = dist_dir / "McSkillChatTrigger_Release.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(install_bat, arcname="Install.bat")
        for file_path in sorted(app_dir_out.rglob("*")):
            if file_path.is_file():
                rel = file_path.relative_to(dist_dir)
                zf.write(file_path, arcname=str(rel))

    release_dir = APP_DIR / "release"
    release_dir.mkdir(parents=True, exist_ok=True)
    release_zip = release_dir / "McSkillChatTrigger_Release.zip"
    shutil.copy2(zip_path, release_zip)

    print("Built --onedir:", exe_path)
    print("Built release ZIP:", zip_path, f"({zip_path.stat().st_size / (1024 * 1024):.1f} MB)")
    print("Synced GitHub release ZIP:", release_zip)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
