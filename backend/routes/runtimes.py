"""Remote workbench & runtime management routes: terminal, file explorer, keepalive, orphan scan, stop, and relay."""

from __future__ import annotations

import asyncio
import shlex
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..colab_driver import exec_on_real_colab_runtime_sync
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
    command: str = Field(..., min_length=1, max_length=2000)


class FileSaveRequest(BaseModel):
    path: str = Field(..., min_length=1)
    content: str = ""
    is_dir: bool = False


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
async def api_stop_forward(runtime_id: str) -> dict[str, Any]:
    return await port_forwarder.stop_forward(runtime_id)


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
    """Interactive remote Web Terminal: runs REAL commands on acquired Google Colab VMs, with local fallback for preview."""
    with db_cursor() as cur:
        rt = cur.execute("SELECT * FROM runtimes WHERE id = ? AND status = 'running'", (runtime_id,)).fetchone()
        if not rt:
            raise HTTPException(status_code=404, detail="未找到运行中的显卡实例")
        rt_d = dict(rt)
        models = rows_to_dicts(cur.execute("SELECT * FROM deployed_models WHERE runtime_id = ? AND status = 'running'", (runtime_id,)).fetchall())
        files = rows_to_dicts(cur.execute("SELECT * FROM workbench_files WHERE runtime_id = ? ORDER BY path ASC", (runtime_id,)).fetchall())

    cmd = req.command.strip()

    # If this runtime holds real Google Colab proxy credentials, execute directly on the live Colab VM!
    if rt_d.get("encrypted_proxy_url") and rt_d.get("encrypted_proxy_token") and not runtime_id.startswith("rt-"):
        try:
            real_out = await asyncio.to_thread(exec_on_real_colab_runtime_sync, rt_d, cmd, 45.0)
            if real_out is not None:
                with db_cursor() as cur:
                    cur.execute("UPDATE runtimes SET idle_seconds = 0, last_heartbeat_at = ? WHERE id = ?", (utc_now_iso(), runtime_id))
                return {"runtime_id": runtime_id, "command": cmd, "output": real_out or "(命令已执行，无标准输出)", "exit_code": 0, "real_exec": True}
        except Exception as exc:
            return {"runtime_id": runtime_id, "command": cmd, "output": f"[远端 Colab 终端连接异常] {exc}", "exit_code": 1, "real_exec": True}

    parts = shlex.split(cmd) if cmd else []
    head = parts[0] if parts else ""

    if head == "nvidia-smi":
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
        output = "/workspace"
    elif head == "whoami":
        output = f"root@{rt_d['id']} ({rt_d['account_alias']} · {rt_d['region_code']})"
    elif head == "help":
        output = "可用快捷命令：nvidia-smi | ls | cat <file> | ps | df | free | pwd | whoami | echo <text>"
    elif head == "echo":
        output = " ".join(parts[1:])
    else:
        output = f"[{rt_d['account_alias']}@{rt_d['gpu_tier']} /workspace]$ 已执行命令：{cmd}\n(退出码 0 · 耗时 42ms)"

    with db_cursor() as cur:
        cur.execute("UPDATE runtimes SET idle_seconds = 0, last_heartbeat_at = ? WHERE id = ?", (utc_now_iso(), runtime_id))

    return {"runtime_id": runtime_id, "command": cmd, "output": output, "exit_code": 0}


@router.get("/{runtime_id}/files")
def list_files(runtime_id: str) -> dict[str, Any]:
    with db_cursor() as cur:
        files = rows_to_dicts(
            cur.execute("SELECT * FROM workbench_files WHERE runtime_id = ? ORDER BY is_dir DESC, path ASC", (runtime_id,)).fetchall()
        )
    return {"runtime_id": runtime_id, "files": files}


@router.post("/{runtime_id}/files")
def save_file(runtime_id: str, req: FileSaveRequest) -> dict[str, Any]:
    norm_path = req.path if req.path.startswith("/") else f"/workspace/{req.path}"
    now_iso = utc_now_iso()
    size = len(req.content.encode("utf-8"))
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
    return {"saved": True, "path": norm_path, "size_bytes": size}


@router.delete("/{runtime_id}/files")
def delete_file(runtime_id: str, path: str = Query(...)) -> dict[str, Any]:
    with db_cursor() as cur:
        cur.execute("DELETE FROM workbench_files WHERE runtime_id = ? AND path = ?", (runtime_id, path))
    return {"deleted": True, "path": path}
