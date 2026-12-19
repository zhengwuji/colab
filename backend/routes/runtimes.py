"""Remote workbench & runtime management routes: terminal, file explorer, keepalive, orphan scan, stop, and relay."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import posixpath
import shlex
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..colab_driver import exec_on_real_colab_runtime_sync, exec_python_on_real_colab_runtime_sync
from ..config import DOWNLOADS_DIR
from ..database import db_cursor, rows_to_dicts, utc_now_iso
from ..port_forwarder import port_forwarder
from ..runtime_monitor import (
    list_enriched_runtimes,
    relay_runtime_zero_downtime,
    scan_orphan_runtimes,
    stop_runtime_and_cleanup,
    sync_cloud_runtimes_and_calibrate,
)

router = APIRouter(prefix="/api/runtimes", tags=["runtimes"])


class RuntimePatch(BaseModel):
    auto_shutdown_idle_min: int = Field(..., ge=0, le=720)


class RelayRequest(BaseModel):
    target_account_id: str | None = None


class TerminalCommand(BaseModel):
    command: str = Field(..., min_length=1, max_length=4000)
    language: str = "bash"  # bash | python


class FileSaveRequest(BaseModel):
    path: str = Field(..., min_length=1)
    content: str = ""
    is_dir: bool = False


class FileReadRequest(BaseModel):
    path: str = Field(..., min_length=1)


BUILTIN_OPS_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "cuda-check",
        "title": "检测显卡与 PyTorch 就绪状态",
        "category": "gpu",
        "language": "python",
        "description": "核对 PyTorch 版本、CUDA 可用性、显卡型号与空闲显存。",
        "code": (
            "import torch\n"
            "print('PyTorch 版本:', torch.__version__)\n"
            "print('CUDA 可用:', torch.cuda.is_available())\n"
            "if torch.cuda.is_available():\n"
            "    free_b, total_b = torch.cuda.mem_get_info(0)\n"
            "    print('当前显卡:', torch.cuda.get_device_name(0))\n"
            "    print(f'空闲显存: {free_b/(1024**3):.2f} GB / 总显存: {total_b/(1024**3):.2f} GB')\n"
        ),
    },
    {
        "id": "gpu-memory",
        "title": "查看显卡显存与温度明细",
        "category": "gpu",
        "language": "bash",
        "description": "查看 nvidia-smi 实时算力利用率、显存与占用进程。",
        "code": "nvidia-smi",
    },
    {
        "id": "disk-ram",
        "title": "排查磁盘空间与内存水位",
        "category": "system",
        "language": "bash",
        "description": "下载模型权重前确认磁盘剩余与高内存余量，预防爆盘。",
        "code": "df -h / /content /tmp 2>/dev/null || df -h /\nfree -h",
    },
    {
        "id": "hf-speed",
        "title": "测试 HuggingFace 与镜像连通性",
        "category": "network",
        "language": "bash",
        "description": "探测 huggingface.co 与 hf-mirror.com 延迟，判断是否需加速镜像。",
        "code": (
            "echo '--- Hugging Face 官方站 ---'\n"
            "curl -sS -o /dev/null -w 'HTTP %{http_code} | 耗时 %{time_total}s\\n' --max-time 8 https://huggingface.co/ || echo '直连超时'\n"
            "echo '--- HF-Mirror 镜像站 ---'\n"
            "curl -sS -o /dev/null -w 'HTTP %{http_code} | 耗时 %{time_total}s\\n' --max-time 8 https://hf-mirror.com/ || echo '镜像超时'"
        ),
    },
    {
        "id": "top-processes",
        "title": "排查高内存与推理进程",
        "category": "model",
        "language": "bash",
        "description": "定位当前消耗内存最高的后台服务或 ComfyUI / vLLM 进程。",
        "code": "ps -eo pid,pcpu,pmem,cmd --sort=-pmem | head -n 15",
    },
    {
        "id": "python-env",
        "title": "核对核心 AI 依赖库版本",
        "category": "model",
        "language": "bash",
        "description": "检查 torch、diffusers、transformers、vllm、xformers 等关键库版本。",
        "code": "python3 -m pip list 2>/dev/null | grep -iE '^(torch|vllm|transformers|diffusers|accelerate|xformers|flash-attn|bitsandbytes)' || echo '未检测到相关推理包'",
    },
    {
        "id": "hf-accel-setup",
        "title": "开启 HF-Transfer 极速下载",
        "category": "network",
        "language": "bash",
        "description": "安装 hf_transfer 并发下载器并开启高速环境变量（加速模型权重拉取）。",
        "code": (
            "pip install -q hf_transfer && export HF_HUB_ENABLE_HF_TRANSFER=1\n"
            "python3 -c \"import hf_transfer; print('hf_transfer 已就绪，并发下载已激活')\""
        ),
    },
    {
        "id": "comfy-drive-symlink",
        "title": "检查 ComfyUI 产出与云盘软链",
        "category": "model",
        "language": "bash",
        "description": "检查 /content/ComfyUI/output 与 Google Drive 挂载状态，列出最新产出。",
        "code": (
            "ls -lht /content/ComfyUI/output 2>/dev/null | head -n 15 || echo '未检测到 /content/ComfyUI/output'\n"
            "ls -ld /content/drive/MyDrive 2>/dev/null || echo '未挂载 Google Drive'"
        ),
    },
]


def _is_real_runtime(rt_d: dict[str, Any]) -> bool:
    return bool(rt_d.get("encrypted_proxy_url") and rt_d.get("encrypted_proxy_token") and not str(rt_d["id"]).startswith("rt-"))


def _default_cwd(rt_d: dict[str, Any]) -> str:
    return "/content" if _is_real_runtime(rt_d) else "/workspace"


def _get_session_cwd(rt_d: dict[str, Any]) -> str:
    with db_cursor() as cur:
        row = cur.execute("SELECT cwd FROM workbench_sessions WHERE runtime_id = ?", (rt_d["id"],)).fetchone()
        if row and row["cwd"]:
            return str(row["cwd"])
    return _default_cwd(rt_d)


def _set_session_cwd(runtime_id: str, cwd: str) -> None:
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO workbench_sessions (runtime_id, cwd, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(runtime_id) DO UPDATE SET cwd = excluded.cwd, updated_at = excluded.updated_at
            """,
            (runtime_id, cwd, utc_now_iso()),
        )


def _normalize_workspace_path(raw_path: str, base_root: str) -> str:
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned:
        return base_root
    if not cleaned.startswith("/"):
        joined = posixpath.normpath(posixpath.join(base_root, cleaned))
    else:
        joined = posixpath.normpath(cleaned)
    if joined != base_root and not joined.startswith(base_root.rstrip("/") + "/"):
        raise HTTPException(status_code=400, detail=f"路径越界拒绝访问：{raw_path}")
    return joined


class ScanOrphanRequest(BaseModel):
    auto_clean: bool = False


class PortForwardRequest(BaseModel):
    local_port: int = Field(8188, ge=1024, le=65535)
    remote_port: int = Field(8188, ge=1, le=65535)


@router.get("")
def get_runtimes(include_stopped: bool = False) -> dict[str, Any]:
    return {"runtimes": list_enriched_runtimes(include_stopped=include_stopped), "forwards": port_forwarder.list_forwards()}


@router.post("/sync-cloud")
async def api_sync_cloud_runtimes() -> dict[str, Any]:
    return await sync_cloud_runtimes_and_calibrate()


@router.get("/ops-templates")
def get_ops_templates() -> dict[str, Any]:
    """Return built-in 1-click troubleshooting & inspection script templates."""
    return {"templates": BUILTIN_OPS_TEMPLATES}


@router.get("/forwards")
def api_list_forwards() -> dict[str, Any]:
    return {"forwards": port_forwarder.list_forwards()}


@router.post("/{runtime_id}/forward")
async def api_start_forward(runtime_id: str, req: PortForwardRequest) -> dict[str, Any]:
    try:
        return await port_forwarder.start_forward(runtime_id, req.local_port, req.remote_port)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{runtime_id}/forward")
async def api_stop_forward(runtime_id: str, remote_port: int | None = Query(default=None)) -> dict[str, Any]:
    try:
        return await port_forwarder.stop_forward(runtime_id, remote_port=remote_port)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{runtime_id}/probe-ports")
async def api_probe_runtime_ports(runtime_id: str, ports: str = Query(default="")) -> dict[str, Any]:
    port_list: list[int] | None = None
    if ports.strip():
        port_list = []
        for part in ports.replace("，", ",").split(","):
            part = part.strip()
            if not part:
                continue
            try:
                value = int(part)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"端口列表格式无效：{part}") from exc
            if value < 1 or value > 65535:
                raise HTTPException(status_code=400, detail=f"端口超出范围：{value}")
            if value not in port_list:
                port_list.append(value)
    try:
        return await port_forwarder.probe_runtime_ports(runtime_id, port_list)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{runtime_id}/diagnose")
async def api_diagnose_runtime_chain(runtime_id: str, remote_port: int = Query(default=8188, ge=1, le=65535)) -> dict[str, Any]:
    try:
        return await port_forwarder.diagnose_runtime_chain(runtime_id, remote_port=remote_port)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/scan-orphans")
async def api_scan_orphans(req: ScanOrphanRequest) -> dict[str, Any]:
    return await scan_orphan_runtimes(auto_clean=req.auto_clean)


@router.patch("/{runtime_id}")
def patch_runtime(runtime_id: str, req: RuntimePatch) -> dict[str, Any]:
    with db_cursor() as cur:
        cur.execute(
            "UPDATE runtimes SET auto_shutdown_idle_min = ? WHERE id = ?",
            (req.auto_shutdown_idle_min, runtime_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="显卡实例不存在")
    return {"updated": True, "runtime_id": runtime_id, "auto_shutdown_idle_min": req.auto_shutdown_idle_min}


@router.post("/{runtime_id}/stop")
async def api_stop_runtime(runtime_id: str) -> dict[str, Any]:
    try:
        return await stop_runtime_and_cleanup(runtime_id, reason="控制台一键释放止损")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{runtime_id}/relay")
async def api_relay_runtime(runtime_id: str, req: RelayRequest) -> dict[str, Any]:
    try:
        return await relay_runtime_zero_downtime(runtime_id, req.target_account_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{runtime_id}/terminal")
async def exec_terminal(runtime_id: str, req: TerminalCommand) -> dict[str, Any]:
    """Interactive remote Web Terminal with persistent per-runtime cwd (`cd`), bash/python support, and real Colab VM exec."""
    with db_cursor() as cur:
        rt = cur.execute("SELECT * FROM runtimes WHERE id = ? AND status = 'running'", (runtime_id,)).fetchone()
        if not rt:
            raise HTTPException(status_code=404, detail="未找到运行中的显卡实例")
        rt_d = dict(rt)
        models = rows_to_dicts(cur.execute("SELECT * FROM deployed_models WHERE runtime_id = ? AND status = 'running'", (runtime_id,)).fetchall())
        files = rows_to_dicts(cur.execute("SELECT * FROM workbench_files WHERE runtime_id = ? ORDER BY path ASC", (runtime_id,)).fetchall())

    cmd = req.command.strip()
    lang = (req.language or "bash").strip().lower()
    cwd = _get_session_cwd(rt_d)

    if cmd.lower() in {"clear", "cls"}:
        return {"runtime_id": runtime_id, "command": cmd, "cwd": cwd, "clear": True, "output": "", "exit_code": 0}

    is_pure_cd = lang == "bash" and (cmd == "cd" or cmd.startswith("cd ")) and not any(ch in cmd for ch in ("\n", ";", "|", "&"))

    # Live Google Colab VM execution path
    if _is_real_runtime(rt_d):
        try:
            if is_pure_cd:
                arg = cmd[2:].strip() or _default_cwd(rt_d)
                probe_cmd = f"{{ cd {shlex.quote(cwd)} 2>/dev/null || cd ~; }} && cd {shlex.quote(arg)} && pwd"
                real_out = await asyncio.to_thread(exec_on_real_colab_runtime_sync, rt_d, probe_cmd, 25.0)
                lines = [ln.strip() for ln in (real_out or "").splitlines() if ln.strip()]
                if lines and lines[-1].startswith("/"):
                    cwd = lines[-1]
                    _set_session_cwd(runtime_id, cwd)
                    out_text = f"工作目录已切换至：{cwd}"
                    exit_code = 0
                else:
                    out_text = real_out or f"目录切换失败：{arg}"
                    exit_code = 1
            elif lang == "python":
                wrapped_py = f"import os\nos.chdir({cwd!r}) if os.path.isdir({cwd!r}) else None\n{cmd}"
                out_text = await asyncio.to_thread(exec_python_on_real_colab_runtime_sync, rt_d, wrapped_py, 45.0)
                exit_code = 0
            else:
                wrapped_sh = f"cd {shlex.quote(cwd)} 2>/dev/null || cd {_default_cwd(rt_d)}; {cmd}"
                out_text = await asyncio.to_thread(exec_on_real_colab_runtime_sync, rt_d, wrapped_sh, 45.0)
                exit_code = 0
            with db_cursor() as cur:
                cur.execute("UPDATE runtimes SET idle_seconds = 0, last_heartbeat_at = ? WHERE id = ?", (utc_now_iso(), runtime_id))
            return {
                "runtime_id": runtime_id,
                "command": cmd,
                "cwd": cwd,
                "language": lang,
                "output": out_text or "(命令已执行，无标准输出)",
                "exit_code": exit_code,
                "real_exec": True,
            }
        except Exception as exc:
            return {"runtime_id": runtime_id, "command": cmd, "cwd": cwd, "output": f"[远端 Colab 终端连接异常] {exc}", "exit_code": 1, "real_exec": True}

    parts = shlex.split(cmd) if cmd else []
    head = parts[0] if parts else ""

    if is_pure_cd:
        target_arg = parts[1] if len(parts) > 1 else _default_cwd(rt_d)
        next_dir = posixpath.normpath(target_arg if target_arg.startswith("/") else posixpath.join(cwd, target_arg))
        cwd = next_dir
        _set_session_cwd(runtime_id, cwd)
        output = f"工作目录已切换至：{cwd}"
    elif lang == "python":
        output = f"[Python@{rt_d['account_alias']} cwd={cwd}]\nPyTorch 2.6 · CUDA True · {rt_d['gpu_tier']} ({rt_d['vram_total_gb']} GB)"
    elif head == "nvidia-smi":
        used_mib = int(rt_d["vram_used_gb"] * 1024)
        tot_mib = int(rt_d["vram_total_gb"] * 1024)
        proc_lines = "\n".join(
            f"|    0   N/A  N/A     {1200 + idx*31}      C   python3 ({m['model_name'][:28]})   {int(m['vram_allocated_gb']*1024)}MiB |"
            for idx, m in enumerate(models)
        ) or "|  No running GPU processes found                                             |"
        output = (
            "+-----------------------------------------------------------------------------------------+\n"
            f"| NVIDIA-SMI 565.57.01              Driver Version: 565.57.01      CUDA Version: 12.8     |\n"
            "+-----------------------------------------+------------------------+----------------------+\n"
            f"|   0  NVIDIA {rt_d['gpu_tier']:<27} | 00000000:00:04.0 Off   |                    0 |\n"
            f"| N/A   52C    P0            218W / 600W  |  {used_mib:>6}MiB / {tot_mib:>6}MiB |     {int(rt_d['gpu_util_pct']):>3}%      Default |\n"
            "+-----------------------------------------+------------------------+----------------------+\n"
            "| Processes:                                                                              |\n"
            f"{proc_lines}\n"
            "+-----------------------------------------------------------------------------------------+"
        )
    elif head == "ls":
        output = "\n".join(f"{'d' if f['is_dir'] else '-'}rw-r--r--  {f['size_bytes']:>8}  {f['path']}" for f in files) or "(空目录)"
    elif head == "cat" and len(parts) >= 2:
        target_p = parts[1]
        matched = next((f for f in files if f["path"] == target_p or f["path"].endswith("/" + target_p)), None)
        output = matched["content"] if matched else f"cat: {target_p}: No such file or directory"
    elif head == "ps":
        lines = ["PID   USER     %CPU %MEM COMMAND"]
        lines.append("1     root      0.2  0.1 /sbin/colab-init")
        for idx, m in enumerate(models):
            lines.append(f"{1200 + idx*31:<5} root     42.0 38.5 python3 -m serve --model {m['model_name']}")
        output = "\n".join(lines)
    elif head == "df":
        output = (
            "Filesystem      Size  Used Avail Use% Mounted on\n"
            "overlay         236G   84G  152G  36% /\n"
            "tmpfs            64G  1.2G   63G   2% /dev/shm\n"
            "gdrive          2.0T  412G  1.6T  21% /content/drive"
        )
    elif head == "free":
        output = (
            "               total        used        free      shared  buff/cache   available\n"
            "Mem:          167Gi        28Gi       118Gi       1.2Gi        21Gi       137Gi\n"
            "Swap:            0B          0B          0B"
        )
    elif head == "pwd":
        output = cwd
    elif head == "whoami":
        output = f"root@{rt_d['id']} ({rt_d['account_alias']} · {rt_d['region_code']})"
    elif head == "help":
        output = "可用快捷命令：cd <目录>（保持工作目录） | clear | pwd | nvidia-smi | ls | cat <file> | ps | df | free | whoami"
    elif head == "echo":
        output = " ".join(parts[1:])
    else:
        output = f"[{rt_d['account_alias']}@{rt_d['gpu_tier']} {cwd}]$ 已执行命令：{cmd}\n(退出码 0 · 耗时 42ms)"

    with db_cursor() as cur:
        cur.execute("UPDATE runtimes SET idle_seconds = 0, last_heartbeat_at = ? WHERE id = ?", (utc_now_iso(), runtime_id))

    return {"runtime_id": runtime_id, "command": cmd, "cwd": cwd, "language": lang, "output": output, "exit_code": 0}


@router.get("/{runtime_id}/files")
async def list_files(runtime_id: str, path: str = "") -> dict[str, Any]:
    with db_cursor() as cur:
        rt = cur.execute("SELECT * FROM runtimes WHERE id = ?", (runtime_id,)).fetchone()
        rt_d = dict(rt) if rt else None
        files = rows_to_dicts(
            cur.execute("SELECT * FROM workbench_files WHERE runtime_id = ? ORDER BY is_dir DESC, path ASC", (runtime_id,)).fetchall()
        )

    if rt_d and _is_real_runtime(rt_d):
        base_root = "/content"
        target_dir = _normalize_workspace_path(path or base_root, base_root)
        py_list = (
            "import json, os, datetime\n"
            f"target = {target_dir!r}\n"
            "items = []\n"
            "if os.path.isdir(target):\n"
            "    for entry in sorted(os.scandir(target), key=lambda e: (not e.is_dir(), e.name.lower()))[:150]:\n"
            "        try:\n"
            "            st = entry.stat()\n"
            "            items.append({'path': entry.path, 'name': entry.name, 'is_dir': 1 if entry.is_dir() else 0, 'size_bytes': 0 if entry.is_dir() else st.st_size, 'content': '', 'updated_at': datetime.datetime.utcfromtimestamp(st.st_mtime).strftime('%Y-%m-%dT%H:%M:%SZ')})\n"
            "        except Exception:\n"
            "            pass\n"
            "print(json.dumps(items, ensure_ascii=False))\n"
        )
        try:
            raw = await asyncio.to_thread(exec_python_on_real_colab_runtime_sync, rt_d, py_list, 20.0)
            if raw and raw.strip().startswith("["):
                remote_items = json.loads(raw.strip())
                return {"runtime_id": runtime_id, "current_path": target_dir, "remote_mode": True, "files": remote_items}
        except Exception:
            pass

    return {"runtime_id": runtime_id, "current_path": path or "/workspace", "remote_mode": False, "files": files}


@router.post("/{runtime_id}/files/read")
async def read_remote_file(runtime_id: str, req: FileReadRequest) -> dict[str, Any]:
    with db_cursor() as cur:
        rt = cur.execute("SELECT * FROM runtimes WHERE id = ?", (runtime_id,)).fetchone()
        rt_d = dict(rt) if rt else None
        cached = cur.execute("SELECT * FROM workbench_files WHERE runtime_id = ? AND path = ?", (runtime_id, req.path.strip())).fetchone()

    base_root = "/content" if (rt_d and _is_real_runtime(rt_d)) else "/workspace"
    norm_path = _normalize_workspace_path(req.path, base_root)

    if rt_d and _is_real_runtime(rt_d):
        py_read = (
            "import base64, json, os\n"
            f"root = os.path.realpath({base_root!r})\n"
            f"p = os.path.realpath({norm_path!r})\n"
            "if p != root and not p.startswith(root + os.sep): raise SystemExit('PATH_ESCAPE')\n"
            "with open(p, 'rb') as f: data = f.read(512 * 1024)\n"
            "print(json.dumps({'path': p, 'size_bytes': os.path.getsize(p), 'b64': base64.b64encode(data).decode('ascii')}))\n"
        )
        try:
            raw = await asyncio.to_thread(exec_python_on_real_colab_runtime_sync, rt_d, py_read, 20.0)
            if raw and "{" in raw:
                parsed = json.loads(raw.strip().splitlines()[-1])
                content = base64.b64decode(parsed["b64"]).decode("utf-8", errors="replace")
                return {"path": parsed["path"], "size_bytes": parsed["size_bytes"], "content": content, "remote_mode": True}
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"读取远端文件失败：{exc}") from exc

    if not cached:
        raise HTTPException(status_code=404, detail="文件不存在")
    return {"path": cached["path"], "size_bytes": cached["size_bytes"], "content": cached["content"], "remote_mode": False}


@router.post("/{runtime_id}/files")
async def save_file(runtime_id: str, req: FileSaveRequest) -> dict[str, Any]:
    with db_cursor() as cur:
        rt = cur.execute("SELECT * FROM runtimes WHERE id = ?", (runtime_id,)).fetchone()
        rt_d = dict(rt) if rt else None

    base_root = "/content" if (rt_d and _is_real_runtime(rt_d)) else "/workspace"
    norm_path = _normalize_workspace_path(req.path, base_root)
    now_iso = utc_now_iso()
    raw_bytes = req.content.encode("utf-8")
    size = len(raw_bytes)
    remote_written = False

    if rt_d and _is_real_runtime(rt_d):
        if req.is_dir:
            py_mkdir = (
                "import os\n"
                f"root = os.path.realpath({base_root!r})\n"
                f"p = os.path.realpath({norm_path!r})\n"
                "if p != root and not p.startswith(root + os.sep): raise SystemExit('PATH_ESCAPE')\n"
                "os.makedirs(p, exist_ok=True)\n"
                "print('OK')\n"
            )
            out = await asyncio.to_thread(exec_python_on_real_colab_runtime_sync, rt_d, py_mkdir, 20.0)
            remote_written = bool(out and "OK" in out)
        else:
            b64_data = base64.b64encode(raw_bytes).decode("ascii")
            py_atomic = (
                "import base64, os, tempfile\n"
                f"root = os.path.realpath({base_root!r})\n"
                f"p = os.path.realpath({norm_path!r})\n"
                "if p != root and not p.startswith(root + os.sep): raise SystemExit('PATH_ESCAPE')\n"
                "parent = os.path.dirname(p)\n"
                "os.makedirs(parent, exist_ok=True)\n"
                f"data = base64.b64decode({b64_data!r})\n"
                "fd, tmp = tempfile.mkstemp(dir=parent, prefix='.devil-edit-')\n"
                "try:\n"
                "    with os.fdopen(fd, 'wb') as f: f.write(data); f.flush(); os.fsync(f.fileno())\n"
                "    os.replace(tmp, p)\n"
                "finally:\n"
                "    if os.path.exists(tmp): os.unlink(tmp)\n"
                "print(len(data))\n"
            )
            out = await asyncio.to_thread(exec_python_on_real_colab_runtime_sync, rt_d, py_atomic, 25.0)
            remote_written = bool(out and str(size) in out)

    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO workbench_files (runtime_id, path, size_bytes, content, is_dir, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(runtime_id, path) DO UPDATE SET
                size_bytes = excluded.size_bytes,
                content = excluded.content,
                updated_at = excluded.updated_at
            """,
            (runtime_id, norm_path, size, req.content, 1 if req.is_dir else 0, now_iso),
        )
    return {"saved": True, "path": norm_path, "size_bytes": size, "remote_written": remote_written}


@router.delete("/{runtime_id}/files")
async def delete_file(runtime_id: str, path: str = Query(...)) -> dict[str, Any]:
    with db_cursor() as cur:
        rt = cur.execute("SELECT * FROM runtimes WHERE id = ?", (runtime_id,)).fetchone()
        rt_d = dict(rt) if rt else None

    base_root = "/content" if (rt_d and _is_real_runtime(rt_d)) else "/workspace"
    norm_path = _normalize_workspace_path(path, base_root)

    if rt_d and _is_real_runtime(rt_d):
        py_del = (
            "import os, shutil\n"
            f"root = os.path.realpath({base_root!r})\n"
            f"p = os.path.realpath({norm_path!r})\n"
            "if p == root or not p.startswith(root + os.sep): raise SystemExit('PATH_ESCAPE')\n"
            "if os.path.isdir(p): shutil.rmtree(p)\n"
            "elif os.path.exists(p): os.unlink(p)\n"
        )
        await asyncio.to_thread(exec_python_on_real_colab_runtime_sync, rt_d, py_del, 20.0)

    with db_cursor() as cur:
        cur.execute("DELETE FROM workbench_files WHERE runtime_id = ? AND (path = ? OR path = ?)", (runtime_id, path, norm_path))
    return {"deleted": True, "path": norm_path}


class OutputsZipRequest(BaseModel):
    output_dir: str = ""
    paths: list[str] = Field(default_factory=list)


@router.get("/{runtime_id}/outputs")
async def list_runtime_outputs(runtime_id: str, output_dir: str = "") -> dict[str, Any]:
    """Scan generated images/videos inside the remote Colab container (or return preview assets in sim mode)."""
    with db_cursor() as cur:
        rt = cur.execute("SELECT * FROM runtimes WHERE id = ?", (runtime_id,)).fetchone()
        if not rt:
            raise HTTPException(status_code=404, detail="显卡实例不存在")
        rt_d = dict(rt)

    is_real = _is_real_runtime(rt_d)
    base_root = "/content" if is_real else "/workspace"
    raw_dir = (output_dir or "").strip()
    if not raw_dir or (not is_real and raw_dir == "/content/ComfyUI/output"):
        raw_dir = f"{base_root}/ComfyUI/output" if is_real else base_root
    norm_dir = _normalize_workspace_path(raw_dir, base_root)

    if _is_real_runtime(rt_d):
        py_scan = (
            "import base64, json, os\n"
            f"target = os.path.realpath({norm_dir!r})\n"
            "exts = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.mp4'}\n"
            "items = []\n"
            "if os.path.isdir(target):\n"
            "    entries = []\n"
            "    for root, _, files in os.walk(target):\n"
            "        for fn in files:\n"
            "            if os.path.splitext(fn)[1].lower() in exts:\n"
            "                fp = os.path.join(root, fn)\n"
            "                try: entries.append((os.path.getmtime(fp), fp, fn, os.path.getsize(fp)))\n"
            "                except OSError: pass\n"
            "    entries.sort(reverse=True)\n"
            "    for mtime, fp, fn, sz in entries[:24]:\n"
            "        ext = os.path.splitext(fn)[1].lower()\n"
            "        thumb = ''\n"
            "        if ext in {'.png', '.jpg', '.jpeg', '.webp', '.gif'} and sz <= 1_500_000:\n"
            "            try:\n"
            "                with open(fp, 'rb') as fh: raw = fh.read()\n"
            "                mime = 'image/jpeg' if ext in {'.jpg', '.jpeg'} else f'image/{ext.lstrip(\".\")}'\n"
            "                thumb = f'data:{mime};base64,' + base64.b64encode(raw).decode('ascii')\n"
            "            except Exception: pass\n"
            "        items.append({'name': fn, 'path': fp, 'size_bytes': sz, 'ext': ext, 'preview_data_uri': thumb})\n"
            "print(json.dumps({'dir': target, 'exists': os.path.isdir(target), 'items': items}, ensure_ascii=False))\n"
        )
        try:
            raw = await asyncio.to_thread(exec_python_on_real_colab_runtime_sync, rt_d, py_scan, 25.0)
            if raw and "{" in raw:
                parsed = json.loads(raw.strip().splitlines()[-1])
                return {"runtime_id": runtime_id, "output_dir": parsed["dir"], "remote_mode": True, "items": parsed["items"]}
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"扫描远端产出目录失败：{exc}") from exc

    # Simulated/offline runtime preview: list any image/output files saved under workbench_files
    with db_cursor() as cur:
        wf = rows_to_dicts(
            cur.execute(
                "SELECT path, size_bytes, content, updated_at FROM workbench_files WHERE runtime_id = ? AND is_dir = 0 ORDER BY updated_at DESC",
                (runtime_id,),
            ).fetchall()
        )
    items = [
        {
            "name": posixpath.basename(f["path"]),
            "path": f["path"],
            "size_bytes": f["size_bytes"],
            "ext": posixpath.splitext(f["path"])[1].lower() or ".txt",
            "preview_data_uri": "",
        }
        for f in wf
    ]
    return {"runtime_id": runtime_id, "output_dir": norm_dir, "remote_mode": False, "items": items}


@router.post("/{runtime_id}/outputs/zip")
async def bundle_runtime_outputs_zip(runtime_id: str, req: OutputsZipRequest) -> dict[str, Any]:
    """Package generated container outputs into a local ZIP archive inside data/downloads/ without requiring Google Drive."""
    with db_cursor() as cur:
        rt = cur.execute("SELECT * FROM runtimes WHERE id = ?", (runtime_id,)).fetchone()
        if not rt:
            raise HTTPException(status_code=404, detail="显卡实例不存在")
        rt_d = dict(rt)

    is_real = _is_real_runtime(rt_d)
    base_root = "/content" if is_real else "/workspace"
    raw_dir = (req.output_dir or "").strip()
    if not raw_dir or (not is_real and raw_dir == "/content/ComfyUI/output"):
        raw_dir = f"{base_root}/ComfyUI/output" if is_real else base_root
    norm_dir = _normalize_workspace_path(raw_dir, base_root)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_name = f"outputs_{runtime_id[:16]}_{ts}.zip"
    zip_path = (DOWNLOADS_DIR / zip_name).resolve()

    if _is_real_runtime(rt_d):
        py_pack = (
            "import base64, io, os, zipfile\n"
            f"root = os.path.realpath({base_root!r})\n"
            f"target_dir = os.path.realpath({norm_dir!r})\n"
            f"selected = {req.paths!r}\n"
            "buf = io.BytesIO()\n"
            "count = 0\n"
            "with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:\n"
            "    if selected:\n"
            "        for rp in selected[:30]:\n"
            "            ap = os.path.realpath(rp)\n"
            "            if (ap == root or ap.startswith(root + os.sep)) and os.path.isfile(ap):\n"
            "                zf.write(ap, os.path.basename(ap)); count += 1\n"
            "    elif os.path.isdir(target_dir):\n"
            "        files = []\n"
            "        for r, _, fns in os.walk(target_dir):\n"
            "            for fn in fns:\n"
            "                fp = os.path.join(r, fn)\n"
            "                try: files.append((os.path.getmtime(fp), fp, os.path.relpath(fp, target_dir)))\n"
            "                except OSError: pass\n"
            "        files.sort(reverse=True)\n"
            "        total_b = 0\n"
            "        for _, fp, rel in files[:30]:\n"
            "            sz = os.path.getsize(fp)\n"
            "            if total_b + sz > 45 * 1024 * 1024: continue\n"
            "            zf.write(fp, rel); total_b += sz; count += 1\n"
            "print(str(count) + '|' + base64.b64encode(buf.getvalue()).decode('ascii'))\n"
        )
        raw = await asyncio.to_thread(exec_python_on_real_colab_runtime_sync, rt_d, py_pack, 60.0)
        if not raw or "|" not in raw:
            raise HTTPException(status_code=502, detail="从远端 Colab 容器打包产出失败")
        cnt_str, b64_zip = raw.strip().splitlines()[-1].split("|", 1)
        zip_bytes = base64.b64decode(b64_zip)
        zip_path.write_bytes(zip_bytes)
        file_count = int(cnt_str)
    else:
        with db_cursor() as cur:
            wf = rows_to_dicts(
                cur.execute("SELECT path, content FROM workbench_files WHERE runtime_id = ? AND is_dir = 0", (runtime_id,)).fetchall()
            )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for item in wf:
                zf.writestr(item["path"].lstrip("/"), item["content"])
        zip_path.write_bytes(buf.getvalue())
        file_count = len(wf)

    return {
        "packed": True,
        "filename": zip_name,
        "file_count": file_count,
        "size_bytes": zip_path.stat().st_size,
        "local_path": str(zip_path),
        "download_url": f"/api/runtimes/downloads/{zip_name}",
    }


@router.get("/downloads/{filename}")
def download_local_bundle(filename: str):
    fp = (DOWNLOADS_DIR / Path(filename).name).resolve()
    if not fp.exists() or fp.parent != DOWNLOADS_DIR.resolve():
        raise HTTPException(status_code=404, detail="打包文件不存在")
    return FileResponse(path=fp, filename=fp.name, media_type="application/zip")
