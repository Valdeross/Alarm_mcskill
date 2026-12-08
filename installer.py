"""Standalone Windows GUI Installer for McSkill Chat Trigger."""

from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

if not getattr(sys, "frozen", False):
    _base_tcl = Path(sys.base_prefix) / "tcl"
    if (_base_tcl / "tcl8.6").is_dir():
        os.environ.setdefault("TCL_LIBRARY", str(_base_tcl / "tcl8.6"))
    if (_base_tcl / "tk8.6").is_dir():
        os.environ.setdefault("TK_LIBRARY", str(_base_tcl / "tk8.6"))

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

import win32com.client

APP_NAME = "McSkill Chat Trigger"
EXE_NAME = "McSkillChatTrigger.exe"
ICON_NAME = "app_icon.ico"
SHORTCUT_NAME = "McSkill Chat Trigger.lnk"

BG_PAGE = "#141415"
BG_CARD = "#19191B"
BG_INPUT = "#232325"
BORDER = "#27272A"
TEXT_PRIMARY = "#EDEDED"
TEXT_SEC = "#A1A1A6"
TEXT_MUTED = "#71717A"
ACCENT = "#E5A93C"


def _payload_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "payload"
    base = Path(__file__).resolve().parent
    return base / "dist"


def _find_payload_file(filename: str) -> Path:
    p = _payload_dir() / filename
    if p.is_file():
        return p
    alt = Path(__file__).resolve().parent / filename
    if alt.is_file():
        return alt
    raise FileNotFoundError(f"Не найден файл дистрибутива: {filename}")


def _default_install_dir() -> Path:
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app) / "Programs" / "McSkillChatTrigger"


def _special_folder(name: str) -> Path:
    shell = win32com.client.Dispatch("WScript.Shell")
    return Path(str(shell.SpecialFolders(name)))


def _create_shortcut(shortcut_path: Path, target_exe: Path, icon_path: Path, work_dir: Path) -> None:
    shortcut_path.parent.mkdir(parents=True, exist_ok=True)
    shell = win32com.client.Dispatch("WScript.Shell")
    lnk = shell.CreateShortcut(str(shortcut_path))
    lnk.TargetPath = str(target_exe)
    lnk.WorkingDirectory = str(work_dir)
    if icon_path.is_file():
        lnk.IconLocation = f"{icon_path},0"
    else:
        lnk.IconLocation = f"{target_exe},0"
    lnk.Description = "Мониторинг ЛС и модер-чата McSkill"
    lnk.Save()


def perform_install(
    install_dir: Path,
    create_desktop: bool = True,
    create_start_menu: bool = True,
    launch_after: bool = False,
) -> Path:
    src_exe = _find_payload_file(EXE_NAME)
    try:
        src_ico = _find_payload_file(ICON_NAME)
    except FileNotFoundError:
        src_ico = None

    install_dir.mkdir(parents=True, exist_ok=True)
    dst_exe = install_dir / EXE_NAME
    dst_ico = install_dir / ICON_NAME

    shutil.copy2(src_exe, dst_exe)
    if src_ico and src_ico.is_file():
        shutil.copy2(src_ico, dst_ico)

    desktop_lnk = _special_folder("Desktop") / SHORTCUT_NAME
    programs_lnk = _special_folder("Programs") / APP_NAME / SHORTCUT_NAME

    if create_desktop:
        _create_shortcut(desktop_lnk, dst_exe, dst_ico, install_dir)
    if create_start_menu:
        _create_shortcut(programs_lnk, dst_exe, dst_ico, install_dir)

    uninstall_bat = install_dir / "Uninstall.bat"
    uninstall_bat.write_text(
        "@echo off\r\n"
        "taskkill /F /IM McSkillChatTrigger.exe >nul 2>&1\r\n"
        f'del /Q "{desktop_lnk}" >nul 2>&1\r\n'
        f'rmdir /S /Q "{programs_lnk.parent}" >nul 2>&1\r\n'
        f'start "" cmd /c "timeout /t 1 >nul & rmdir /S /Q ""{install_dir}"""\r\n',
        encoding="utf-8",
    )

    if launch_after:
        subprocess.Popen([str(dst_exe)], cwd=str(install_dir))

    return dst_exe


class InstallerApp:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title(f"Установка — {APP_NAME}")
        self.root.configure(bg=BG_PAGE)
        self.root.resizable(False, False)

        scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        w = int(round(560 * scale))
        h = int(round(360 * scale))
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

        try:
            ico = _find_payload_file(ICON_NAME)
            self.root.iconbitmap(str(ico))
        except Exception:
            pass

        self.var_dir = tk.StringVar(value=str(_default_install_dir()))
        self.var_desktop = tk.BooleanVar(value=True)
        self.var_start_menu = tk.BooleanVar(value=True)
        self.var_launch = tk.BooleanVar(value=True)

        self._build_ui()

    def _build_ui(self) -> None:
        wrap = tk.Frame(self.root, bg=BG_PAGE, padx=24, pady=22)
        wrap.pack(fill="both", expand=True)

        tk.Label(
            wrap,
            text=f"Установка {APP_NAME}",
            bg=BG_PAGE,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 16, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            wrap,
            text="Приложение установится в отдельную папку, а на рабочем столе появится ярлык.",
            bg=BG_PAGE,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(fill="x", pady=(4, 16))

        card = tk.Frame(wrap, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, padx=16, pady=14)
        card.pack(fill="x")

        tk.Label(
            card,
            text="Папка установки",
            bg=BG_CARD,
            fg=TEXT_SEC,
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 6))

        dir_row = tk.Frame(card, bg=BG_CARD)
        dir_row.pack(fill="x", pady=(0, 12))

        entry = tk.Entry(
            dir_row,
            textvariable=self.var_dir,
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            insertbackground=TEXT_PRIMARY,
            relief="flat",
            highlightbackground=BORDER,
            highlightthickness=1,
            font=("Consolas", 9),
        )
        entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))

        tk.Button(
            dir_row,
            text="Обзор…",
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            activebackground="#2E2E32",
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            bd=0,
            padx=14,
            pady=5,
            cursor="hand2",
            font=("Segoe UI", 9),
            command=self._choose_dir,
        ).pack(side="right")

        for text, var in (
            ("Создать ярлык на рабочем столе", self.var_desktop),
            ("Добавить ярлык в меню «Пуск»", self.var_start_menu),
            ("Запустить после установки", self.var_launch),
        ):
            tk.Checkbutton(
                card,
                text=text,
                variable=var,
                bg=BG_CARD,
                fg=TEXT_PRIMARY,
                selectcolor=BG_INPUT,
                activebackground=BG_CARD,
                activeforeground=TEXT_PRIMARY,
                font=("Segoe UI", 9),
                anchor="w",
                bd=0,
                highlightthickness=0,
            ).pack(fill="x", pady=2)

        footer = tk.Frame(wrap, bg=BG_PAGE)
        footer.pack(fill="x", pady=(18, 0))

        self.lbl_status = tk.Label(
            footer,
            text="Настройки и логи будут храниться в %LOCALAPPDATA%\\McSkillChatTrigger",
            bg=BG_PAGE,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
            anchor="w",
        )
        self.lbl_status.pack(side="left", fill="x", expand=True)

        tk.Button(
            footer,
            text="Отмена",
            bg=BG_INPUT,
            fg=TEXT_SEC,
            activebackground="#2E2E32",
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            bd=0,
            padx=16,
            pady=7,
            cursor="hand2",
            font=("Segoe UI", 9),
            command=self.root.destroy,
        ).pack(side="right", padx=(8, 0))

        tk.Button(
            footer,
            text="Установить",
            bg=TEXT_PRIMARY,
            fg=BG_PAGE,
            activebackground="#D4D4D8",
            activeforeground=BG_PAGE,
            relief="flat",
            bd=0,
            padx=20,
            pady=7,
            cursor="hand2",
            font=("Segoe UI", 9, "bold"),
            command=self._on_install,
        ).pack(side="right")

    def _choose_dir(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.var_dir.get(), title="Выберите папку установки")
        if chosen:
            p = Path(chosen)
            if p.name.lower() != "mcskillchattrigger":
                p = p / "McSkillChatTrigger"
            self.var_dir.set(str(p))

    def _on_install(self) -> None:
        target = Path(self.var_dir.get().strip() or str(_default_install_dir()))
        try:
            perform_install(
                install_dir=target,
                create_desktop=bool(self.var_desktop.get()),
                create_start_menu=bool(self.var_start_menu.get()),
                launch_after=bool(self.var_launch.get()),
            )
            messagebox.showinfo(
                APP_NAME,
                f"Установка завершена.\nПапка программы: {target}",
            )
            self.root.destroy()
        except Exception as exc:
            messagebox.showerror(
                "Ошибка установки",
                f"Не удалось установить программу:\n{exc}\n\nЕсли программа запущена, закройте её и повторите попытку.",
            )

    def run(self) -> None:
        self.root.mainloop()


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--silent", action="store_true")
    parser.add_argument("--no-launch", action="store_true")
    parser.add_argument("--dir", default="")
    args, _ = parser.parse_known_args()

    if args.silent:
        target = Path(args.dir) if args.dir else _default_install_dir()
        perform_install(
            install_dir=target,
            create_desktop=True,
            create_start_menu=True,
            launch_after=not args.no_launch,
        )
        return 0

    app = InstallerApp()
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
