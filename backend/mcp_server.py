"""Standard Model Context Protocol (MCP) stdio server for 魔鬼colab辅助.

Allows any MCP-compatible AI Agent (Antigravity, Claude Code, Cursor, Codex, Windsurf)
to operate all features of 魔鬼colab辅助 with structured, self-describing tools.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

# Ensure project root is on sys.path when invoked directly as `python backend/mcp_server.py`
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from mcp.server.fastmcp import FastMCP  # noqa: E402

from backend.cu_batches import add_cu_batch, list_account_batches  # noqa: E402
from backend.database import db_cursor, init_db, rows_to_dicts  # noqa: E402
from backend.drive_manager import download_drive_file_to_local, list_account_drive_files  # noqa: E402
from backend.account_health import compute_health_matrix  # noqa: E402
from backend.env_snapshot import (  # noqa: E402
    create_env_snapshot,
    delete_env_snapshot,
    get_env_snapshot_path,
    list_env_snapshots,
    restore_env_snapshot,
)
from backend.local_guard import local_auth_headers  # noqa: E402
from backend.notebook_presets import (  # noqa: E402
    apply_preset_to_notebook,
    delete_preset as delete_notebook_preset,
    list_presets as list_notebook_presets,
    notebook_queue_runner,
    save_preset as save_notebook_preset,
)
from backend.port_forwarder import port_forwarder  # noqa: E402
from backend.model_gateway import (  # noqa: E402
    deploy_recipe_to_runtime,
    estimate_vram,
    handle_chat_completion,
    run_model_benchmark,
    undeploy_model,
)
from backend.notebook_manager import (  # noqa: E402
    export_notebook_to_recipe,
    load_notebook_detail,
    notebook_runner,
    save_imported_notebook,
    update_notebook_params,
    upload_notebook_to_google_drive,
)
from backend.proxy_manager import (  # noqa: E402
    generate_mihomo_config,
    get_region_summary,
    import_subscription_nodes,
    preflight_check_nodes,
)
from backend.race_engine import race_engine  # noqa: E402
from backend.routes.accounts import list_accounts, sync_account_cu  # noqa: E402
from backend.routes.ledger import get_ledger  # noqa: E402
from backend.routes.overview import get_overview  # noqa: E402
from backend.routes.race import RacerPresetCreate, create_preset, delete_preset, list_presets  # noqa: E402
from backend.routes.runtimes import (  # noqa: E402
    BUILTIN_OPS_TEMPLATES,
    OutputsZipRequest,
    TerminalCommand,
    bundle_runtime_outputs_zip,
    exec_terminal,
    list_runtime_outputs,
)
from backend.runtime_monitor import (  # noqa: E402
    list_enriched_runtimes,
    relay_runtime_zero_downtime,
    scan_orphan_runtimes,
    stop_runtime_and_cleanup,
)

init_db()

mcp = FastMCP(
    "devil-colab",
    instructions=(
        "魔鬼colab辅助本地 MCP 服务：用于管理 Google Colab 多账号算力池、多区域并发抢卡、"
        "代理池健康预检、.ipynb 剧本导入/改参/推送至 Colab/实时云端执行、显存规划与成本审计。"
        "最高铁律：已抢到的算力卡默认永久持续保活，除非用户明确要求手动停止某张卡，严禁自动释放（auto_stop_runtime 必须保持 False）、"
        "严禁调用 stop/unassign 停机，且任何操作都不得导致已抢到的算力卡丢失、断开或停止。"
    ),
)


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def _local_base_url() -> str:
    return os.environ.get("DEVIL_COLAB_BASE_URL", "http://127.0.0.1:8765").rstrip("/")


async def _local_http_request(
    method: str,
    path: str,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> Any:
    """Call the local Devil Colab HTTP API, auto-attaching X-Devil-Token from data/.access_token when present."""
    url = _local_base_url() + (path if path.startswith("/") else "/" + path)
    merged_headers = local_auth_headers({"Accept": "application/json", **(headers or {})})
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.request(method.upper(), url, json=json_body, headers=merged_headers)
    if resp.status_code >= 400:
        detail: Any
        try:
            detail = resp.json()
        except ValueError:
            detail = resp.text
        return {"ok": False, "status_code": resp.status_code, "error": detail}
    ctype = resp.headers.get("content-type", "")
    if "application/json" in ctype:
        return resp.json()
    return resp.text


def _resolve_account_id(selector: str) -> str:
    sel = selector.strip()
    with db_cursor() as cur:
        row = cur.execute(
            "SELECT id FROM accounts WHERE id = ? OR UPPER(alias) = UPPER(?) OR LOWER(email) = LOWER(?)",
            (sel, sel, sel),
        ).fetchone()
    if not row:
        raise ValueError(f"未找到账号「{selector}」，请先调用 colab_list_accounts 查看可用账号")
    return str(row["id"])


@mcp.tool()
def colab_status(chart_range: str = "30d") -> str:
    """获取魔鬼colab辅助全局总览：总剩余 CU、燃烧速率、最短木桶续航、在线 GPU、在线模型、已导入 .ipynb 与安全体检分。"""
    ov = get_overview(range_key=chart_range if chart_range in {"24h", "7d", "30d"} else "30d")
    with db_cursor() as cur:
        nbs = rows_to_dicts(cur.execute("SELECT id, name, filename, code_cell_count, param_count, colab_url FROM notebooks ORDER BY updated_at DESC").fetchall())
    return _dump({"kpis": ov["kpis"], "online_runtimes": ov["online_runtimes"], "online_models": ov["online_models"], "notebooks": nbs, "security_score": ov["security"]["score"]})


@mcp.tool()
def colab_list_accounts() -> str:
    """列出全部已托管的 Google Colab 账号（别名、邮箱、剩余 CU、订阅等级、加密授权状态与调度优先序）。"""
    return _dump(list_accounts())


@mcp.tool()
async def colab_sync_accounts(account: str = "") -> str:
    """实时向 Google Colab 查询并同步计算单元 (CU) 余额。account 留空则同步全部账号，或传入别名(如 A1)/邮箱/ID。"""
    if account.strip():
        aid = _resolve_account_id(account)
        return _dump(await sync_account_cu(aid))
    accs = list_accounts()["accounts"]
    results = []
    for a in accs:
        results.append(await sync_account_cu(a["id"]))
    return _dump({"synced_count": len(results), "results": results})


@mcp.tool()
def colab_list_notebooks() -> str:
    """列出已导入的全部 .ipynb Colab 剧本（ID、文件名、代码格数、#@param 参数数、已同步 Colab 链接）。"""
    with db_cursor() as cur:
        items = rows_to_dicts(cur.execute("SELECT * FROM notebooks ORDER BY updated_at DESC").fetchall())
    return _dump({"notebooks": items, "running": notebook_runner.is_running()})


@mcp.tool()
def colab_import_notebook(file_path: str, custom_name: str = "") -> str:
    """从本机磁盘路径导入一个 .ipynb 文件（如 C:\\path\\to\\your_notebook.ipynb），自动解析所有单元格与 #@param 表单参数。"""
    p = Path(file_path.strip().strip('"').strip("'"))
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(f"文件不存在：{p}")
    nb = save_imported_notebook(p.read_bytes(), filename=p.name, source_path=str(p), custom_name=custom_name)
    return _dump(nb)


@mcp.tool()
def colab_get_notebook_detail(notebook_id: str) -> str:
    """查看指定 Notebook 的全部单元格标题、标签、当前 #@param 表单参数值及最近一次运行状态与输出。"""
    detail = load_notebook_detail(notebook_id)
    live = notebook_runner.get_live_state(notebook_id)
    return _dump({"notebook": detail, "live_run_state": live})


@mcp.tool()
def colab_update_notebook_params(notebook_id: str, updates: list[dict[str, Any]]) -> str:
    """修改 Notebook 中指定单元格的 #@param 参数（仅写回副本，不改原文件）。updates 格式：[{'cell_index': 8, 'name': 'PORT', 'value': 8188}]。"""
    detail = update_notebook_params(notebook_id, updates)
    return _dump({"changed_count": detail.get("changed_count", 0), "notebook_id": notebook_id, "updated_at": detail["updated_at"]})


@mcp.tool()
async def colab_push_notebook_to_drive(notebook_id: str, account: str = "A1") -> str:
    """将已导入/改好参数的 .ipynb 一键上传到指定已授权 Google 账号的 Google Drive，并返回官方 Google Colab 直达打开链接。"""
    aid = _resolve_account_id(account)
    res = await asyncio.to_thread(upload_notebook_to_google_drive, notebook_id, aid)
    return _dump(res)


@mcp.tool()
async def colab_run_notebook(
    notebook_id: str,
    exec_mode: str = "dry_run",
    account: str = "",
    accelerator: str = "T4",
    cell_indices: list[int] | None = None,
    auto_stop_runtime: bool = False,
    wait_for_completion: bool = True,
) -> str:
    """
    实时执行 .ipynb 剧本并捕获每个单元格的逐行输出。
    - exec_mode: 'colab_kernel'（真实 Google Colab 云端内核，需指定已授权 account 与 accelerator=CPU/T4/L4/A100/H100/G4）| 'local_python'（本机 Python 实时执行）| 'dry_run'（零 CU 流程校验）。
    - auto_stop_runtime: 默认 False（保持持续保活，绝不自动释放已抢到的算力卡；仅当用户明确要求释放时才传 True）。
    """
    aid = _resolve_account_id(account) if account.strip() else ""
    start_res = await notebook_runner.start_run(
        notebook_id=notebook_id,
        cell_indices=cell_indices or [],
        exec_mode=exec_mode,
        account_id=aid,
        accelerator=accelerator,
        auto_stop_runtime=auto_stop_runtime,
    )
    if wait_for_completion:
        for _ in range(1800):
            if not notebook_runner.is_running():
                break
            await asyncio.sleep(0.5)
    return _dump({"start": start_res, "live_state": notebook_runner.get_live_state(notebook_id)})


@mcp.tool()
async def colab_race_gpu(
    action: str = "status",
    gpu_priorities: list[str] | None = None,
    regions: list[str] | None = None,
    max_rounds: int = 10,
    sticky_geo: bool = True,
    min_vram_gb: float = 0.0,
    high_ram: bool = True,
    target_win_count: int = 1,
    post_win_notebook_id: str = "",
) -> str:
    """控制多区域并发抢卡引擎（支持 min_vram_gb 防降配拦截、高内存 High-RAM、多卡抢占与胜出自动运行剧本）。action 支持 'status' | 'start' | 'stop'。"""
    if action == "start":
        res = await race_engine.start_race(
            {
                "gpu_priorities": gpu_priorities or ["G4-Blackwell-96GB", "A100-40GB", "L4-24GB"],
                "regions": regions or ["SE", "US", "JP", "DE"],
                "max_rounds": max_rounds,
                "sticky_geo": sticky_geo,
                "min_vram_gb": min_vram_gb,
                "high_ram": high_ram,
                "target_win_count": target_win_count,
                "post_win_notebook_id": post_win_notebook_id,
            }
        )
        return _dump(res)
    if action == "stop":
        return _dump(await race_engine.stop_race())
    with db_cursor() as cur:
        tasks = rows_to_dicts(cur.execute("SELECT * FROM race_tasks ORDER BY started_at DESC LIMIT 5").fetchall())
    return _dump({"running": race_engine.is_running(), "active_task_id": race_engine.active_task_id, "recent_tasks": tasks})


@mcp.tool()
def colab_race_presets(
    action: str = "list",
    name: str = "",
    preset_id: str = "",
    gpu_priorities: list[str] | None = None,
    min_vram_gb: float = 0.0,
    regions: list[str] | None = None,
    high_ram: bool = True,
    target_win_count: int = 1,
    post_win_notebook_id: str = "",
) -> str:
    """管理抢卡策略预设方案库。action 支持 'list' | 'save' | 'delete'。"""
    if action == "save":
        req = RacerPresetCreate(
            name=name,
            gpu_priorities=gpu_priorities or ["G4-Blackwell-96GB", "A100-40GB"],
            min_vram_gb=min_vram_gb,
            regions=regions or ["SE", "US", "JP", "DE"],
            high_ram=high_ram,
            target_win_count=target_win_count,
            post_win_notebook_id=post_win_notebook_id,
        )
        return _dump(create_preset(req))
    if action == "delete":
        return _dump(delete_preset(preset_id))
    return _dump(list_presets())


@mcp.tool()
def colab_cu_batches(
    action: str = "list",
    account: str = "A1",
    granted_cu: float = 100.0,
    expires_days: int = 90,
    note: str = "",
    sync_account_balance: bool = False,
) -> str:
    """管理账号 90 天滚动计算单元批次与 14 天临期预警。action 支持 'list' | 'add'。"""
    aid = _resolve_account_id(account)
    if action == "add":
        return _dump(
            add_cu_batch(
                account_id=aid,
                granted_cu=granted_cu,
                expires_days=expires_days,
                note=note,
                sync_account_balance=sync_account_balance,
            )
        )
    return _dump(list_account_batches(aid))


@mcp.tool()
async def colab_manage_proxies(
    action: str = "list",
    name: str = "",
    url: str = "",
    content: str = "",
) -> str:
    """管理区域代理池。action 支持 'list' | 'preflight' | 'import' | 'mihomo_config'。"""
    if action == "preflight":
        return _dump(await preflight_check_nodes())
    if action == "import":
        return _dump(import_subscription_nodes(name or "AI导入订阅", url, content))
    if action == "mihomo_config":
        return generate_mihomo_config()
    return _dump({"regions": get_region_summary()})


@mcp.tool()
async def colab_manage_runtimes(
    action: str = "list",
    runtime_id: str = "",
    auto_clean_orphans: bool = False,
) -> str:
    """管理在线显卡实例。action 支持 'list' | 'stop'（仅限用户明确手动要求时调用！）| 'relay'（无感续命）| 'scan_orphans'（仅扫描不自动停机）。"""
    if action == "stop":
        return _dump(await stop_runtime_and_cleanup(runtime_id, reason="AI 助手释放止损"))
    if action == "relay":
        return _dump(await relay_runtime_zero_downtime(runtime_id))
    if action == "scan_orphans":
        return _dump(await scan_orphan_runtimes(auto_clean=auto_clean_orphans))
    return _dump({"runtimes": list_enriched_runtimes(include_stopped=False)})


@mcp.tool()
async def colab_models_and_gateway(
    action: str = "vram_calc",
    params_b: float = 32.0,
    quantization: str = "FP8",
    context_k: int = 32,
    recipe_id: str = "",
    runtime_id: str = "",
    model_id: str = "",
    prompt: str = "",
) -> str:
    """模型与统一网关工具。action 支持 'vram_calc' | 'list_models' | 'deploy' | 'stop_model' | 'chat' | 'benchmark' | 'notebook_to_recipe'。"""
    if action == "vram_calc":
        return _dump(estimate_vram(params_b, quantization, context_k))
    if action == "deploy":
        return _dump(deploy_recipe_to_runtime(recipe_id, runtime_id, allow_cohost=True))
    if action == "stop_model":
        return _dump(undeploy_model(model_id))
    if action == "chat":
        return _dump(await handle_chat_completion(model_id or None, [{"role": "user", "content": prompt or "你好"}]))
    if action == "benchmark":
        return _dump(await run_model_benchmark(model_id))
    if action == "notebook_to_recipe":
        return _dump(export_notebook_to_recipe(recipe_id))
    with db_cursor() as cur:
        models = rows_to_dicts(cur.execute("SELECT * FROM deployed_models WHERE status = 'running'").fetchall())
    return _dump({"online_models": models})


@mcp.tool()
def colab_ledger(account_alias: str = "") -> str:
    """查询 UTC 算力账本审计、真实法币成本与对比商用 API 的省钱统计。"""
    return _dump(get_ledger(account_alias=account_alias))


@mcp.tool()
async def colab_workbench(
    action: str = "templates",
    runtime_id: str = "",
    command: str = "",
    language: str = "bash",
    output_dir: str = "/content/ComfyUI/output",
) -> str:
    """远端工作台高阶工具：执行持久目录(cd)终端命令、获取内置排障模板、扫描容器产出画廊或打包 ZIP 下载至本机 data/downloads/。
    action 支持 'templates' | 'exec' | 'outputs' | 'pack_outputs'。"""
    if action == "templates":
        return _dump({"templates": BUILTIN_OPS_TEMPLATES})
    if action == "exec":
        return _dump(await exec_terminal(runtime_id, TerminalCommand(command=command, language=language)))
    if action == "outputs":
        return _dump(await list_runtime_outputs(runtime_id, output_dir=output_dir))
    if action == "pack_outputs":
        return _dump(await bundle_runtime_outputs_zip(runtime_id, OutputsZipRequest(output_dir=output_dir)))
    raise ValueError(f"不支持的 workbench action: {action}")


@mcp.tool()
async def colab_drive(
    action: str = "list",
    account: str = "A1",
    query: str = "",
    file_id: str = "",
    filename: str = "",
) -> str:
    """管理指定 Google 账号的 Google Drive 产出文件与本机 data/downloads/ 缓存。action 支持 'list' | 'download'。"""
    aid = _resolve_account_id(account)
    if action == "download":
        return _dump(await asyncio.to_thread(download_drive_file_to_local, aid, file_id, filename))
    return _dump(await asyncio.to_thread(list_account_drive_files, aid, query))


@mcp.tool()
async def colab_runtime_ports(
    action: str = "list",
    runtime_id: str = "",
    local_port: int = 8188,
    remote_port: int = 8188,
    ports: list[int] | None = None,
) -> str:
    """多端口转发与链路诊断。action 支持 'list' | 'forward' | 'stop_forward'（remote_port 留空停全部）| 'probe_ports' | 'diagnose'。
    仅操作端口转发，绝不停止任何已抢到的 GPU 算力卡。"""
    if action == "forward":
        return _dump(await port_forwarder.start_forward(runtime_id, local_port, remote_port))
    if action == "stop_forward":
        return _dump(await port_forwarder.stop_forward(runtime_id, remote_port=remote_port if remote_port else None))
    if action == "probe_ports":
        return _dump(await port_forwarder.probe_runtime_ports(runtime_id, ports or None))
    if action == "diagnose":
        return _dump(await port_forwarder.diagnose_runtime_chain(runtime_id, remote_port=remote_port))
    return _dump({"forwards": port_forwarder.list_forwards()})


@mcp.tool()
def colab_notebook_presets(
    action: str = "list",
    notebook_id: str = "",
    preset_id: str = "",
    name: str = "",
    params: dict[str, Any] | None = None,
    description: str = "",
) -> str:
    """Notebook #@param 参数预设 CRUD 与一键应用。action 支持 'list' | 'save' | 'delete' | 'apply'。"""
    if action == "save":
        return _dump(save_notebook_preset(notebook_id, name, params or {}, description=description, preset_id=preset_id or None))
    if action == "delete":
        return _dump(delete_notebook_preset(preset_id))
    if action == "apply":
        return _dump(apply_preset_to_notebook(notebook_id, preset_id))
    return _dump({"presets": list_notebook_presets(notebook_id)})


@mcp.tool()
async def colab_notebook_queue(
    action: str = "state",
    runtime_id: str = "",
    items: list[dict[str, Any]] | None = None,
    job_id: str = "",
    wait_for_completion: bool = True,
) -> str:
    """Notebook 串行队列：按顺序在指定 runtime 执行多个 Notebook/预设。action 支持 'state' | 'enqueue' | 'stop' | 'delete'。
    队列固定 auto_stop_runtime=False，绝不释放已抢到的 GPU 算力卡。"""
    if action == "enqueue":
        job = notebook_queue_runner.enqueue_job(runtime_id, items or [], auto_zip_outputs=True, notify_on_step=True)
        if wait_for_completion:
            for _ in range(3600):
                state = notebook_queue_runner.get_queue_state()
                match = next((j for j in state.get("jobs", []) if j.get("id") == job.get("id")), None)
                if match and match.get("status") not in {"queued", "running"}:
                    return _dump({"job": match, "queue_state": state})
                await asyncio.sleep(0.5)
        return _dump({"job": job, "queue_state": notebook_queue_runner.get_queue_state()})
    if action == "stop":
        return _dump(notebook_queue_runner.stop_active_job())
    if action == "delete":
        return _dump(notebook_queue_runner.delete_job(job_id))
    return _dump(notebook_queue_runner.get_queue_state())


@mcp.tool()
async def colab_env_snapshots(
    action: str = "list",
    runtime_id: str = "",
    snapshot_id: str = "",
    name: str = "",
    target_runtime_id: str = "",
) -> str:
    """ComfyUI / 环境快照：创建、列举、恢复、删除。action 支持 'list' | 'create' | 'restore' | 'delete'。"""
    if action == "create":
        return _dump(await asyncio.to_thread(create_env_snapshot, runtime_id, name or "环境快照"))
    if action == "restore":
        return _dump(await asyncio.to_thread(restore_env_snapshot, snapshot_id, target_runtime_id or runtime_id))
    if action == "delete":
        return _dump(delete_env_snapshot(snapshot_id))
    if action == "download_path":
        return _dump({"snapshot_id": snapshot_id, "path": str(get_env_snapshot_path(snapshot_id))})
    return _dump({"snapshots": list_env_snapshots()})


@mcp.tool()
def colab_account_health() -> str:
    """账号健康矩阵（健康分/限流次数/24h 失败率/OAuth 剩余天数/建议）+ 24h × 区域成功率热力图。只读，不修改任何账号或运行时。"""
    return _dump(compute_health_matrix())


@mcp.tool()
async def colab_local_api(
    method: str = "GET",
    path: str = "/api/health",
    json_body: dict[str, Any] | None = None,
) -> str:
    """调用本机 HTTP API（http://127.0.0.1:8765），自动附带 data/.access_token 对应的 X-Devil-Token，开启本地安全锁后依然可用。"""
    return _dump(await _local_http_request(method, path, json_body=json_body))


if __name__ == "__main__":
    mcp.run(transport="stdio")
