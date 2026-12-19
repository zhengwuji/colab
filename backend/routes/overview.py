"""Overview dashboard, security health, CU converter, backups, and Ctrl+K global search routes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from ..backup_scheduler import prune_old_backups, run_auto_backup_if_due
from ..config import APP_NAME, APP_VERSION, GPU_TIERS
from ..database import db_cursor, get_all_settings, get_setting, rows_to_dicts, utc_now_iso
from ..runtime_monitor import list_enriched_runtimes
from ..security import compute_security_health, create_encrypted_backup, list_backups, restore_encrypted_backup
from .ai_bridge import build_ai_prompt_snippet, build_mcp_config_snippet

router = APIRouter(prefix="/api", tags=["overview"])


class ConvertRequest(BaseModel):
    cu_amount: float
    usd_per_100_cu: float = 9.99
    cny_rate: float = 7.25


class BackupRequest(BaseModel):
    note: str = "手动快照"


class RestoreRequest(BaseModel):
    filename: str


class PruneBackupsRequest(BaseModel):
    keep_last: int | None = None


@router.get("/overview")
def get_overview(range_key: str = Query("30d", alias="range", pattern="^(24h|7d|30d)$")) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    today_str = now.strftime("%Y-%m-%d")
    thirty_days_ago = (now.date() - timedelta(days=29)).strftime("%Y-%m-%d")

    with db_cursor() as cur:
        accounts = rows_to_dicts(cur.execute("SELECT * FROM accounts ORDER BY alias ASC").fetchall())
        models = rows_to_dicts(cur.execute("SELECT * FROM deployed_models WHERE status = 'running' ORDER BY deployed_at DESC").fetchall())
        total_deploys = cur.execute("SELECT COALESCE(SUM(deploy_count), 0) FROM model_recipes").fetchone()[0]
        proxy_count = cur.execute("SELECT COUNT(*) FROM proxy_nodes").fetchone()[0]
        notebooks_brief = rows_to_dicts(cur.execute("SELECT id, filename FROM notebooks ORDER BY updated_at DESC LIMIT 10").fetchall())
        notebook_count = len(notebooks_brief)
        today_cu = cur.execute("SELECT COALESCE(SUM(cu_used), 0.0) FROM ledger_entries WHERE utc_date = ?", (today_str,)).fetchone()[0]
        month_cu = cur.execute("SELECT COALESCE(SUM(cu_used), 0.0) FROM ledger_entries WHERE utc_date >= ?", (thirty_days_ago,)).fetchone()[0]
        ledger_rows = rows_to_dicts(
            cur.execute("SELECT * FROM ledger_entries WHERE utc_date >= ? ORDER BY utc_date ASC, utc_hour ASC", (thirty_days_ago,)).fetchall()
        )

    runtimes = list_enriched_runtimes(include_stopped=False)
    total_cu = round(sum(float(a["cu_balance"]) for a in accounts), 1)
    active_accounts = [a for a in accounts if a["status"] == "active"]
    schedulable_cu = round(sum(float(a["cu_balance"]) for a in active_accounts), 1)
    burn_rate = round(sum(float(r["cu_per_hour"]) for r in runtimes), 2)

    theoretical_runway_hours = round(total_cu / burn_rate, 1) if burn_rate > 0 else 0.0
    # Fix the "total CU illusion": compute shortest barrel TTL across currently billing runtimes
    min_barrel_ttl = round(min((r["effective_ttl_hours"] for r in runtimes), default=0.0), 1)
    min_barrel_account = ""
    if runtimes:
        bottleneck = min(runtimes, key=lambda r: r["effective_ttl_hours"])
        min_barrel_account = f"{bottleneck['account_alias']} ({bottleneck['gpu_tier']})"

    vram_used_total = round(sum(float(r["vram_used_gb"]) for r in runtimes), 1)
    vram_cap_total = round(sum(float(r["vram_total_gb"]) for r in runtimes), 1)

    # Build chart series for 24h / 7d / 30d with per-account breakdown & CNY cost
    series: list[dict[str, Any]] = []
    if range_key == "24h":
        by_hour: dict[int, dict[str, Any]] = {
            h: {"label": f"{h:02d}:00", "cu": 0.0, "cost_cny": 0.0, "minutes": 0.0, "by_account": {}}
            for h in range(24)
        }
        for row in ledger_rows:
            if row["utc_date"] == today_str:
                h = int(row["utc_hour"]) % 24
                slot = by_hour[h]
                slot["cu"] = round(slot["cu"] + row["cu_used"], 2)
                slot["cost_cny"] = round(slot["cost_cny"] + row["cost_cny"], 2)
                slot["minutes"] = round(slot["minutes"] + row["duration_minutes"], 1)
                slot["by_account"][row["account_alias"]] = round(slot["by_account"].get(row["account_alias"], 0.0) + row["cu_used"], 2)
        series = list(by_hour.values())
    else:
        days = 7 if range_key == "7d" else 30
        by_day: dict[str, dict[str, Any]] = {}
        for i in range(days - 1, -1, -1):
            d = (now.date() - timedelta(days=i)).strftime("%Y-%m-%d")
            by_day[d] = {"date": d, "label": d[5:], "cu": 0.0, "cost_cny": 0.0, "minutes": 0.0, "by_account": {}}
        for row in ledger_rows:
            if row["utc_date"] in by_day:
                slot = by_day[row["utc_date"]]
                slot["cu"] = round(slot["cu"] + row["cu_used"], 2)
                slot["cost_cny"] = round(slot["cost_cny"] + row["cost_cny"], 2)
                slot["minutes"] = round(slot["minutes"] + row["duration_minutes"], 1)
                slot["by_account"][row["account_alias"]] = round(slot["by_account"].get(row["account_alias"], 0.0) + row["cu_used"], 2)
        series = list(by_day.values())

    peak_cu = round(max((s["cu"] for s in series), default=0.0), 2)
    security = compute_security_health()

    return {
        "app_name": APP_NAME,
        "app_version": APP_VERSION,
        "kpis": {
            "total_cu": total_cu,
            "schedulable_cu": schedulable_cu,
            "account_count": len(accounts),
            "burn_rate_per_hour": burn_rate,
            "billing_gpu_count": len(runtimes),
            "theoretical_runway_hours": theoretical_runway_hours,
            "min_barrel_ttl_hours": min_barrel_ttl,
            "min_barrel_account": min_barrel_account,
            "today_cu": round(float(today_cu), 2),
            "month_cu": round(float(month_cu), 2),
            "online_gpu_count": len(runtimes),
            "online_model_count": len(models),
            "total_deploys": int(total_deploys),
            "vram_used_total_gb": vram_used_total,
            "vram_cap_total_gb": vram_cap_total,
            "proxy_count": int(proxy_count),
            "notebook_count": int(notebook_count),
            "expiring_soon_cu": float(security.get("expiring_soon_cu", 0.0)),
            "expiring_accounts_count": int(security.get("expiring_accounts_count", 0)),
        },
        "chart": {
            "range": range_key,
            "peak_cu": peak_cu,
            "series": series,
        },
        "online_models": models,
        "online_runtimes": runtimes,
        "security": security,
        "settings": get_all_settings(),
        "ai_bridge": {
            "ai_prompt": build_ai_prompt_snippet(accounts=accounts, notebooks=notebooks_brief),
            "mcp_config_json": __import__("json").dumps(build_mcp_config_snippet(), ensure_ascii=False, indent=2),
            "llms_txt_url": "http://127.0.0.1:8765/llms.txt",
        },
    }


@router.get("/security/health")
def get_security_health() -> dict[str, Any]:
    return compute_security_health()


@router.post("/security/acknowledge-logins")
def acknowledge_failed_logins() -> dict[str, Any]:
    with db_cursor() as cur:
        cur.execute("UPDATE security_events SET acknowledged = 1 WHERE event_type = 'failed_login' AND acknowledged = 0")
        updated = cur.rowcount
    return {"acknowledged": updated, "security": compute_security_health()}


@router.post("/security/simulate-failed-login")
def simulate_failed_login() -> dict[str, Any]:
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO security_events (event_type, severity, source_ip, detail, acknowledged, created_at)
            VALUES ('failed_login', 'warning', '203.0.113.88', '检测到异常远程口令尝试失败，已临时限速 60 秒', 0, ?)
            """,
            (utc_now_iso(),),
        )
    return {"recorded": True, "security": compute_security_health()}


@router.get("/backups")
def api_list_backups() -> dict[str, Any]:
    return {"backups": list_backups()}


@router.post("/backups")
def api_create_backup(req: BackupRequest) -> dict[str, Any]:
    return create_encrypted_backup(note=req.note)


@router.post("/backups/prune")
def api_prune_backups(req: PruneBackupsRequest | None = None) -> dict[str, Any]:
    keep_last = req.keep_last if req and req.keep_last is not None else None
    if keep_last is None:
        try:
            keep_last = int(float(get_setting("auto_backup_keep_last", "10") or 10))
        except (TypeError, ValueError):
            keep_last = 10
    return prune_old_backups(keep_last=keep_last)


@router.post("/backups/auto-run")
def api_auto_run_backup() -> dict[str, Any]:
    """Run the due auto-backup scheduler; when it is not due (or disabled), force one backup + prune."""
    due_result = run_auto_backup_if_due()
    if due_result.get("ran"):
        return {**due_result, "forced": False}
    try:
        keep_last = max(1, int(float(get_setting("auto_backup_keep_last", "10") or 10)))
    except (TypeError, ValueError):
        keep_last = 10
    backup = create_encrypted_backup(note="手动触发自动备份")
    pruned = prune_old_backups(keep_last=keep_last)
    return {
        "enabled": due_result.get("enabled"),
        "due": True,
        "ran": True,
        "forced": True,
        "reason": due_result.get("reason", "not_due"),
        "backup": backup,
        "pruned": pruned,
    }


@router.post("/backups/restore")
def api_restore_backup(req: RestoreRequest) -> dict[str, Any]:
    try:
        return restore_encrypted_backup(req.filename)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"恢复失败：{exc}") from exc


@router.post("/tools/cu-convert")
def convert_cu(req: ConvertRequest) -> dict[str, Any]:
    usd = round((req.cu_amount / 100.0) * req.usd_per_100_cu, 2)
    cny = round(usd * req.cny_rate, 2)
    hours_by_gpu = [
        {
            "gpu_tier": g["id"],
            "label": g["label"],
            "cu_per_hour": g["cu_per_hour"],
            "hours": round(req.cu_amount / g["cu_per_hour"], 1),
        }
        for g in GPU_TIERS
    ]
    return {
        "cu_amount": req.cu_amount,
        "usd": usd,
        "cny": cny,
        "cny_per_cu": round(cny / max(0.01, req.cu_amount), 3),
        "hours_by_gpu": hours_by_gpu,
    }


@router.get("/search")
def global_search(q: str = Query("", min_length=0)) -> dict[str, Any]:
    kw = q.strip().lower()
    nav_items = [
        {"type": "page", "id": "overview", "title": "算力总览", "subtitle": "全局 KPI、实时负载与安全体检"},
        {"type": "page", "id": "accounts", "title": "账号与算力池", "subtitle": "多账号 CU 余额、选号策略与凭据加密"},
        {"type": "page", "id": "race", "title": "多区域抢卡", "subtitle": "并发竞速抢卡、SSE 实时流与出卡热力图"},
        {"type": "page", "id": "proxies", "title": "代理节点池", "subtitle": "订阅解析、预检评分与 mihomo 配置"},
        {"type": "page", "id": "workbench", "title": "远端工作台", "subtitle": "Web Terminal、文件管理与热迁移续命"},
        {"type": "page", "id": "recipes", "title": "模型配方广场", "subtitle": "一键搭模型、显存计算器与一卡混部"},
        {"type": "page", "id": "notebooks", "title": "Notebook 剧本 (.ipynb)", "subtitle": "导入 Colab .ipynb、可视化改参、一键同步至 Drive 并在 Colab 打开"},
        {"type": "page", "id": "drive", "title": "网盘与产出 (Google Drive)", "subtitle": "查看网盘容量、浏览 ComfyUI 产出与一键下载到本地"},
        {"type": "page", "id": "models", "title": "我的在线模型", "subtitle": "API 端点、吞吐监控与 Key 签发"},
        {"type": "page", "id": "gateway", "title": "统一网关试验场", "subtitle": "试聊、生视频、双模型盲测与并发压测"},
        {"type": "page", "id": "ledger", "title": "算力账本审计", "subtitle": "UTC 自动对账、法币成本与省钱报表"},
        {"type": "page", "id": "settings", "title": "系统设置", "subtitle": "驱动模式、安全中心、Webhook 与巡检"},
    ]

    results: list[dict[str, Any]] = []
    for n in nav_items:
        if not kw or kw in n["title"].lower() or kw in n["subtitle"].lower() or kw in n["id"]:
            results.append(n)

    with db_cursor() as cur:
        for a in rows_to_dicts(cur.execute("SELECT id, alias, email, cu_balance FROM accounts").fetchall()):
            if not kw or kw in a["alias"].lower() or kw in a["email"].lower():
                results.append({"type": "account", "id": a["id"], "page": "accounts", "title": f"账号 {a['alias']}", "subtitle": f"{a['email']} · {a['cu_balance']} CU"})
        for m in rows_to_dicts(cur.execute("SELECT id, model_name, gpu_tier, account_alias FROM deployed_models WHERE status='running'").fetchall()):
            if not kw or kw in m["model_name"].lower() or kw in m["gpu_tier"].lower():
                results.append({"type": "model", "id": m["id"], "page": "models", "title": m["model_name"], "subtitle": f"{m['gpu_tier']} ({m['account_alias']})"})
        for r in rows_to_dicts(cur.execute("SELECT id, name, engine, recommended_gpu FROM model_recipes").fetchall()):
            if kw and (kw in r["name"].lower() or kw in r["engine"].lower()):
                results.append({"type": "recipe", "id": r["id"], "page": "recipes", "title": r["name"], "subtitle": f"配方 · {r['engine']} · 推荐 {r['recommended_gpu']}"})
        for p in rows_to_dicts(cur.execute("SELECT id, name, country_code, country_name, health_score FROM proxy_nodes LIMIT 40").fetchall()):
            if kw and (kw in p["name"].lower() or kw in p["country_code"].lower() or kw in p["country_name"]):
                results.append({"type": "proxy", "id": p["id"], "page": "proxies", "title": p["name"], "subtitle": f"{p['country_code']} {p['country_name']} · 健康分 {p['health_score']}"})

    return {"query": q, "results": results[:25]}
