# McSkill Chat Trigger (`Alarm_mcskill`)

Десктоп-утилита для **McSkill** (`McSkill.exe` + OpenJDK `java.exe` / `javaw.exe`): в реальном времени отслеживает игровой чат из `latest.log`, оповещает о **личных сообщениях (ЛС)**, **модер-чате**, пользовательских **триггер-словах** и нарушениях **правил проекта (4.1 / 4.2 / 4.4 / RMT / читы)**, воспроизводит мягкий акустический звук и показывает мини-окно (HUD) поверх игры без перехвата фокуса.

---

## Скачать и установить (Windows 10 / 11, без Python)

**[Скачать McSkillChatTrigger_Release.zip (v1.0.6, ~22.9 МБ)](https://github.com/Valdeross/Alarm_mcskill/raw/main/release/McSkillChatTrigger_Release.zip)** · [Подробная документация и архитектура (`DOCS.md`)](DOCS.md)

1. Скачайте и распакуйте `McSkillChatTrigger_Release.zip`.
2. Запустите **`Install.bat`** (или сразу `McSkillChatTrigger\McSkillChatTrigger.exe`, если установка не нужна).
3. Нажмите `Enter` — программа установится в `%LOCALAPPDATA%\Programs\McSkillChatTrigger`, а на Рабочем столе (включая OneDrive Desktop) и в меню «Пуск» появится ярлык **McSkill Chat Trigger**.
   - Права администратора, Python и сторонние библиотеки не требуются.
   - Настройки, кэш звуков, кэш пака триггеров и ротируемые логи хранятся в `%LOCALAPPDATA%\McSkillChatTrigger`.
   - Для переносного (**Portable**) запуска создайте пустой файл `portable.txt` рядом с `McSkillChatTrigger.exe` — тогда данные будут сохраняться прямо в папке с программой.
   - Для тихой установки в скриптах поддерживается ключ `Install.bat /silent [папка]`.

---

## Основные возможности

- **GPU-интерфейс Edge WebView2 (`Nothing OS × unslop`)**:
  - 4 сворачиваемые группы и 7 вкладок (`Обзор и лента`, `Правила проекта`, `Каналы и слова`, `Авто-детектор`, `Звук`, `Мини-окно HUD`, `Пути и обновления`);
  - тёмная OLED (`#0A0A0B`) и светлая матовая (`#F2F2F0`) темы с синхронизацией заголовка окна Windows;
  - хоткеи для любой раскладки EN/RU (`Ctrl+K`, `Ctrl+1..7`, `Ctrl+P`, `Esc`).
- **Офлайн-справочник и поиск по правилам McSkill (`rules_db.json`, 227 правил)**:
  - мгновенный поиск (`< 3 мс`) по кодам (`4.2`), старой нумерации (`3.2 → 4.2`), русскому сленгу, стеммингу и с защитой от опечаток;
  - мост «Лента ↔ Правила» (клик по срабатыванию сразу открывает пункт и подставляет ник), 1-click копирование кода/цитаты/команды, свои правила сервера (`custom_rules.json`) и синхронизация с GitHub / `mcskill.net/rules`.
- **Радар активных КД рекламы варпов (`4.4`)** с настройкой интервала (1–60 мин) прямо в интерфейсе.
- **ЛС, Модер-чат и Общий/Локальный/Торговый чат**:
  - раздельное управление каналами `ЛС` и `Модер-чат` (`Все входящие` или `По триггерам`), игнорирование исходящих `Вы -> ...` и собственных сообщений;
  - поддержка как современных серверов с PUA-глифами (`next_chat` / `next_essentials`), так и legacy-форматов (`BunkerTech`, торговый канал `[$]`, `[T]`, кириллические ники);
  - автоопределение кодировки лога (`UTF-8` с fallback на `Windows-1251`) и побайтовая буферизация `LogTailer` без потери глифов на границе чтения.
- **Авто-детектор правил McSkill** (работает в `ЛС`, `GLOBAL` и `LOCAL`, отключён в `Модер-чате`):
  - `4.2 Мат` (прямой, транслит, завуалированный `xуй`, `п*з*д*ц`, `6ля`, `б л я`, `бллляять`, формы с `ъ`),
  - `4.2 Банворд` (RU/EN сленговые и дискриминационные банворды, включая завуалированные),
  - `4.2 Оскорбление`, `4.2 Угрозы` (реал, доксинг, сваттинг, суицид), `4.2 Политика/Розжиг`, `4.2 Нарко/18+`,
  - `4.2 Реклама/Ссылка` (сторонние URL кроме `mcskill.net` / `mcskill.ru`, а также реклама контактов `тг @...` / `дс @...`),
  - `RMT / Реал` и `Читы / Дюп`,
  - `4.4 Варп ...` (трекер повторной рекламы варпа одним игроком чаще заданного интервала, по умолчанию 10 мин),
  - `4.1 Капс` (опционально; игнорирует URL, команды, смайлики `:DDDDDD` и безопасные аббревиатуры).
- **Горячее автообновление пака триггеров (`triggers_pack.json`)**:
  - при старте и каждые 30 минут (или кнопкой **«Обновить пак триггеров»**) программа подтягивает свежие правила с GitHub и применяет их на лету без перезапуска и пересборки `.exe`.
- **Акустический микшер**: 6 синтезируемых мягких сигналов (`marimba_warm`, `wood_tap`, `water_drop`, `velvet_chord`, `glass_dew`, `breath_pulse`), раздельная громкость для ЛС / Модер-чата / Триггеров, антиспам-пауза и масштабирование громкости собственных `.wav`.
- **HUD поверх игры**: окна с `WS_EX_NOACTIVATE | WS_EX_TOPMOST` (не сворачивают игру и не перехватывают управление), выбор угла экрана, масштаба, шрифта, прозрачности и режима «сквозь клики» (`WS_EX_TRANSPARENT`).
- **Надёжный системный трей и автообновление**: сворачивание в трей с восстановлением после перезапуска `explorer.exe` (`TaskbarCreated`), пробуждение уже запущенного экземпляра из трея и автообновление самой программы с GitHub с сохранением `config.json`.

---

## Граф связей и архитектура

### 1. Взаимодействие модулей во время работы (Runtime & Imports)

```mermaid
flowchart TB
    subgraph External["Внешняя среда (Windows / Сеть)"]
        GameProc["McSkill.exe и OpenJDK java.exe / javaw.exe"]
        ClientLogs["clients/{Клиент}/logs/latest.log и 20*.log.gz"]
        GitHubApp["GitHub: version.json и Release.zip"]
        GitHubPack["GitHub: triggers_pack.json"]
        UserAudio["Аудиоустройство Windows (winsound)"]
    end

    subgraph RuntimeData["Данные пользователя (%LOCALAPPDATA%\\McSkillChatTrigger)"]
        CfgFile["config.json"]
        PackCache["triggers_pack.json (кэш)"]
        WavCache["sounds_cache/*.wav"]
        LogFile["notifier.log (+ .1, .2)"]
    end

    subgraph App["Приложение (Python 3.13)"]
        Main["main.py — UI, журнал, трей, цикл опроса"]
        Cfg["config.py — NotifierConfig, пути и константы"]
        PW["process_watcher.py — поиск процесса, лога и ника"]
        CP["chat_parser.py — LogTailer и парсер строк"]
        RD["rules_detector.py — CompiledRulesPack и WarpAdTracker"]
        HUD["hud_popup.py — безфокусные HUD-карточки"]
        SND["sound_player.py — синтез WAV и playback"]
        UPD["updater.py — автообновление EXE и пака триггеров"]
    end

    GameProc --> PW
    ClientLogs --> PW
    ClientLogs --> CP

    Main --> Cfg
    Main --> PW
    Main --> CP
    Main --> RD
    Main --> HUD
    Main --> SND
    Main --> UPD
    Main --> LogFile

    CP --> Cfg
    CP --> RD
    HUD --> Cfg
    SND --> Cfg
    SND --> WavCache
    SND --> UserAudio

    UPD --> Cfg
    UPD --> RD
    UPD --> GitHubApp
    UPD --> GitHubPack
    UPD --> PackCache

    RD --> Cfg
    RD --> PackCache
    Cfg --> CfgFile
```

### 2. Пайплайн сборки, дистрибуции и тестирования

```mermaid
flowchart LR
    Src["Исходники: main.py + модули"] --> Build["build_exe.py / McSkillChatTrigger.spec"]
    Pack["triggers_pack.json"] --> Build
    Manifest["asInvoker.manifest"] --> Build
    VerInfo["version_info.txt"] --> Build

    Build -->|"PyInstaller --onedir (без numpy)"| DistDir["dist/McSkillChatTrigger/ (+ _internal/)"]
    Build -->|"Генерирует установщик"| InstallBat["Install.bat"]
    DistDir --> RelZip["dist и release/McSkillChatTrigger_Release.zip"]
    InstallBat --> RelZip

    RelZip -->|"Запуск у пользователя"| UserDir["%LOCALAPPDATA%\\Programs\\McSkillChatTrigger"]
    InstallBat -->|"PowerShell-шаг"| Shortcuts["Ярлыки + Uninstall.bat"]

    Tests["tests_smoke.py"] -->|"Изолированный прогон (TempDir + mock winsound)"| Src
    Tests -->|"Проверяет целостность"| RelZip
    Tests -->|"Сверяет версию"| VerJson["version.json"]
```

---

## Подробное описание каждого файла

### Ядро приложения (Python-модули)

| Файл | За что отвечает | Ключевые сущности и связи |
| :--- | :--- | :--- |
| [`main.py`](main.py) | Точка входа, графический интерфейс на `CustomTkinter` (4 вкладки: «Обзор и журнал», «Каналы и триггеры», «Звук», «Окно и система»), системный трей, единичный экземпляр (`Mutex`), антифлуд (12 с) и фоновые тики опроса. | `McSkillNotifierApp`, `Win32TrayController` (отдельный Win32-поток с `TaskbarCreated` и `DestroyMenu`), `HistoryEntry`, `StatusDot`, потокобезопасная очередь `post_ui()` / `_drain_ui_queue()`, `RotatingFileHandler` для `notifier.log`. Связывает все модули: `config`, `process_watcher`, `chat_parser`, `rules_detector`, `hud_popup`, `sound_player`, `updater`. |
| [`config.py`](config.py) | Управление конфигурацией, версией приложения (`APP_VERSION`), путями хранения данных и константами McSkill (PUA-глифы каналов/рангов, пресеты звуков, углы экрана). | `NotifierConfig`, `load_config()`, `save_config()` (атомарная запись через `.tmp` + `os.replace`), безопасные конвертеры `_safe_bool` / `_safe_int` / `_safe_float`, пути `APP_DIR`, `CONFIG_PATH`, `TRIGGERS_PACK_CACHE_PATH`, `SOUNDS_CACHE_DIR`, `LOG_PATH`, словари `RANK_GLYPHS`, `SOUND_PRESETS`, `CORNER_LABELS`. Используется всеми модулями ядра. |
| [`process_watcher.py`](process_watcher.py) | Обнаружение запущенного лаунчера `McSkill.exe` и игровых процессов OpenJDK (`java.exe` / `javaw.exe` через Win32 `CreateToolhelp32Snapshot`, с исключением IDE/Gradle JVM), выбор самого свежего `latest.log`, запуск лаунчера и автоопределение ника игрока. | `ProcessState`, `enumerate_processes()`, `find_active_log()`, `detect_player_nick()` (in-memory кэш `_NICK_SIG_CACHE` + резервное чтение до 5 свежих `20*.log.gz` после полуночной ротации), `inspect_runtime()`, `launch_mcskill()`. Вызывается из `main.py`. |
| [`chat_parser.py`](chat_parser.py) | Инкрементальное чтение лога (`LogTailer`) и разбор строк чата в структурированные сообщения, сопоставление пользовательских триггеров (подстрока и кэшированный Regex) и итоговое решение о срабатывании. | `LogTailer` (буферизация сырых байтов `_partial_bytes`, декодирование `UTF-8` с fallback `cp1251`, отслеживание ротации по `(st_ino, st_ctime_ns)` и `st_size`), `ChatMessage`, `parse_chat_line()` (PUA-глифы + legacy-форматы `BunkerTech`, `[$]`, `[T]`, кириллические ники), `find_trigger_matches()`, `find_invalid_regex_triggers()`, `evaluate_alert()` (правила 4.1/4.2 работают в `PM`/`GLOBAL`/`LOCAL`, в `MOD` — только режим канала и личные триггеры). Вызывает `rules_detector` и `config`. |
| [`rules_detector.py`](rules_detector.py) | Движок детектора нарушений (`4.1 Капс`, `4.2 Мат/Банворд/Оскорбление/Угрозы/Политика/Нарко/Реклама`, `RMT`, `Читы/Дюп`, `4.4 Варп`) с антиобходом (гомоглифы, разреженный текст `х у й`, маскировка `п*з*д*ц`, растяжки `бллляять`) и горячей перезагрузкой базы правил. | `CompiledRulesPack`, `compile_rules_pack()` (отсекает битые regex по одному, не ломая пак), `load_initial_pack()`, `get_active_pack()`, `set_active_pack()`, `resolve_bundled_pack_path()`, `detect_mcskill_violations()`, `has_excessive_caps()`, `extract_warp_ad()`, `WarpAdTracker` (с автоочисткой старых записей). Используется в `chat_parser.py`, `updater.py` и `main.py`. |
| [`hud_popup.py`](hud_popup.py) | Отрисовка и стекирование всплывающих карточек уведомлений поверх полноэкранной/оконной игры без перехвата фокуса (`WS_EX_NOACTIVATE`). | `HudPopupManager` (стек до 5 карточек с разворотом от выбранного угла и расчётом рабочей области `SPI_GETWORKAREA`), `_ToastCard` (Pillow-рендер скруглённой подложки, динамическая высота по `canvas.bbox`, авто-усечение длинного ника до таймстампа, 64-битный `SetWindowLongPtrW`, режим `WS_EX_TRANSPARENT` «сквозь клики»), `PopupPayload`. Вызывается из `main.py`. |
| [`sound_player.py`](sound_player.py) | Процедурный синтез 6 мягких акустических `.wav`-сигналов, программное масштабирование пользовательских 8/16-бит PCM `.wav` файлов и асинхронное воспроизведение через `winsound`. | `VoicePrimitive`, `_synthesize_wav()` (затухание гармоник + `tanh`-лимитер, атомарная запись через `.tmp.wav`), `ensure_preset_wav()`, `_prepare_scaled_custom_wav()`, `_prune_sounds_cache()` (ограничивает кэш 32 файлами), `compute_effective_volume()`, `perceptual_gain()`, `play_alert_sound()`, `play_preset()`, `stop_sound()`. Вызывается из `main.py`. |
| [`updater.py`](updater.py) | Проверка обновлений самой программы (`version.json` + GitHub Releases API), безопасная распаковка архива обновления и удалённая синхронизация `triggers_pack.json` с GitHub. | `UpdateInfo`, `check_for_update()`, `prepare_update_from_zip()` (проверка `testzip()`, защита от Zip-Slip, генерация `apply_update.bat` с `cd /d "%TEMP%"` и ретраями замены `_internal`), `download_and_launch_updater()` (проверка `Content-Length`), `TriggersPackSyncResult`, `sync_triggers_pack()` (`Cache-Control: no-cache`, валидация, атомарная запись кэша, `set_active_pack()`). Вызывает `config` и `rules_detector`; вызывается из `main.py`. |

### Данные, конфиги и пакеты правил

| Файл | За что отвечает | Как используется |
| :--- | :--- | :--- |
| [`triggers_pack.json`](triggers_pack.json) | Каноническая база правил проекта, гомоглифов, исключений капса/варпов и дополнительных триггеров. | Вшивается в сборку (`_internal/triggers_pack.json`) и размещается в корне ветки `main` на GitHub как источник автообновления для всех пользователей. |
| [`version.json`](version.json) | Манифест последней версии программы для встроенного апдейтера (`version`, `download_url`, `notes`). | Опрашивается функцией `check_for_update()` из `updater.py` по `raw.githubusercontent.com`. |
| [`requirements.txt`](requirements.txt) | Зафиксированный минимальный список Python-зависимостей (`customtkinter`, `pillow`, `pywin32`, `pyinstaller`). | Используется при настройке окружения разработчика (`pip install -r requirements.txt`). |

### Сборка, манифесты, тесты и дистрибутив

| Файл | За что отвечает | Связи |
| :--- | :--- | :--- |
| [`build_exe.py`](build_exe.py) | Автоматизированный скрипт сборки `--onedir` релиза без `numpy` и лишних модулей (~32.8 МБ на диске / ~14.8 МБ ZIP). | Генерирует `app_icon.ico`, запускает `PyInstaller` (добавляя `triggers_pack.json`, `version_info.txt`, `asInvoker.manifest` и `EXCLUDE_MODULES`), чистит случайные runtime-файлы, создаёт `dist/Install.bat` (с созданием ярлыков и `Uninstall.bat` через PowerShell), упаковывает `dist/McSkillChatTrigger_Release.zip` и синхронизирует его в `release/McSkillChatTrigger_Release.zip`. |
| [`McSkillChatTrigger.spec`](McSkillChatTrigger.spec) | Спецификация `PyInstaller`, генерируемая/используемая при сборке `--onedir` дистрибутива. | Содержит список `datas` (`customtkinter`, `triggers_pack.json`), `hiddenimports` (`PIL._tkinter_finder`), `excludes`, пути к иконке, манифесту и ресурсам версии. |
| [`asInvoker.manifest`](asInvoker.manifest) | Windows UAC-манифест запуска с правами текущего пользователя (`level="asInvoker"`). | Встраивается в `McSkillChatTrigger.exe` при сборке, чтобы Windows не запрашивала права администратора и не блокировала запуск. |
| [`version_info.txt`](version_info.txt) | Ресурс метаданных Windows PE (`VSVersionInfo`: `FileVersion`, `ProductVersion`, описание и название продукта). | Встраивается в свойства `McSkillChatTrigger.exe` во время сборки. |
| [`Launch_McSkill_Notifier.bat`](Launch_McSkill_Notifier.bat) | Локальный ярлык-скрипт для быстрого запуска `main.py` без консольного окна через `.venv\Scripts\pythonw.exe`. | Удобен при разработке и отладке из исходников. |
| [`release/McSkillChatTrigger_Release.zip`](release/McSkillChatTrigger_Release.zip) | Готовый релизный архив с `Install.bat` и папкой `McSkillChatTrigger/` (`McSkillChatTrigger.exe` + `_internal/`). | Скачивается пользователями напрямую и автообновлением через `FALLBACK_ZIP_URL` / `version.json`. |
| [`tests_smoke.py`](tests_smoke.py) | Автоматический набор дымовых и регрессионных тестов, полностью изолированный от рабочего `%LOCALAPPDATA%` и звука. | Проверяет парсер (включая `cp1251`, побайтовый разрыв UTF-8, `BunkerTech [$]`), все правила 4.1/4.2/4.4, горячую перезагрузку `triggers_pack.json`, устойчивость конфига, поиск ника в `.log.gz`, синтез всех звуков, непересечение текста HUD, геометрию UI в `980×700`/`900×660` и целостность `release/McSkillChatTrigger_Release.zip`. |
| [`.gitignore`](.gitignore) | Правила исключения временных и локальных файлов из Git (`__pycache__/`, `build/`, `dist/`, `sounds_cache/`, `*.spec`, `*.log`, `config.json`, `app_icon.ico`, `.venv/`). | Предотвращает случайную публикацию личного `config.json` и артефактов локальной сборки. |
| [`README.md`](README.md) | Документация проекта, схемы связей, описание файлов и инструкция по обновлению и сборке. | Описывает весь репозиторий. |

### Файлы, создаваемые во время работы и установки (вне Git)

| Путь | Назначение |
| :--- | :--- |
| `%LOCALAPPDATA%\Programs\McSkillChatTrigger\` | Установленная программа (`McSkillChatTrigger.exe`, `app_icon.ico`, `_internal/`, `Uninstall.bat`). |
| `%LOCALAPPDATA%\McSkillChatTrigger\config.json` | Персональные настройки пользователя (никогда не затирается при обновлении программы или пака триггеров). |
| `%LOCALAPPDATA%\McSkillChatTrigger\triggers_pack.json` | Локальный кэш актуального пака правил, скачанный с GitHub. |
| `%LOCALAPPDATA%\McSkillChatTrigger\sounds_cache\` | Кэш сгенерированных и масштабированных `.wav`-файлов (автоочистка, не более 32 последних файлов). |
| `%LOCALAPPDATA%\McSkillChatTrigger\notifier.log` | Диагностический лог с авторотацией (`512 КБ × 3` файла). |

---

## Как обновлять только пак триггеров (без пересборки `.exe`)

Чтобы добавить новые слова, фразы или регулярные выражения для всех пользователей сразу:

1. Откройте [`triggers_pack.json`](triggers_pack.json) на GitHub (или локально с последующим `git push` в `main`).
2. Добавьте нужные записи:
   - **Простые слова/фразы** (без синтаксиса regex, автоматически проверяются и в завуалированном виде с учётом гомоглифов и `п*з*д*ц`):
     - в общий список `"extra_triggers": ["новоеслово", "другая фраза"]` (будет срабатывать с меткой `Пак триггеров`), или
     - в массив `"words": [...]` внутри конкретной категории в `"rules"` (например, `"4.2 Банворд"`).
   - **Сложные регулярные выражения** — в массив `"patterns": [...]` нужной категории. Если в одном шаблоне окажется опечатка, компилятор пропустит только его и сохранит работоспособность всего пака.
   - **Исключения** — в `"safe_caps_acronyms"` (слова, не считающиеся капсом 4.1) или `"ignored_warps"` (служебные подкоманды `/warp ...`).
3. По желанию обновите `"version"` (например, `"1.0.5"` → `"1.0.6"` или `"2026.12.16"`). Даже если оставить прежний `"version"`, клиенты всё равно подхватят обновление по изменению SHA-256 при условии `version_remote >= version_local`.
4. Сохраните коммит в ветку `main` — при следующем автообновлении (раз в 30 мин, при старте или по кнопке **«Обновить пак триггеров»**) все запущенные клиенты автоматически применят новый пул правил.

---

## Запуск и сборка из исходников

Требуется Python 3.10+ (Windows 10 / 11):

```powershell
pip install -r requirements.txt
python main.py
```

Прогон всех автоматических тестов:

```powershell
python tests_smoke.py
```

Сборка `--onedir` релиза (`dist/McSkillChatTrigger`, `dist/Install.bat` и синхронизация в `release/McSkillChatTrigger_Release.zip`):

```powershell
python build_exe.py
```
