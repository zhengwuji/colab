"""Managed local mihomo (Clash Meta) multi-port proxy kernel lifecycle controller."""

from __future__ import annotations

import io
import shutil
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
                out = subprocess.check_output(["tasklist", "/FI", f"PID eq {pid}"], text=True, errors="ignore")
                if str(pid) in out:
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

        log_fh = open(MIHOMO_LOG_FILE, "a", encoding="utf-8")
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self._proc = subprocess.Popen(
            [str(bin_path), "-f", str(MIHOMO_CONFIG_FILE)],
            cwd=str(DATA_DIR),
            stdout=log_fh,
            stderr=log_fh,
            stdin=subprocess.DEVNULL,
            creationflags=flags,
        )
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

    def download_official_binary(self) -> dict[str, Any]:
        """Download latest official Windows amd64 mihomo binary directly from MetaCubeX GitHub Releases into bin/mihomo.exe."""
        existing = self.resolve_binary()
        if existing:
            return {"ok": True, "already_exists": True, "message": f"已检测到可用核心：{existing}", **self.status()}

        BIN_DIR.mkdir(parents=True, exist_ok=True)
        target_exe = BIN_DIR / ("mihomo.exe" if sys.platform == "win32" else "mihomo")
        api_url = "https://api.github.com/repos/MetaCubeX/mihomo/releases/latest"
        try:
            with httpx.Client(timeout=httpx.Timeout(20.0, read=90.0), follow_redirects=True) as client:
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
                with zipfile.ZipFile(io.BytesIO(dl_resp.content)) as zf:
                    exe_member = next((m for m in zf.namelist() if m.lower().endswith(".exe")), None)
                    if not exe_member:
                        return {"ok": False, "message": "压缩包中未找到 .exe 可执行文件", **self.status()}
                    target_exe.write_bytes(zf.read(exe_member))
            return {
                "ok": True,
                "downloaded": True,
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
