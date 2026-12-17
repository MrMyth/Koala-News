<p align="center">
  <img src="assets/images/koala.png" alt="Koala News" width="128" height="128">
</p>

<h1 align="center">Koala News</h1>

<p align="center">
  <strong>Портативный агрегатор новостей для Windows.</strong><br>
  Подписки из RSS, Atom, YouTube, Telegram, Twitch, Reddit, GitHub и десятков других источников в одном локальном приложении.
</p>

<p align="center">
  <a href="#russian">Русский</a> · <a href="#english">English</a>
</p>

<a id="russian"></a>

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
- **Умное добавление ссылок:** кандидаты, проверка, обнаружение ссылок на ленты, `discover`, папки (`folders`), параметры источников (`source options`), приоритет, скрытие, включение, перетаскивание.
- **Полные тексты:** извлечение полного текста, очищенный HTML, изображения, вложения, ссылки на статьи, `fetch_full_text`, `NO_FULL_TEXT_KINDS`.
- **Поиск:** SQLite FTS5 `trigram`, полный текст, резервный поиск через LIKE, сохранённые поиски, `article_search`, `search_full_text`.
- **Организация:** папки, группы источников, `source_columns`, `article_columns`, теги, правила, избранное, любимые слова, закладки, «прочитать позже», сортировка и группировка статей, прочитанные/непрочитанные, дайджест, ежедневный дайджест, подкасты, YouTube.
- **Twitch Drops:** отслеживание текущих крупных игр и Drops.
- **Game Deals:** магазины и провайдеры, недавние и новые предложения, `cheapshark`, `itch`, `game_deals`, магазины CheapShark.
- **Уведомления:** групповые и одиночные, группировка по категориям (включая группировку по источнику для Game Deals), приоритет, любимые слова, стримы, новые записи, Twitch Drops, Game Deals, потеря и восстановление сети, звуки, ограничение частоты, длительность, трей, нативные всплывающие уведомления.
- **Язык и темы:** русский / английский, `i18n`, светлая / тёмная / цветная темы, собственные цвета акцента, базы и статусов, разделители, выделение статей, настраиваемая типографика для всех `FONT_ROLE_KEYS`, адаптивные настройки из 8 вкладок, вкладки сверху или слева.
- **Печать и экспорт:** печать, экспорт в HTML, OPML, восстановление из резервной копии, просмотр статей.

### Автоматизация и обслуживание

- Периодическая проверка источников, индивидуальные интервалы, проверка при запуске, планирование по расписанию, офлайн-режим.
- **Автоматические резервные копии базы данных.** `auto_backup_enabled`, `auto_backup_interval_days`, `auto_backup_keep`, `koala_auto_backup_*.db`.
- **Автоматические резервные копии OPML.** `opml_backup_enabled`, `opml_backup_interval_days`, `opml_backup_keep`, `koala_opml_auto_backup_*.opml`.
  - Реальные подключённые RSS/Atom-ленты.
  - Название источника, URL, тип, папка.
  - Включает отключённые и скрытые источники.
  - **Не** включает полную базу данных, статьи, кэш, теги, правила, избранное, статус прочтения, пароли источников.
  - Встроенные сервисы `twitch_drops`, `game_deals` и другие не-ленточные сервисы не попадают в OPML.
  - Без перезаписи; поддерживаются хранение и перепланирование; ручной экспорт OPML остаётся доступным.
- **Восстановление и сброс базы данных**, защитные копии, `BackupWorker`, `SQLITE_TIMEOUT`, WAL, схема `SCHEMA_VERSION=4`.
- **Хранение:** `retention_days`, `retention_max_per_source`, `retention_preserve_bookmarks`, очистка кэша, очистка логов.
- **Автозапуск**, запуск свёрнутым, сворачивание и закрытие в трей, ярлыки, один экземпляр.
- **Прокси**, свой User-Agent, офлайн-режим, проверки безопасных URL, защита частных сетей, проверка редиректов, тайм-аут, `KOALA_ALLOW_PRIVATE_HTTP`.
- **Портативное размещение:** данные и пользовательские настройки хранятся рядом с приложением, а не в реестре или системных папках.

---

## Требования

- **Windows** (автозапуск, трей, ярлыки, DPAPI, создание ярлыков через PowerShell).
- **Python 3.12+** для сборок из исходников и с общими библиотеками; разработка и тестирование используют текущее окружение.
- Доступ в интернет для установки пакетов Python и проверки онлайн-источников. В работе доступен **офлайн-режим**.
- Qt WebEngine, Qt Multimedia, поддержка печати.

Пакеты Python зафиксированы в [`requirements.lock.txt`](requirements.lock.txt). Минимальный прямой список — [`requirements.txt`](requirements.txt).

---

## Быстрый старт

```bat
git clone https://github.com/MrMyth/Koala-News.git
cd Koala-News
setup.bat
start.bat
```

`setup.bat` создаёт `.venv`, устанавливает и обновляет `pip`, устанавливает зависимости из `requirements.lock.txt`.

### Запуск из исходников

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.venv\Scripts\python.exe main.py
```

Или:

```bat
start.bat
```

### Папки с данными

```text
app/       Код приложения
assets/    Встроенные изображения и звуки
backups/   Резервные копии базы данных, настроек, сброса и OPML
cache/     Изображения, веб-кэш, временный кэш
data/      База данных SQLite
icons/     Сгенерированные или скопированные иконки приложения
logs/      Логи приложения
settings/  Пользовательская конфигурация
sounds/    Доступные звуки уведомлений
tests/     Регрессионные тесты
```

Приложение пересоздаёт `data`, `settings`, `cache`, `backups`, `logs`, `sounds`, `icons`. **Не коммитьте** `.venv`, `build`, `dist`, `data`, `settings`, `backups`, `cache`, `logs`, сгенерированные `sounds`, сгенерированные `icons`, `__pycache__` и `*.pyc`.

---

## Сборка EXE

### Вариант A — Полная портативная сборка

```bat
setup.bat
build.bat
```

Результат:

```text
dist\Koala News\Koala News.exe
```

`build.bat` использует **PyInstaller**: `--onedir`, `--windowed`, `--noconfirm`, `--clean`, `--name "Koala News"`, `--icon`, `--collect-submodules app`, `--exclude-module tests`, `--exclude-module pytest`. В сборку входят Python, Qt, `PySide6`, `PySide6_WebEngine`, aiohttp, lxml, feedparser, readability, код `app`, `assets` и сгенерированные рабочие папки. **Копируйте всю папку `dist\Koala News`**, а не только `.exe`. Отдельный Python или общий `.venv` не нужны. Портативные данные хранятся рядом с `Koala News.exe`. В `dist\Koala News` также копируются `LICENSE`, `THIRD_PARTY_NOTICES.md` и папка `licenses/`.

### Вариант B — Компактный лаунчер и общие библиотеки

```bat
setup.bat
build_shared.bat
```

Результат:

```text
dist\KoalaNewsShared\Koala News.exe
```

Небольшой исполняемый файл-лаунчер запускает:

```text
<venv>\Scripts\pythonw.exe main.py
```

Требования на целевом компьютере:

- Python 3.12+
- существующий **`.venv`** или `KOALA_VENV`, или `KOALA_PYTHON`
- `KOALA_HOME`, `main.py`, `app`, `assets`
- установленные зависимости из `requirements.lock.txt`

Переменные окружения:

```powershell
$env:KOALA_HOME   = "E:\Koala News"
$env:KOALA_VENV   = "C:\Shared\KoalaNews\.venv"
$env:KOALA_PYTHON = "C:\Shared\KoalaNews\.venv\Scripts\pythonw.exe"
```

Настройка общего `.venv`:

```powershell
python -m venv C:\Shared\KoalaNews\.venv
C:\Shared\KoalaNews\.venv\Scripts\python.exe -m pip install --upgrade pip
C:\Shared\KoalaNews\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
```

`KOALA_APP_DIR` является псевдонимом. Если `KOALA_HOME` не задан, лаунчер ищет `main.py` и `app` в текущей папке, папке exe и родительских папках. Ошибки записываются в `%TEMP%\koala-news-shared-launcher.log`.

Исходники:

```text
build_shared.bat
packaging/build_shared.ps1
packaging/SharedLauncher.cs
```

---

## Настройки

Настройки хранятся в `settings/config.json`. Пользовательские данные и предпочтения намеренно не попадают в систему контроля версий.

### Основные настройки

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

### Автоматические резервные копии OPML

```json
{
  "opml_backup_enabled": true,
  "opml_backup_interval_days": 7,
  "opml_backup_keep": 3
}
```

Создаваемые файлы:

```text
backups/koala_opml_auto_backup_YYYYMMDD_HHMMSS.opml
```

### Автоматические резервные копии базы данных

```json
{
  "auto_backup_enabled": true,
  "auto_backup_interval_days": 7,
  "auto_backup_keep": 3
}
```

Настройки можно экспортировать, импортировать, сбрасывать и предварительно просматривать. **Локальные для компьютера** ключи `browser`, `window_geometry`, `articles_splitter_state`, `autostart`, `offline_mode`, `proxy_enabled`, `proxy_url`, `proxy_username`, `proxy_password`, `custom_user_agent` не экспортируются в переносимых настройках.

---

## Данные и резервные копии

- **OPML** экспортирует реальные подписки на ленты, а не всё содержимое базы данных.
- **Резервная копия базы данных** использует SQLite backup, проверку, защитные копии, восстановление, `reset_db`, `reset_all`.
- **Плановые резервные копии OPML** не зависят от плановых резервных копий базы данных.
- **Пароли источников.** Пароли лент хранятся локально. В Windows `app.core.secrets` защищает их с помощью DPAPI (`dpapi:`). При переносе учётных данных в другую учётную запись Windows или на другой компьютер пароли нужно ввести заново. Пароль прокси является локальным для компьютера и не экспортируется с переносимыми настройками.
- **Безопасная работа с файловой системой.** `_safe_directory`, `_safe_url`, `valid_http_url`, `safe_image_url`, отсутствие символических и жёстких ссылок там, где это требуется, ограничения размера и времени резервных копий, `_quote_ident`, без выполнения внешних инструкций.

---

## Разработка

```powershell
python -m compileall -q app tests main.py
python -m unittest discover -s tests -t .
```

Текущий регрессионный набор: сотни тестов, включая перенос и сброс настроек, аудит ключей `i18n`, столбцы источников и статей, главное окно, репозиторий, FTS, резервное копирование, OPML, схему, RuTube, парсер статей, очистку HTML, `test_opml_backup`.

**Структура проекта**

```text
app/core/           Настройки, i18n, пути, секреты, типографика, безопасные помощники
app/database/       Схема SQLite, репозиторий, помощники БД
app/parsers/        Парсеры лент, платформ и статей, OPML
app/services/       HTTP, обновление, резервное копирование, OPML, изображения, кэш, воркеры
app/ui/             MainWindow, настройки, диалоги, тема, просмотрщик, компоненты
app/notifications/  Звуки, всплывающие уведомления, уведомления
licenses/           Тексты лицензий и уведомления сторонних компонентов
packaging/          Упаковка общего лаунчера
tests/              Регрессионные тесты
assets/             Встроенные иконки и звуки
```

**Локализация (`i18n`).** Плоские ключи; `RU`, `EN`, `tr`, `error_text`, `_ERROR_KEYS`, `_MISSING_KEYS`. Добавляйте парные записи в RU и EN, `tr(...)`, `objectName`, тесты.

**Стили.** `app.ui.theme.build_stylesheet`; никаких `setStyleSheet` у отдельных виджетов; только глобальный QSS.

---

## Git и чистая выгрузка для GitHub

Запустите:

```bat
prepare_github.bat
```

Скрипт создаёт:

```text
export\<имя текущей папки>\
```

Пример для папки `Koala News`:

```text
export\Koala News\
```

В результат попадают только исходники и встроенные ресурсы:

```text
app/                
assets/             (включая `assets/sounds/sound1.wav` … `sound9.wav`)
tests/              
packaging/          
licenses/           (тексты лицензий сторонних компонентов)
main.py
README.md
LICENSE
THIRD_PARTY_NOTICES.md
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

Не копируются `.venv`, `.git`, `__pycache__`, `*.pyc`, `build`, `dist`, `data`, `settings`, `cache`, `backups`, `logs`, сгенерированные `sounds` и `icons` в корне, секреты и пользовательские данные. Существующий результат не перезаписывается; удалите `export\<имя текущей папки>` вручную, если хотите пересоздать его.

Внутри сгенерированной папки:

```bat
git init
git add .
git commit -m "Koala News"
```

`.gitignore`. Храните в репозитории `assets`, `app`, `tests`, `main.py`, `README.md`, `LICENSE`, `THIRD_PARTY_NOTICES.md`, `licenses/`, `pyproject.toml`, `requirements*.txt`, упаковку лаунчера, `.bat`.
**Не коммитьте** `.venv`, `__pycache__`, `build`, `dist`, `settings`, `data`, `cache`, `backups`, `logs`, `sounds`, `icons`, сгенерированные `.opml`, сгенерированные `.db`, `.exe`, секреты, ключи API, токены.

**Нужны настоящие резервные копии исходников?** Плановые резервные копии `.opml` должны лежать в `backups/`, а не в Git.

---

## Лицензия

Исходный код Koala News распространяется по лицензии **MIT** — см. [`LICENSE`](LICENSE).

Сторонние компоненты (PySide6/Qt, Python, aiohttp, lxml, feedparser, readability-lxml и другие) распространяются по собственным лицензиям. Их перечень, уведомления и полные тексты лицензий находятся в [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) и папке [`licenses/`](licenses/).

---
---

<a id="english"></a>

<h1 align="center">Koala News</h1>

<p align="center">
  <strong>Portable news aggregator for Windows.</strong><br>
  Subscriptions from RSS, Atom, YouTube, Telegram, Twitch, Reddit, GitHub and dozens of other sources in a single local app.
</p>

<p align="center">
  <a href="#features">Features</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#building-exe">Building EXE</a> ·
  <a href="#data-and-backups">Data and backups</a> ·
  <a href="#development">Development</a>
</p>

---

## Features

### Reading and subscriptions

- **Many sources:** RSS / Atom, YouTube, Steam, Epic Games, GitHub, Itch, Reddit, GoodGame, Twitch, Kick, RuTube, Twitch Drops, Telegram, Mastodon, Lemmy, Hacker News, Habr, DTF, Stack Overflow, Bluesky, Vimeo, Medium, DEV, Tumblr, LiveJournal, Game Deals, OPML.
- **Source articles and all articles:** the second tab, “Source articles”, is available only when exactly one source is selected and shows only its publications; the third tab, “All articles”, also filters the list by that source when one source is selected, and shows all sources when multiple or no sources are selected.
- **Smart link adding:** candidates, validation, feed-link discovery, `discover`, folders (`folders`), source options (`source options`), priority, hiding, enabling, drag-and-drop.
- **Full texts:** full-text extraction, sanitized HTML, images, enclosures, article links, `fetch_full_text`, `NO_FULL_TEXT_KINDS`.
- **Search:** SQLite FTS5 `trigram`, full text, LIKE fallback, saved searches, `article_search`, `search_full_text`.
- **Organization:** folders, source groups, `source_columns`, `article_columns`, tags, rules, favorites, favorite words, bookmarks, read later, article sorting and grouping, read/unread, digest, daily digest, podcasts, YouTube.
- **Twitch Drops:** current big games and Drops tracking.
- **Game Deals:** stores and providers, recent and new offers, `cheapshark`, `itch`, `game_deals`, CheapShark stores.
- **Notifications:** grouped and individual, per-category grouping (including by source for Game Deals), priority, favorite words, streams, new records, Twitch Drops, Game Deals, network lost and restored, sounds, throttling, duration, tray, native toast notifications.
- **Language and themes:** Russian / English, `i18n`, light / dark / color themes, custom accent, base and status colors, separators, article selection, customizable typography for all `FONT_ROLE_KEYS`, responsive 8-tab settings, tabs on top or on the left.
- **Print and export:** print, HTML export, OPML, backup restore, article viewing.

### Automation and maintenance

- Periodic source checks, per-source intervals, startup checks, scheduled checks, offline mode.
- **Automatic database backups.** `auto_backup_enabled`, `auto_backup_interval_days`, `auto_backup_keep`, `koala_auto_backup_*.db`.
- **Automatic OPML backups.** `opml_backup_enabled`, `opml_backup_interval_days`, `opml_backup_keep`, `koala_opml_auto_backup_*.opml`.
  - Real connected RSS/Atom feeds.
  - Source name, URL, kind, folder.
  - Includes disabled and hidden sources.
  - Does **not** include the full database, articles, cache, tags, rules, favorites, read state, or source passwords.
  - Built-in `twitch_drops`, `game_deals`, and other non-feed services are not included in OPML.
  - No overwrite; retention and rescheduling are supported; manual OPML export remains available.
- **Database restore and reset**, safety copies, `BackupWorker`, `SQLITE_TIMEOUT`, WAL, schema `SCHEMA_VERSION=4`.
- **Retention:** `retention_days`, `retention_max_per_source`, `retention_preserve_bookmarks`, cache cleanup, log cleanup.
- **Autostart**, start minimized, minimize and close to tray, shortcuts, single instance.
- **Proxy**, custom User-Agent, offline mode, safe URL checks, private-network protections, redirect validation, timeout, `KOALA_ALLOW_PRIVATE_HTTP`.
- **Portable layout:** data and user settings live next to the app, not in the registry or system folders.

---

## Requirements

- **Windows** (autostart, tray, shortcuts, DPAPI, PowerShell shortcut creation).
- **Python 3.12+** for source and shared-library builds; development and testing use the current environment.
- Internet access for installing Python packages and checking online sources. **Offline mode** is available at runtime.
- Qt WebEngine, Qt Multimedia, print support.

Python packages are pinned in [`requirements.lock.txt`](requirements.lock.txt). The minimal direct list is [`requirements.txt`](requirements.txt).

---

## Quick start

```bat
git clone https://github.com/MrMyth/Koala-News.git
cd Koala-News
setup.bat
start.bat
```

`setup.bat` creates `.venv`, installs and upgrades `pip`, and installs dependencies from `requirements.lock.txt`.

### Run from source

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
backups/   Database, settings, reset, and OPML backups
cache/     Images, web cache, temporary cache
data/      SQLite database
icons/     Generated or copied application icons
logs/      Application logs
settings/  User configuration
sounds/    Available notification sounds
tests/     Regression tests
```

The app recreates `data`, `settings`, `cache`, `backups`, `logs`, `sounds`, `icons`. **Do not commit** `.venv`, `build`, `dist`, `data`, `settings`, `backups`, `cache`, `logs`, generated `sounds`, generated `icons`, `__pycache__`, or `*.pyc`.

---

## Building EXE

### Option A — Full portable standalone

```bat
setup.bat
build.bat
```

Output:

```text
dist\Koala News\Koala News.exe
```

`build.bat` uses **PyInstaller**: `--onedir`, `--windowed`, `--noconfirm`, `--clean`, `--name "Koala News"`, `--icon`, `--collect-submodules app`, `--exclude-module tests`, `--exclude-module pytest`. Python, Qt, `PySide6`, `PySide6_WebEngine`, aiohttp, lxml, feedparser, readability, the `app` code, `assets`, and generated runtime folders are bundled. **Copy the whole `dist\Koala News` folder**, not only the `.exe`. No separate Python or shared `.venv` is needed. Portable data is stored next to `Koala News.exe`. `LICENSE`, `THIRD_PARTY_NOTICES.md`, and the `licenses/` folder are also copied into `dist\Koala News`.

### Option B — Tiny launcher and shared libraries

```bat
setup.bat
build_shared.bat
```

Output:

```text
dist\KoalaNewsShared\Koala News.exe
```

A small launcher executable starts:

```text
<venv>\Scripts\pythonw.exe main.py
```

Requirements on the target computer:

- Python 3.12+
- existing **`.venv`** or `KOALA_VENV`, or `KOALA_PYTHON`
- `KOALA_HOME`, `main.py`, `app`, `assets`
- installed dependencies from `requirements.lock.txt`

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

`KOALA_APP_DIR` is an alias. If `KOALA_HOME` is omitted, the launcher searches the current folder, the exe folder, and parent folders for `main.py` and `app`. Errors are logged to `%TEMP%\koala-news-shared-launcher.log`.

Sources:

```text
build_shared.bat
packaging/build_shared.ps1
packaging/SharedLauncher.cs
```

---

## Settings

Settings are stored in `settings/config.json`. User data and preferences are intentionally kept out of version control.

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

Settings can be exported, imported, reset, and previewed. **Machine-local** keys `browser`, `window_geometry`, `articles_splitter_state`, `autostart`, `offline_mode`, `proxy_enabled`, `proxy_url`, `proxy_username`, `proxy_password`, `custom_user_agent` are not exported in portable settings.

---

## Data and backups

- **OPML** exports actual feed subscriptions, not all database content.
- **Database backup** uses SQLite backup, validation, safety copies, restore, `reset_db`, `reset_all`.
- **Scheduled OPML backups** are independent from scheduled database backups.
- **Source passwords.** Feed passwords are stored locally. On Windows, `app.core.secrets` protects them with DPAPI (`dpapi:`). When moving credentials to another Windows account or another computer, re-enter the passwords. The proxy password is machine-local and is not exported with portable settings.
- **Safe filesystem handling.** `_safe_directory`, `_safe_url`, `valid_http_url`, `safe_image_url`, no symlinks or hardlinks where required, backup size and time limits, `_quote_ident`, with no execution of external instructions.

---

## Development

```powershell
python -m compileall -q app tests main.py
python -m unittest discover -s tests -t .
```

The current regression suite includes hundreds of tests covering settings transfer and reset, the `i18n` key audit, source and article columns, the main window, repository, FTS, backups, OPML, schema, RuTube, article parser, HTML sanitization, and `test_opml_backup`.

**Project structure**

```text
app/core/           Settings, i18n, paths, secrets, typography, safe helpers
app/database/       SQLite schema, repository, DB helpers
app/parsers/        Feed, platform, and article parsers, OPML
app/services/       HTTP, refresh, backup, OPML, images, cache, workers
app/ui/             MainWindow, settings, dialogs, theme, viewer, components
app/notifications/  Sounds, toast, notifications
licenses/           Third-party license texts and notices
packaging/          Shared launcher packaging
tests/              Regression tests
assets/             Bundled icons and sounds
```

**Localization (`i18n`).** Flat keys; `RU`, `EN`, `tr`, `error_text`, `_ERROR_KEYS`, `_MISSING_KEYS`. Add matching RU and EN entries, `tr(...)`, `objectName`, and tests.

**Styles.** `app.ui.theme.build_stylesheet`; no per-widget `setStyleSheet`; global QSS only.

---

## Git and clean GitHub export

Run:

```bat
prepare_github.bat
```

The script creates:

```text
export\<current folder name>\
```

Example for a folder named `Koala News`:

```text
export\Koala News\
```

The output contains only source code and bundled resources:

```text
app/                
assets/             (including `assets/sounds/sound1.wav` … `sound9.wav`)
tests/              
packaging/          
licenses/           (third-party license texts and notices)
main.py
README.md
LICENSE
THIRD_PARTY_NOTICES.md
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

`.venv`, `.git`, `__pycache__`, `*.pyc`, `build`, `dist`, `data`, `settings`, `cache`, `backups`, `logs`, generated root `sounds` and `icons`, secrets, and user data are not copied. An existing output is not overwritten; delete `export\<current folder name>` manually if you want to regenerate it.

Inside the generated folder:

```bat
git init
git add .
git commit -m "Koala News"
```

`.gitignore`. Keep `assets`, `app`, `tests`, `main.py`, `README.md`, `LICENSE`, `THIRD_PARTY_NOTICES.md`, `licenses/`, `pyproject.toml`, `requirements*.txt`, launcher packaging, and `.bat` files in the repository.
**Do not commit** `.venv`, `__pycache__`, `build`, `dist`, `settings`, `data`, `cache`, `backups`, `logs`, `sounds`, `icons`, generated `.opml`, generated `.db`, `.exe`, secrets, API keys, or tokens.

**Need real source backups?** Scheduled `.opml` backups belong in `backups/`, not in Git.

---

## License

Koala News source code is released under the **MIT License** — see [`LICENSE`](LICENSE).

Third-party components (PySide6/Qt, Python, aiohttp, lxml, feedparser, readability-lxml, and others) are distributed under their own licenses. See [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) and the [`licenses/`](licenses/) folder for the list, notices, and full license texts.
