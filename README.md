# FlashCopier 1.1

**Simple yet powerful file copy & move handler for Windows** — by **WagMak**.

**[Download for Windows (x64)](https://github.com/wagdimaktri/FlashCopier/releases/latest)** · **[Live Showcase Website](https://wagdimaktri.github.io/FlashCopier/)** · **[All Releases](https://github.com/wagdimaktri/FlashCopier/releases)**

<div dir="rtl" align="right">

**أداة سريعة وآمنة لإدارة عمليات نسخ الملفات ونقلها على نظام Windows — تطوير WagMak**

</div>

---

## FlashCopier in Pictures

![FlashCopier 1.1 for Windows showing two transfer tabs and a copy queue](docs/assets/overview.png)

[Transfer queue](docs/assets/queue.png) · [Copy options](docs/assets/options.png) · [Appearance](docs/assets/themes.png) · [الواجهة العربية](docs/assets/arabic.png)

---

## Overview

**FlashCopier** replaces slow, unrecoverable Windows Explorer file transfers with a tray-first, high-speed queueable copy and move engine. It intercepts standard `Ctrl+C` / `Ctrl+V` pastes and Explorer right-drag operations seamlessly, keeps multiple simultaneous transfers organized in a single tabbed Copy Window, and protects your data during cross-drive moves and failing-disk rescues.

<div dir="rtl" align="right">

يستبدل **FlashCopier** نافذة النسخ التقليدية في Windows بمحرّك نسخ ونقل سريع، آمن، وقابل للإدارة عبر قوائم الانتظار. يعمل بهدوء في منطقة الإعلام (System Tray) لالتقاط أوامر النسخ واللصق (`Ctrl+C / Ctrl+V`) والسحب بزر الفأرة الأيمن، مع واجهة ثنائية اللغة تدعم **العربية (RTL)** والإنجليزية بالكامل وتبديل فوري للمظهر واللغة دون إعادة تشغيل.

</div>

---

## Key Features in v1.1

- **High-Speed Reusable-Buffer I/O Pipeline**: Tuned 4 MB reusable chunk pipeline (`256 KB` to `16 MB` configurable) eliminating per-file allocation overhead across both tiny-file batches and multi-gigabyte SSD / SMB network transfers, backed by an optional `LocalSystem` Windows Service (`FlashCopierService`) for local volumes and automatic user-session routing for UNC/mapped network shares.
- **Tray-First Workflow & `FlashCopier_config`**:
  - Lives quietly in the Windows system tray (**double-click** the tray icon to toggle **Active** colored / **Disabled** gray).
  - Tray right-click menu features a live **`Active Transfers (N) ▸`** snapshot sub-menu (click any transfer to focus its tab, or `Pause / Resume All` & `Cancel All`), **`New Copy...`**, **`New Move...`**, **`Configuration...`**, **`Help & Privacy`**, **`About`**, and **`Exit`**.
  - Dedicated **`FlashCopier_config`** shortcut opens the singleton Configuration window with instant tab-row **`Active`** and **`Exit App`** controls.
- **Tabbed Multi-Copy & Drag-Then-Browse Waiting Mode**:
  - Simultaneous copies/moves open as tabs inside one compact Copy Window (right-click any tab to separate it into its own window) and show a non-blocking 3-second Finish notification on completion.
  - Launching **`New Copy...`** or **`New Move...`** opens a clean Waiting window — drop files onto it and FlashCopier immediately prompts for the destination folder and starts.
  - Focused 3-tab detail drawer (`Copy list` | `Files log` | `Options`) with `Remove` / `Remove all`, `.scl` copy-list save/load, per-transfer speed limiting, and sequential **`Start paused queues`** FIFO chaining.
- **Data Safety & Failing-Drive Rescue**:
  - **Cross-Drive Move Guard**: Same-drive moves stay instant while cross-drive/network moves confirm before deleting source files (`Cancel`, `Change to Copy`, or `Move`).
  - **Bad HDD/SSD Recovery**: Toggle directly on the Copy Window to switch to 4 KB sector-by-sector retries and zero-fill unreadable blocks so the rest of the file is salvaged. During a Move, the original source file is **never** deleted if bad sectors occurred.
  - **Post-Crash Partial File Resume**: Resumes interrupted large files directly from the exact byte offset already written on disk.
  - **FAT32 & DST Timestamp Sync**: Automatically ignores FAT32 2-second rounding and exact 1-hour Daylight Saving Time shifts on *Overwrite if different*.
  - **Force Unlock & Retry**: Identifies processes locking a file via the Windows Restart Manager API (`rstrtmgr.dll`) while protecting critical OS processes.
- **4 Distinct Architectural Themes + Custom Accent Color**:
  - **`System`** (Windows 11 Fluent 2 monochrome chrome + live Windows accent), **`Classic 3D`** (authentic Win2000 0px 2px 3D bevels), **`Modern rounded`** (deep active topbar & concentric rounded cards), and **`MacOS`** (frosted neutral surfaces, traffic-light dots & capsule pills) — each supporting Follow System, Bright, and Dark modes, custom **Progress Bar Colors**, and a 1-click / custom **Accent Color** picker with automatic text contrast.
- **Zero-Telemetry Privacy & Built-In GitHub Updater**: Zero telemetry, zero analytics, and zero file-data collection. Local IPC runs exclusively over **Windows Named Pipes** (`\\.\pipe\FlashCopierService_IPC` & `\\.\pipe\FlashCopierUI_IPC_<user>`) with zero localhost TCP ports. Includes a built-in GitHub Releases updater under **Configuration → General → Updates** (automatic daily check or 1-click **Check for Updates**).

---

## Project Structure

```text
FlashCopier/
├── main.py              # CLI & desktop entrypoint (--tray, --config, --service, --copy, --move, --paste)
├── config.py            # INI configuration, 4-theme palettes, live Windows accent & auto-contrast helpers
├── engine.py            # Reusable-buffer copy/move engine, Bad HDD/SSD 4 KB recovery, FAT32/DST tolerance
├── win_ipc.py           # Pure-ctypes Windows Named Pipes IPC server & client (LocalSystem ↔ User DACL)
├── service.py           # Optional LocalSystem Windows Service (Named Pipe token-authenticated IPC)
├── ipc_client.py        # RemoteCopyAdapter bridging service transfers to the user-session UI
├── updater.py           # Native WinHTTP GitHub Releases updater (version check & x64 installer download)
├── explorer_hook.py     # Win32 Explorer Ctrl+C / Ctrl+V paste interceptor
├── sc2_api_server.py    # Named shared-memory IPC server for Explorer right-drag shell menu
├── file_unlock.py       # Windows Restart Manager locking-process detector & safe unlocker
├── tray.py              # Win32 Shell_NotifyIcon tray controller & Active Transfers sub-menu
├── qt_main.py           # Background tray/IPC controller & singleton Configuration manager
├── qt_copy.py           # Tabbed Multi-Copy window, 3-tab drawer & drag-then-browse waiting flow
├── qt_dialogs.py        # 4-tab Configuration panel, Collision/Error/Move dialogs, 3s FinishToast & About
├── qt_theme.py          # Multi-soul QSS generator & adaptive native/frameless window shell
├── qt_widgets.py        # Custom HiDPI vector icons, theme-matched progress bars & hover menus
├── i18n.py              # Live localization strings (English & العربية RTL)
├── help.html            # Bundled offline Help, Options & Privacy reference
├── build_nuitka.ps1     # Single-binary Nuitka standalone + Inno Setup 6 build script
├── installer.iss        # Inno Setup 6 LZMA2/ultra64 installer with zero-error locked-DLL rotation
└── tests/
    └── test_engine.py   # Automated unit test suite (engine, IPC, recovery, resume, WCAG contrast)
```

---

## Running from Source

**Requirements:** Windows 10 or Windows 11 (x64) and Python 3.11+.

```powershell
pip install -r requirements.txt

# Start background tray agent & open Configuration
python main.py --config

# Or start silently in the Windows system tray
python main.py --tray
```

### Running the Unit Test Suite

```powershell
python -m unittest discover -s tests -v
```

---

## Building the Native Windows Installer

Compiling `dist\FlashCopier_1.1_Windows_x64_Setup.exe` requires [Inno Setup 6](https://jrsoftware.org/isinfo.php) (`winget install JRSoftware.InnoSetup`) and a C compiler for Nuitka (MinGW64 / MSVC — Nuitka downloads MinGW64 automatically if needed):

```powershell
powershell -ExecutionPolicy Bypass -File .\build_nuitka.ps1
```

This produces the standalone native `FlashCopier.exe` and compiles **`dist\FlashCopier_1.1_Windows_x64_Setup.exe`** (~18 MB LZMA2/ultra64 solid installer).

---

## License & Third-Party Notices

- **FlashCopier** is free and open-source software released by **WagMak** under the **GNU General Public License v3.0 (GPL-3.0)** — see [`LICENSE`](LICENSE).
- Third-party component licenses (**PySide6 / Qt 6** under LGPLv3, **SC2ShellExt** under GPLv2-or-later, and **pywin32** under PSF-2.0) are documented in [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md).
