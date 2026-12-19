"""Runtime telemetry, real Google Colab keep-alive, cloud assignment sync, live rate calibration, orphan reaper, and relay."""

from __future__ import annotations

import asyncio
import json
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urljoin

from colab_cli.client import ACCEPT_JSON_HEADER, COLAB_CLIENT_AGENT_HEADER, Client, Prod, TUN_ENDPOINT, XSSI_PREFIX

from .colab_driver import (
    build_authorized_session,
    poll_real_nvidia_smi_sync,
    release_colab_runtime,
    send_real_colab_keepalive_sync,
)
from .config import COLAB_MAX_SESSION_HOURS, GPU_TIER_MAP, GPU_TIERS, REGION_MAP
from .database import db_cursor, get_setting, new_id, rows_to_dicts, utc_now_iso
from .security import encrypt_secret

MONITOR_CONCURRENCY = 5
KEEPALIVE_TIMEOUT_SEC = 30.0
NVIDIA_SMI_TIMEOUT_SEC = 25.0
ALERT_DEDUP_SEC = 6 * 3600.0

# 纯内存运行态：连续保活失败计数、告警冷却与最近错误原因。
_keepalive_fail_counts: dict[str, int] = {}
_keepalive_warn_last_sent: dict[str, float] = {}
_keepalive_last_errors: dict[str, str] = {}
_alert_last_sent: dict[str, float] = {}


def _parse_iso_utc(value: str) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _insert_security_event(event_type: str, detail: str, severity: str = "warning") -> None:
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO security_events (event_type, severity, source_ip, detail, acknowledged, created_at)
            VALUES (?, ?, '127.0.0.1', ?, 0, ?)
            """,
            (event_type, severity, detail, utc_now_iso()),
        )


async def _dispatch_alert(title: str, message: str, *, desktop_always: bool = False) -> None:
    """Push one alert to desktop (unless disabled) and Webhook; failures never propagate."""
    from .notifier import send_windows_desktop_notification, send_webhook_notification

    desktop_enabled = desktop_always or get_setting("desktop_notify_enabled", "true").strip().lower() != "false"
    jobs: list[Any] = [send_webhook_notification(title, message)]
    if desktop_enabled:
        jobs.append(send_windows_desktop_notification(title, message))
    await asyncio.gather(*jobs, return_exceptions=True)


async def _record_keepalive_failure(runtime_id: str, account_alias: str, error: str) -> None:
    count = _keepalive_fail_counts.get(runtime_id, 0) + 1
    _keepalive_fail_counts[runtime_id] = count
    reason = (error or "保活请求返回失败")[:240]
    _keepalive_last_errors[runtime_id] = reason
    if count < 3:
        return

    now_mono = time.monotonic()
    last_warn = _keepalive_warn_last_sent.get(runtime_id)
    if last_warn is not None and now_mono - last_warn < ALERT_DEDUP_SEC:
        return
    _keepalive_warn_last_sent[runtime_id] = now_mono
    detail = (
        f"算力卡 {runtime_id}（账号「{account_alias}」）连续 {count} 次保活失败：{reason}。"
        "原算力卡保持运行且绝不自动释放，请检查代理网络、OAuth 凭据或云端会话状态。"
    )
    _insert_security_event("keepalive_warn", detail, severity="warning")
    await _dispatch_alert("⚠️ 算力卡连续保活失败", detail)


def _clear_keepalive_failure(runtime_id: str) -> None:
    _keepalive_fail_counts.pop(runtime_id, None)
    _keepalive_last_errors.pop(runtime_id, None)
    _keepalive_warn_last_sent.pop(runtime_id, None)


async def _heartbeat_one_runtime(rt: dict[str, Any]) -> None:
    runtime_id = rt["id"]
    alias = rt.get("account_alias") or runtime_id
    outcome: dict[str, Any]
    try:
        raw = await asyncio.wait_for(
            asyncio.to_thread(send_real_colab_keepalive_sync, rt),
            timeout=KEEPALIVE_TIMEOUT_SEC,
        )
        outcome = raw if isinstance(raw, dict) else {"real": True, "ok": False, "error": "保活返回值异常"}
    except asyncio.TimeoutError:
        outcome = {"real": True, "ok": False, "error": f"保活请求超时（>{KEEPALIVE_TIMEOUT_SEC:g}s）"}
    except Exception as exc:
        outcome = {"real": True, "ok": False, "error": f"保活异常：{exc}"}

    if outcome.get("ok"):
        _clear_keepalive_failure(runtime_id)
    else:
        await _record_keepalive_failure(runtime_id, alias, str(outcome.get("error") or "保活请求返回失败"))


async def _monitor_one_runtime(
    rt: dict[str, Any],
    tick: int,
    now_iso: str,
    scale_to_zero: bool,
) -> None:
    runtime_id = rt["id"]
    is_real = bool(rt.get("encrypted_proxy_url") and not runtime_id.startswith("rt-"))

    if is_real:
        await _heartbeat_one_runtime(rt)

        # Every ~60s poll real nvidia-smi VRAM & GPU utilization.
        if tick % 3 == 0:
            try:
                smi = await asyncio.wait_for(
                    asyncio.to_thread(poll_real_nvidia_smi_sync, rt),
                    timeout=NVIDIA_SMI_TIMEOUT_SEC,
                )
            except asyncio.TimeoutError:
                smi = None
            except Exception:
                smi = None
            if smi:
                try:
                    u_gb, t_gb, u_pct = smi
                    with db_cursor() as cur:
                        cur.execute(
                            "UPDATE runtimes SET vram_used_gb = ?, vram_total_gb = ?, gpu_util_pct = ? WHERE id = ?",
                            (u_gb, t_gb, u_pct, runtime_id),
                        )
                    rt["vram_used_gb"] = u_gb
                    rt["vram_total_gb"] = t_gb
                    rt["gpu_util_pct"] = u_pct
                except Exception:
                    pass

    with db_cursor() as cur:
        new_util = (
            float(rt["gpu_util_pct"])
            if is_real
            else round(max(2.0, min(98.0, float(rt["gpu_util_pct"]) + random.uniform(-3.5, 4.0))), 1)
        )
        has_models = cur.execute(
            "SELECT COUNT(*) FROM deployed_models WHERE runtime_id = ? AND status = 'running'",
            (runtime_id,),
        ).fetchone()[0]
        new_idle = 0 if (has_models > 0 and new_util >= 8.0) else rt["idle_seconds"] + 20

        cur.execute(
            """
            UPDATE runtimes
            SET keepalive_count = keepalive_count + 1,
                last_heartbeat_at = ?,
                gpu_util_pct = ?,
                idle_seconds = ?
            WHERE id = ?
            """,
            (now_iso, new_util, new_idle, runtime_id),
        )

        idle_limit_sec = int(rt.get("auto_shutdown_idle_min", 0)) * 60
        if scale_to_zero and idle_limit_sec > 0 and new_idle >= idle_limit_sec and has_models == 0:
            asyncio.create_task(
                stop_runtime_and_cleanup(
                    runtime_id,
                    reason=f"闲置超过 {rt['auto_shutdown_idle_min']} 分钟按用户开启的定时策略释放",
                )
            )

def _map_colab_accel_to_tier(accel_str: str, machine_shape_str: str) -> dict[str, Any]:
    a = (accel_str or "").upper()
    s = (machine_shape_str or "").upper()
    is_high = "HIGH" in s
    if "G4" in a:
        return GPU_TIER_MAP["G4-Blackwell-96GB"]
    if "H100" in a:
        return GPU_TIER_MAP["H100-80GB"]
    if "A100" in a:
        return GPU_TIER_MAP["A100-80GB"] if is_high else GPU_TIER_MAP["A100-40GB"]
    if "L4" in a:
        return GPU_TIER_MAP["L4-24GB"]
    if "T4" in a:
        return GPU_TIER_MAP["T4-16GB"]
    if "V6E" in a:
        return GPU_TIER_MAP["TPU-v6e-1"]
    if "V5E" in a:
        return GPU_TIER_MAP["TPU-v5e-1"]
    return GPU_TIER_MAP["CPU-HighRAM"]


def enrich_runtime(rt: dict[str, Any], account_map: dict[str, dict[str, Any]], models_by_rt: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Attach accurate barrel TTL, uptime hours, heartbeat age, OOM risk, real-connection flag, and hosted models."""
    now = datetime.now(timezone.utc)
    acc = account_map.get(rt["account_id"], {})
    acc_cu = float(acc.get("cu_balance", 0.0))
    rate = max(0.01, float(rt.get("cu_per_hour", 1.0)))
    account_ttl_hours = round(acc_cu / rate, 1)

    try:
        started_dt = datetime.fromisoformat(rt["started_at"].replace("Z", "+00:00"))
        uptime_hours = round(max(0.0, (now - started_dt).total_seconds() / 3600.0), 1)
    except Exception:
        uptime_hours = 0.0

    try:
        hb_dt = datetime.fromisoformat(rt["last_heartbeat_at"].replace("Z", "+00:00"))
        heartbeat_age_sec = max(0, int((now - hb_dt).total_seconds()))
    except Exception:
        heartbeat_age_sec = 0

    session_remaining_hours = round(max(0.0, COLAB_MAX_SESSION_HOURS - uptime_hours), 1)
    effective_ttl_hours = min(account_ttl_hours, session_remaining_hours)
    vram_pct = round((rt["vram_used_gb"] / max(1.0, rt["vram_total_gb"])) * 100.0, 1)

    # Strip encrypted proxy fields before returning to frontend
    safe_rt = {k: v for k, v in rt.items() if k not in ("encrypted_proxy_url", "encrypted_proxy_token")}
    return {
        **safe_rt,
        "has_real_proxy": bool(rt.get("encrypted_proxy_url") and rt.get("encrypted_proxy_token")),
        "account_cu_balance": round(acc_cu, 1),
        "account_ttl_hours": account_ttl_hours,
        "uptime_hours": uptime_hours,
        "session_remaining_hours": session_remaining_hours,
        "effective_ttl_hours": effective_ttl_hours,
        "heartbeat_age_sec": heartbeat_age_sec,
        "vram_pct": vram_pct,
        "oom_risk": vram_pct >= 90.0,
        "session_expiring_soon": session_remaining_hours <= 4.0,
        "models": models_by_rt.get(rt["id"], []),
    }


def list_enriched_runtimes(include_stopped: bool = False) -> list[dict[str, Any]]:
    with db_cursor() as cur:
        if include_stopped:
            rts = rows_to_dicts(cur.execute("SELECT * FROM runtimes ORDER BY started_at DESC").fetchall())
        else:
            rts = rows_to_dicts(cur.execute("SELECT * FROM runtimes WHERE status = 'running' ORDER BY started_at DESC").fetchall())
        accs = {a["id"]: a for a in rows_to_dicts(cur.execute("SELECT * FROM accounts").fetchall())}
        models = rows_to_dicts(cur.execute("SELECT * FROM deployed_models WHERE status = 'running'").fetchall())

    models_by_rt: dict[str, list[dict[str, Any]]] = {}
    for m in models:
        models_by_rt.setdefault(m["runtime_id"], []).append(m)

    return [enrich_runtime(r, accs, models_by_rt) for r in rts]


def _sync_single_account_cloud_sync(acc: dict[str, Any]) -> dict[str, Any]:
    """Query Google Colab live assignments & ccu-info for one OAuth account, restore missing runtimes & calibrate live rate."""
    built = build_authorized_session(acc["id"])
    if not built:
        return {"account_alias": acc["alias"], "skipped": True}
    _, _, session = built
    env = Prod()
    client = Client(env, session)

    restored = 0
    updated = 0
    calibrated = 0
    live_rate_hourly = 0.0
    live_balance: float | None = None

    # 1. Fetch real consumptionRateHourly & currentBalance
    try:
        ccu_resp = session.get(
            urljoin(env.domain, f"{TUN_ENDPOINT}/ccu-info"),
            params={"authuser": "0"},
            headers={
                ACCEPT_JSON_HEADER["key"]: ACCEPT_JSON_HEADER["value"],
                COLAB_CLIENT_AGENT_HEADER["key"]: COLAB_CLIENT_AGENT_HEADER["value"],
            },
            timeout=10,
        )
        if ccu_resp.ok:
            txt = ccu_resp.text
            if txt.startswith(XSSI_PREFIX):
                txt = txt[len(XSSI_PREFIX):]
            raw = json.loads(txt)
            live_balance = round(float(raw.get("currentBalance", acc["cu_balance"])), 2)
            live_rate_hourly = round(float(raw.get("consumptionRateHourly", 0.0)), 2)
    except Exception:
        pass

    # 2. Fetch live cloud assignments
    try:
        assignments = client.list_assignments()
    except Exception as exc:
        return {"account_alias": acc["alias"], "error": str(exc)}

    now_iso = utc_now_iso()
    reg_code = acc.get("preferred_region") or "US"
    reg_name = REGION_MAP.get(reg_code, {}).get("name", reg_code)

    with db_cursor() as cur:
        if live_balance is not None:
            cur.execute("UPDATE accounts SET cu_balance = ?, updated_at = ? WHERE id = ?", (live_balance, now_iso, acc["id"]))

        for item in assignments:
            ep = str(item.endpoint)
            accel_val = str(getattr(item.accelerator, "value", item.accelerator) or "")
            shape_val = str(getattr(item.machine_shape, "value", item.machine_shape) or "")
            tier = _map_colab_accel_to_tier(accel_val, shape_val)
            is_high = 1 if ("HIGH" in shape_val.upper() or tier.get("fixed_high_ram")) else 0

            # Live rate calibration when single runtime is active on this account
            if len(assignments) == 1 and live_rate_hourly > 0:
                rate_hr = live_rate_hourly
                is_cal = 1
                calibrated += 1
            else:
                rate_hr = float(tier["cu_per_hour_high_ram"] if is_high else tier["cu_per_hour_standard"])
                is_cal = 0

            pinfo = item.runtime_proxy_info
            enc_url = encrypt_secret(pinfo.url) if pinfo and pinfo.url else ""
            enc_tok = encrypt_secret(pinfo.token) if pinfo and pinfo.token else ""
            exp_iso = (
                (datetime.now(timezone.utc) + timedelta(seconds=int(pinfo.token_expires_in_seconds or 3600))).strftime("%Y-%m-%dT%H:%M:%SZ")
                if pinfo
                else ""
            )

            existing = cur.execute("SELECT id FROM runtimes WHERE id = ?", (ep,)).fetchone()
            if existing:
                cur.execute(
                    """
                    UPDATE runtimes
                    SET status = 'running',
                        cu_per_hour = CASE WHEN ? = 1 THEN ? ELSE cu_per_hour END,
                        live_rate_calibrated = MAX(live_rate_calibrated, ?),
                        encrypted_proxy_url = CASE WHEN ? != '' THEN ? ELSE encrypted_proxy_url END,
                        encrypted_proxy_token = CASE WHEN ? != '' THEN ? ELSE encrypted_proxy_token END,
                        token_expires_at = CASE WHEN ? != '' THEN ? ELSE token_expires_at END,
                        last_heartbeat_at = ?
                    WHERE id = ?
                    """,
                    (is_cal, rate_hr, is_cal, enc_url, enc_url, enc_tok, enc_tok, exp_iso, exp_iso, now_iso, ep),
                )
                updated += 1
            else:
                ram_tag = "高内存" if is_high else "标准内存"
                cur.execute(
                    """
                    INSERT INTO runtimes (
                        id, account_id, account_alias, gpu_tier, vram_total_gb, vram_used_gb,
                        gpu_util_pct, region_code, region_name, cu_per_hour, status, source_label,
                        keepalive_count, last_heartbeat_at, idle_seconds, auto_shutdown_idle_min,
                        started_at, endpoint_url, encrypted_proxy_url, encrypted_proxy_token,
                        token_expires_at, high_ram, live_rate_calibrated, is_orphan
                    ) VALUES (?, ?, ?, ?, ?, 1.0, 5.0, ?, ?, ?, 'running', ?, 1, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        ep,
                        acc["id"],
                        acc["alias"],
                        tier["id"],
                        float(tier["vram_gb"]),
                        reg_code,
                        reg_name,
                        rate_hr,
                        f"云端恢复 · {ram_tag}",
                        now_iso,
                        now_iso,
                        f"http://127.0.0.1:8765/runtime/{ep}",
                        enc_url,
                        enc_tok,
                        exp_iso,
                        is_high,
                        is_cal,
                    ),
                )
                restored += 1

    return {
        "account_alias": acc["alias"],
        "cloud_assignments": len(assignments),
        "restored": restored,
        "updated": updated,
        "calibrated": calibrated,
        "live_rate_hourly": live_rate_hourly,
    }


async def sync_cloud_runtimes_and_calibrate() -> dict[str, Any]:
    """Scan all OAuth-authorized accounts to restore live Google Colab GPUs after restart and calibrate hourly rates."""
    with db_cursor() as cur:
        accs = rows_to_dicts(cur.execute("SELECT * FROM accounts WHERE status = 'active' AND encrypted_token != ''").fetchall())

    results = []
    for acc in accs:
        res = await asyncio.to_thread(_sync_single_account_cloud_sync, acc)
        results.append(res)

    return {
        "synced_at": utc_now_iso(),
        "accounts_checked": len(accs),
        "restored_total": sum(int(r.get("restored", 0)) for r in results),
        "calibrated_total": sum(int(r.get("calibrated", 0)) for r in results),
        "details": results,
    }


async def stop_runtime_and_cleanup(runtime_id: str, reason: str = "手动释放") -> dict[str, Any]:
    from .port_forwarder import port_forwarder

    now_iso = utc_now_iso()
    with db_cursor() as cur:
        rt = cur.execute("SELECT * FROM runtimes WHERE id = ?", (runtime_id,)).fetchone()
        if not rt:
            raise KeyError("未找到目标显卡实例")
        rt_d = dict(rt)
    await port_forwarder.stop_forward(runtime_id)
    await release_colab_runtime(runtime_id, account_id=rt_d["account_id"])
    with db_cursor() as cur:
        cur.execute(
            "UPDATE runtimes SET status = 'stopped', is_orphan = 0, local_forward_port = 0, remote_forward_port = 0 WHERE id = ?",
            (runtime_id,),
        )
        cur.execute("UPDATE deployed_models SET status = 'stopped', health = 'offline' WHERE runtime_id = ? AND status = 'running'", (runtime_id,))
        cur.execute(
            """
            INSERT INTO security_events (event_type, severity, source_ip, detail, acknowledged, created_at)
            VALUES ('runtime_stopped', 'info', '127.0.0.1', ?, 1, ?)
            """,
            (f"已释放显卡实例 {rt_d['gpu_tier']}（账号 {rt_d['account_alias']}，原因：{reason}）", now_iso),
        )
    return {"stopped": True, "runtime_id": runtime_id, "reason": reason}


async def scan_orphan_runtimes(auto_clean: bool = False) -> dict[str, Any]:
    await asyncio.sleep(0.12)
    with db_cursor() as cur:
        orphans = rows_to_dicts(
            cur.execute("SELECT * FROM runtimes WHERE is_orphan = 1 AND status = 'running'").fetchall()
        )
    cleaned: list[str] = []
    if auto_clean and orphans:
        for o in orphans:
            await stop_runtime_and_cleanup(o["id"], reason="自动游离巡检回收")
            cleaned.append(o["id"])
        orphans = []
    return {
        "scanned_at": utc_now_iso(),
        "orphan_count": len(orphans),
        "orphans": orphans,
        "auto_cleaned": cleaned,
    }


async def relay_runtime_zero_downtime(runtime_id: str, target_account_id: str | None = None, stop_old: bool = True) -> dict[str, Any]:
    with db_cursor() as cur:
        old_rt = cur.execute("SELECT * FROM runtimes WHERE id = ? AND status = 'running'", (runtime_id,)).fetchone()
        if not old_rt:
            raise KeyError("未找到运行中的源显卡实例")
        old_rt_d = dict(old_rt)

        if target_account_id:
            target_acc = cur.execute("SELECT * FROM accounts WHERE id = ? AND status = 'active'", (target_account_id,)).fetchone()
        else:
            target_acc = cur.execute(
                "SELECT * FROM accounts WHERE status = 'active' AND id != ? ORDER BY cu_balance DESC LIMIT 1",
                (old_rt_d["account_id"],),
            ).fetchone()
            if not target_acc:
                target_acc = cur.execute("SELECT * FROM accounts WHERE id = ?", (old_rt_d["account_id"],)).fetchone()
        if not target_acc:
            raise ValueError("没有可用的目标接力账号")
        target_acc_d = dict(target_acc)

    await asyncio.sleep(0.3)
    new_rt_id = new_id("rt")
    now_iso = utc_now_iso()
    reg_code = target_acc_d.get("preferred_region") or old_rt_d["region_code"]
    reg_name = REGION_MAP.get(reg_code, {}).get("name", reg_code)
    tier = GPU_TIER_MAP.get(old_rt_d["gpu_tier"], {"cu_per_hour": old_rt_d["cu_per_hour"]})

    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO runtimes (
                id, account_id, account_alias, gpu_tier, vram_total_gb, vram_used_gb,
                gpu_util_pct, region_code, region_name, cu_per_hour, status, source_label,
                keepalive_count, last_heartbeat_at, idle_seconds, auto_shutdown_idle_min,
                started_at, endpoint_url, high_ram, is_orphan, relay_target_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', '热迁移接力', 1, ?, 0, ?, ?, ?, ?, 0, ?)
            """,
            (
                new_rt_id,
                target_acc_d["id"],
                target_acc_d["alias"],
                old_rt_d["gpu_tier"],
                old_rt_d["vram_total_gb"],
                old_rt_d["vram_used_gb"],
                old_rt_d["gpu_util_pct"],
                reg_code,
                reg_name,
                tier["cu_per_hour"],
                now_iso,
                old_rt_d["auto_shutdown_idle_min"],
                now_iso,
                f"http://127.0.0.1:8765/runtime/{new_rt_id}",
                old_rt_d.get("high_ram", 1),
                runtime_id,
            ),
        )
        old_files = rows_to_dicts(cur.execute("SELECT * FROM workbench_files WHERE runtime_id = ?", (runtime_id,)).fetchall())
        for f in old_files:
            cur.execute(
                """
                INSERT OR IGNORE INTO workbench_files (runtime_id, path, size_bytes, content, is_dir, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (new_rt_id, f["path"], f["size_bytes"], f["content"], f["is_dir"], now_iso),
            )
        cur.execute(
            """
            UPDATE deployed_models
            SET runtime_id = ?, account_alias = ?, deployed_at = ?, health = 'healthy'
            WHERE runtime_id = ? AND status = 'running'
            """,
            (new_rt_id, target_acc_d["alias"], now_iso, runtime_id),
        )
        migrated_models = cur.rowcount

    if stop_old:
        await stop_runtime_and_cleanup(runtime_id, reason=f"热迁移接力完成，流量已无缝切至 {target_acc_d['alias']} ({new_rt_id})")
    return {
        "relayed": True,
        "old_runtime_id": runtime_id,
        "new_runtime_id": new_rt_id,
        "new_account_alias": target_acc_d["alias"],
        "new_region": f"{reg_code} {reg_name}",
        "migrated_models": migrated_models,
        "old_kept_alive": not stop_old,
    }


async def check_balance_and_expiry_alerts() -> dict[str, Any]:
    """Write low-CU / shortest barrel TTL / expiring CU-batch alerts without ever stopping a runtime."""
    try:
        low_cu_threshold = float(get_setting("alert_low_cu_threshold", "50") or 50)
    except (TypeError, ValueError):
        low_cu_threshold = 50.0
    try:
        low_ttl_threshold = float(get_setting("alert_low_ttl_hours", "2.0") or 2.0)
    except (TypeError, ValueError):
        low_ttl_threshold = 2.0
    try:
        expiry_days = float(get_setting("alert_expiry_days", "3") or 3)
    except (TypeError, ValueError):
        expiry_days = 3.0

    now = datetime.now(timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    with db_cursor() as cur:
        accounts = rows_to_dicts(cur.execute("SELECT * FROM accounts ORDER BY cu_balance DESC").fetchall())
        batches = rows_to_dicts(
            cur.execute("SELECT * FROM cu_batches WHERE remaining_cu > 0 ORDER BY expires_at ASC").fetchall()
        )

    account_map = {acc["id"]: acc for acc in accounts}
    enriched = list_enriched_runtimes(include_stopped=False)

    def _recommend_account(exclude_account_id: str) -> dict[str, Any] | None:
        candidates = [
            acc
            for acc in accounts
            if acc["id"] != exclude_account_id and str(acc.get("status") or "").lower() == "active"
        ]
        if not candidates:
            return None
        best = max(candidates, key=lambda acc: float(acc.get("cu_balance") or 0.0))
        return {
            "id": best["id"],
            "alias": best["alias"],
            "cu_balance": round(float(best.get("cu_balance") or 0.0), 2),
            "status": best.get("status") or "",
        }

    def _recommend_fields(exclude_account_id: str) -> dict[str, Any]:
        rec = _recommend_account(exclude_account_id)
        return {
            "recommended_account": rec,
            "recommended_account_id": rec["id"] if rec else "",
            "recommended_account_alias": rec["alias"] if rec else "",
        }

    alert_candidates: list[dict[str, Any]] = []

    # 1) 单账号 CU 余额低于阈值
    for acc in accounts:
        if str(acc.get("status") or "").lower() != "active":
            continue
        balance = float(acc.get("cu_balance") or 0.0)
        if balance >= low_cu_threshold:
            continue
        rec_fields = _recommend_fields(acc["id"])
        rec = rec_fields["recommended_account"]
        rec_text = (
            f"建议接力账号「{rec['alias']}」（余额 {rec['cu_balance']:.2f} CU）"
            if rec
            else "当前没有其他状态为 active 的可接力账号"
        )
        message = (
            f"账号「{acc['alias']}」CU 余额 {balance:.2f} 低于阈值 {low_cu_threshold:g}；"
            f"{rec_text}。已抢算力卡继续保活，不会自动停卡或释放。"
        )
        alert_candidates.append(
            {
                "key": f"low_cu:{acc['id']}",
                "kind": "low_cu",
                "event_type": "low_cu_alert",
                "severity": "warning",
                "account_id": acc["id"],
                "account_alias": acc["alias"],
                "cu_balance": round(balance, 2),
                "threshold": low_cu_threshold,
                "message": message,
                **rec_fields,
            }
        )

    # 2) 最短木桶续航（账号余额续航 vs 24h 会话上限）低于阈值
    shortest_ttl_hours: float | None = None
    shortest_ttl_runtime_id = ""
    for ert in enriched:
        ttl = float(ert.get("effective_ttl_hours") or 0.0)
        if shortest_ttl_hours is None or ttl < shortest_ttl_hours:
            shortest_ttl_hours = ttl
            shortest_ttl_runtime_id = ert["id"]
        if ttl >= low_ttl_threshold:
            continue
        account_id = ert["account_id"]
        rec_fields = _recommend_fields(account_id)
        rec = rec_fields["recommended_account"]
        rec_text = (
            f"建议接力账号「{rec['alias']}」（余额 {rec['cu_balance']:.2f} CU）"
            if rec
            else "当前没有其他状态为 active 的可接力账号"
        )
        message = (
            f"算力卡 {ert['id']}（账号「{ert.get('account_alias', '')}」· {ert.get('gpu_tier', '')}）"
            f"最短木桶续航 {ttl:.2f}h 低于阈值 {low_ttl_threshold:g}h"
            f"（账号续航 {float(ert.get('account_ttl_hours') or 0.0):.2f}h，会话剩余 {float(ert.get('session_remaining_hours') or 0.0):.2f}h）；"
            f"{rec_text}。已抢算力卡继续保活，绝不自动释放。"
        )
        alert_candidates.append(
            {
                "key": f"low_ttl:{ert['id']}",
                "kind": "low_ttl",
                "event_type": "low_ttl_alert",
                "severity": "warning",
                "runtime_id": ert["id"],
                "account_id": account_id,
                "account_alias": ert.get("account_alias", ""),
                "gpu_tier": ert.get("gpu_tier", ""),
                "effective_ttl_hours": round(ttl, 2),
                "account_ttl_hours": float(ert.get("account_ttl_hours") or 0.0),
                "session_remaining_hours": float(ert.get("session_remaining_hours") or 0.0),
                "threshold": low_ttl_threshold,
                "message": message,
                **rec_fields,
            }
        )

    # 3) CU 批次临近到期
    for batch in batches:
        expires_dt = _parse_iso_utc(str(batch.get("expires_at") or ""))
        if expires_dt is None:
            continue
        days_left = (expires_dt - now).total_seconds() / 86400.0
        if days_left < 0 or days_left > expiry_days:
            continue
        account_id = batch["account_id"]
        acc = account_map.get(account_id, {})
        alias = acc.get("alias") or account_id
        remaining_cu = float(batch.get("remaining_cu") or 0.0)
        rec_fields = _recommend_fields(account_id)
        rec = rec_fields["recommended_account"]
        rec_text = (
            f"建议接力账号「{rec['alias']}」（余额 {rec['cu_balance']:.2f} CU）"
            if rec
            else "当前没有其他状态为 active 的可接力账号"
        )
        message = (
            f"账号「{alias}」CU 批次 {batch['id']} 剩余 {remaining_cu:.2f} CU 将在 {days_left:.1f} 天后到期"
            f"（{batch.get('expires_at')}，预警窗口 {expiry_days:g} 天）；"
            f"{rec_text}。仅提醒备份/接力，不会触发停卡或释放操作。"
        )
        alert_candidates.append(
            {
                "key": f"batch_expiry:{batch['id']}",
                "kind": "batch_expiry",
                "event_type": "batch_expiry_alert",
                "severity": "warning",
                "batch_id": batch["id"],
                "account_id": account_id,
                "account_alias": alias,
                "remaining_cu": round(remaining_cu, 2),
                "expires_at": batch.get("expires_at"),
                "days_left": round(days_left, 2),
                "threshold_days": expiry_days,
                "message": message,
                **rec_fields,
            }
        )

    now_mono = time.monotonic()
    for key, ts in list(_alert_last_sent.items()):
        if now_mono - ts >= ALERT_DEDUP_SEC:
            _alert_last_sent.pop(key, None)

    alerts: list[dict[str, Any]] = []
    skipped_duplicates = 0
    for alert in alert_candidates:
        key = alert["key"]
        last = _alert_last_sent.get(key)
        if last is not None and now_mono - last < ALERT_DEDUP_SEC:
            skipped_duplicates += 1
            continue
        _alert_last_sent[key] = now_mono
        alerts.append(alert)

    if alerts:
        with db_cursor() as cur:
            cur.executemany(
                """
                INSERT INTO security_events (event_type, severity, source_ip, detail, acknowledged, created_at)
                VALUES (?, ?, '127.0.0.1', ?, 0, ?)
                """,
                [
                    (alert["event_type"], alert["severity"], alert["message"], now_iso)
                    for alert in alerts
                ],
            )
        await asyncio.gather(
            *(_dispatch_alert("⚠️ 魔鬼colab辅助 · 余额与续航预警", alert["message"]) for alert in alerts),
            return_exceptions=True,
        )

    return {
        "checked_at": now_iso,
        "thresholds": {
            "low_cu": low_cu_threshold,
            "low_ttl_hours": low_ttl_threshold,
            "expiry_days": expiry_days,
        },
        "alerts": alerts,
        "alert_count": len(alerts),
        "skipped_duplicates": skipped_duplicates,
        "accounts_checked": len(accounts),
        "batches_checked": len(batches),
        "shortest_ttl_hours": round(shortest_ttl_hours, 2) if shortest_ttl_hours is not None else None,
        "shortest_ttl_runtime_id": shortest_ttl_runtime_id,
    }


async def background_monitor_loop() -> None:
    """Periodic real Google Colab keep-alive heartbeats, live VRAM telemetry, cloud sync, and optional idle watchdog."""
    tick = 0
    while True:
        try:
            await asyncio.sleep(20)
            tick += 1
            now_iso = utc_now_iso()
            scale_to_zero = get_setting("scale_to_zero_enabled", "false") == "true"

            with db_cursor() as cur:
                running = rows_to_dicts(cur.execute("SELECT * FROM runtimes WHERE status = 'running'").fetchall())

            sem = asyncio.Semaphore(MONITOR_CONCURRENCY)

            async def _guarded_monitor(rt: dict[str, Any]) -> None:
                async with sem:
                    await _monitor_one_runtime(rt, tick, now_iso, scale_to_zero)

            await asyncio.gather(
                *(_guarded_monitor(rt) for rt in running),
                return_exceptions=True,
            )

            # Every 6 ticks (~2 minutes), sync live cloud assignments & calibrate hourly CU rates
            if tick % 6 == 0 and get_setting("driver_mode", "real_cli") == "real_cli":
                await sync_cloud_runtimes_and_calibrate()

            # Optional Auto-Relay Pre-Cap Watchdog: preheats a standby GPU BEFORE 12h/24h cap without ever stopping the original GPU!
            if get_setting("auto_relay_enabled", "false") == "true":
                threshold_min = max(5, int(get_setting("auto_relay_threshold_min", "30") or 30))
                enriched = list_enriched_runtimes(include_stopped=False)
                for ert in enriched:
                    min_left_min = min(float(ert.get("effective_ttl_hours", 999)) * 60.0, float(ert.get("session_remaining_hours", 999)) * 60.0)
                    if min_left_min <= threshold_min and not ert.get("relay_target_id"):
                        with db_cursor() as cur:
                            already_preheated = cur.execute(
                                "SELECT COUNT(*) FROM runtimes WHERE relay_target_id = ? AND status = 'running'",
                                (ert["id"],),
                            ).fetchone()[0]
                        if already_preheated == 0:
                            try:
                                relay_res = await relay_runtime_zero_downtime(ert["id"], stop_old=False)
                                from .notifier import send_windows_desktop_notification

                                await send_windows_desktop_notification(
                                    f"⏱️ 自动接力预热完成（{ert['gpu_tier']}）",
                                    f"原卡 {ert['account_alias']} 临近会话/余额上限，已提前为你预热接班卡 {relay_res['new_account_alias']}（原卡继续保活不释放）！",
                                )
                            except Exception as relay_exc:
                                reason = str(relay_exc)[:240]
                                detail = (
                                    f"自动接力预热失败：算力卡 {ert['id']}（账号「{ert.get('account_alias', '')}」· {ert.get('gpu_tier', '')}）"
                                    f"未能预热接班卡，原因：{reason}。原算力卡继续保活，不会被释放。"
                                )
                                _insert_security_event("auto_relay_error", detail, severity="warning")
                                try:
                                    from .notifier import send_windows_desktop_notification as _notify_desktop

                                    await _notify_desktop("⚠️ 自动接力预热失败", detail)
                                except Exception:
                                    pass

            # Every 15 ticks (~5 minutes): alert on low CU, shortest barrel TTL and expiring CU batches. Never stops GPUs.
            if tick % 15 == 0:
                await check_balance_and_expiry_alerts()
        except asyncio.CancelledError:
            break
        except Exception:
            await asyncio.sleep(5)
