# Third-Party Open-Source Notices

**FlashCopier** is Copyright (C) 2026 **WagMak** and is distributed under the **GNU General Public License v3.0 (GPL-3.0)** (see [`LICENSE`](LICENSE)).

FlashCopier incorporates or dynamically links with the following open-source software components:

---

## 1. PySide6 / Qt for Python (Qt 6)
- **Usage:** Graphical user interface runtime (`QtCore`, `QtGui`, `QtWidgets`, Windows platform & style plugins), dynamically linked as shared libraries (`.dll` / `.pyd`) in compiled Windows releases.
- **License:** GNU Lesser General Public License v3.0 (**LGPL-3.0-only**).
- **Upstream & Source:** https://code.qt.io/cgit/pyside/pyside-setup.git/ and https://www.qt.io/licensing/
- **LGPLv3 Notice:** End users may replace or relink the dynamically loaded Qt/PySide6 shared libraries in the installation directory with compatible modified versions under the terms of the LGPLv3.

---

## 2. SC2ShellExt (`assets/shell/SC2ShellExt64.dll`, `assets/shell/SC2ShellExt.dll`)
- **Usage:** Optional Windows Explorer right-drag context-menu shell extension communicating over the local `SuperCopier2` named shared-memory IPC protocol implemented independently in `sc2_api_server.py`.
- **Original Authors:** SuperCopier2 Team (GliGli, Yogi, ZeuS) and contributors.
- **License:** GNU General Public License (**GPL-2.0-or-later**).
- **Upstream Source:** SuperCopier 2.2 beta open-source distribution (`SC2ShellExt` Delphi/C++ shell extension module, https://sourceforge.net/projects/supercopier/).

---

## 3. pywin32 (Python for Windows Extensions)
- **Usage:** Win32 API bindings for system tray notifications, clipboard hooks, and Windows Service integration.
- **Author:** Mark Hammond and contributors.
- **License:** Python Software Foundation License v2 (**PSF-2.0**).
- **Upstream:** https://github.com/mhammond/pywin32
