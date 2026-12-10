"""Windows-friendly local launcher & stopper for 魔鬼colab辅助 (127.0.0.1:8765 local-only)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
PID_FILE = DATA_DIR / "server.pid"
LOG_FILE = DATA_DIR / "server.log"

HOST = "127.0.0.1"
PORT = 8765
URL = f"http://{HOST}:{PORT}"
HEALTH_URL = f"{URL}/api/health"


def is_server_alive(timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def find_listening_pids(port: int = PORT) -> list[int]:
    """Find PIDs listening on 127.0.0.1:<port> using Windows built-in netstat."""
    pids: set[int] = set()
    try:
        out = subprocess.check_output(
            ["netstat", "-ano", "-p", "TCP"],
            text=True,
            errors="ignore",
        )
        pattern = re.compile(rf"^\s*TCP\s+(?:127\.0\.0\.1|0\.0\.0\.0|\[::1\]|\[::\]):{port}\s+\S+\s+LISTENING\s+(\d+)\s*$", re.IGNORECASE)
        for line in out.splitlines():
            m = pattern.match(line)
            if m:
                pid = int(m.group(1))
                if pid > 0 and pid != os.getpid():
                    pids.add(pid)
    except Exception:
        pass
    return sorted(pids)


def kill_pid(pid: int) -> bool:
    try:
        res = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


def cmd_start(open_browser: bool = True) -> int:
    if is_server_alive():
        print(f"[魔鬼colab辅助] 本地服务已在运行：{URL}")
        if open_browser:
            print(f"[魔鬼colab辅助] 正在自动打开浏览器：{URL}")
            webbrowser.open(URL)
        return 0

    print(f"[魔鬼colab辅助] 正在启动仅本地服务 ({URL}) ...")

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"

    log_fh = open(LOG_FILE, "a", encoding="utf-8")
    creation_flags = 0
    if sys.platform == "win32":
        creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", HOST, "--port", str(PORT)],
        cwd=str(BASE_DIR),
        env=env,
        stdout=log_fh,
        stderr=log_fh,
        stdin=subprocess.DEVNULL,
        creationflags=creation_flags,
        close_fds=True,
    )
    PID_FILE.write_text(str(proc.pid), encoding="utf-8")

    # Wait until /api/health returns HTTP 200 before opening browser
    ready = False
    for _ in range(60):
        if is_server_alive(timeout=0.5):
            ready = True
            break
        if proc.poll() is not None:
            break
        time.sleep(0.35)

    if not ready:
        print(f"[魔鬼colab辅助] 启动失败，请检查日志文件：{LOG_FILE}")
        return 1

    print(f"[魔鬼colab辅助] 启动成功！(PID: {proc.pid} · 地址: {URL})")
    if open_browser:
        print(f"[魔鬼colab辅助] 正在自动打开浏览器：{URL}")
        webbrowser.open(URL)
    print("[魔鬼colab辅助] 服务已在后台运行；如需关闭，请双击 stop.bat。")
    return 0


def cmd_stop() -> int:
    targets: set[int] = set()
    if PID_FILE.exists():
        try:
            pid_val = int(PID_FILE.read_text(encoding="utf-8").strip())
            if pid_val > 0:
                targets.add(pid_val)
        except Exception:
            pass

    for p in find_listening_pids(PORT):
        targets.add(p)

    # Also stop any managed mihomo proxy kernel child process cleanly
    mihomo_pid_file = DATA_DIR / "mihomo.pid"
    if mihomo_pid_file.exists():
        try:
            mpid = int(mihomo_pid_file.read_text(encoding="utf-8").strip())
            if mpid > 0:
                kill_pid(mpid)
        except Exception:
            pass
        mihomo_pid_file.unlink(missing_ok=True)

    if not targets:
        print(f"[魔鬼colab辅助] 当前未检测到运行中的本地服务（端口 {PORT} 空闲）。")
        if PID_FILE.exists():
            PID_FILE.unlink(missing_ok=True)
        return 0

    killed = 0
    for pid in sorted(targets):
        if kill_pid(pid):
            killed += 1

    # Wait briefly for socket release
    for _ in range(15):
        if not is_server_alive(timeout=0.3) and not find_listening_pids(PORT):
            break
        time.sleep(0.2)

    PID_FILE.unlink(missing_ok=True)
    if not find_listening_pids(PORT):
        print(f"[魔鬼colab辅助] 服务已成功停止（已结束 {killed} 个进程，端口 {PORT} 已释放）。")
        return 0
    print(f"[魔鬼colab辅助] 警告：端口 {PORT} 仍被占用，请检查任务管理器。")
    return 1


def main() -> int:
    action = sys.argv[1].lower() if len(sys.argv) > 1 else "start"
    no_browser = "--no-browser" in sys.argv[2:]
    if action == "start":
        return cmd_start(open_browser=not no_browser)
    if action == "stop":
        return cmd_stop()
    if action == "status":
        alive = is_server_alive()
        print(f"[魔鬼colab辅助] 运行状态：{'运行中' if alive else '已停止'} ({URL})")
        return 0 if alive else 1
    print("用法: python backend/launcher.py [start|stop|status]")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
