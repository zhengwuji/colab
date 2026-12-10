"""Desktop & multi-channel Webhook notification dispatcher for 魔鬼colab辅助."""

from __future__ import annotations

import asyncio
import sys
from typing import Any

import httpx

from .database import db_cursor, get_all_settings, utc_now_iso


async def send_windows_desktop_notification(title: str, message: str) -> dict[str, Any]:
    """Trigger a non-blocking native Windows desktop notification balloon via PowerShell WinForms."""
    if sys.platform != "win32":
        return {"ok": False, "reason": "non_windows"}

    safe_title = title.replace("'", " ").replace("\n", " ")[:80]
    safe_msg = message.replace("'", " ").replace("\n", " ")[:220]
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "Add-Type -AssemblyName System.Drawing; "
        "$n = New-Object System.Windows.Forms.NotifyIcon; "
        "$n.Icon = [System.Drawing.SystemIcons]::Information; "
        "$n.Visible = $true; "
        f"$n.ShowBalloonTip(7000, '{safe_title}', '{safe_msg}', [System.Windows.Forms.ToolTipIcon]::Info); "
        "Start-Sleep -Seconds 3; "
        "$n.Dispose()"
    )
    try:
        proc = await asyncio.create_subprocess_exec(
            "powershell",
            "-NoProfile",
            "-WindowStyle",
            "Hidden",
            "-Command",
            ps_script,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        # Fire and forget so API never blocks for 3 seconds
        asyncio.create_task(proc.wait())
        return {"ok": True, "channel": "windows_desktop"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


async def send_webhook_notification(title: str, message: str, provider: str = "", url: str = "") -> dict[str, Any]:
    settings = get_all_settings()
    prov = (provider or settings.get("webhook_provider") or "feishu").strip().lower()
    target_url = (url or settings.get("webhook_url") or "").strip()
    if not target_url:
        return {"ok": False, "skipped": True, "reason": "未配置 Webhook URL"}

    full_text = f"{title}\n{message}"
    if prov == "feishu":
        payload: dict[str, Any] = {"msg_type": "text", "content": {"text": full_text}}
    elif prov == "dingtalk":
        payload = {"msgtype": "text", "text": {"content": full_text}}
    elif prov == "wecom":
        payload = {"msgtype": "text", "text": {"content": full_text}}
    elif prov == "bark":
        payload = {"title": title, "body": message, "sound": "alarm", "level": "timeSensitive"}
    else:
        payload = {"text": full_text, "content": full_text}

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(target_url, json=payload)
        return {"ok": resp.status_code < 400, "status_code": resp.status_code, "provider": prov}
    except Exception as exc:
        return {"ok": False, "provider": prov, "error": str(exc)}


async def notify_race_won(
    account_alias: str,
    gpu_tier: str,
    vram_gb: float,
    region_code: str,
    region_name: str,
    high_ram: bool,
) -> dict[str, Any]:
    settings = get_all_settings()
    title = f"🎉 魔鬼colab辅助 · 抢卡成功！"
    ram_txt = "高内存 High-RAM" if high_ram else "标准内存"
    msg = f"账号「{account_alias}」已锁定 {gpu_tier} ({vram_gb:.1f}GB · {ram_txt} · {region_code} {region_name})，已开启永久保活。"

    results: dict[str, Any] = {}
    if settings.get("desktop_notify_enabled", "true") == "true":
        results["desktop"] = await send_windows_desktop_notification(title, msg)
    if settings.get("webhook_auto_push_on_win", "true") == "true" and settings.get("webhook_url"):
        results["webhook"] = await send_webhook_notification(title, msg)

    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO security_events (event_type, severity, source_ip, detail, acknowledged, created_at)
            VALUES ('race_won_notify', 'info', '127.0.0.1', ?, 1, ?)
            """,
            (msg, utc_now_iso()),
        )
    return results
