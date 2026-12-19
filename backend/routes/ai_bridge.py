"""AI-Native self-discovery routes: /llms.txt, /api/ai-manifest, and dynamic path auto-sync."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse

from ..config import APP_NAME, APP_VERSION
from ..database import db_cursor, rows_to_dicts

router = APIRouter(tags=["ai_bridge"])


def get_live_base_dir() -> Path:
    """Always resolve the live directory of the software dynamically (portable across any drive/folder)."""
    return Path(__file__).resolve().parent.parent.parent


def get_pointer_file() -> Path:
    return Path.home() / ".devil-colab-path.json"


def get_global_skill_file() -> Path:
    return Path.home() / ".agents" / "skills" / "devil-colab" / "SKILL.md"


def build_mcp_config_snippet() -> dict[str, Any]:
    root = get_live_base_dir()
    return {
        "mcpServers": {
            "devil-colab": {
                "command": sys.executable,
                "args": [str((root / "backend" / "mcp_server.py").resolve())],
                "cwd": str(root.resolve()),
            }
        }
    }


def build_ai_prompt_snippet(
    accounts: list[dict[str, Any]] | None = None,
    notebooks: list[dict[str, Any]] | None = None,
) -> str:
    root = str(get_live_base_dir().resolve())
    cli = str((get_live_base_dir() / "cli.py").resolve())
    mcp_py = str((get_live_base_dir() / "backend" / "mcp_server.py").resolve())
    launcher_py = str((get_live_base_dir() / "backend" / "launcher.py").resolve())
    pointer_path = str(get_pointer_file().resolve())

    acc_brief = (
        "、".join(f"{a['alias']}({a['cu_balance']} CU)" for a in accounts)
        if accounts
        else "尚未授权（可在网页「账号与算力池」一键 Google 登录）"
    )
    nb_brief = (
        "、".join(f"{n['filename']}[{n['id']}]" for n in notebooks)
        if notebooks
        else "暂无（可用 nb import 导入）"
    )
    return (
        f"你现在可以直接操作我本机的「{APP_NAME}」（当前实时目录：{root}，纯本地服务：http://127.0.0.1:8765，无公网暴露）来帮我管理 Google Colab 多账号算力、抢卡和 .ipynb 剧本。\n"
        f"（路径自动实时检测：若我以后移动了软件文件夹，可直接读取 {pointer_path} 或访问 http://127.0.0.1:8765/api/ai-manifest 自动获取最新路径。）\n\n"
        f"【当前实时状态】\n"
        f"- 已授权账号：{acc_brief}\n"
        f"- 已导入剧本：{nb_brief}\n\n"
        f"【优先调用方式（任选其一，全部返回标准 UTF-8 JSON）】\n"
        f"1. 终端统一 CLI（零配置直接可用）：\n"
        f"   - 查看总览/余额/剧本：python \"{cli}\" status\n"
        f"   - 实时同步 Google 余额：python \"{cli}\" accounts sync\n"
        f"   - 导入本地 .ipynb：python \"{cli}\" nb import \"<本机.ipynb路径>\"\n"
        f"   - 查看单元格与 #@param：python \"{cli}\" nb inspect <notebook_id>\n"
        f"   - 修改 #@param 参数：python \"{cli}\" nb set-param <notebook_id> PORT=8188\n"
        f"   - 推送到 Drive 并在 Colab 打开：python \"{cli}\" nb push <notebook_id> --account A1\n"
        f"   - 实时流式运行单元（默认永久保活不释放）：python \"{cli}\" nb run <notebook_id> --mode colab_kernel --account A1 --gpu T4\n"
        f"   - 仅查看在线显卡状态（禁止擅自停机）：python \"{cli}\" runtime list\n"
        f"   - 打包下载容器产出至本机 data/downloads：python \"{cli}\" runtime pack-outputs <runtime_id>\n"
        f"   - 查看 90 天算力批次临期余额：python \"{cli}\" accounts batches --account A1\n"
        f"2. MCP Server（如已配置）：{sys.executable} \"{mcp_py}\"（暴露 18 个 colab_* 高阶工具）。\n"
        f"3. 实时自发现文档：若本地服务未启动可先运行 python \"{launcher_py}\" start --no-browser，随后访问 http://127.0.0.1:8765/llms.txt 获取完整接口说明。\n\n"
        f"【最高操作铁律（必须严格遵守）】\n"
        f"- 抢到算力卡后默认一直持续保活，绝不自动释放实例！除非我明确手动指令「停止/释放某张卡」，严禁调用 runtime stop、严禁传 auto_stop_runtime=True 或 --auto-stop、严禁开启自动关机/自动清理。\n"
        f"- 每次操作（查状态、同步余额、改 .ipynb 参数、推送 Drive、运行单元格、部署模型、修改设置等）都不得导致已抢到的算力卡丢失、断开、重建或停止。\n"
        f"- 改 .ipynb 参数只通过 nb set-param 写副本，不要改动我磁盘上的原始 .ipynb 文件。\n"
        f"- 绝不输出或泄露加密保存的 OAuth Token 与 API Key。"
    )


def sync_runtime_location_registry() -> dict[str, str]:
    """
    Persist the current live installation path into `~/.devil-colab-path.json` and
    refresh the global Agent Skill (`~/.agents/skills/devil-colab/SKILL.md`) automatically
    so moving the software folder to any drive (e.g. C:\\ root) immediately updates all AI paths.
    """
    root = get_live_base_dir().resolve()
    cli_path = (root / "cli.py").resolve()
    mcp_path = (root / "backend" / "mcp_server.py").resolve()
    launcher_path = (root / "backend" / "launcher.py").resolve()
    start_bat = (root / "start.bat").resolve()
    stop_bat = (root / "stop.bat").resolve()
    pointer = get_pointer_file()

    payload = {
        "app": APP_NAME,
        "version": APP_VERSION,
        "app_dir": str(root),
        "cli_path": str(cli_path),
        "mcp_server_path": str(mcp_path),
        "launcher_path": str(launcher_path),
        "start_bat": str(start_bat),
        "stop_bat": str(stop_bat),
        "python": sys.executable,
        "base_url": "http://127.0.0.1:8765",
        "llms_txt_url": "http://127.0.0.1:8765/llms.txt",
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }

    try:
        pointer.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass

    skill_file = get_global_skill_file()
    skill_md = (
        "---\n"
        "name: devil-colab\n"
        "description: |\n"
        f"  操作本机「魔鬼colab辅助」（当前自动检测路径：{root}，仅本地 127.0.0.1:8765）来管理 Google Colab 多账号算力池、实时同步 CU 余额、多区域并发抢卡、代理节点健康预检、导入与编辑 .ipynb 剧本、一键推送到 Google Drive 并在 Colab 打开、以及实时流式执行 Notebook 单元格。当用户提到「魔鬼colab」「魔鬼colab辅助」「同步 CU」「Colab 抢卡」「导入 ipynb」「改 ipynb 参数」「传到 Colab」或需要自动化操作多账号 Colab 算力时使用此技能。\n"
        "---\n\n"
        "# 魔鬼colab辅助 — AI 极简操控技能\n\n"
        f"- **当前实时软件路径**：`{root}`（每次启动自动刷新，也可读取 `{pointer}` 或 `http://127.0.0.1:8765/api/ai-manifest` 获取最新位置）\n"
        "- **本地服务地址**：`http://127.0.0.1:8765`（纯本机运行，无公网暴露）\n\n"
        "## 1. 优先调用方式（按优先级）\n\n"
        "### 方式 A：MCP 工具（若已接入 `devil-colab` MCP Server）\n"
        f"MCP 启动命令：`{sys.executable} \"{mcp_path}\"`\n"
        "- `colab_status`：查看全池账号、真实 CU 余额、在线 GPU、最短木桶续航与已导入 `.ipynb`。\n"
        "- `colab_list_accounts` / `colab_sync_accounts(account=\"\")`：列出账号或向 Google Colab 实时刷新 CU 余额。\n"
        "- `colab_import_notebook(file_path)` / `colab_get_notebook_detail(notebook_id)`：导入本机 `.ipynb` 并读取单元格与 `#@param` 表单参数。\n"
        "- `colab_update_notebook_params(notebook_id, updates)`：修改 `#@param` 参数（仅改副本，不破坏用户原文件）。\n"
        "- `colab_push_notebook_to_drive(notebook_id, account=\"A1\")`：一键上传到已授权账号的 Google Drive 并返回官方 Colab 直达链接。\n"
        "- `colab_run_notebook(notebook_id, exec_mode=\"colab_kernel\"|\"local_python\"|\"dry_run\", account=\"A1\", accelerator=\"T4\", auto_stop_runtime=False)`：实时流式执行单元格并获取逐格完整输出（默认持续保活）。\n"
        "- `colab_race_gpu` / `colab_manage_proxies` / `colab_manage_runtimes` / `colab_models_and_gateway` / `colab_ledger`。\n\n"
        "### 方式 B：统一 JSON CLI（零配置，随时可用）\n"
        "```powershell\n"
        f"python \"{cli_path}\" status\n"
        f"python \"{cli_path}\" accounts list\n"
        f"python \"{cli_path}\" accounts sync\n"
        f"python \"{cli_path}\" nb list\n"
        f"python \"{cli_path}\" nb import \"<本机.ipynb路径>\"\n"
        f"python \"{cli_path}\" nb inspect <notebook_id>\n"
        f"python \"{cli_path}\" nb set-param <notebook_id> PORT=8188\n"
        f"python \"{cli_path}\" nb push <notebook_id> --account A1\n"
        f"python \"{cli_path}\" nb run <notebook_id> --mode colab_kernel --account A1 --gpu T4\n"
        f"python \"{cli_path}\" runtime list\n"
        "```\n\n"
        "### 方式 C：服务启停与自发现手册\n"
        f"- 启动 Web 控制台并自动打开浏览器：`cmd.exe /c \"{start_bat}\"`（或仅后台拉起：`python \"{launcher_path}\" start --no-browser`）\n"
        f"- 停止本地服务：`cmd.exe /c \"{stop_bat}\"`\n"
        "- 读取实时环境手册：`http://127.0.0.1:8765/llms.txt`\n\n"
        "## 2. 算力卡保活与安全红线（最高优先级）\n"
        "1. **永久持续保活 · 严禁自动释放**：抢到算力卡后系统默认一直保活，**除非用户明确要求手动停止/释放某张卡，严禁自动释放（必须保持 `auto_stop_runtime=False`、不加 `--auto-stop`、不擅自调用 `runtime stop` 或 `--auto-clean`）**。\n"
        "2. **操作零丢失保护**：执行任何操作（查状态、同步 CU、改 `.ipynb` 参数、推 Drive、运行单元、部署模型、改配置）时，**严禁导致已抢到的在线算力卡丢失、重建、断开或停止**。\n"
        "3. **保护原始文件**：修改 `.ipynb` 参数时只调用 `set-param` / `colab_update_notebook_params` 操作副本，绝不直接覆写用户磁盘原始文件。\n"
        "4. **凭据保密**：严禁解密并打印 `accounts.encrypted_token` 或 `CIVITAI_API_KEY` 等敏感密钥。\n"
    )
    try:
        skill_file.parent.mkdir(parents=True, exist_ok=True)
        skill_file.write_text(skill_md, encoding="utf-8")
    except OSError:
        pass
    return payload


@router.get("/api/ai-manifest")
def get_ai_manifest() -> dict[str, Any]:
    root = get_live_base_dir().resolve()
    with db_cursor() as cur:
        accounts = rows_to_dicts(cur.execute("SELECT id, alias, email, cu_balance, tier_label, status FROM accounts ORDER BY alias").fetchall())
        notebooks = rows_to_dicts(cur.execute("SELECT id, name, filename, code_cell_count, param_count, colab_url FROM notebooks ORDER BY updated_at DESC").fetchall())
        runtimes = rows_to_dicts(cur.execute("SELECT id, account_alias, gpu_tier, region_code, cu_per_hour, status FROM runtimes WHERE status = 'running'").fetchall())

    mcp_cfg = build_mcp_config_snippet()
    cli_path = str((root / "cli.py").resolve())
    skill_path = str(get_global_skill_file().resolve())

    return {
        "app": APP_NAME,
        "version": APP_VERSION,
        "local_only": True,
        "app_dir": str(root),
        "pointer_file": str(get_pointer_file().resolve()),
        "base_url": "http://127.0.0.1:8765",
        "llms_txt_url": "http://127.0.0.1:8765/llms.txt",
        "cli_path": cli_path,
        "skill_path": skill_path,
        "mcp_config": mcp_cfg,
        "mcp_config_json": json.dumps(mcp_cfg, ensure_ascii=False, indent=2),
        "ai_prompt": build_ai_prompt_snippet(accounts=accounts, notebooks=notebooks),
        "cli_examples": [
            f'python "{cli_path}" status',
            f'python "{cli_path}" accounts sync',
            f'python "{cli_path}" accounts batches --account A1',
            f'python "{cli_path}" nb list',
            f'python "{cli_path}" nb import "<本机.ipynb路径>"',
            f'python "{cli_path}" nb set-param <notebook_id> PORT=8188',
            f'python "{cli_path}" nb push <notebook_id> --account A1',
            f'python "{cli_path}" nb run <notebook_id> --mode colab_kernel --account A1 --gpu T4',
            f'python "{cli_path}" runtime list',
            f'python "{cli_path}" runtime pack-outputs <runtime_id>',
            f'python "{cli_path}" runtime forwards',
            f'python "{cli_path}" runtime probe-ports <runtime_id> --ports 8188,8888,6006',
            f'python "{cli_path}" runtime diagnose <runtime_id> --remote-port 8188',
            f'python "{cli_path}" runtime stop-forward <runtime_id> --remote-port 8188',
            f'python "{cli_path}" presets',
            f'python "{cli_path}" token show',
            f'python "{cli_path}" token rotate',
        ],
        "new_endpoints": {
            "multi_port_forward": "/api/runtimes/forwards | POST/DELETE /api/runtimes/{runtime_id}/forward?remote_port=8188",
            "probe_ports": "GET /api/runtimes/{runtime_id}/probe-ports?ports=8188,8888,6006",
            "diagnose_chain": "GET /api/runtimes/{runtime_id}/diagnose?remote_port=8188",
            "notebook_presets": "GET/POST /api/notebooks/{notebook_id}/presets | POST /api/notebooks/{notebook_id}/presets/{preset_id}/apply | DELETE /api/notebooks/presets/{preset_id}",
            "notebook_queue": "GET/POST /api/notebooks/queue | POST /api/notebooks/queue/stop | DELETE /api/notebooks/queue/{job_id}（串行执行，auto_stop_runtime=False）",
            "env_snapshots": "GET /api/env-snapshots | POST /api/runtimes/{runtime_id}/env-snapshots | POST /api/env-snapshots/{id}/restore | GET /api/env-snapshots/{id}/download | DELETE /api/env-snapshots/{id}",
            "account_health": "GET /api/accounts/health-matrix（账号健康分 + 24h × 区域成功率热力图）",
            "model_gateway": "POST /v1/chat/completions（stream=true 返回 SSE data: [DONE]，响应头 X-Devil-Gateway-Mode: local_fallback）| PATCH /api/settings gateway_require_api_key=true 后需 Authorization: Bearer sk-devil-colab-...；GET/POST/DELETE /api/gateway/keys",
            "backups": "POST /api/backups/prune | POST /api/backups/auto-run",
            "security_token": "GET /api/settings/security-token | POST /api/settings/security-token/rotate（仅 127.0.0.1）| POST /api/settings/check-alerts",
        },
        "live_context": {
            "accounts": accounts,
            "notebooks": notebooks,
            "active_runtimes": runtimes,
        },
    }


@router.get("/llms.txt", response_class=PlainTextResponse)
def get_llms_txt() -> str:
    m = get_ai_manifest()
    root = get_live_base_dir().resolve()
    acc_lines = "\n".join(
        f"- {a['alias']} ({a['email']}): {a['cu_balance']} CU [{a['tier_label']}, {a['status']}]"
        for a in m["live_context"]["accounts"]
    ) or "- (尚未授权账号，可在 Web 端「账号与算力池」一键 Google OAuth 登录)"

    nb_lines = "\n".join(
        f"- {n['id']} | {n['filename']} ({n['code_cell_count']} 代码格 / {n['param_count']} 参数)"
        + (f" | Colab: {n['colab_url']}" if n.get("colab_url") else "")
        for n in m["live_context"]["notebooks"]
    ) or "- (尚未导入 .ipynb，可用 `python cli.py nb import <path>` 导入)"

    rt_lines = "\n".join(
        f"- {r['id']} | {r['gpu_tier']} ({r['account_alias']} · {r['region_code']}) · {r['cu_per_hour']} CU/h"
        for r in m["live_context"]["active_runtimes"]
    ) or "- (当前无在线计费 GPU)"

    return (
        f"# {APP_NAME} (v{APP_VERSION}) — AI 操作手册 (llms.txt)\n\n"
        f"> 当前实时安装目录：`{root}`（自动检测，移动文件夹后重启自动刷新）\n"
        f"> 本地独占 Google Colab 多账号算力调度、多区域抢卡、代理池、.ipynb 剧本可视化执行与统一网关控制台。\n"
        f"> 仅运行于本机 `http://127.0.0.1:8765`（无公网暴露）。\n\n"
        f"## 1. 实时环境上下文\n\n"
        f"### 已授权账号\n{acc_lines}\n\n"
        f"### 已导入 Notebook (.ipynb)\n{nb_lines}\n\n"
        f"### 当前在线计费 GPU\n{rt_lines}\n\n"
        f"## 2. 推荐 AI 调用方式\n\n"
        f"### 方式 A：MCP Server（最推荐）\n"
        f"启动命令：`{sys.executable} \"{root / 'backend' / 'mcp_server.py'}\"`\n"
        f"核心工具：`colab_status`, `colab_list_accounts`, `colab_sync_accounts`, `colab_list_notebooks`, "
        f"`colab_import_notebook`, `colab_get_notebook_detail`, `colab_update_notebook_params`, "
        f"`colab_push_notebook_to_drive`, `colab_run_notebook`, `colab_race_gpu`, `colab_race_presets`, `colab_cu_batches`, "
        f"`colab_manage_proxies`, `colab_manage_runtimes`, `colab_workbench`, `colab_drive`, `colab_models_and_gateway`, `colab_ledger`。\n\n"
        f"新增工具：`colab_runtime_ports`（多端口转发/探活/链路诊断）、`colab_notebook_presets`（参数预设 CRUD/应用）、"
        f"`colab_notebook_queue`（串行队列，auto_stop_runtime=False）、`colab_env_snapshots`（环境快照）、"
        f"`colab_account_health`（账号健康矩阵 + 24h × 区域热力图）、`colab_local_api`（自动附带 data/.access_token）。\n\n"
        f"### 方式 B：统一 JSON CLI（零配置）\n"
        + "\n".join(f"- `{cmd}`" for cmd in m["cli_examples"])
        + "\n\n## 3. 算力卡保活与安全铁律\n"
        "- **抢到算力卡后默认一直持续保活，绝不自动释放**：除非用户明确要求手动停止，严禁调用 `runtime stop`、`auto_stop_runtime=True` 或 `--auto-stop`。\n"
        "- **任何操作不得导致已抢到的算力卡丢失或停止**：查看状态、改参、同步余额、推送 Drive、运行单元格或部署模型时，必须保持已在线算力卡持续存活不断连。\n"
        "- 绝不修改用户磁盘上的原始 `.ipynb` 文件（修改参数仅写回 `data/notebooks/` 副本）。\n"
        "- 绝不将解密后的 Google OAuth Token 打印到日志或输出给第三方。\n"
        "\n## 4. 新接口速查\n"
        "- 多端口转发：`GET /api/runtimes/forwards`；`POST /api/runtimes/{runtime_id}/forward` Body `{local_port, remote_port}`；`DELETE /api/runtimes/{runtime_id}/forward?remote_port=8188`（不传则停全部）。\n"
        "- 多端口探活：`GET /api/runtimes/{runtime_id}/probe-ports?ports=8188,8888,6006`。\n"
        "- 链路诊断：`GET /api/runtimes/{runtime_id}/diagnose?remote_port=8188`（本地 mihomo → Google API → Colab 代理 → 远端端口逐跳结果）。\n"
        "- Notebook 参数预设：`GET/POST /api/notebooks/{notebook_id}/presets`，`POST /api/notebooks/{notebook_id}/presets/{preset_id}/apply`，`DELETE /api/notebooks/presets/{preset_id}`；串行队列 `GET/POST /api/notebooks/queue`（`runtime_id` + `items:[{notebook_id, preset_id?, cell_indices?}]`），队列始终 `auto_stop_runtime=False`。\n"
        "- 环境快照：`GET /api/env-snapshots`，`POST /api/runtimes/{runtime_id}/env-snapshots` Body `{name, include_paths?}`，`POST /api/env-snapshots/{id}/restore` Body `{target_runtime_id}`，`GET /api/env-snapshots/{id}/download`，`DELETE /api/env-snapshots/{id}`。\n"
        "- 账号健康矩阵：`GET /api/accounts/health-matrix`（健康分/限流/失败率/OAuth 剩余天数/建议 + 24h × 区域热力图 top5 与最佳时段）。\n"
        "- 统一网关：`POST /v1/chat/completions`（`stream=true` 逐行 SSE，最后 `data: [DONE]`，响应头 `X-Devil-Gateway-Mode: local_fallback`）；开启 `gateway_require_api_key=true` 后需 `Authorization: Bearer sk-devil-colab-...`（错 Key 401 / 禁用 Key 403 / 超月配额 429 / 超 RPM 429），密钥管理 `GET/POST /api/gateway/keys`、`DELETE /api/gateway/keys/{key_id}`。\n"
        "- 本地安全锁：`PATCH /api/settings` 设置 `local_access_token_enabled=true` 后所有 `/api/*` 与 `/v1/*` 需带 `X-Devil-Token`（或 `Authorization: Bearer` / `?token=` / `devil_token` Cookie），`/api/health` 始终放行；非法 Host 头 403；令牌查看/轮换 `GET /api/settings/security-token`、`POST /api/settings/security-token/rotate`（仅 127.0.0.1）；CLI 与 MCP 的本地 HTTP helper 自动读取 `data/.access_token`。\n"
        "- 告警与备份：`POST /api/settings/check-alerts` 手动触发低 CU / 低 TTL / 批次临期检查；`POST /api/backups/prune` Body `{keep_last}` 清理旧快照；`POST /api/backups/auto-run` 立即执行一次自动备份策略。\n"
    )
