"""FlashCopier 1.1 — Queueable File Copy & Move Manager (PySide6 Entrypoint)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FlashCopier 1.1 — High-Speed Queueable File Copy & Move Manager")
    parser.add_argument("--copy", nargs="+", help="Source files/folders to copy")
    parser.add_argument("--move", nargs="+", help="Source files/folders to move")
    parser.add_argument("--paste", help="Paste clipboard files into this destination folder")
    parser.add_argument("--dest", help="Destination directory")
    parser.add_argument("--config", action="store_true", help="Open configuration dialog")
    parser.add_argument("--tray", action="store_true", help="Start minimized to system tray")
    parser.add_argument("--service", action="store_true", help="Run as Windows Service")
    parser.add_argument("--run-elevated", help="Run a saved .scl task elevated and exit on close")
    parser.add_argument("--elevated-hub", action="store_true", help="Start FlashCopier Configuration elevated")
    parser.add_argument("--restart-app", action="store_true", help="Restart FlashCopier after theme/language change")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    if args.service:
        from service import run_win32_service

        return run_win32_service()

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication

    from config import APP_NAME, AppConfig
    from qt_main import MainWindow, send_to_existing_instance
    from qt_theme import get_app_icon

    if args.run_elevated:
        import json
        from qt_copy import CopyWindow

        scl_path = Path(args.run_elevated)
        data = json.loads(scl_path.read_text(encoding="utf-8"))
        try:
            scl_path.unlink(missing_ok=True)
        except OSError:
            pass

        qapp = QApplication(sys.argv)
        qapp.setApplicationName(APP_NAME)
        qapp.setQuitOnLastWindowClosed(True)
        qapp.setWindowIcon(get_app_icon())
        cfg = AppConfig.load()
        if cfg.language == "العربية":
            qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft)

        mode = data.get("mode", "copy")
        dest_dir = Path(data.get("dest_dir", "."))
        raw_items = data.get("items", [])
        pending_items = [it for it in raw_items if it.get("status", "pending") in ("pending", "copying", "error")]
        sources = [Path(it["source"]) for it in (pending_items or raw_items) if it.get("source") and not it.get("is_dir", False)]
        if not sources:
            sources = [Path(it["source"]) for it in (pending_items or raw_items) if it.get("source")]
        if not sources:
            return 0
        cw = CopyWindow(mode, sources, dest_dir, cfg, on_close_callback=lambda _w: qapp.quit())
        cw.show()
        return qapp.exec()

    if args.elevated_hub or args.restart_app:
        import time

        # Wait briefly for previous instance to release UI IPC port
        time.sleep(0.5)
    else:
        if args.paste:
            if send_to_existing_instance({"cmd": "paste", "dest": args.paste}):
                return 0
        elif args.copy:
            if send_to_existing_instance({"cmd": "task", "mode": "copy", "sources": args.copy, "dest": args.dest}):
                return 0
        elif args.move:
            if send_to_existing_instance({"cmd": "task", "mode": "move", "sources": args.move, "dest": args.dest}):
                return 0
        elif args.config:
            if send_to_existing_instance({"cmd": "config"}):
                return 0
        elif not args.tray:
            if send_to_existing_instance({"cmd": "show"}):
                return 0

    qapp = QApplication(sys.argv)
    qapp.setApplicationName(APP_NAME)
    qapp.setQuitOnLastWindowClosed(False)
    qapp.setWindowIcon(get_app_icon())

    cfg = AppConfig.load()
    if cfg.language == "العربية":
        qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft)

    win = MainWindow(cfg, start_in_tray=True)

    if args.paste:
        QTimer.singleShot(100, lambda: win.paste_from_clipboard(Path(args.paste)))
    elif args.copy:
        QTimer.singleShot(
            100,
            lambda: win.launch_cli_task("copy", [Path(p) for p in args.copy], Path(args.dest) if args.dest else None),
        )
    elif args.move:
        QTimer.singleShot(
            100,
            lambda: win.launch_cli_task("move", [Path(p) for p in args.move], Path(args.dest) if args.dest else None),
        )
    elif args.config or not args.tray:
        QTimer.singleShot(80, win._open_config)

    return qapp.exec()


if __name__ == "__main__":
    raise SystemExit(main())
