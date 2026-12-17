# Third-Party Notices

Koala News is licensed under the MIT License (see [`LICENSE`](LICENSE)).

This file lists the third-party components included in Koala News source distributions,
runtime environments, and executable builds, together with their licenses and copyright
notices. Full license texts are in the [`licenses/`](licenses/) folder.

## Runtime components

| Component | Version | License | Copyright / notes |
| --- | --- | --- | --- |
| Qt for Python: `PySide6`, `PySide6_Essentials`, `PySide6_Addons`, `PySide6_WebEngine`, `PySide6_Pdf`, `shiboken6` | 6.12.0 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only; used under LGPL-3.0 | Copyright (c) The Qt Company Ltd. and contributors. Qt WebEngine includes Chromium and other third-party components under their own licenses; see <https://doc.qt.io/qt-6/licenses-used-in-qt.html>. Qt/PySide6 source code: <https://code.qt.io/cgit/pyside/pyside-setup.git/>. See `LGPL-3.0.txt` and `GPL-3.0.txt`. |
| Python runtime and standard library | 3.12+ (version bundled by PyInstaller) | PSF-2.0 | Copyright (c) Python Software Foundation and contributors. See `PSF-2.0.txt`. |
| `feedparser` | 6.0.14 | BSD-2-Clause | Copyright (C) 2010-2025 Kurt McKee; Copyright (C) 2002-2008 Mark Pilgrim. See `BSD-2-Clause.txt`. |
| `feedparser-sgmllib` | 2.1.0 | PSF-2.0 | See `PSF-2.0.txt`. |
| `aiohttp` | 3.14.5 | Apache-2.0 AND MIT | Copyright aio-libs contributors. Includes `llhttp`, Copyright (c) 2018 Fedor Indutny, under MIT. See `Apache-2.0.txt` and `MIT.txt`. |
| `aiohappyeyeballs` | 2.7.1 | PSF-2.0 | Copyright J. Nick Koston and contributors. See `PSF-2.0.txt`. |
| `aiosignal` | 1.4.0 | Apache-2.0 | Copyright aio-libs contributors. See `Apache-2.0.txt`. |
| `attrs` | 26.1.0 | MIT | Copyright (c) 2015 Hynek Schlawack and the attrs contributors. See `MIT.txt`. |
| `chardet` | 5.2.0 | LGPL-2.1-or-later | Copyright Mark Pilgrim and contributors. See `LGPL-2.1.txt`. |
| `cssselect` | 1.3.0 | BSD-3-Clause | Copyright (c) 2007-2012 Ian Bicking and contributors. See `BSD-3-Clause.txt`. |
| `frozenlist` | 1.8.0 | Apache-2.0 | Copyright aio-libs contributors. See `Apache-2.0.txt`. |
| `idna` | 3.20 | BSD-3-Clause | Copyright (c) 2013-2026 Kim Davies and contributors. See `BSD-3-Clause.txt`. |
| `lxml` | 6.1.3 | BSD-3-Clause | Copyright (c) 2004 Infrae and contributors. Binary wheels bundle zlib, iconv, libxml2, libxslt, and libexslt under their own licenses; see `lxml-LICENSES.txt` and `BSD-3-Clause.txt`. |
| `lxml_html_clean` | 0.4.6 | BSD-3-Clause | Copyright (c) 2004 Infrae. See `BSD-3-Clause.txt`. |
| `multidict` | 7.2.1 | Apache-2.0 | Copyright aio-libs contributors. See `Apache-2.0.txt`. |
| `propcache` | 0.5.4 | Apache-2.0 | Copyright 2016-2021 Andrew Svetlov and aio-libs team. See `Apache-2.0.txt` and the NOTICE text below. |
| `readability-lxml` | 0.9 | Apache-2.0 | Copyright Yuri Baburov and contributors. See `Apache-2.0.txt` and the NOTICE text below. |
| `yarl` | 1.25.1 | Apache-2.0 | Copyright 2016-2021 Andrew Svetlov and aio-libs team. See `Apache-2.0.txt` and the NOTICE text below. |

## Build-time tools

| Component | Version | License | Copyright / notes |
| --- | --- | --- | --- |
| PyInstaller | 6.22.3 | GPL-2.0-or-later with Bootloader Exception; runtime hooks under Apache-2.0; isolated submodule under MIT | Copyright (c) PyInstaller Development Team, Giovanni Bajo, and McMillan Enterprises, Inc. The bootloader and runtime components are embedded in executables built with PyInstaller; the Bootloader Exception permits distributing those executables under other licenses. Full terms: `PyInstaller.txt`. |

Other packages pinned in `requirements.lock.txt` (for example `altgraph`, `packaging`,
`pefile`, `pyinstaller-hooks-contrib`, and `pywin32-ctypes`) are used only as build-time
tools and are not part of the Koala News runtime.

## Apache NOTICE texts

### propcache and yarl

```text
   Copyright 2016-2021, Andrew Svetlov and aio-libs team

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.
```

### readability-lxml

```text
python-readability includes test fixtures derived from Mozilla Readability.

Readability
Copyright (c) 2010 Arc90 Inc
Copyright (c) 2010-2026 Mozilla and Contributors

Mozilla Readability is licensed under the Apache License, Version 2.0.
The imported fixture provenance and upstream commit are recorded in each
pages/*/metadata.json file.

python-readability also includes a fixed sample from dragnet_data.

dragnet_data

The imported Dragnet data is licensed under CC BY 4.0. The full license is
included at pages/dragnet/LICENSE. Fixture provenance and the pinned upstream
commit are recorded in each pages/dragnet/*/metadata.json file. Gold text was
wrapped in HTML paragraphs for the benchmark; source page HTML is unchanged.

python-readability also includes primary saved HTML pages from
jcharum/lxml-readability commit cec2d35c55cc8b94f0f6ff582cf700dab377af8a.
The upstream README declares that project under Apache License 2.0. Provenance
and the generated-baseline method are recorded in pages/jcharum/*/regression.json.
```

## License texts

- [`licenses/MIT.txt`](licenses/MIT.txt)
- [`licenses/BSD-2-Clause.txt`](licenses/BSD-2-Clause.txt)
- [`licenses/BSD-3-Clause.txt`](licenses/BSD-3-Clause.txt)
- [`licenses/Apache-2.0.txt`](licenses/Apache-2.0.txt)
- [`licenses/PSF-2.0.txt`](licenses/PSF-2.0.txt)
- [`licenses/LGPL-2.1.txt`](licenses/LGPL-2.1.txt)
- [`licenses/LGPL-3.0.txt`](licenses/LGPL-3.0.txt)
- [`licenses/GPL-3.0.txt`](licenses/GPL-3.0.txt)
- [`licenses/PyInstaller.txt`](licenses/PyInstaller.txt)
- [`licenses/lxml-LICENSES.txt`](licenses/lxml-LICENSES.txt)
