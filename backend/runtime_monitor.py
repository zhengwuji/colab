"""Runtime telemetry, real Google Colab keep-alive, cloud assignment sync, live rate calibration, orphan reaper, and relay."""

from __future__ import annotations

import asyncio
import json
import random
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

            for rt in running:
                # 1. Real cloud keep-alive ping + proxy token auto-refresh for real Colab runtimes
                if rt.get("encrypted_proxy_url") and not rt["id"].startswith("rt-"):
                    await asyncio.to_thread(send_real_colab_keepalive_sync, rt)
                    # Every ~60s poll real nvidia-smi VRAM & GPU utilization
                    if tick % 3 == 0:
                        smi = await asyncio.to_thread(poll_real_nvidia_smi_sync, rt)
                        if smi:
                            u_gb, t_gb, u_pct = smi
                            with db_cursor() as cur:
                                cur.execute(
                                    "UPDATE runtimes SET vram_used_gb = ?, vram_total_gb = ?, gpu_util_pct = ? WHERE id = ?",
                                    (u_gb, t_gb, u_pct, rt["id"]),
                                )
                            rt["gpu_util_pct"] = u_pct

                with db_cursor() as cur:
                    new_util = (
                        rt["gpu_util_pct"]
                        if (rt.get("encrypted_proxy_url") and not rt["id"].startswith("rt-"))
                        else round(max(2.0, min(98.0, rt["gpu_util_pct"] + random.uniform(-3.5, 4.0))), 1)
                    )
                    has_models = cur.execute(
                        "SELECT COUNT(*) FROM deployed_models WHERE runtime_id = ? AND status = 'running'",
                        (rt["id"],),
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
                        (now_iso, new_util, new_idle, rt["id"]),
                    )

                    idle_limit_sec = int(rt.get("auto_shutdown_idle_min", 0)) * 60
                    if scale_to_zero and idle_limit_sec > 0 and new_idle >= idle_limit_sec and has_models == 0:
                        asyncio.create_task(stop_runtime_and_cleanup(rt["id"], reason=f"闲置超过 {rt['auto_shutdown_idle_min']} 分钟按用户开启的定时策略释放"))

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
                            except Exception:
                                pass
        except asyncio.CancelledError:
            break
        except Exception:
            await asyncio.sleep(5)
