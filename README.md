# FlashCopier 1.2

**Simple yet powerful file copy & move handler for Windows** — by **WagMak**.

**[Download Latest (Windows x64)](https://github.com/wagdimaktri/FlashCopier/releases/latest)** · **[Live Showcase Website](https://wagdimaktri.github.io/FlashCopier/)** · **[All Releases (v1.2 & v1.1)](https://github.com/wagdimaktri/FlashCopier/releases)**

<div dir="rtl" align="right">

**أداة سريعة وآمنة لإدارة عمليات نسخ الملفات ونقلها على نظام Windows — تطوير WagMak**

</div>

---

## FlashCopier in Pictures

![FlashCopier 1.2 Windows Copy theme with live throughput graph and extended controls](docs/assets/win_copy_theme.png)

[Windows Copy graph](docs/assets/win_copy_details.png) · [File conflicts](docs/assets/win_copy_collision.png) · [FTP / FTPS transfer](docs/assets/ftp_copy.png) · [5 Themes & Appearance](docs/assets/themes_v12.png) · [Dark transfer queue](docs/assets/queue.png) · [الواجهة العربية](docs/assets/arabic.png)

---

## What's New in 1.2

Includes all features from v1.1, plus:

- **Stability Fixes**: Hardened single-instance enforcement (no duplicate tray/background processes), improved Explorer clipboard/paste reliability, automatic taskbar & sleep/wake recovery, and graceful local transfer fallback.
- **New Theme — Windows Copy**: Native Windows-like copy window with a live throughput speed graph (freezes cleanly on pause), one-click **Extended options**, and a Windows-style file conflict dialog.
- **FTP / FTPS File Transfers**: Download (`FTP → Local`), upload (`Local → FTP`), or transfer directly between servers (`FTP → FTP`) with Explicit TLS and encrypted saved profiles.
- **UI & Theme Polish**: Theme-accurate Apple, Windows 11, and Classic 3D toggles across the app, always-on theme-matched colored status indicators, `Always on top` off by default, and **Check for Updates** right inside **About**.

---

## Overview

**FlashCopier** replaces the standard Windows file copy dialog with a fast, reliable, queueable copy and move manager. It runs quietly in the system tray, seamlessly handles Explorer `Ctrl+C` / `Ctrl+V` and right-drag transfers, keeps simultaneous jobs organized in one tabbed window, and includes built-in FTP/FTPS transfers and drive-safety protections.

<div dir="rtl" align="right">

يستبدل **FlashCopier** نافذة النسخ التقليدية في Windows بمحرّك نسخ ونقل سريع وآمن وقابل للإدارة عبر قوائم الانتظار. يعمل بهدوء في منطقة الإعلام (System Tray) لالتقاط أوامر النسخ واللصق (`Ctrl+C / Ctrl+V`) والسحب بزر الفأرة الأيمن، مع دعم نقل الملفات عبر **FTP / FTPS** وواجهة ثنائية اللغة تدعم **العربية (RTL)** والإنجليزية بالكامل.

</div>

---

## Highlights

- **Fast & Reliable Transfers**: High-speed local, external drive, and network file transfers with an optional background Windows service.
- **Tabbed Multi-Copy & Queue Control**: Run multiple transfers in one compact window, detach tabs anytime, pause/resume, reorder or edit pending items, cap transfer speed, and chain paused queues automatically.
- **Data Safety & Drive Recovery**:
  - Confirms cross-drive and network moves before deleting source files.
  - Resumes interrupted large transfers and skips false FAT32/DST timestamp conflicts.
  - Bad HDD/SSD recovery mode salvages readable data from failing drives without ever deleting Move originals when errors occur.
  - Detects and helps unlock busy files locked by user applications.
- **Built-In FTP / FTPS Transfers**: Download (`FTP → Local`), upload (`Local → FTP`), or transfer directly between servers (`FTP → FTP`) from the tray menu, with Explicit TLS (FTPS) and encrypted saved server presets.
- **5 Visual Themes + Custom Accent**: Switch live between **System**, **Windows Copy** (native Windows-like copy window with live speed graph), **Classic 3D**, **Modern rounded**, and **MacOS** in Light, Dark, or Follow System mode, plus custom progress bar and accent colors.
- **Bilingual UI & Built-In Updates**: Live switching between **English** and **Arabic (RTL)**, plus automatic or manual GitHub release updates — with **zero telemetry or tracking**.

---

## Running from Source

**Requirements:** Windows 10 or Windows 11 (x64) and Python 3.11+.

```powershell
pip install -r requirements.txt

# Open Configuration and start in the system tray
python main.py --config

# Start directly in the system tray
python main.py --tray
```

### Unit Tests

```powershell
python -m unittest discover -s tests -v
```

### Building the Windows Installer

Requires [Inno Setup 6](https://jrsoftware.org/isinfo.php) and a C compiler for Nuitka:

```powershell
powershell -ExecutionPolicy Bypass -File .\build_nuitka.ps1
```

---

## License & Third-Party Notices

- **FlashCopier** is free and open-source software released by **WagMak** under the **GNU General Public License v3.0 (GPL-3.0)** — see [`LICENSE`](LICENSE).
- Third-party component licenses (**PySide6 / Qt 6**, **SC2ShellExt**, and **pywin32**) are listed in [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md).
