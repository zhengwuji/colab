"""Unified JSON CLI for 魔鬼colab辅助 — designed for effortless AI Agent & power-user control."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

from backend.cu_batches import add_cu_batch, list_account_batches
from backend.database import db_cursor, init_db, rows_to_dicts
from backend.drive_manager import download_drive_file_to_local, list_account_drive_files
from backend.local_guard import (
    get_or_create_local_token,
    is_token_guard_enabled,
    local_auth_headers,
    read_local_token,
    rotate_local_token,
    token_preview,
)
from backend.model_gateway import estimate_vram
from backend.notebook_manager import (
    load_notebook_detail,
    notebook_runner,
    save_imported_notebook,
    update_notebook_params,
    upload_notebook_to_google_drive,
)
from backend.proxy_manager import get_region_summary, preflight_check_nodes
from backend.routes.accounts import list_accounts, sync_account_cu
from backend.routes.ledger import get_ledger
from backend.routes.overview import get_overview
from backend.routes.race import list_presets
from backend.routes.runtimes import (
    OutputsZipRequest,
    TerminalCommand,
    bundle_runtime_outputs_zip,
    exec_terminal,
    list_runtime_outputs,
)
from backend.runtime_monitor import list_enriched_runtimes, scan_orphan_runtimes, stop_runtime_and_cleanup


def _out(data: Any) -> int:
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def _local_base_url() -> str:
    return os.environ.get("DEVIL_COLAB_BASE_URL", "http://127.0.0.1:8765").rstrip("/")


async def _local_http_request(
    method: str,
    path: str,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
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
        raise SystemExit(json.dumps({"ok": False, "status_code": resp.status_code, "error": detail}, ensure_ascii=False, indent=2))
    ctype = resp.headers.get("content-type", "")
    if "application/json" in ctype:
        return resp.json()
    return resp.text


def _resolve_acc(sel: str) -> str:
    with db_cursor() as cur:
        r = cur.execute(
            "SELECT id FROM accounts WHERE id = ? OR UPPER(alias) = UPPER(?) OR LOWER(email) = LOWER(?)",
            (sel, sel, sel),
        ).fetchone()
    if not r:
        raise SystemExit(f"错误：未找到账号 {sel}")
    return str(r["id"])


async def _run(args: argparse.Namespace) -> int:
    init_db()
    cmd = args.command

    if cmd == "status":
        ov = get_overview(range_key="30d")
        with db_cursor() as cur:
            nbs = rows_to_dicts(cur.execute("SELECT id, name, filename, code_cell_count, param_count, colab_url FROM notebooks").fetchall())
        return _out({"kpis": ov["kpis"], "online_runtimes": ov["online_runtimes"], "notebooks": nbs, "security_score": ov["security"]["score"]})

    if cmd == "accounts":
        if args.sub == "list":
            return _out(list_accounts())
        if args.sub == "sync":
            accs = list_accounts()["accounts"]
            if args.account:
                aid = _resolve_acc(args.account)
                return _out(await sync_account_cu(aid))
            res = [await sync_account_cu(a["id"]) for a in accs]
            return _out({"synced": len(res), "results": res})
        if args.sub == "batches":
            return _out(list_account_batches(_resolve_acc(args.account)))
        if args.sub == "add-batch":
            return _out(
                add_cu_batch(
                    account_id=_resolve_acc(args.account),
                    granted_cu=args.cu,
                    expires_days=args.days,
                    note=args.note,
                    sync_account_balance=args.sync_bal,
                )
            )

    if cmd == "nb":
        if args.sub == "list":
            with db_cursor() as cur:
                return _out({"notebooks": rows_to_dicts(cur.execute("SELECT id, name, filename, code_cell_count, param_count, colab_url FROM notebooks ORDER BY updated_at DESC").fetchall())})
        if args.sub == "import":
            p = Path(args.path)
            if not p.exists():
                raise SystemExit(f"错误：文件不存在 {p}")
            return _out(save_imported_notebook(p.read_bytes(), filename=p.name, source_path=str(p)))
        if args.sub == "inspect":
            return _out(load_notebook_detail(args.notebook_id))
        if args.sub == "set-param":
            detail = load_notebook_detail(args.notebook_id)
            updates = []
            for pair in args.pairs:
                if "=" not in pair:
                    continue
                k, v = pair.split("=", 1)
                for c in detail["cells"]:
                    for p in c.get("params", []):
                        if p["name"] == k:
                            cast_v: Any = v
                            if p["type"] == "boolean":
                                cast_v = v.lower() in ("1", "true", "yes", "on")
                            elif p["type"] == "integer":
                                cast_v = int(v)
                            elif p["type"] == "number":
                                cast_v = float(v)
                            updates.append({"cell_index": c["index"], "name": k, "value": cast_v})
            res = update_notebook_params(args.notebook_id, updates)
            return _out({"changed_count": res.get("changed_count", 0), "notebook_id": args.notebook_id})
        if args.sub == "push":
            aid = _resolve_acc(args.account)
            return _out(upload_notebook_to_google_drive(args.notebook_id, aid))
        if args.sub == "run":
            aid = _resolve_acc(args.account) if args.account else ""
            cells = [int(x) for x in args.cells.split(",") if x.strip()] if args.cells else []
            await notebook_runner.start_run(
                notebook_id=args.notebook_id,
                cell_indices=cells,
                exec_mode=args.mode,
                account_id=aid,
                accelerator=args.gpu,
                auto_stop_runtime=args.auto_stop,
            )
            while notebook_runner.is_running():
                await asyncio.sleep(0.3)
            return _out(notebook_runner.get_live_state(args.notebook_id))

    if cmd == "proxies":
        if args.sub == "preflight":
            return _out(await preflight_check_nodes())
        return _out({"regions": get_region_summary()})

    if cmd == "runtime":
        if args.sub == "list":
            return _out({"runtimes": list_enriched_runtimes()})
        if args.sub == "forwards":
            return _out(await _local_http_request("GET", "/api/runtimes/forwards"))
        if args.sub == "stop-forward":
            qs = f"?remote_port={args.remote_port}" if args.remote_port else ""
            return _out(await _local_http_request("DELETE", f"/api/runtimes/{args.runtime_id}/forward{qs}"))
        if args.sub == "probe-ports":
            qs = f"?ports={args.ports}" if args.ports else ""
            return _out(await _local_http_request("GET", f"/api/runtimes/{args.runtime_id}/probe-ports{qs}", timeout=60.0))
        if args.sub == "diagnose":
            return _out(
                await _local_http_request(
                    "GET",
                    f"/api/runtimes/{args.runtime_id}/diagnose?remote_port={args.remote_port}",
                    timeout=60.0,
                )
            )
        if args.sub == "stop":
            return _out(await stop_runtime_and_cleanup(args.runtime_id, reason="CLI 释放"))
        if args.sub == "scan-orphans":
            return _out(await scan_orphan_runtimes(auto_clean=args.auto_clean))
        if args.sub == "exec":
            return _out(await exec_terminal(args.runtime_id, TerminalCommand(command=args.command_text, language=args.lang)))
        if args.sub == "outputs":
            return _out(await list_runtime_outputs(args.runtime_id, output_dir=args.dir))
        if args.sub == "pack-outputs":
            return _out(await bundle_runtime_outputs_zip(args.runtime_id, OutputsZipRequest(output_dir=args.dir)))

    if cmd == "presets":
        return _out(list_presets())

    if cmd == "drive":
        aid = _resolve_acc(args.account)
        if args.sub == "download":
            return _out(download_drive_file_to_local(aid, args.file_id, args.filename))
        return _out(list_account_drive_files(aid, query=args.query))

    if cmd == "vram-calc":
        return _out(estimate_vram(args.params_b, args.quant, args.ctx))

    if cmd == "ledger":
        return _out(get_ledger(account_alias=args.account or ""))

    if cmd == "token":
        if args.sub == "show":
            token = read_local_token() or get_or_create_local_token()
            return _out(
                {
                    "enabled": is_token_guard_enabled(),
                    "token_preview": token_preview(token),
                    "token": token,
                    "token_file": str(Path("data") / ".access_token"),
                }
            )
        if args.sub == "rotate":
            token = rotate_local_token()
            return _out(
                {
                    "enabled": is_token_guard_enabled(),
                    "token_preview": token_preview(token),
                    "token": token,
                    "rotated": True,
                }
            )
        if args.sub == "probe":
            return _out(await _local_http_request("GET", "/api/health"))

    return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cli.py", description="魔鬼colab辅助 — AI 与命令行统一控制入口（JSON 输出）")
    sp = p.add_subparsers(dest="command", required=True)

    sp.add_parser("status", help="查看全局总览、余额、在线 GPU 与已导入剧本")

    p_acc = sp.add_parser("accounts", help="管理 Google Colab 账号与实时 CU 同步")
    sp_acc = p_acc.add_subparsers(dest="sub", required=True)
    sp_acc.add_parser("list", help="列出全部账号")
    p_sync = sp_acc.add_parser("sync", help="同步真实 Google Colab CU 余额")
    p_sync.add_argument("--account", default="", help="指定账号别名/邮箱/ID，留空同步全部")
    p_bat = sp_acc.add_parser("batches", help="查看账号 90 天 CU 批次与临期预警")
    p_bat.add_argument("--account", default="A1")
    p_addb = sp_acc.add_parser("add-batch", help="登记一笔 90 天计算单元批次")
    p_addb.add_argument("--account", default="A1")
    p_addb.add_argument("--cu", type=float, required=True)
    p_addb.add_argument("--days", type=int, default=90)
    p_addb.add_argument("--note", default="90天算力批次")
    p_addb.add_argument("--sync-bal", action="store_true")

    p_nb = sp.add_parser("nb", help="管理 .ipynb 剧本：导入、改参、上传 Drive、实时执行")
    sp_nb = p_nb.add_subparsers(dest="sub", required=True)
    sp_nb.add_parser("list", help="列出已导入剧本")
    p_imp = sp_nb.add_parser("import", help="从本地路径导入 .ipynb")
    p_imp.add_argument("path", help="本地 .ipynb 路径")
    p_ins = sp_nb.add_parser("inspect", help="查看单元格与 #@param 表单参数")
    p_ins.add_argument("notebook_id")
    p_set = sp_nb.add_parser("set-param", help="修改 #@param 参数，例如 PORT=8188")
    p_set.add_argument("notebook_id")
    p_set.add_argument("pairs", nargs="+", help="KEY=VALUE 参数对")
    p_push = sp_nb.add_parser("push", help="上传至已授权账号 Google Drive 并返回 Colab 链接")
    p_push.add_argument("notebook_id")
    p_push.add_argument("--account", default="A1", help="账号别名或邮箱")
    p_run = sp_nb.add_parser("run", help="实时流式执行 Notebook 单元格")
    p_run.add_argument("notebook_id")
    p_run.add_argument("--mode", default="dry_run", choices=["colab_kernel", "local_python", "dry_run"])
    p_run.add_argument("--account", default="", help="colab_kernel 模式所需账号别名/邮箱")
    p_run.add_argument("--gpu", default="T4", help="GPU 档位：CPU/T4/L4/A100/H100/G4")
    p_run.add_argument("--cells", default="", help="逗号分隔的 Cell 索引，留空执行全部代码格")
    p_run.add_argument("--auto-stop", action="store_true", help="显式开启执行后释放（默认关闭：保持已抢算力卡一直保活）")

    p_prx = sp.add_parser("proxies", help="代理节点池查看与预检")
    sp_prx = p_prx.add_subparsers(dest="sub", required=True)
    sp_prx.add_parser("list", help="按区域汇总代理节点")
    sp_prx.add_parser("preflight", help="全池健康预检")

    p_rt = sp.add_parser("runtime", help="在线 GPU 运行时管理与扫游离")
    sp_rt = p_rt.add_subparsers(dest="sub", required=True)
    sp_rt.add_parser("list", help="列出在线 GPU")
    sp_rt.add_parser("forwards", help="列出全部多端口转发记录")
    p_rt_sf = sp_rt.add_parser("stop-forward", help="停止指定运行时的端口转发（可只停一个远端端口）")
    p_rt_sf.add_argument("runtime_id")
    p_rt_sf.add_argument("--remote-port", type=int, default=None)
    p_rt_pp = sp_rt.add_parser("probe-ports", help="探测容器内多个远端端口（ComfyUI/Jupyter/TensorBoard 等）")
    p_rt_pp.add_argument("runtime_id")
    p_rt_pp.add_argument("--ports", default="", help="逗号分隔的端口列表，留空使用默认端口组")
    p_rt_dg = sp_rt.add_parser("diagnose", help="诊断本地端口 -> 运行时 -> 推理服务整条链路")
    p_rt_dg.add_argument("runtime_id")
    p_rt_dg.add_argument("--remote-port", type=int, default=8188)
    p_rt_stop = sp_rt.add_parser("stop", help="释放指定 GPU 实例")
    p_rt_stop.add_argument("runtime_id")
    p_rt_scan = sp_rt.add_parser("scan-orphans", help="扫描游离计费实例")
    p_rt_scan.add_argument("--auto-clean", action="store_true")
    p_rt_exec = sp_rt.add_parser("exec", help="在指定在线实例上执行命令（保持 cd 目录）")
    p_rt_exec.add_argument("runtime_id")
    p_rt_exec.add_argument("command_text")
    p_rt_exec.add_argument("--lang", default="bash", choices=["bash", "python"])
    p_rt_out = sp_rt.add_parser("outputs", help="查看容器生成产出目录（如 /content/ComfyUI/output）")
    p_rt_out.add_argument("runtime_id")
    p_rt_out.add_argument("--dir", default="/content/ComfyUI/output")
    p_rt_zip = sp_rt.add_parser("pack-outputs", help="将容器产出打包 ZIP 下载至 data/downloads/")
    p_rt_zip.add_argument("runtime_id")
    p_rt_zip.add_argument("--dir", default="/content/ComfyUI/output")

    sp.add_parser("presets", help="查看抢卡策略预设列表")

    p_drv = sp.add_parser("drive", help="浏览/下载 Google Drive 产出")
    sp_drv = p_drv.add_subparsers(dest="sub", required=True)
    p_drv_l = sp_drv.add_parser("list", help="列出 Google Drive 文件与本地 downloads")
    p_drv_l.add_argument("--account", default="A1")
    p_drv_l.add_argument("--query", default="")
    p_drv_d = sp_drv.add_parser("download", help="下载指定 Google Drive 文件至本地 data/downloads/")
    p_drv_d.add_argument("file_id")
    p_drv_d.add_argument("--account", default="A1")
    p_drv_d.add_argument("--filename", default="")

    p_vram = sp.add_parser("vram-calc", help="显存适配计算器")
    p_vram.add_argument("--params-b", type=float, default=32.0)
    p_vram.add_argument("--quant", default="FP8")
    p_vram.add_argument("--ctx", type=int, default=32)

    p_led = sp.add_parser("ledger", help="算力账本审计与省钱报表")
    p_led.add_argument("--account", default="")

    p_tok = sp.add_parser("token", help="本地安全锁访问令牌：查看（show）、轮换（rotate）、健康探测（probe）")
    sp_tok = p_tok.add_subparsers(dest="sub", required=True)
    sp_tok.add_parser("show", help="查看 data/.access_token（已脱敏预览与完整 token）")
    sp_tok.add_parser("rotate", help="轮换 data/.access_token")
    sp_tok.add_parser("probe", help="带自动令牌探测本地 HTTP /api/health")
    return p


if __name__ == "__main__":
    parser = build_parser()
    raise SystemExit(asyncio.run(_run(parser.parse_args())))
