"""GitHub Releases updater for FlashCopier 1.1 using native WinHTTP (no bundled OpenSSL)."""

from __future__ import annotations

import ctypes
import json
import os
import re
import threading
import urllib.parse
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from config import APP_NAME, APP_REPO_URL, APP_RELEASES_URL, APP_VERSION

GITHUB_REPO = "wagdimaktri/FlashCopier"
GITHUB_LATEST_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
USER_AGENT = f"{APP_NAME}/{APP_VERSION}"

if os.name == "nt":
    _winhttp = ctypes.WinDLL("winhttp", use_last_error=True)

    WINHTTP_ACCESS_TYPE_DEFAULT_PROXY = 0
    WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY = 4
    WINHTTP_FLAG_SECURE = 0x00800000

    WINHTTP_QUERY_CONTENT_LENGTH = 5
    WINHTTP_QUERY_STATUS_CODE = 19
    WINHTTP_QUERY_FLAG_NUMBER = 0x20000000

    _winhttp.WinHttpOpen.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
    ]
    _winhttp.WinHttpOpen.restype = wintypes.HANDLE

    _winhttp.WinHttpSetTimeouts.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    _winhttp.WinHttpSetTimeouts.restype = wintypes.BOOL

    _winhttp.WinHttpConnect.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCWSTR,
        wintypes.WORD,
        wintypes.DWORD,
    ]
    _winhttp.WinHttpConnect.restype = wintypes.HANDLE

    _winhttp.WinHttpOpenRequest.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.POINTER(wintypes.LPCWSTR),
        wintypes.DWORD,
    ]
    _winhttp.WinHttpOpenRequest.restype = wintypes.HANDLE

    _winhttp.WinHttpSendRequest.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_size_t,
    ]
    _winhttp.WinHttpSendRequest.restype = wintypes.BOOL

    _winhttp.WinHttpReceiveResponse.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    _winhttp.WinHttpReceiveResponse.restype = wintypes.BOOL

    _winhttp.WinHttpQueryHeaders.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPVOID,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    _winhttp.WinHttpQueryHeaders.restype = wintypes.BOOL

    _winhttp.WinHttpQueryDataAvailable.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _winhttp.WinHttpQueryDataAvailable.restype = wintypes.BOOL

    _winhttp.WinHttpReadData.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _winhttp.WinHttpReadData.restype = wintypes.BOOL

    _winhttp.WinHttpCloseHandle.argtypes = [wintypes.HANDLE]
    _winhttp.WinHttpCloseHandle.restype = wintypes.BOOL


@dataclass
class UpdateInfo:
    current_version: str
    latest_version: str
    tag_name: str
    release_url: str
    asset_name: str
    asset_url: str
    asset_size: int
    release_notes: str
    is_update_available: bool


def parse_version(v: str) -> tuple[int, ...]:
    """Parse version strings like 'v1.1', '1.2.0', or '1.1-beta' into numeric tuples."""
    cleaned = (v or "").strip().lstrip("vV")
    nums = [int(x) for x in re.findall(r"\d+", cleaned)]
    return tuple(nums) if nums else (0,)


def is_newer_version(remote: str, current: str) -> bool:
    """Return True if remote semantic version is strictly greater than current."""
    r = list(parse_version(remote))
    c = list(parse_version(current))
    max_len = max(len(r), len(c))
    r.extend([0] * (max_len - len(r)))
    c.extend([0] * (max_len - len(c)))
    return tuple(r) > tuple(c)


def select_windows_installer_asset(assets: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick the best Windows x64 .exe installer asset from a GitHub Release assets list."""
    exe_assets = [
        a for a in assets
        if isinstance(a, dict) and str(a.get("name", "")).lower().endswith(".exe") and a.get("browser_download_url")
    ]
    if not exe_assets:
        return None
    for a in exe_assets:
        name = str(a.get("name", "")).lower()
        if "x64" in name and ("setup" in name or "installer" in name):
            return a
    for a in exe_assets:
        name = str(a.get("name", "")).lower()
        if "x64" in name or "setup" in name or "installer" in name:
            return a
    return exe_assets[0]


def _winhttp_open_request(url: str, headers: str = "", timeout_ms: int = 12000):
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    if not host:
        raise ValueError(f"Invalid URL: {url}")
    is_https = parsed.scheme.lower() == "https"
    port = parsed.port or (443 if is_https else 80)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    h_session = _winhttp.WinHttpOpen(USER_AGENT, WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY, None, None, 0)
    if not h_session:
        h_session = _winhttp.WinHttpOpen(USER_AGENT, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY, None, None, 0)
    if not h_session:
        err = ctypes.get_last_error()
        raise OSError(err, f"WinHttpOpen failed: {err}")

    h_connect = None
    h_request = None
    try:
        _winhttp.WinHttpSetTimeouts(h_session, timeout_ms, timeout_ms, timeout_ms, timeout_ms)
        h_connect = _winhttp.WinHttpConnect(h_session, host, port, 0)
        if not h_connect:
            err = ctypes.get_last_error()
            raise OSError(err, f"WinHttpConnect failed: {err}")

        flags = WINHTTP_FLAG_SECURE if is_https else 0
        h_request = _winhttp.WinHttpOpenRequest(h_connect, "GET", path, None, None, None, flags)
        if not h_request:
            err = ctypes.get_last_error()
            raise OSError(err, f"WinHttpOpenRequest failed: {err}")

        hdr_str = headers if headers else None
        hdr_len = len(headers) if headers else 0
        if not _winhttp.WinHttpSendRequest(h_request, hdr_str, hdr_len, None, 0, 0, 0):
            err = ctypes.get_last_error()
            raise OSError(err, f"WinHttpSendRequest failed: {err}")

        if not _winhttp.WinHttpReceiveResponse(h_request, None):
            err = ctypes.get_last_error()
            raise OSError(err, f"WinHttpReceiveResponse failed: {err}")

        status = wintypes.DWORD(0)
        sz = wintypes.DWORD(ctypes.sizeof(status))
        _winhttp.WinHttpQueryHeaders(
            h_request,
            WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
            None,
            ctypes.byref(status),
            ctypes.byref(sz),
            None,
        )
        status_code = int(status.value)
        if status_code < 200 or status_code >= 300:
            raise RuntimeError(f"HTTP {status_code} from {host}")

        content_len = wintypes.DWORD(0)
        cl_sz = wintypes.DWORD(ctypes.sizeof(content_len))
        total_bytes = 0
        if _winhttp.WinHttpQueryHeaders(
            h_request,
            WINHTTP_QUERY_CONTENT_LENGTH | WINHTTP_QUERY_FLAG_NUMBER,
            None,
            ctypes.byref(content_len),
            ctypes.byref(cl_sz),
            None,
        ):
            total_bytes = int(content_len.value)

        return h_session, h_connect, h_request, total_bytes
    except Exception:
        if h_request:
            _winhttp.WinHttpCloseHandle(h_request)
        if h_connect:
            _winhttp.WinHttpCloseHandle(h_connect)
        _winhttp.WinHttpCloseHandle(h_session)
        raise


def http_get_bytes(url: str, headers: dict[str, str] | None = None, timeout_ms: int = 10000) -> bytes:
    """Fetch URL bytes using WinHTTP on Windows (or urllib fallback elsewhere)."""
    if os.name != "nt":
        import urllib.request

        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
        with urllib.request.urlopen(req, timeout=timeout_ms / 1000.0) as resp:
            return resp.read()

    hdr_text = "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items())
    h_session, h_connect, h_request, _total = _winhttp_open_request(url, headers=hdr_text, timeout_ms=timeout_ms)
    try:
        chunks: list[bytes] = []
        avail = wintypes.DWORD(0)
        read_n = wintypes.DWORD(0)
        while True:
            if not _winhttp.WinHttpQueryDataAvailable(h_request, ctypes.byref(avail)):
                err = ctypes.get_last_error()
                raise OSError(err, f"WinHttpQueryDataAvailable failed: {err}")
            n = int(avail.value)
            if n == 0:
                break
            buf = ctypes.create_string_buffer(n)
            if not _winhttp.WinHttpReadData(h_request, buf, n, ctypes.byref(read_n)):
                err = ctypes.get_last_error()
                raise OSError(err, f"WinHttpReadData failed: {err}")
            if int(read_n.value) == 0:
                break
            chunks.append(buf.raw[: int(read_n.value)])
        return b"".join(chunks)
    finally:
        _winhttp.WinHttpCloseHandle(h_request)
        _winhttp.WinHttpCloseHandle(h_connect)
        _winhttp.WinHttpCloseHandle(h_session)


def check_for_updates(current_version: str = APP_VERSION, timeout_ms: int = 10000) -> UpdateInfo:
    """Query GitHub Releases latest endpoint and return structured UpdateInfo."""
    raw = http_get_bytes(
        GITHUB_LATEST_API,
        headers={"Accept": "application/vnd.github+json"},
        timeout_ms=timeout_ms,
    )
    data = json.loads(raw.decode("utf-8", errors="replace"))
    tag = str(data.get("tag_name") or "").strip()
    latest_ver = tag.lstrip("vV") or current_version
    release_url = str(data.get("html_url") or APP_RELEASES_URL)
    notes = str(data.get("body") or "").strip()
    asset = select_windows_installer_asset(list(data.get("assets") or []))
    asset_name = str(asset.get("name") or "") if asset else ""
    asset_url = str(asset.get("browser_download_url") or "") if asset else ""
    asset_size = int(asset.get("size") or 0) if asset else 0
    return UpdateInfo(
        current_version=current_version,
        latest_version=latest_ver,
        tag_name=tag or f"v{latest_ver}",
        release_url=release_url or APP_REPO_URL,
        asset_name=asset_name,
        asset_url=asset_url,
        asset_size=asset_size,
        release_notes=notes,
        is_update_available=is_newer_version(latest_ver, current_version),
    )


def download_installer(
    url: str,
    dest_path: Path,
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
    timeout_ms: int = 30000,
) -> Path:
    """Stream installer download to dest_path with progress callback (downloaded_bytes, total_bytes)."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")

    if os.name != "nt":
        import urllib.request

        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout_ms / 1000.0) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            with open(tmp_path, "wb") as f:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("Download cancelled")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress_cb is not None:
                        progress_cb(done, total)
        tmp_path.replace(dest_path)
        return dest_path

    h_session, h_connect, h_request, total = _winhttp_open_request(url, timeout_ms=timeout_ms)
    done = 0
    try:
        avail = wintypes.DWORD(0)
        read_n = wintypes.DWORD(0)
        with open(tmp_path, "wb") as f:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("Download cancelled")
                if not _winhttp.WinHttpQueryDataAvailable(h_request, ctypes.byref(avail)):
                    err = ctypes.get_last_error()
                    raise OSError(err, f"WinHttpQueryDataAvailable failed: {err}")
                n = int(avail.value)
                if n == 0:
                    break
                buf = ctypes.create_string_buffer(min(n, 65536))
                if not _winhttp.WinHttpReadData(h_request, buf, len(buf), ctypes.byref(read_n)):
                    err = ctypes.get_last_error()
                    raise OSError(err, f"WinHttpReadData failed: {err}")
                got = int(read_n.value)
                if got == 0:
                    break
                f.write(buf.raw[:got])
                done += got
                if progress_cb is not None:
                    progress_cb(done, total)
        tmp_path.replace(dest_path)
        return dest_path
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    finally:
        _winhttp.WinHttpCloseHandle(h_request)
        _winhttp.WinHttpCloseHandle(h_connect)
        _winhttp.WinHttpCloseHandle(h_session)


def launch_installer(installer_path: Path) -> None:
    """Launch the downloaded Windows installer."""
    if os.name == "nt":
        os.startfile(str(installer_path))  # type: ignore[attr-defined]
