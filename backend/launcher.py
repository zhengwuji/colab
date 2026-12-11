"""Windows-friendly local launcher & stopper for 魔鬼colab辅助 (127.0.0.1:8765 local-only)."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from contextlib import contextmanager
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
PID_FILE = DATA_DIR / "server.pid"
LOG_FILE = DATA_DIR / "server.log"
DESKTOP_LOCK_FILE = DATA_DIR / "desktop.lock"
DESKTOP_PORT_FILE = DATA_DIR / "desktop.port"

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
PORT = DEFAULT_PORT
URL = f"http://{HOST}:{PORT}"
HEALTH_URL = f"{URL}/api/health"


def _saved_port() -> int:
    if DESKTOP_PORT_FILE.exists():
        try:
            p = int(DESKTOP_PORT_FILE.read_text(encoding="utf-8").strip())
            if 1024 <= p <= 65535:
                return p
        except Exception:
            pass
    return DEFAULT_PORT


def is_server_alive(timeout: float = 1.0, port: int | None = None) -> bool:
    target_port = port or _saved_port()
    try:
        with urllib.request.urlopen(f"http://{HOST}:{target_port}/api/health", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def _is_port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((HOST, port)) != 0


def _pick_launch_port(preferred: int = DEFAULT_PORT) -> int:
    if _is_port_free(preferred):
        return preferred
    for cand in range(preferred + 1, preferred + 35):
        if _is_port_free(cand):
            return cand
    return preferred


@contextmanager
def _single_instance_launch_lock():
    """Acquire exclusive file lock on data/desktop.lock to prevent duplicate concurrent launches."""
    fh = open(DESKTOP_LOCK_FILE, "a+", encoding="utf-8")
    locked = False
    try:
        if sys.platform == "win32":
            import msvcrt
            for _ in range(10):
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    time.sleep(0.25)
        yield locked
    finally:
        if locked and sys.platform == "win32":
            try:
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        fh.close()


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
    with _single_instance_launch_lock():
        existing_port = _saved_port()
        for check_port in dict.fromkeys((existing_port, DEFAULT_PORT)):
            if is_server_alive(port=check_port):
                live_url = f"http://{HOST}:{check_port}"
                print(f"[魔鬼colab辅助] 检测到本地服务已在运行（单实例复用）：{live_url}")
                if open_browser:
                    print(f"[魔鬼colab辅助] 正在自动打开浏览器：{live_url}")
                    webbrowser.open(live_url)
                return 0

        chosen_port = _pick_launch_port(DEFAULT_PORT)
        launch_url = f"http://{HOST}:{chosen_port}"
        if chosen_port != DEFAULT_PORT:
            print(f"[魔鬼colab辅助] 提示：默认端口 {DEFAULT_PORT} 已被其他程序占用，自动切换至空闲本地端口 {chosen_port}")
        print(f"[魔鬼colab辅助] 正在启动仅本地服务 ({launch_url}) ...")

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"

        log_fh = open(LOG_FILE, "a", encoding="utf-8")
        creation_flags = 0
        if sys.platform == "win32":
            creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW

        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", HOST, "--port", str(chosen_port)],
            cwd=str(BASE_DIR),
            env=env,
            stdout=log_fh,
            stderr=log_fh,
            stdin=subprocess.DEVNULL,
            creationflags=creation_flags,
            close_fds=True,
        )
        PID_FILE.write_text(str(proc.pid), encoding="utf-8")
        DESKTOP_PORT_FILE.write_text(str(chosen_port), encoding="utf-8")

        ready = False
        for _ in range(60):
            if is_server_alive(timeout=0.5, port=chosen_port):
                ready = True
                break
            if proc.poll() is not None:
                break
            time.sleep(0.35)

        if not ready:
            print(f"[魔鬼colab辅助] 启动失败，请检查日志文件：{LOG_FILE}")
            return 1

        print(f"[魔鬼colab辅助] 启动成功！(PID: {proc.pid} · 地址: {launch_url})")
        if open_browser:
            print(f"[魔鬼colab辅助] 正在自动打开浏览器：{launch_url}")
            webbrowser.open(launch_url)
        print("[魔鬼colab辅助] 服务已在后台运行；如需关闭，请双击 stop.bat。")
        return 0


def cmd_stop() -> int:
    active_port = _saved_port()
    targets: set[int] = set()
    if PID_FILE.exists():
        try:
            pid_val = int(PID_FILE.read_text(encoding="utf-8").strip())
            if pid_val > 0:
                targets.add(pid_val)
        except Exception:
            pass

    for check_p in {DEFAULT_PORT, active_port}:
        for p in find_listening_pids(check_p):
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
        print(f"[魔鬼colab辅助] 当前未检测到运行中的本地服务（端口 {active_port} 空闲）。")
        PID_FILE.unlink(missing_ok=True)
        DESKTOP_PORT_FILE.unlink(missing_ok=True)
        return 0

    killed = 0
    for pid in sorted(targets):
        if kill_pid(pid):
            killed += 1

    # Wait briefly for socket release
    for _ in range(15):
        if not is_server_alive(timeout=0.3, port=active_port) and not find_listening_pids(active_port):
            break
        time.sleep(0.2)

    PID_FILE.unlink(missing_ok=True)
    DESKTOP_PORT_FILE.unlink(missing_ok=True)
    if not find_listening_pids(active_port):
        print(f"[魔鬼colab辅助] 服务已成功停止（已结束 {killed} 个进程，端口 {active_port} 已释放）。")
        return 0
    print(f"[魔鬼colab辅助] 警告：端口 {active_port} 仍被占用，请检查任务管理器。")
    return 1


def main() -> int:
    action = sys.argv[1].lower() if len(sys.argv) > 1 else "start"
    no_browser = "--no-browser" in sys.argv[2:]
    if action == "start":
        return cmd_start(open_browser=not no_browser)
    if action == "stop":
        return cmd_stop()
    if action == "status":
        active_port = _saved_port()
        alive = is_server_alive(port=active_port)
        print(f"[魔鬼colab辅助] 运行状态：{'运行中' if alive else '已停止'} (http://{HOST}:{active_port})")
        return 0 if alive else 1
    print("用法: python backend/launcher.py [start|stop|status]")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
