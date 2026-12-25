"""Ledger audit, real CNY cost & commercial API savings analytics, CSV/JSON export, settings, and Webhook notifications."""

from __future__ import annotations

import csv
import io
import json
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse, JSONResponse
from pydantic import BaseModel

from ..database import db_cursor, get_all_settings, rows_to_dicts, set_setting, utc_now_iso
from ..local_guard import (
    get_or_create_local_token,
    is_token_guard_enabled,
    rotate_local_token,
    token_preview,
)
from ..notifier import send_windows_desktop_notification
from ..runtime_monitor import check_balance_and_expiry_alerts

router = APIRouter(prefix="/api", tags=["ledger_and_settings"])


class SettingsPatch(BaseModel):
    updates: dict[str, str]


class WebhookTestRequest(BaseModel):
    provider: str = "feishu"
    url: str = ""
    message: str = "【魔鬼colab辅助】测试通知：通道连通正常，当前在线显卡监控守护运行中。"


@router.get("/ledger")
def get_ledger(account_alias: str = "", gpu_tier: str = "") -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if account_alias:
        clauses.append("account_alias = ?")
        params.append(account_alias)
    if gpu_tier:
        clauses.append("gpu_tier = ?")
        params.append(gpu_tier)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with db_cursor() as cur:
        entries = rows_to_dicts(
            cur.execute(f"SELECT * FROM ledger_entries {where} ORDER BY utc_date DESC, utc_hour DESC, id DESC", params).fetchall()
        )
        all_accounts = rows_to_dicts(
            cur.execute(
                """
                SELECT account_alias,
                       ROUND(SUM(cu_used), 2) AS cu_used,
                       ROUND(SUM(cost_cny), 2) AS cost_cny,
                       ROUND(SUM(CASE WHEN commercial_equiv_cny > cost_cny THEN commercial_equiv_cny - cost_cny ELSE 0 END), 2) AS saved_cny,
                       ROUND(SUM(duration_minutes), 1) AS minutes
                FROM ledger_entries
                GROUP BY account_alias
                ORDER BY account_alias ASC
                """
            ).fetchall()
        )
        all_gpu_tiers = [
            str(r["gpu_tier"])
            for r in cur.execute(
                "SELECT DISTINCT gpu_tier FROM ledger_entries WHERE gpu_tier IS NOT NULL AND gpu_tier != '' ORDER BY gpu_tier ASC"
            ).fetchall()
        ]

    total_cu = round(sum(float(e["cu_used"]) for e in entries), 2)
    total_cost_cny = round(sum(float(e["cost_cny"]) for e in entries), 2)
    total_comm_cny = round(sum(float(e["commercial_equiv_cny"]) for e in entries), 2)
    total_saved_cny = round(max(0.0, total_comm_cny - total_cost_cny), 2)
    savings_pct = round((total_saved_cny / total_comm_cny) * 100, 1) if total_comm_cny > 0 else 0.0
    total_tokens = sum(int(e["tokens_served"]) for e in entries)
    total_videos = sum(int(e["videos_generated"]) for e in entries)
    total_minutes = round(sum(float(e["duration_minutes"]) for e in entries), 1)

    chat_cost = sum(float(e["cost_cny"]) for e in entries if int(e["tokens_served"]) > 0)
    video_cost = sum(float(e["cost_cny"]) for e in entries if int(e["videos_generated"]) > 0)
    cost_per_million_tokens = round((chat_cost / (total_tokens / 1_000_000)), 2) if total_tokens > 0 else 0.0
    cost_per_video = round(video_cost / total_videos, 2) if total_videos > 0 else 0.0

    # Group by account
    by_account: dict[str, dict[str, Any]] = {}
    for e in entries:
        al = e["account_alias"]
        slot = by_account.setdefault(al, {"account_alias": al, "cu_used": 0.0, "cost_cny": 0.0, "saved_cny": 0.0, "minutes": 0.0})
        slot["cu_used"] = round(slot["cu_used"] + e["cu_used"], 2)
        slot["cost_cny"] = round(slot["cost_cny"] + e["cost_cny"], 2)
        slot["saved_cny"] = round(slot["saved_cny"] + max(0.0, e["commercial_equiv_cny"] - e["cost_cny"]), 2)
        slot["minutes"] = round(slot["minutes"] + e["duration_minutes"], 1)

    return {
        "summary": {
            "total_cu": total_cu,
            "total_cost_cny": total_cost_cny,
            "commercial_equiv_cny": total_comm_cny,
            "total_saved_cny": total_saved_cny,
            "savings_pct": savings_pct,
            "total_tokens": total_tokens,
            "total_videos": total_videos,
            "total_minutes": total_minutes,
            "cost_per_million_tokens_cny": cost_per_million_tokens,
            "cost_per_video_cny": cost_per_video,
        },
        "by_account": list(by_account.values()),
        "all_accounts": all_accounts,
        "all_gpu_tiers": all_gpu_tiers,
        "filters": {"account_alias": account_alias, "gpu_tier": gpu_tier},
        "entries": entries,
    }


@router.get("/ledger/export")
def export_ledger(
    fmt: str = Query("csv", pattern="^(csv|json)$"),
    account_alias: str = "",
    gpu_tier: str = "",
):
    data = get_ledger(account_alias=account_alias, gpu_tier=gpu_tier)
    entries = data["entries"]
    if fmt == "json":
        return JSONResponse(
            content=data,
            headers={"Content-Disposition": "attachment; filename=devil_colab_ledger.json"},
        )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["UTC日期", "UTC小时", "账号", "显卡档位", "消耗CU", "时长(分钟)", "实际成本(CNY)", "商用等效(CNY)", "Token数", "视频数", "备注"])
    for e in entries:
        writer.writerow([
            e["utc_date"],
            e["utc_hour"],
            e["account_alias"],
            e["gpu_tier"],
            e["cu_used"],
            e["duration_minutes"],
            e["cost_cny"],
            e["commercial_equiv_cny"],
            e["tokens_served"],
            e["videos_generated"],
            e["note"],
        ])
    return PlainTextResponse(
        content="\ufeff" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=devil_colab_ledger.csv"},
    )


@router.get("/settings")
def api_get_settings() -> dict[str, Any]:
    return {"settings": get_all_settings()}


@router.patch("/settings")
def api_patch_settings(req: SettingsPatch) -> dict[str, Any]:
    for k, v in req.updates.items():
        set_setting(k, str(v))
    return {"settings": get_all_settings()}


@router.post("/settings/test-webhook")
async def test_webhook(req: WebhookTestRequest) -> dict[str, Any]:
    url = req.url.strip()
    if not url:
        # Local dry-run confirmation when URL not configured yet
        with db_cursor() as cur:
            cur.execute(
                """
                INSERT INTO security_events (event_type, severity, source_ip, detail, acknowledged, created_at)
                VALUES ('webhook_test', 'info', '127.0.0.1', ?, 1, ?)
                """,
                (f"Webhook 模拟演练成功（渠道：{req.provider}，未填写远端 URL）", utc_now_iso()),
            )
        return {"ok": True, "mode": "dry_run", "message": f"本地模拟推送成功（渠道：{req.provider}），填写实际 Webhook URL 后可实时发送。"}

    payload = (
        {"msg_type": "text", "content": {"text": req.message}}
        if req.provider == "feishu"
        else {"text": req.message, "content": req.message}
    )
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(url, json=payload)
        return {"ok": resp.status_code < 400, "status_code": resp.status_code, "message": f"HTTP {resp.status_code} 推送完成"}
    except Exception as exc:
        return {"ok": False, "message": f"推送失败：{exc}"}


@router.post("/settings/test-desktop-notify")
async def api_test_desktop_notify() -> dict[str, Any]:
    res = await send_windows_desktop_notification(
        "🎉 魔鬼colab辅助 · 桌面强提醒测试",
        "桌面弹窗通道正常！抢到高内存算力卡后即使最小化浏览器也会第一时间通知你。",
    )
    return {"ok": bool(res.get("ok")), "detail": res, "message": "已发送 Windows 桌面强提醒弹窗" if res.get("ok") else "桌面通知仅支持 Windows 环境"}


_LOOPBACK_CLIENTS = {"127.0.0.1", "::1", "localhost", "testclient", "::ffff:127.0.0.1"}


def _require_loopback_client(request: Request) -> None:
    host = (request.client.host if request.client else "") or ""
    if host.strip().lower() not in _LOOPBACK_CLIENTS:
        raise HTTPException(status_code=403, detail="本地安全令牌仅允许从 127.0.0.1 本机访问")


def _security_token_payload(token: str, *, rotated: bool = False) -> dict[str, Any]:
    return {
        "enabled": is_token_guard_enabled(),
        "token_preview": token_preview(token),
        "token": token,
        "rotated": rotated,
    }


@router.get("/settings/security-token")
def api_get_security_token(request: Request) -> dict[str, Any]:
    """Return the local access token (127.0.0.1 only) so local console / CLI / MCP can copy it."""
    _require_loopback_client(request)
    return _security_token_payload(get_or_create_local_token())


@router.post("/settings/security-token/rotate")
def api_rotate_security_token(request: Request) -> dict[str, Any]:
    """Rotate data/.access_token and return the brand-new token (127.0.0.1 only)."""
    _require_loopback_client(request)
    new_token = rotate_local_token()
    return _security_token_payload(new_token, rotated=True)


@router.post("/settings/check-alerts")
async def api_check_alerts(request: Request) -> dict[str, Any]:
    """Manually trigger low-CU / low-TTL / expiring-batch alert evaluation (never stops any GPU)."""
    _require_loopback_client(request)
    return await check_balance_and_expiry_alerts()
