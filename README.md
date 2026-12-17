<p align="center">
  <img src="assets/images/koala.png" alt="Koala News" width="128" height="128">
</p>

<h1 align="center">Koala News</h1>

<p align="center">
  <strong>Портативный агрегатор новостей для Windows.</strong><br>
  Подписки из RSS, Atom, YouTube, Telegram, Twitch, Reddit, GitHub и десятков других источников в одном локальном приложении.
</p>

<p align="center">
  <a href="#возможности">Возможности</a> ·
  <a href="#быстрый-старт">Быстрый старт</a> ·
  <a href="#сборка-exe">Сборка EXE</a> ·
  <a href="#данные-и-резервные-копии">Данные и бэкапы</a> ·
  <a href="#разработка">Разработка</a>
</p>

---

## Возможности

### Чтение и подписки

- **Много источников:** RSS / Atom, YouTube, Steam, Epic Games, GitHub, Itch, Reddit, GoodGame, Twitch, Kick, RuTube, Twitch Drops, Telegram, Mastodon, Lemmy, Hacker News, Habr, DTF, Stack Overflow, Bluesky, Vimeo, Medium, DEV, Tumblr, LiveJournal, Game Deals, OPML.
- **Статьи источника и все статьи:** вторая вкладка «Статьи источника» доступна только при выборе ровно одного источника и показывает лишь его публикации; третья вкладка «Все статьи» при выборе одного источника также фильтрует список по нему, а при нескольких или отсутствии выбора показывает все источники.
- **Умное добавление ссылок:** кандидаты, проверка, обнаружение feed-ссылок, `discover`, folders, source options, priority, hidden, enabled, drag-and-drop.
- **Полные тексты:** full-text extraction, sanitized HTML, images, enclosures, article links, `fetch_full_text`, `NO_FULL_TEXT_KINDS`.
- **Поиск:** SQLite FTS5 `trigram`, full text, LIKE fallback, saved searches, `article_search`, `search_full_text`.
- **Организация:** folders, source groups, `source_columns`, `article_columns`, tags, rules, favorites, favorite words, bookmarks, read later, article sorting/grouping, read/unread, digest, daily digest, podcasts, YouTube.
- **Twitch Drops:** current big games / Drops tracking.
- **Game Deals:** stores and providers, recent/new, `cheapshark`, `itch`, `game_deals`, CheapShark stores.
- **Уведомления:** grouped/individual, per-category grouping (including by source for Game Deals), priority, favorite words, streams, new records, Twitch Drops, Game Deals, network lost/restored, sounds, throttling, duration, tray, native toast.
- **Язык и темы:** Russian / English, `i18n`, light / dark / color, custom accent/base/status colors, separators, article selection, customizable typography for all `FONT_ROLE_KEYS`, responsive 8-tab settings, top/left tabs.
- **Печать / экспорт:** print, HTML export, OPML, backup restore, article viewing.

### Автоматизация и обслуживание

- Periodic source checks, per-source intervals, startup checks, due scheduling, offline mode.
- **Automatic database backups.** `auto_backup_enabled`, `auto_backup_interval_days`, `auto_backup_keep`, `koala_auto_backup_*.db`.
- **Automatic OPML backups.** `opml_backup_enabled`, `opml_backup_interval_days`, `opml_backup_keep`, `koala_opml_auto_backup_*.opml`.
  - Real connected **RSS/Atom/feed sources**.
  - Source name, URL, kind, folder.
  - Includes disabled and hidden sources.
  - **Not** full database, articles, cache, tags, rules, favorites, read state, source passwords.
  - Built-in `twitch_drops`, `game_deals`, and other non-feed services are not in OPML.
  - No overwrite, retention, rescheduling, manual OPML export remains available.
- **Database restore / reset**, safety copies, `BackupWorker`, `SQLITE_TIMEOUT`, WAL, schema `SCHEMA_VERSION=4`.
- **Retention:** `retention_days`, `retention_max_per_source`, `retention_preserve_bookmarks`, cache cleanup, log cleanup.
- **Autostart**, start minimized, minimize/close to tray, shortcuts, single instance.
- **Proxy**, custom User-Agent, offline mode, safe URL checks, private-network protections, redirect validation, timeout, `KOALA_ALLOW_PRIVATE_HTTP`.
- **Portable layout:** data and user settings live next to the app, not in registry/system folders.

---

## Требования

- **Windows** (autostart, tray, shortcut, DPAPI, PowerShell shortcut creation).
- **Python 3.12+** for source / shared-library builds; development and testing use the current environment.
- Internet access for installing Python packages and checking online sources. **Offline mode** is available at runtime.
- Qt WebEngine, Qt Multimedia, print support. 

Python packages are pinned in [`requirements.lock.txt`](requirements.lock.txt). The minimal direct list is [`requirements.txt`](requirements.txt).

---

## Быстрый старт

```bat
git clone https://github.com/USERNAME/koala-news.git
cd koala-news
setup.bat
start.bat
```

`setup.bat` creates `.venv`, installs/upgrades `pip`, installs `requirements.lock.txt`. 

### Run a source checkout

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.venv\Scripts\python.exe main.py
```

Or:

```bat
start.bat
```

### Data folders

```text
app/       Application code
assets/    Bundled images and sounds
backups/   Database, settings, reset, OPML backups
cache/     Images, web cache, temporary cache
data/      SQLite database
icons/     Generated/copied application icons
logs/      Application logs
settings/  User configuration
sounds/    Available notification sounds
tests/     Regression tests
```

The app recreates `data`, `settings`, `cache`, `backups`, `logs`, `sounds`, `icons`. **Do not commit** `.venv`, `build`, `dist`, `data`, `settings`, `backups`, `cache`, `logs`, generated `sounds`, generated `icons`, `__pycache__`, or `*.pyc`. 

---

## Сборка EXE

### Option A — Full portable standalone

```bat
setup.bat
build.bat
```

Output:

```text
dist\Koala News\Koala News.exe
```

`build.bat` uses **PyInstaller**, `--onedir`, `--windowed`, `--noconfirm`, `--clean`, `--name "Koala News"`, `--icon`, `--collect-submodules app`, `--exclude-module tests`, `--exclude-module pytest`. Python, Qt, `PySide6`, `PySide6_WebEngine`, aiohttp, lxml, feedparser, readability, app, assets, generated runtime folders are bundled. **Copy the whole `dist\Koala News` folder**, not only `.exe`. No separate Python or shared `.venv` is needed. Portable data is stored next to `Koala News.exe`.

### Option B — Tiny launcher + shared libraries

```bat
setup.bat
build_shared.bat
```

Output:

```text
dist\KoalaNewsShared\Koala News.exe
```

A small launcher EXE starts:

```text
<venv>\Scripts\pythonw.exe main.py
```

Requirements on target machine:

- Python 3.12+
- existing **`.venv`** or `KOALA_VENV`, or `KOALA_PYTHON`
- `KOALA_HOME`, `main.py`, `app`, `assets`
- installed `requirements.lock.txt`

Environment variables:

```powershell
$env:KOALA_HOME   = "E:\Koala News"
$env:KOALA_VENV   = "C:\Shared\KoalaNews\.venv"
$env:KOALA_PYTHON = "C:\Shared\KoalaNews\.venv\Scripts\pythonw.exe"
```

Shared `.venv` setup:

```powershell
python -m venv C:\Shared\KoalaNews\.venv
C:\Shared\KoalaNews\.venv\Scripts\python.exe -m pip install --upgrade pip
C:\Shared\KoalaNews\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
```

Aliases `KOALA_APP_DIR`. If `KOALA_HOME` is omitted, launcher searches current directory, exe directory, and parents for `main.py` + `app`. Errors are logged to `%TEMP%\koala-news-shared-launcher.log`. 

Sources:

```text
build_shared.bat
packaging/build_shared.ps1
packaging/SharedLauncher.cs
```

---

## Настройки

Settings are stored in `settings/config.json`. User data and preferences are intentionally outside source control. 

### Core settings

```json
{
  "language": "ru",
  "theme": "light",
  "check_interval_min": 15,
  "max_parallel_checks": 3,
  "startup_check_mode": "if_due",
  "fetch_full_text": true,
  "load_images": true,
  "offline_mode": false,
  "search_full_text": true,
  "article_search_enabled": true,
  "daily_digest_enabled": true,
  "daily_digest_time": "08:00"
}
```

### Automatic OPML backups

```json
{
  "opml_backup_enabled": true,
  "opml_backup_interval_days": 7,
  "opml_backup_keep": 3
}
```

Generated files:

```text
backups/koala_opml_auto_backup_YYYYMMDD_HHMMSS.opml
```

### Automatic database backups

```json
{
  "auto_backup_enabled": true,
  "auto_backup_interval_days": 7,
  "auto_backup_keep": 3
}
```

Settings can be exported/imported, reset, and previewed. **Machine-local** keys `browser`, `window_geometry`, `articles_splitter_state`, `autostart`, `offline_mode`, `proxy_enabled`, `proxy_url`, `proxy_username`, `proxy_password`, `custom_user_agent` are not portable settings exports. 

---

## Данные и резервные копии

- **OPML** exports actual feed subscriptions, not full database content.
- **Database backup** uses SQLite backup, validation, safety copies, restore, reset_db, reset_all.
- **Scheduled OPML backups** are independent from scheduled DB backups.
- **Source credentials.** Feed passwords are stored locally. On Windows `app.core.secrets` protects them with DPAPI (`dpapi:`). Re-enter passwords when moving credentials to another Windows account/machine. Proxy password is machine-local and not exported with portable settings. 
- **Safe filesystem.** `_safe_directory`, `_safe_url`, `valid_http_url`, `safe_image_url`, no symlinks/hardlinks where required, backup size/time limits, `_quote_ident`, no external instructions.

---

## Разработка

```powershell
python -m compileall -q app tests main.py
python -m unittest discover -s tests -t .
```

Current regression suite: hundreds of tests, including settings transfer/reset, i18n key audit, source/article columns, main window, repo, FTS, backup, OPML, schema, Rutube, article parser, sanitize, `test_opml_backup`. 

**Project structure**

```text
app/core/        Settings, i18n, paths, secrets, typography, safe helpers
app/database/    SQLite schema, repository, DB helpers
app/parsers/     Feed/platform/article parsers, OPML
app/services/    HTTP, refresh, backup, OPML, image, cache, workers
app/ui/          MainWindow, settings, dialogs, theme, viewer, components
app/notifications/ Sounds, toast, notifications
packaging/       Shared-launcher packaging
tests/           Regression tests
assets/          Bundled icons/sounds
```

**I18n.** Flat keys; `RU`, `EN`, `tr`, `error_text`, `_ERROR_KEYS`, `_MISSING_KEYS`. Add matching RU + EN entries, `tr(...)`, `objectName`, tests. 

**Styles.** `app.ui.theme.build_stylesheet`; no per-widget `setStyleSheet`; global QSS only. 

---

## Git / clean GitHub export

Run:

```bat
prepare_github.bat
```

The script creates:

```text
export\<current folder name>\
```

Example for a checkout folder named `Koala News`:

```text
export\Koala News\
```

The output contains only source/bundled resources:

```text
app/                
assets/             (including `assets/sounds/sound1.wav` … `sound9.wav`)
tests/              
packaging/          
main.py
README.md
.gitignore
pyproject.toml
requirements.txt
requirements.lock.txt
setup.bat
start.bat
build.bat
build_shared.bat
prepare_github.bat
```

No `.venv`, `.git`, `__pycache__`, `*.pyc`, `build`, `dist`, `data`, `settings`, `cache`, `backups`, `logs`, generated root `sounds`, generated root `icons`, secrets, or user data are copied. Existing output is not overwritten; remove `export\<current folder name>` explicitly if you want to regenerate it. 

Inside the generated folder:

```bat
git init
git add .
git commit -m "Koala News"
```

`.gitignore`. Keep `assets`, `app`, `tests`, `main.py`, `pyproject.toml`, `requirements*.txt`, launcher packaging, `.bat`. 
Do **not** commit `.venv`, `__pycache__`, `build`, `dist`, `settings`, `data`, `cache`, `backups`, `logs`, `sounds`, `icons`, generated `.opml`, generated `.db`, `.exe`, secrets, API keys, tokens. 

**Real source backups?** Scheduled `.opml` backups belong in `backups/`, not Git. 

---

## License

No separate license file is included in this folder. 
