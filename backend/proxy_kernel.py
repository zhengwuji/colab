"""Managed local mihomo (Clash Meta) multi-port proxy kernel lifecycle controller."""

from __future__ import annotations

import ctypes
import hashlib
import io
import os
import shutil
import secrets
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import httpx

from .config import BIN_DIR, DATA_DIR
from .database import get_setting, utc_now_iso
from .proxy_manager import generate_mihomo_config

MIHOMO_CONFIG_FILE = DATA_DIR / "mihomo_runtime.yaml"
MIHOMO_PID_FILE = DATA_DIR / "mihomo.pid"
MIHOMO_LOG_FILE = DATA_DIR / "mihomo.log"
MIHOMO_LOG_MAX_BYTES = 5 * 1024 * 1024
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


def _pid_is_alive(pid: int) -> bool:
    """Check a PID without spawning tasklist; use OpenProcess on Windows and kill(pid, 0) elsewhere."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        open_process.restype = wintypes.HANDLE
        get_exit_code_process = kernel32.GetExitCodeProcess
        get_exit_code_process.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        get_exit_code_process.restype = wintypes.BOOL
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        close_handle.restype = wintypes.BOOL

        handle = open_process(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD()
            if not get_exit_code_process(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == _STILL_ACTIVE
        finally:
            close_handle(handle)

    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _rotate_log_if_needed() -> None:
    """Keep one previous log file once mihomo.log exceeds 5 MiB."""
    try:
        if not MIHOMO_LOG_FILE.exists() or MIHOMO_LOG_FILE.stat().st_size <= MIHOMO_LOG_MAX_BYTES:
            return
        old_log = MIHOMO_LOG_FILE.with_name(MIHOMO_LOG_FILE.name + ".old")
        os.replace(MIHOMO_LOG_FILE, old_log)
    except OSError:
        pass


class ProxyKernelManager:
    def __init__(self) -> None:
        self._proc: subprocess.Popen[bytes] | None = None
        self._started_at: str = ""

    def resolve_binary(self) -> Path | None:
        custom = get_setting("mihomo_binary_path", "").strip()
        if custom and Path(custom).is_file():
            return Path(custom)
        for name in ("mihomo.exe", "mihomo-windows-amd64.exe", "clash-meta.exe", "mihomo"):
            cand = BIN_DIR / name
            if cand.is_file():
                return cand
            found = shutil.which(name)
            if found:
                return Path(found)
        return None

    def is_running(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        if MIHOMO_PID_FILE.exists():
            try:
                pid = int(MIHOMO_PID_FILE.read_text(encoding="utf-8").strip())
                if _pid_is_alive(pid):
                    return True
            except Exception:
                pass
        return False

    def status(self) -> dict[str, Any]:
        bin_path = self.resolve_binary()
        running = self.is_running()
        pid = self._proc.pid if (self._proc and self._proc.poll() is None) else None
        if pid is None and running and MIHOMO_PID_FILE.exists():
            try:
                pid = int(MIHOMO_PID_FILE.read_text(encoding="utf-8").strip())
            except Exception:
                pid = None
        return {
            "running": running,
            "pid": pid,
            "binary_found": bin_path is not None,
            "binary_path": str(bin_path) if bin_path else "",
            "expected_bin_dir": str(BIN_DIR),
            "config_path": str(MIHOMO_CONFIG_FILE),
            "started_at": self._started_at,
        }

    def start(self) -> dict[str, Any]:
        if self.is_running():
            return {"ok": True, "already_running": True, **self.status()}

        yaml_text = generate_mihomo_config()
        MIHOMO_CONFIG_FILE.write_text(yaml_text, encoding="utf-8")

        bin_path = self.resolve_binary()
        if not bin_path:
            return {
                "ok": False,
                "config_written": True,
                "message": f"已生成多端口配置至 {MIHOMO_CONFIG_FILE}，但未检测到 mihomo.exe。请将 mihomo.exe 放入 {BIN_DIR} 或在系统设置中指定路径后一键启动。",
                **self.status(),
            }

        _rotate_log_if_needed()
        log_fh = open(MIHOMO_LOG_FILE, "a", encoding="utf-8")
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            self._proc = subprocess.Popen(
                [str(bin_path), "-f", str(MIHOMO_CONFIG_FILE)],
                cwd=str(DATA_DIR),
                stdout=log_fh,
                stderr=log_fh,
                stdin=subprocess.DEVNULL,
                creationflags=flags,
            )
        finally:
            # Popen 已把句柄继承给子进程，父进程立即关闭自己的副本避免长期占用日志文件。
            log_fh.close()
        self._started_at = utc_now_iso()
        MIHOMO_PID_FILE.write_text(str(self._proc.pid), encoding="utf-8")
        return {"ok": True, "message": f"mihomo 代理内核已启动 (PID {self._proc.pid})", **self.status()}

    def stop(self) -> dict[str, Any]:
        stopped = False
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except Exception:
                self._proc.kill()
            stopped = True
        self._proc = None

        if MIHOMO_PID_FILE.exists():
            try:
                pid = int(MIHOMO_PID_FILE.read_text(encoding="utf-8").strip())
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                stopped = True
            except Exception:
                pass
            MIHOMO_PID_FILE.unlink(missing_ok=True)
        return {"ok": True, "stopped": stopped, **self.status()}

    def download_official_binary(self, proxy_url: str = "") -> dict[str, Any]:
        """Download latest official Windows amd64 mihomo binary directly from MetaCubeX GitHub Releases into bin/mihomo.exe."""
        existing = self.resolve_binary()
        if existing:
            return {"ok": True, "already_exists": True, "message": f"已检测到可用核心：{existing}", **self.status()}

        BIN_DIR.mkdir(parents=True, exist_ok=True)
        target_exe = BIN_DIR / ("mihomo.exe" if sys.platform == "win32" else "mihomo")
        api_url = "https://api.github.com/repos/MetaCubeX/mihomo/releases/latest"
        proxy = (proxy_url or get_setting("mihomo_download_proxy", "")).strip()
        try:
            with httpx.Client(
                timeout=httpx.Timeout(20.0, read=90.0),
                follow_redirects=True,
                proxy=proxy or None,
            ) as client:
                rel = client.get(api_url, headers={"Accept": "application/vnd.github+json"}).json()
                assets = rel.get("assets") or []
                asset = next(
                    (
                        a
                        for a in assets
                        if "windows-amd64" in str(a.get("name", "")).lower()
                        and str(a.get("name", "")).lower().endswith(".zip")
                        and "compatible" not in str(a.get("name", "")).lower()
                    ),
                    None,
                ) or next(
                    (a for a in assets if "windows-amd64" in str(a.get("name", "")).lower() and str(a.get("name", "")).lower().endswith(".zip")),
                    None,
                )
                if not asset or not asset.get("browser_download_url"):
                    return {"ok": False, "message": "未在官方 Release 中找到适用于 Windows amd64 的 mihomo 压缩包", **self.status()}

                dl_resp = client.get(asset["browser_download_url"])
                dl_resp.raise_for_status()
                archive_bytes = dl_resp.content
                expected_sha256 = ""
                raw_digest = str(asset.get("digest") or "").strip().lower()
                if raw_digest.startswith("sha256:"):
                    expected_sha256 = raw_digest.split(":", 1)[1].strip()
                    if len(expected_sha256) != 64 or any(c not in "0123456789abcdef" for c in expected_sha256):
                        return {
                            "ok": False,
                            "message": f"官方 Release 的 SHA256 digest 字段格式无效：{asset.get('digest')!r}，已拒绝写入内核文件",
                            **self.status(),
                        }
                actual_sha256 = hashlib.sha256(archive_bytes).hexdigest()
                if expected_sha256 and not secrets.compare_digest(actual_sha256, expected_sha256):
                    return {
                        "ok": False,
                        "sha256_verified": False,
                        "expected_sha256": expected_sha256,
                        "actual_sha256": actual_sha256,
                        "message": (
                            "官方 Release 压缩包 SHA256 校验失败，已拒绝落盘："
                            f"期望 {expected_sha256}，实际 {actual_sha256}"
                        ),
                        **self.status(),
                    }
                with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
                    exe_member = next((m for m in zf.namelist() if m.lower().endswith(".exe")), None)
                    if not exe_member:
                        return {"ok": False, "message": "压缩包中未找到 .exe 可执行文件", **self.status()}
                    target_exe.write_bytes(zf.read(exe_member))
            return {
                "ok": True,
                "downloaded": True,
                "sha256_verified": bool(expected_sha256),
                "expected_sha256": expected_sha256,
                "actual_sha256": actual_sha256,
                "proxy_used": proxy,
                "message": f"已下载官方 mihomo 内核 ({rel.get('tag_name', '')}) 至 {target_exe}",
                **self.status(),
            }
        except Exception as exc:
            return {
                "ok": False,
                "message": f"自动拉取官方 mihomo 失败：{exc}（也可手动从 https://github.com/MetaCubeX/mihomo/releases 下载放入 bin/mihomo.exe）",
                **self.status(),
            }


proxy_kernel_manager = ProxyKernelManager()
