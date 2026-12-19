"""Unit and integration tests for WagMakCopier 22."""

from __future__ import annotations

import ctypes
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import (
    AppConfig,
    format_rename_pattern,
    kbps_to_speed_step,
    resolve_unique_rename,
    speed_step_to_kbps,
)
from engine import CollisionDecision, CopyEngine, format_bytes
from explorer_hook import _url_to_path, get_process_name_by_hwnd
from ipc_client import RemoteCopyAdapter, ServiceClient
from sc2_api_server import SC2ApiServer, get_win_username
from service import ServiceCore


class TestConfigAndRename(unittest.TestCase):
    def test_config_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ini = Path(tmp) / "test.ini"
            cfg = AppConfig(
                language="Français",
                speed_limit_enabled=True,
                speed_limit_kbps=2048,
                progress_fg_color1="#112233",
                progress_fg_color2="#445566",
                size_unit="mb",
                handled_processes=["explorer.exe", "totalcmd.exe"],
            )
            cfg.save(ini)
            loaded = AppConfig.load(ini)
            self.assertEqual(loaded.language, "Français")
            self.assertTrue(loaded.speed_limit_enabled)
            self.assertEqual(loaded.speed_limit_kbps, 2048)
            self.assertEqual(loaded.progress_fg_color1, "#112233")
            self.assertEqual(loaded.progress_fg_color2, "#445566")
            self.assertEqual(loaded.size_unit, "mb")
            self.assertEqual(loaded.handled_processes, ["explorer.exe", "totalcmd.exe"])

    def test_speed_steps_and_units(self) -> None:
        step = kbps_to_speed_step(5120)
        self.assertEqual(speed_step_to_kbps(step), 5120)
        self.assertIn("MB", format_bytes(2 * 1024 * 1024, "mb"))
        self.assertIn("KB", format_bytes(4096, "kb"))

    def test_rename_patterns(self) -> None:
        self.assertEqual(format_rename_pattern("<name> (<#>).<ext>", "report.pdf", 3), "report (3).pdf")
        self.assertEqual(format_rename_pattern("<name>_<###>.<ext>", "data.bin", 7), "data_007.bin")
        self.assertEqual(format_rename_pattern("copy_<full>", "notes.txt", 1), "copy_notes.txt")
        self.assertEqual(format_rename_pattern("<name>_<#> .<ext>", "README", 2), "README_2 ")

    def test_resolve_unique_rename(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "file (1).txt").write_text("a", encoding="utf-8")
            (d / "file (2).txt").write_text("b", encoding="utf-8")
            out = resolve_unique_rename(d, "file.txt", "<name> (<#>).<ext>")
            self.assertEqual(out.name, "file (3).txt")


class TestCopyEngine(unittest.TestCase):
    def test_recursive_copy_and_scl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src_dir"
            (src / "sub").mkdir(parents=True)
            (src / "a.txt").write_text("hello", encoding="utf-8")
            (src / "sub" / "b.txt").write_text("world!", encoding="utf-8")
            dest = root / "dest_dir"

            cfg = AppConfig(fast_free_space_check=False)
            eng = CopyEngine("copy", [src], dest, cfg)
            eng.start()
            eng.wait(timeout=10)

            self.assertEqual(eng.stats.state, "done")
            self.assertEqual((dest / "src_dir" / "a.txt").read_text(encoding="utf-8"), "hello")
            self.assertEqual((dest / "src_dir" / "sub" / "b.txt").read_text(encoding="utf-8"), "world!")

            scl = root / "queue.scl"
            eng.save_scl(scl)
            eng2 = CopyEngine("copy", [], dest, cfg)
            count = eng2.load_scl(scl)
            self.assertEqual(count, 2)

    def test_move_cleans_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "move_src"
            src.mkdir()
            (src / "item.bin").write_bytes(b"1234567890")
            dest = root / "move_dst"

            cfg = AppConfig(fast_free_space_check=False)
            eng = CopyEngine("move", [src], dest, cfg)
            eng.start()
            eng.wait(timeout=10)

            self.assertEqual(eng.stats.state, "done")
            self.assertFalse(src.exists())
            self.assertEqual((dest / "move_src" / "item.bin").read_bytes(), b"1234567890")

    def test_collision_policies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "s.txt"
            src.write_text("NEW_CONTENT", encoding="utf-8")
            dest_dir = root / "out"
            dest_dir.mkdir()
            dst = dest_dir / "s.txt"
            dst.write_text("OLD", encoding="utf-8")

            cfg = AppConfig(fast_free_space_check=False, default_collision_policy="skip")
            eng = CopyEngine("copy", [src], dest_dir, cfg)
            eng.start()
            eng.wait(timeout=10)
            self.assertEqual(dst.read_text(encoding="utf-8"), "OLD")

            cfg2 = AppConfig(fast_free_space_check=False, default_collision_policy="rename_new")
            eng2 = CopyEngine("copy", [src], dest_dir, cfg2)
            eng2.start()
            eng2.wait(timeout=10)
            self.assertEqual((dest_dir / "s (1).txt").read_text(encoding="utf-8"), "NEW_CONTENT")

            cfg3 = AppConfig(fast_free_space_check=False, default_collision_policy="overwrite")
            eng3 = CopyEngine("copy", [src], dest_dir, cfg3)
            eng3.start()
            eng3.wait(timeout=10)
            self.assertEqual(dst.read_text(encoding="utf-8"), "NEW_CONTENT")

    def test_resume_partial_transfer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "big.bin"
            payload = b"ABCDEFGHIJKLMNOPQRSTUVWXYZ" * 100
            src.write_bytes(payload)

            dest_dir = root / "out"
            dest_dir.mkdir()
            dst = dest_dir / "big.bin"
            dst.write_bytes(payload[:500])

            cfg = AppConfig(
                fast_free_space_check=False,
                default_collision_policy="resume",
                resume_no_age_verification=True,
                copy_buffer_size=4096,
            )
            eng = CopyEngine("copy", [src], dest_dir, cfg)
            eng.start()
            eng.wait(timeout=10)
            self.assertEqual(eng.stats.state, "done")
            self.assertEqual(dst.read_bytes(), payload)

    def test_queue_reorder_and_sort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = []
            for name, sz in [("c.txt", 30), ("a.txt", 10), ("b.bin", 20)]:
                p = root / name
                p.write_bytes(b"x" * sz)
                files.append(p)
            eng = CopyEngine("copy", [], root / "dst", AppConfig())
            eng.add_paths(files)
            eng.sort_pending("size")
            self.assertEqual([i.source.name for i in eng.items], ["a.txt", "b.bin", "c.txt"])
            eng.move_indices([2], "top")
            self.assertEqual([i.source.name for i in eng.items], ["c.txt", "a.txt", "b.bin"])
            eng.remove_indices([1])
            self.assertEqual([i.source.name for i in eng.items], ["c.txt", "b.bin"])


class TestServiceIPCAndHooks(unittest.TestCase):
    def test_service_ipc_copy_and_collision(self) -> None:
        pipe_name = rf"\\.\pipe\FlashCopierTest_{os.getpid()}"
        core = ServiceCore(pipe_name=pipe_name)
        core.start()
        try:
            client = ServiceClient(pipe_name=pipe_name)
            self.assertTrue(client.is_available())

            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                src = root / "hello.txt"
                src.write_text("FROM_SERVICE", encoding="utf-8")
                dst_dir = root / "out"
                dst_dir.mkdir()
                (dst_dir / "hello.txt").write_text("OLD", encoding="utf-8")

                cfg = AppConfig(fast_free_space_check=False, default_collision_policy="ask", ui_update_interval_ms=50)
                prompted = []

                def on_col(item, dst):
                    prompted.append(str(dst))
                    return CollisionDecision(action="overwrite")

                adapter = RemoteCopyAdapter(
                    client=client,
                    mode="copy",
                    sources=[src],
                    dest_dir=dst_dir,
                    config=cfg,
                    on_collision=on_col,
                )
                adapter.start()
                deadline = time.monotonic() + 10.0
                while not adapter.is_finished and time.monotonic() < deadline:
                    time.sleep(0.05)

                self.assertEqual(adapter.stats.state, "done")
                self.assertEqual(len(prompted), 1)
                self.assertEqual((dst_dir / "hello.txt").read_text(encoding="utf-8"), "FROM_SERVICE")
        finally:
            core.stop()

    def test_win32_tray_menu_items_populated(self) -> None:
        if os.name != "nt":
            return
        import win32con
        import win32gui

        hmenu = win32gui.CreatePopupMenu()
        try:
            win32gui.AppendMenu(hmenu, win32con.MF_STRING | win32con.MF_CHECKED, 1001, "Active (Capture Ctrl+C / Ctrl+V)")
            win32gui.AppendMenu(hmenu, win32con.MF_STRING, 1002, "New Copy...")
            win32gui.AppendMenu(hmenu, win32con.MF_STRING, 1008, "Exit")
            self.assertEqual(win32gui.GetMenuItemCount(hmenu), 3)

            user32 = ctypes.windll.user32
            user32.GetMenuStringW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint]
            user32.GetMenuStringW.restype = ctypes.c_int
            buf = ctypes.create_unicode_buffer(128)
            user32.GetMenuStringW(hmenu, 0, buf, 128, win32con.MF_BYPOSITION)
            self.assertEqual(buf.value, "Active (Capture Ctrl+C / Ctrl+V)")
        finally:
            win32gui.DestroyMenu(hmenu)

    def test_url_to_path_and_proc_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            url = "file:///" + tmp.replace("\\", "/")
            resolved = _url_to_path(url)
            self.assertEqual(resolved, Path(tmp))
        self.assertEqual(get_process_name_by_hwnd(0), "")

    def test_sc2_api_drag_drop_protocol(self) -> None:
        if os.name != "nt":
            return
        import struct
        from ctypes import wintypes

        executed = []
        prefix = f"SuperCopier2 API Test {os.getpid()}"
        srv = SC2ApiServer(
            is_active_fn=lambda: True,
            on_execute_list=lambda mode, srcs, dst: executed.append((mode, [str(s) for s in srcs], str(dst))),
            prefix=prefix,
        )
        self.assertTrue(srv.start())
        try:
            k32 = ctypes.windll.kernel32
            user = get_win_username()
            h_mtx = k32.OpenMutexW(0x1F0001, False, f"{prefix} Mutex {user}")
            h_map = k32.OpenFileMappingW(0x000F001F, False, f"{prefix} FileMapping {user}")
            h_cli = k32.OpenEventW(0x1F0003, False, f"{prefix} ClientEvent {user}")
            h_api = k32.OpenEventW(0x1F0003, False, f"{prefix} APIEvent {user}")
            self.assertTrue(h_mtx and h_map and h_cli and h_api)

            k32.MapViewOfFile.restype = ctypes.c_void_p
            view = k32.MapViewOfFile(h_map, 0x000F001F, 0, 0, 0x20000)

            def rpc(payload: bytes) -> bytes:
                k32.WaitForSingleObject(h_mtx, 2000)
                ctypes.memmove(view, payload, len(payload))
                k32.SetEvent(h_cli)
                self.assertEqual(k32.WaitForSingleObject(h_api, 2000), 0)
                out = (ctypes.c_char * 512).from_address(view).raw
                # End transaction (cmd=2)
                ctypes.memmove(view, struct.pack("<I", 2), 4)
                k32.SetEvent(h_cli)
                self.assertEqual(k32.WaitForSingleObject(h_api, 2000), 0)
                k32.ReleaseMutex(h_mtx)
                return out

            # 1. IsActivated (cmd=20)
            r = rpc(struct.pack("<I", 20))
            self.assertEqual(struct.unpack_from("<I", r, 0)[0], 1)

            # 2. GetString (cmd=5, id=51)
            r = rpc(struct.pack("<II", 5, 51))
            slen = struct.unpack_from("<I", r, 0)[0]
            self.assertEqual(r[4 : 4 + slen * 2].decode("utf-16-le"), "Copy here with FlashCopier")

            # 3. CreateCopyList (cmd=10) & ExecuteCopyList (cmd=21, op=2 -> Copy!)
            r = rpc(struct.pack("<I", 10))
            lid = struct.unpack_from("<I", r, 0)[0]
            self.assertGreater(lid, 0)
            src_str = r"C:\Temp\demo.txt"
            rpc(struct.pack("<II", 11, lid) + struct.pack("<I", len(src_str)) + src_str.encode("utf-16-le"))
            dst_str = r"D:\Target"
            rpc(struct.pack("<III", 21, lid, 2) + struct.pack("<I", len(dst_str)) + dst_str.encode("utf-16-le"))

            # 4. CreateCopyList (cmd=10) & ExecuteCopyList (cmd=21, op=1 -> Move!)
            r2 = rpc(struct.pack("<I", 10))
            lid2 = struct.unpack_from("<I", r2, 0)[0]
            rpc(struct.pack("<II", 11, lid2) + struct.pack("<I", len(src_str)) + src_str.encode("utf-16-le"))
            rpc(struct.pack("<III", 21, lid2, 1) + struct.pack("<I", len(dst_str)) + dst_str.encode("utf-16-le"))

            self.assertEqual(
                executed,
                [
                    ("copy", [r"C:\Temp\demo.txt"], r"D:\Target"),
                    ("move", [r"C:\Temp\demo.txt"], r"D:\Target"),
                ],
            )

            k32.UnmapViewOfFile(view)
            for h in (h_api, h_cli, h_map, h_mtx):
                k32.CloseHandle(h)
        finally:
            srv.stop()

    def test_same_folder_copy_and_move_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "note.txt"
            src.write_text("KEEP_ME_SAFE", encoding="utf-8")

            cfg = AppConfig(fast_free_space_check=False)
            eng_cp = CopyEngine("copy", [src], root, cfg)
            eng_cp.start()
            eng_cp.wait(timeout=10)
            self.assertEqual(src.read_text(encoding="utf-8"), "KEEP_ME_SAFE")
            self.assertEqual((root / "note (1).txt").read_text(encoding="utf-8"), "KEEP_ME_SAFE")

            eng_mv = CopyEngine("move", [src], root, cfg)
            eng_mv.start()
            eng_mv.wait(timeout=10)
            self.assertEqual(src.read_text(encoding="utf-8"), "KEEP_ME_SAFE")

    def test_always_overwrite_and_overwrite_if_different_ask_only_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            dst = root / "dst"
            src.mkdir()
            dst.mkdir()

            for i in range(3):
                (src / f"f{i}.txt").write_text(f"new-{i}", encoding="utf-8")
                (dst / f"f{i}.txt").write_text(f"old-{i}-diff", encoding="utf-8")

            prompts: list[str] = []

            def on_col_always_ow(item, dest_p):
                prompts.append(item.source.name)
                return CollisionDecision(action="overwrite", always=True)

            cfg = AppConfig(fast_free_space_check=False, default_collision_policy="ask")
            eng1 = CopyEngine("copy", [src / f"f{i}.txt" for i in range(3)], dst, cfg, on_collision=on_col_always_ow)
            eng1.start()
            eng1.wait(timeout=10)
            self.assertEqual(len(prompts), 1)
            for i in range(3):
                self.assertEqual((dst / f"f{i}.txt").read_text(encoding="utf-8"), f"new-{i}")

            # Reset destinations: f0 different, f1 identical (size & mtime), f2 different
            prompts.clear()
            for i in range(3):
                s_file = src / f"f{i}.txt"
                d_file = dst / f"f{i}.txt"
                s_file.write_text(f"v2-{i}-changed", encoding="utf-8")
                if i == 1:
                    d_file.write_text(f"v2-{i}-changed", encoding="utf-8")
                    st = s_file.stat()
                    os.utime(d_file, (st.st_atime, st.st_mtime))
                else:
                    d_file.write_text(f"old-{i}", encoding="utf-8")

            def on_col_always_diff(item, dest_p):
                prompts.append(item.source.name)
                return CollisionDecision(action="overwrite_if_different", always=True)

            eng2 = CopyEngine("copy", [src / f"f{i}.txt" for i in range(3)], dst, cfg, on_collision=on_col_always_diff)
            eng2.start()
            eng2.wait(timeout=10)
            self.assertEqual(len(prompts), 1)
            self.assertEqual((dst / "f0.txt").read_text(encoding="utf-8"), "v2-0-changed")
            self.assertEqual((dst / "f2.txt").read_text(encoding="utf-8"), "v2-2-changed")

    def test_remote_adapter_forwards_config_and_syncs_always(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            dst = root / "dst"
            src.mkdir()
            dst.mkdir()
            for i in range(3):
                (src / f"r{i}.txt").write_text(f"remote-new-{i}", encoding="utf-8")
                (dst / f"r{i}.txt").write_text(f"old-{i}", encoding="utf-8")

            pipe_name = rf"\\.\pipe\FlashCopierTestRemote_{os.getpid()}"
            srv = ServiceCore(pipe_name=pipe_name)
            srv.start()
            try:
                client = ServiceClient(pipe_name=pipe_name)
                prompts: list[str] = []

                def on_col(item, dest_p):
                    prompts.append(item.source.name)
                    return CollisionDecision(action="overwrite_if_different", always=True)

                cfg = AppConfig(fast_free_space_check=False, ui_update_interval_ms=30)
                adapter = RemoteCopyAdapter(
                    client,
                    "copy",
                    [src / f"r{i}.txt" for i in range(3)],
                    dst,
                    cfg,
                    on_collision=on_col,
                )
                adapter.start()
                deadline = time.monotonic() + 10.0
                while not adapter.is_finished and time.monotonic() < deadline:
                    time.sleep(0.05)

                self.assertEqual(len(prompts), 1)
                self.assertEqual(adapter.collision_policy, "overwrite_if_different")
                for i in range(3):
                    self.assertEqual((dst / f"r{i}.txt").read_text(encoding="utf-8"), f"remote-new-{i}")

                # Also verify default_collision_policy="overwrite" is forwarded without prompting
                prompts.clear()
                for i in range(3):
                    (dst / f"r{i}.txt").write_text(f"stale-{i}", encoding="utf-8")
                cfg2 = AppConfig(fast_free_space_check=False, ui_update_interval_ms=30, default_collision_policy="overwrite")
                adapter2 = RemoteCopyAdapter(
                    client,
                    "copy",
                    [src / f"r{i}.txt" for i in range(3)],
                    dst,
                    cfg2,
                    on_collision=on_col,
                )
                adapter2.start()
                deadline = time.monotonic() + 10.0
                while not adapter2.is_finished and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertEqual(prompts, [])
                for i in range(3):
                    self.assertEqual((dst / f"r{i}.txt").read_text(encoding="utf-8"), f"remote-new-{i}")
            finally:
                srv.stop()


class TestFlashCopierFeatures(unittest.TestCase):
    def test_file_unlock_detection_and_protected(self) -> None:
        from file_unlock import PROTECTED_PROCESSES, is_file_in_use_error, terminate_user_processes

        self.assertTrue(is_file_in_use_error("[WinError 32] The process cannot access the file because it is being used by another process"))
        self.assertTrue(is_file_in_use_error("Sharing violation on target"))
        self.assertFalse(is_file_in_use_error("File not found"))
        for sys_proc in ("explorer.exe", "csrss.exe", "lsass.exe", "winlogon.exe", "flashcopier.exe"):
            self.assertIn(sys_proc, PROTECTED_PROCESSES)
        # Protected PIDs/names must never be terminated
        killed, msgs = terminate_user_processes([(99999999, "explorer.exe", True)])
        self.assertEqual(killed, 0)
        self.assertTrue(msgs and "protected system process" in msgs[0])

    def test_write_transfer_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "sample.txt"
            src.write_text("log-body", encoding="utf-8")
            dst = root / "out"
            cfg = AppConfig(fast_free_space_check=False)
            eng = CopyEngine("copy", [src], dst, cfg)
            eng.start()
            eng.wait(timeout=10)
            log_file = root / "transfer.log"
            eng.write_transfer_log(log_file)
            text = log_file.read_text(encoding="utf-8")
            self.assertIn("FlashCopier Transfer Log", text)
            self.assertIn("sample.txt", text)
            self.assertIn("DONE", text)

    def test_config_themes_and_finish_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ini = Path(tmp) / "flashcopier.ini"
            cfg = AppConfig(
                theme_style="macos26",
                theme_mode="dark",
                visual_verification_badges=False,
                default_copy_end="shutdown_log",
                finish_command="echo done",
                finish_app_path=r"C:\Windows\notepad.exe",
            )
            cfg.save(ini)
            loaded = AppConfig.load(ini)
            self.assertEqual(loaded.theme_style, "macos26")
            self.assertEqual(loaded.theme_mode, "dark")
            self.assertFalse(loaded.visual_verification_badges)
            self.assertEqual(loaded.default_copy_end, "shutdown_log")
            self.assertEqual(loaded.finish_command, "echo done")
            self.assertEqual(loaded.finish_app_path, r"C:\Windows\notepad.exe")

    def test_theme_palette_contrast(self) -> None:
        from config import get_theme_palette

        def _lum(hex_c: str) -> float:
            hex_c = hex_c.lstrip("#")
            rgb = [int(hex_c[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
            lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
            return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

        for style in ("system_win", "classic", "win11", "macos26"):
            for mode in ("light", "dark"):
                pal = get_theme_palette(style, mode)
                l1, l2 = _lum(pal["bg"]), _lum(pal["fg"])
                ratio = (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)
                self.assertGreaterEqual(ratio, 4.5, f"Low contrast for {style}/{mode}: {pal['bg']} vs {pal['fg']}")

    def test_fat32_and_dst_timestamp_tolerance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s_dir = root / "src"
            d_dir = root / "dst"
            s_dir.mkdir()
            d_dir.mkdir()
            f1 = s_dir / "photo.jpg"
            f2 = d_dir / "photo.jpg"
            f1.write_bytes(b"IMGDATA12345")
            f2.write_bytes(b"ORIGINAL_DST")
            base_t = 1700000000.0
            os.utime(f1, (base_t, base_t))
            # Simulate FAT32 1.8s rounding + exact 1-hour DST shift (3600s)
            os.utime(f2, (base_t + 3601.5, base_t + 3601.5))

            cfg = AppConfig(default_collision_policy="overwrite_if_different", ignore_fat_dst_shift=True)
            eng = CopyEngine("copy", [f1], d_dir, cfg)
            eng.start()
            eng.wait(timeout=10)
            self.assertEqual(f2.read_bytes(), b"ORIGINAL_DST")  # Skipped cleanly!

            # With a real 5-minute difference, it MUST overwrite
            os.utime(f2, (base_t + 300.0, base_t + 300.0))
            eng2 = CopyEngine("copy", [f1], d_dir, cfg)
            eng2.start()
            eng2.wait(timeout=10)
            self.assertEqual(f2.read_bytes(), b"IMGDATA12345")

    def test_max_error_retries_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "a.txt"
            dst = root / "dst"
            src.write_bytes(b"hello")
            dst.mkdir()

            cfg = AppConfig(default_error_policy="retry", max_error_retries=2, copy_error_retry_interval_ms=10)
            eng = CopyEngine("copy", [src], dst, cfg)
            attempts = [0]

            def always_fail(*_args, **_kwargs):
                attempts[0] += 1
                raise OSError("Simulated I/O failure")

            with patch.object(eng, "_copy_file_chunked", side_effect=always_fail):
                eng.start()
                eng.wait(timeout=10)
            # 1 initial attempt + 2 retries = 3 total attempts, then error recorded without infinite loop
            self.assertEqual(attempts[0], 3)
            self.assertEqual(eng.stats.state, "done_errors")

    def test_bad_disk_recovery_salvage_and_move_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "old_disk.bin"
            dst = root / "dst"
            dst.mkdir()
            # 12 KB file: sector 0 (4KB) OK, sector 1 (4KB) simulated bad, sector 2 (4KB) OK
            payload = (b"A" * 4096) + (b"B" * 4096) + (b"C" * 4096)
            src.write_bytes(payload)

            cfg = AppConfig(bad_disk_recovery=True, bad_disk_retries=1, bad_disk_action="zero_fill", copy_error_retry_interval_ms=1)
            eng = CopyEngine("move", [src], dst, cfg)

            real_open = open

            class _FlakyReader:
                def __init__(self, f):
                    self._f = f
                    self._pos = 0

                def seek(self, pos: int) -> None:
                    self._pos = pos
                    self._f.seek(pos)

                def read(self, n: int) -> bytes:
                    if self._pos < 8192 and (self._pos + n) > 4096:
                        raise OSError("CRC bad sector")
                    data = self._f.read(n)
                    self._pos += len(data)
                    return data

                def readinto(self, b) -> int:
                    data = self.read(len(b))
                    b[: len(data)] = data
                    return len(data)

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    self._f.close()

            def fake_open(path, mode="r", *a, **kw):
                f = real_open(path, mode, *a, **kw)
                if Path(path) == src and "r" in mode:
                    return _FlakyReader(f)
                return f

            with patch("builtins.open", side_effect=fake_open):
                eng.start()
                eng.wait(timeout=10)

            out_file = dst / "old_disk.bin"
            self.assertTrue(out_file.exists())
            out_bytes = out_file.read_bytes()
            self.assertEqual(len(out_bytes), 12288)
            self.assertEqual(out_bytes[:4096], b"A" * 4096)
            self.assertEqual(out_bytes[4096:8192], b"\x00" * 4096)  # Bad sector zero-filled
            self.assertEqual(out_bytes[8192:], b"C" * 4096)
            self.assertEqual(eng.items[0].bad_bytes, 4096)
            # CRITICAL SAFETY RULE: Move MUST NOT delete source when bad sectors occurred!
            self.assertTrue(src.exists())

    def test_resume_after_crash_ignores_stale_mtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "big.bin"
            dst_dir = root / "dst"
            dst_dir.mkdir()
            data = b"0123456789ABCDEF" * 4096  # 64 KB
            src.write_bytes(data)
            os.utime(src, (1600000000.0, 1600000000.0))  # Old source mtime

            dst_file = dst_dir / "big.bin"
            dst_file.write_bytes(data[:20000])  # Partial file left after crash (mtime = now!)

            cfg = AppConfig(default_collision_policy="resume", resume_no_age_verification=False)
            eng = CopyEngine("copy", [src], dst_dir, cfg)
            eng.start()
            eng.wait(timeout=10)
            self.assertEqual(dst_file.read_bytes(), data)

    def test_pause_and_resume_completes_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s_dir = root / "src"
            d_dir = root / "dst"
            s_dir.mkdir()
            d_dir.mkdir()
            for i in range(40):
                (s_dir / f"f{i}.bin").write_bytes(b"Z" * 16384)
            cfg = AppConfig()
            eng = CopyEngine("copy", [s_dir], d_dir, cfg)
            eng.pause()
            eng.start()
            time.sleep(0.08)
            self.assertTrue(eng.is_paused)
            eng.resume()
            eng.wait(timeout=10)
            self.assertEqual(eng.stats.state, "done")
            self.assertEqual(len(list((d_dir / "src").glob("*.bin"))), 40)

    def test_bad_disk_dest_write_error_does_not_duplicate_or_delete_source(self) -> None:
        """Destination write failures during Bad Disk Recovery must NOT trigger 4 KB duplicate append or delete Move source."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "important.bin"
            dst = root / "dst"
            dst.mkdir()
            src.write_bytes(b"ABCDEFGH")

            cfg = AppConfig(
                bad_disk_recovery=True,
                default_error_policy="skip",
                fast_free_space_check=False,
            )
            eng = CopyEngine("move", [src], dst, cfg)
            calls = [0]
            orig_write_all = eng._write_all

            def injected_write_all(f_dst, view):
                calls[0] += 1
                if calls[0] == 1:
                    f_dst.write(view[:2])
                    raise OSError("[Errno 28] No space left on device")
                return orig_write_all(f_dst, view)

            eng._write_all = injected_write_all  # type: ignore[method-assign]
            eng.start()
            eng.wait(timeout=10)

            self.assertEqual(eng.stats.state, "done_errors")
            self.assertEqual(eng.items[0].status, "error")
            # Move source MUST remain intact when destination write failed!
            self.assertTrue(src.exists())
            self.assertEqual(src.read_bytes(), b"ABCDEFGH")

    def test_move_or_copy_folder_into_own_subfolder_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            parent = root / "Project"
            sub = parent / "Sub"
            sub.mkdir(parents=True)
            f = parent / "doc.txt"
            f.write_text("SAFE", encoding="utf-8")

            cfg = AppConfig(fast_free_space_check=False)
            eng = CopyEngine("move", [parent], sub, cfg)
            eng.start()
            eng.wait(timeout=10)

            self.assertEqual(eng.stats.state, "done_errors")
            self.assertTrue(f.exists())
            self.assertFalse((sub / "Project").exists())

    def test_languages_complete_and_no_hook_log_written(self) -> None:
        from explorer_hook import _hook_log
        from i18n import TRANSLATIONS

        self.assertEqual(set(TRANSLATIONS.keys()), {"English", "العربية"})
        self.assertEqual(set(TRANSLATIONS["English"].keys()), set(TRANSLATIONS["العربية"].keys()))

        with tempfile.TemporaryDirectory() as tmp:
            old_la = os.environ.get("LOCALAPPDATA")
            os.environ["LOCALAPPDATA"] = tmp
            try:
                _hook_log("test paste path C:\\Secret")
                self.assertFalse((Path(tmp) / "WagMakCopier" / "hook.log").exists())
            finally:
                if old_la is None:
                    os.environ.pop("LOCALAPPDATA", None)
                else:
                    os.environ["LOCALAPPDATA"] = old_la


class TestNamedPipesAndUpdater(unittest.TestCase):
    def test_named_pipe_roundtrip_and_unauthorized_rejection(self) -> None:
        if os.name != "nt":
            return
        from win_ipc import NamedPipeServer, named_pipe_request

        pipe_name = rf"\\.\pipe\FlashCopierUnitPipe_{os.getpid()}"
        srv = NamedPipeServer(
            pipe_name,
            lambda req: {"ok": True, "echo": req.get("msg")} if req.get("token") == "good" else {"ok": False, "error": "unauthorized"},
            allow_authenticated_users=False,
        )
        srv.start()
        try:
            time.sleep(0.05)
            ok_resp = named_pipe_request(pipe_name, {"token": "good", "msg": "hi"}, timeout=2.0)
            self.assertTrue(ok_resp["ok"])
            self.assertEqual(ok_resp["echo"], "hi")

            bad_resp = named_pipe_request(pipe_name, {"token": "wrong", "msg": "hi"}, timeout=2.0)
            self.assertFalse(bad_resp["ok"])
            self.assertEqual(bad_resp["error"], "unauthorized")
        finally:
            srv.stop()

    def test_updater_version_and_asset_selection(self) -> None:
        import json
        from updater import check_for_updates, is_newer_version, parse_version, select_windows_installer_asset

        self.assertEqual(parse_version("v1.1"), (1, 1))
        self.assertEqual(parse_version("1.2.0"), (1, 2, 0))
        self.assertTrue(is_newer_version("1.2", "1.1"))
        self.assertTrue(is_newer_version("v1.1.1", "1.1"))
        self.assertFalse(is_newer_version("1.1", "1.1"))
        self.assertFalse(is_newer_version("1.0.9", "1.1"))

        assets = [
            {"name": "source.zip", "browser_download_url": "https://example.com/source.zip", "size": 100},
            {"name": "FlashCopier_1.2_x86.exe", "browser_download_url": "https://example.com/x86.exe", "size": 200},
            {"name": "FlashCopier_1.2_Windows_x64_Setup.exe", "browser_download_url": "https://example.com/x64.exe", "size": 300},
        ]
        picked = select_windows_installer_asset(assets)
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertEqual(picked["name"], "FlashCopier_1.2_Windows_x64_Setup.exe")

        fake_release = json.dumps(
            {
                "tag_name": "v1.2",
                "html_url": "https://github.com/wagdimaktri/FlashCopier/releases/tag/v1.2",
                "body": "Bug fixes",
                "assets": assets,
            }
        ).encode("utf-8")

        with patch("updater.http_get_bytes", return_value=fake_release):
            info = check_for_updates("1.1")
        self.assertTrue(info.is_update_available)
        self.assertEqual(info.latest_version, "1.2")
        self.assertEqual(info.asset_name, "FlashCopier_1.2_Windows_x64_Setup.exe")


class TestV12StabilityThemeAndFtp(unittest.TestCase):
    def test_single_instance_mutex_blocks_duplicate_and_releases(self) -> None:
        if os.name != "nt":
            return
        from main import acquire_single_instance_mutex, release_single_instance_mutex

        mname = f"Local\\FlashCopier_TestMutex_{os.getpid()}"
        ok1, h1 = acquire_single_instance_mutex(mname)
        self.assertTrue(ok1)
        self.assertNotEqual(h1, 0)
        try:
            ok2, h2 = acquire_single_instance_mutex(mname)
            self.assertFalse(ok2)
            self.assertEqual(h2, 0)
        finally:
            release_single_instance_mutex(h1)

        ok3, h3 = acquire_single_instance_mutex(mname)
        self.assertTrue(ok3)
        release_single_instance_mutex(h3)

    def test_win_copy_theme_palette_and_config_roundtrip(self) -> None:
        from config import APP_VERSION, get_theme_palette

        self.assertEqual(APP_VERSION, "1.2")
        for mode in ("light", "dark"):
            pal = get_theme_palette("win_copy", mode)
            self.assertEqual(pal["accent"], "#06B025")
            self.assertEqual(pal["green"], "#06B025")

        with tempfile.TemporaryDirectory() as tmp:
            ini = Path(tmp) / "wc.ini"
            cfg = AppConfig(theme_style="win_copy", theme_mode="dark")
            cfg.save(ini)
            loaded = AppConfig.load(ini)
            self.assertEqual(loaded.theme_style, "win_copy")
            self.assertEqual(loaded.theme_mode, "dark")

    def test_ftp_dpapi_profiles_and_list_parsing(self) -> None:
        from ftp_engine import (
            FtpProfile,
            delete_ftp_profile,
            dpapi_decrypt,
            dpapi_encrypt,
            load_ftp_profiles,
            parse_ftp_list_line,
            save_ftp_profile,
        )

        if os.name == "nt":
            enc = dpapi_encrypt("SuperSecret#2026!")
            self.assertTrue(enc)
            self.assertNotIn("SuperSecret", enc)
            self.assertEqual(dpapi_decrypt(enc), "SuperSecret#2026!")

        with tempfile.TemporaryDirectory() as tmp:
            pfile = Path(tmp) / "ftp_profiles.json"
            prof = FtpProfile(name="Prod", host="ftp.example.com", port=2121, use_tls=True, username="ops", password="MyPassword123")
            save_ftp_profile(prof, save_password=True, path=pfile)
            raw_txt = pfile.read_text(encoding="utf-8")
            self.assertNotIn("MyPassword123", raw_txt)
            loaded = load_ftp_profiles(pfile)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].host, "ftp.example.com")
            self.assertEqual(loaded[0].port, 2121)
            if os.name == "nt":
                self.assertEqual(loaded[0].resolved_password(), "MyPassword123")
            delete_ftp_profile("Prod", path=pfile)
            self.assertEqual(load_ftp_profiles(pfile), [])

        e1 = parse_ftp_list_line("drwxr-xr-x 2 root root 4096 Dec 19 17:00 backups", "/")
        self.assertIsNotNone(e1)
        assert e1 is not None
        self.assertTrue(e1.is_dir)
        self.assertEqual(e1.path, "/backups")

        e2 = parse_ftp_list_line("12-19-26  05:00PM       1048576 archive.zip", "/backups")
        self.assertIsNotNone(e2)
        assert e2 is not None
        self.assertFalse(e2.is_dir)
        self.assertEqual(e2.size, 1048576)
        self.assertEqual(e2.path, "/backups/archive.zip")

    def test_ftp_copy_engine_all_three_directions(self) -> None:
        from ftp_engine import FtpCopyEngine, FtpProfile, RemoteEntry

        class _FakeFtp:
            def __init__(self, store: dict[str, bytes]) -> None:
                self.store = store

            def mlsd(self, path: str = "/"):
                p = path.rstrip("/") or "/"
                for k, v in self.store.items():
                    if k.startswith(p if p == "/" else p + "/"):
                        rel = k[len(p):].lstrip("/")
                        if "/" not in rel and rel:
                            yield (rel, {"type": "file", "size": str(len(v))})

            def mkd(self, path: str) -> None:
                _ = path

            def retrbinary(self, cmd: str, cb, blocksize: int = 65536) -> None:
                remote = cmd.split(" ", 1)[1]
                data = self.store[remote]
                for i in range(0, len(data), 16):
                    cb(data[i : i + 16])

            def storbinary(self, cmd: str, fp, blocksize: int = 65536) -> None:
                remote = cmd.split(" ", 1)[1]
                chunks = []
                while True:
                    c = fp.read(16)
                    if not c:
                        break
                    chunks.append(c)
                self.store[remote] = b"".join(chunks)

            def quit(self) -> None:
                pass

        store_a: dict[str, bytes] = {"/data/hello.bin": b"FLASHCOPIER_FTP_PAYLOAD_1234567890"}
        store_b: dict[str, bytes] = {}
        prof_a = FtpProfile(name="A", host="host-a")
        prof_b = FtpProfile(name="B", host="host-b")

        def _fake_connect(p: FtpProfile):
            return _FakeFtp(store_a if p.host == "host-a" else store_b)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AppConfig()

            # 1. FTP -> Local
            dl_dir = root / "dl"
            eng1 = FtpCopyEngine(
                direction="ftp_to_local",
                config=cfg,
                source_profile=prof_a,
                source_remote_entries=[RemoteEntry(name="hello.bin", path="/data/hello.bin", is_dir=False, size=len(store_a["/data/hello.bin"]))],
                dest_local_dir=dl_dir,
                connect_fn=_fake_connect,
            )
            eng1.start()
            eng1.wait(timeout=10)
            self.assertEqual(eng1.stats.state, "done")
            self.assertEqual((dl_dir / "hello.bin").read_bytes(), store_a["/data/hello.bin"])

            # 2. Local -> FTP
            up_file = root / "upload.txt"
            up_file.write_bytes(b"UPLOADED_VIA_FLASHCOPIER_12")
            eng2 = FtpCopyEngine(
                direction="local_to_ftp",
                config=cfg,
                dest_profile=prof_b,
                source_local_paths=[up_file],
                dest_remote_dir="/incoming",
                connect_fn=_fake_connect,
            )
            eng2.start()
            eng2.wait(timeout=10)
            self.assertEqual(eng2.stats.state, "done")
            self.assertEqual(store_b["/incoming/upload.txt"], b"UPLOADED_VIA_FLASHCOPIER_12")

            # 3. FTP -> FTP (streamed)
            eng3 = FtpCopyEngine(
                direction="ftp_to_ftp",
                config=cfg,
                source_profile=prof_a,
                dest_profile=prof_b,
                source_remote_entries=[RemoteEntry(name="hello.bin", path="/data/hello.bin", is_dir=False, size=len(store_a["/data/hello.bin"]))],
                dest_remote_dir="/mirror",
                connect_fn=_fake_connect,
            )
            eng3.start()
            eng3.wait(timeout=10)
            self.assertEqual(eng3.stats.state, "done")
            self.assertEqual(store_b["/mirror/hello.bin"], store_a["/data/hello.bin"])

    def test_v12_defaults_and_paused_graph_freeze(self) -> None:
        cfg = AppConfig()
        self.assertFalse(cfg.always_on_top)
        self.assertTrue(cfg.visual_verification_badges)

        from PySide6.QtWidgets import QApplication
        from qt_widgets import WinCopySpeedGraphWidget

        app = QApplication.instance() or QApplication([])
        _ = app
        g = WinCopySpeedGraphWidget(cfg)
        g.push_sample(500 * 1024 * 1024, "Speed: 500 MB/Sec", paused=False)
        g.push_sample(520 * 1024 * 1024, "Speed: 520 MB/Sec", paused=False)
        snap = list(g._samples)
        for _ in range(10):
            g.push_sample(0.0, "Speed: 0 B/Sec", paused=True)
        self.assertEqual(list(g._samples), snap)
        self.assertTrue(g._paused)


if __name__ == "__main__":
    unittest.main()
