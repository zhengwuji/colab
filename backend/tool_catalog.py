"""Authoritative metadata catalog for all Devil Colab MCP tools.

Pure static metadata — safe to import from FastAPI without loading ``mcp_server``
and safe to share publicly (contains no paths, accounts, credentials, or notebook content).
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

ALLOWED_EFFECTS = frozenset({"read", "write", "remote", "runtime_control", "unknown"})

TOOL_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "name": "colab_status",
        "summary": "查看全局总览（CU 余额、燃烧速率、续航、在线实例与安全分）",
        "effects": ["read"],
    },
    {
        "name": "colab_list_accounts",
        "summary": "列出本地托管账号元数据",
        "effects": ["read"],
    },
    {
        "name": "colab_sync_accounts",
        "summary": "向 Google Colab 实时查询并同步 CU 余额",
        "effects": ["write", "remote"],
    },
    {
        "name": "colab_list_notebooks",
        "summary": "列出已导入的 Notebook 副本元数据",
        "effects": ["read"],
    },
    {
        "name": "colab_import_notebook",
        "summary": "从磁盘导入 .ipynb 到受管副本目录并解析参数",
        "effects": ["read", "write"],
    },
    {
        "name": "colab_get_notebook_detail",
        "summary": "查看 Notebook 单元格、#@param 参数与最近运行记录",
        "effects": ["read"],
    },
    {
        "name": "colab_update_notebook_params",
        "summary": "按声明类型校验并更新受管副本中的 #@param 参数",
        "effects": ["write"],
    },
    {
        "name": "colab_push_notebook_to_drive",
        "summary": "上传受管 .ipynb 副本到 Google Drive 并返回 Colab 链接",
        "effects": ["write", "remote"],
    },
    {
        "name": "colab_run_notebook",
        "summary": "执行 Notebook 单元格并采集输出（默认保活不释放）",
        "effects": ["write", "remote", "runtime_control"],
        "action_effects": {
            "dry_run": ["read", "write"],
            "local_python": ["write"],
            "colab_kernel": ["write", "remote", "runtime_control"],
        },
    },
    {
        "name": "colab_race_gpu",
        "summary": "控制多区域并发抢卡引擎（status/start/stop）",
        "effects": ["read", "write", "remote", "runtime_control"],
        "action_effects": {
            "status": ["read"],
            "start": ["write", "remote", "runtime_control"],
            "stop": ["write", "runtime_control"],
        },
    },
    {
        "name": "colab_race_presets",
        "summary": "管理抢卡策略预设（list/save/delete）",
        "effects": ["read", "write"],
        "action_effects": {
            "list": ["read"],
            "save": ["write"],
            "delete": ["write"],
        },
    },
    {
        "name": "colab_cu_batches",
        "summary": "管理 90 天滚动 CU 批次（list/add）",
        "effects": ["read", "write"],
        "action_effects": {
            "list": ["read"],
            "add": ["write"],
        },
    },
    {
        "name": "colab_manage_proxies",
        "summary": "管理区域代理池与健康预检（list/preflight/import/mihomo_config）",
        "effects": ["read", "write", "remote"],
        "action_effects": {
            "list": ["read"],
            "mihomo_config": ["read"],
            "preflight": ["read", "remote"],
            "import": ["write"],
        },
    },
    {
        "name": "colab_manage_runtimes",
        "summary": "管理在线显卡实例（list/scan_orphans/relay/stop，stop 仅限用户手动指令）",
        "effects": ["read", "write", "remote", "runtime_control"],
        "action_effects": {
            "list": ["read"],
            "scan_orphans": ["read"],
            "relay": ["write", "remote", "runtime_control"],
            "stop": ["write", "remote", "runtime_control"],
        },
    },
    {
        "name": "colab_models_and_gateway",
        "summary": "模型显存测算、部署与网关调用",
        "effects": ["read", "write", "remote", "runtime_control"],
        "action_effects": {
            "vram_calc": ["read"],
            "list_models": ["read"],
            "notebook_to_recipe": ["write"],
            "chat": ["remote"],
            "benchmark": ["remote"],
            "deploy": ["write", "remote", "runtime_control"],
            "stop_model": ["write", "remote", "runtime_control"],
        },
    },
    {
        "name": "colab_ledger",
        "summary": "查询 UTC 算力账本审计与法币成本统计",
        "effects": ["read"],
    },
    {
        "name": "colab_workbench",
        "summary": "远端工作台命令执行、模板查询与产出打包",
        "effects": ["read", "write", "remote", "runtime_control"],
        "action_effects": {
            "templates": ["read"],
            "scan_outputs": ["read", "remote"],
            "pack_outputs": ["write", "remote"],
            "exec": ["write", "remote", "runtime_control"],
        },
    },
    {
        "name": "colab_drive",
        "summary": "列出或下载 Google Drive 产出文件到本地",
        "effects": ["read", "write", "remote"],
        "action_effects": {
            "list": ["read", "remote"],
            "download": ["write", "remote"],
        },
    },
    {
        "name": "colab_runtime_ports",
        "summary": "多端口转发、探活与链路诊断",
        "effects": ["read", "write", "remote", "runtime_control"],
        "action_effects": {
            "list": ["read"],
            "probe_ports": ["read", "remote"],
            "diagnose": ["read", "remote"],
            "forward": ["write", "remote", "runtime_control"],
            "stop_forward": ["write", "remote", "runtime_control"],
        },
    },
    {
        "name": "colab_notebook_presets",
        "summary": "Notebook 参数预设 CRUD 与应用",
        "effects": ["read", "write"],
        "action_effects": {
            "list": ["read"],
            "save": ["write"],
            "delete": ["write"],
            "apply": ["write"],
        },
    },
    {
        "name": "colab_notebook_queue",
        "summary": "Notebook 串行队列控制（始终 auto_stop_runtime=False）",
        "effects": ["read", "write", "runtime_control"],
        "action_effects": {
            "state": ["read"],
            "enqueue": ["write", "remote", "runtime_control"],
            "stop": ["write", "runtime_control"],
            "delete": ["write"],
        },
    },
    {
        "name": "colab_env_snapshots",
        "summary": "环境快照创建、列举、恢复与删除",
        "effects": ["read", "write", "remote", "runtime_control"],
        "action_effects": {
            "list": ["read"],
            "delete": ["write"],
            "create": ["write", "remote"],
            "restore": ["write", "remote", "runtime_control"],
        },
    },
    {
        "name": "colab_account_health",
        "summary": "只读账号健康矩阵与 24h × 区域成功率热力图",
        "effects": ["read"],
    },
    {
        "name": "colab_local_api",
        "summary": "通用本机 HTTP API 透传（具体副作用随方法与路径变化）",
        "effects": ["unknown"],
    },
)


def get_tool_catalog() -> list[dict[str, Any]]:
    """Return a deep-copied, share-safe list of tool metadata entries."""
    return [deepcopy(item) for item in TOOL_CATALOG]


def get_tool_names() -> list[str]:
    return [str(item["name"]) for item in TOOL_CATALOG]


def get_tool_count() -> int:
    return len(TOOL_CATALOG)


def render_tools_markdown() -> str:
    """Render concise Markdown list of MCP tools with effect labels for llms.txt/prompts."""
    lines: list[str] = []
    for item in TOOL_CATALOG:
        effects = ",".join(item.get("effects") or [])
        line = f"- `{item['name']}` [{effects}]：{item['summary']}"
        action_effects = item.get("action_effects")
        if isinstance(action_effects, dict) and action_effects:
            detail = "；".join(f"{k}={','.join(v)}" for k, v in action_effects.items())
            line += f"（{detail}）"
        lines.append(line)
    return "\n".join(lines)


def diff_tool_names(expected: list[str] | set[str], actual: list[str] | set[str]) -> dict[str, list[str]]:
    """Return exact set differences between catalog tool names and discovered tool names."""
    exp_set = set(expected)
    act_set = set(actual)
    return {
        "missing_from_catalog": sorted(act_set - exp_set),
        "extra_in_catalog": sorted(exp_set - act_set),
    }
