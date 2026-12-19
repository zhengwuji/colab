"""Account and region-hour health analytics for the local Colab console.

This module is intentionally read-only: it derives health scores and region/hour
recommendations from existing tables and never mutates account or runtime state.
"""

from __future__ import annotations

import math
from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Any

from .config import REGION_MAP
from .database import db_cursor, rows_to_dicts, utc_now_iso

_RATE_LIMIT_EVENTS = {
    "account_cooldown",
    "rate_limit",
    "rate_limited",
    "ratelimit",
    "too_many_requests",
    "http_429",
}
_FAIL_EVENTS = {
    "probe_miss",
    "proxy_empty",
    "proxy_failover",
    "proxy_circuit",
    "proxy_failed",
    "hardware_rejected",
    "failed",
    "fail",
    "failure",
    "error",
    "timeout",
    "cancel",
    "cancelled",
}
_NEUTRAL_EVENTS = {
    "init",
    "dispatch",
    "won",
    "post_win",
    "post_win_notebook",
    "post_win_warn",
    "cooldown",
    "info",
    "probe",
    "probe_ok",
}


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(raw: Any) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        dt = raw
    elif isinstance(raw, date):
        dt = datetime(raw.year, raw.month, raw.day, tzinfo=timezone.utc)
    elif isinstance(raw, (int, float)):
        try:
            return datetime.fromtimestamp(float(raw), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    else:
        text = str(raw).strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d"):
                try:
                    dt = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    dt = None
            if dt is None:
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _days_remaining(raw: Any, now: datetime) -> int:
    dt = _parse_dt(raw)
    if not dt:
        return 0
    seconds = (dt - now).total_seconds()
    if seconds <= 0:
        return 0
    return max(1, int(math.ceil(seconds / 86400.0)))


def _cooldown_remaining_seconds(raw: Any, now: datetime) -> int:
    dt = _parse_dt(raw)
    if not dt:
        return 0
    seconds = (dt - now).total_seconds()
    if seconds <= 0:
        return 0
    return int(math.ceil(seconds))


def _parse_log_clock(raw: Any) -> dt_time | None:
    text = str(raw or "").strip()
    if not text:
        return None
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    return None


def _event_text(log: dict[str, Any]) -> tuple[str, str]:
    event_type = str(log.get("event_type") or "").strip().lower()
    message = str(log.get("message") or "").lower()
    return event_type, message


def _is_rate_limit_log(log: dict[str, Any]) -> bool:
    event_type, message = _event_text(log)
    if event_type in _RATE_LIMIT_EVENTS:
        return True
    if "rate" in event_type and "limit" in event_type:
        return True
    if "限流" in message or "too many requests" in message or "429" in message:
        return True
    return False


def _is_fail_log(log: dict[str, Any]) -> bool:
    event_type, message = _event_text(log)
    if _is_rate_limit_log(log):
        return False
    level = str(log.get("level") or "").strip().lower()
    if event_type in _NEUTRAL_EVENTS:
        return level == "error"
    if event_type in _FAIL_EVENTS:
        return True
    if level == "error":
        return True
    if "失败" in message or "fail" in message or "error" in message or "timeout" in message:
        return event_type not in {"init", "dispatch", "won", "post_win", "post_win_notebook"}
    return False


def _log_is_recent_24h(log: dict[str, Any], task_started_at: Any, cutoff: datetime, now: datetime) -> bool:
    task_dt = _parse_dt(task_started_at)
    if task_dt is not None:
        # race_logs.ts only stores local HH:MM:SS; the owning task's start date is
        # the best available calendar anchor for the 24-hour window.
        return task_dt >= cutoff - timedelta(minutes=1) or (now - task_dt).total_seconds() <= 86400.0

    clock = _parse_log_clock(log.get("ts"))
    if clock is not None:
        local_tz = datetime.now().astimezone().tzinfo or timezone.utc
        today = now.astimezone(local_tz).date()
        candidate = datetime.combine(today, clock, tzinfo=local_tz).astimezone(timezone.utc)
        if candidate > now + timedelta(minutes=5):
            candidate -= timedelta(days=1)
        return candidate >= cutoff

    ts_dt = _parse_dt(log.get("ts"))
    if ts_dt is not None:
        return cutoff <= ts_dt <= now + timedelta(minutes=5)
    return True


def _load_account_log_stats(now: datetime) -> dict[str, dict[str, int]]:
    cutoff = now - timedelta(hours=24)
    cutoff_iso = cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")
    stats: dict[str, dict[str, int]] = {}
    with db_cursor() as cur:
        rows = rows_to_dicts(
            cur.execute(
                """
                SELECT l.id, l.task_id, l.ts, l.level, l.event_type, l.account_alias, l.message,
                       t.started_at AS task_started_at
                FROM race_logs l
                LEFT JOIN race_tasks t ON t.id = l.task_id
                WHERE t.started_at IS NULL OR t.started_at >= ?
                ORDER BY l.id ASC
                """,
                (cutoff_iso,),
            ).fetchall()
        )
    for log in rows:
        alias = str(log.get("account_alias") or "").strip()
        if not alias:
            continue
        if not _log_is_recent_24h(log, log.get("task_started_at"), cutoff, now):
            continue
        slot = stats.setdefault(alias, {"rate_limit": 0, "fail": 0})
        if _is_rate_limit_log(log):
            slot["rate_limit"] += 1
        elif _is_fail_log(log):
            slot["fail"] += 1
    return stats


def _load_active_runtime_counts() -> dict[str, int]:
    with db_cursor() as cur:
        rows = rows_to_dicts(
            cur.execute(
                "SELECT account_id, COUNT(*) AS cnt FROM runtimes WHERE status = 'running' GROUP BY account_id"
            ).fetchall()
        )
    return {str(r["account_id"]): int(r["cnt"] or 0) for r in rows}


def _load_batch_expiry(now: datetime) -> dict[str, dict[str, Any]]:
    with db_cursor() as cur:
        rows = rows_to_dicts(
            cur.execute(
                """
                SELECT account_id, granted_cu, remaining_cu, expires_at
                FROM cu_batches
                WHERE remaining_cu > 0
                """
            ).fetchall()
        )
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        exp = _parse_dt(row.get("expires_at"))
        if not exp or exp <= now:
            continue
        account_id = str(row.get("account_id") or "")
        slot = out.setdefault(
            account_id,
            {"earliest_expires_at": None, "earliest_days": None, "active_batch_cu": 0.0},
        )
        slot["active_batch_cu"] = float(slot["active_batch_cu"]) + float(row.get("remaining_cu") or 0.0)
        if slot["earliest_expires_at"] is None or exp < slot["earliest_expires_at"]:
            slot["earliest_expires_at"] = exp
            slot["earliest_days"] = _days_remaining(exp.isoformat().replace("+00:00", "Z"), now)
    return out


def _region_stats_rows() -> list[dict[str, Any]]:
    with db_cursor() as cur:
        return rows_to_dicts(
            cur.execute(
                """
                SELECT region_code, gpu_tier, hour_utc, attempts, hits, avg_rounds
                FROM region_hit_stats
                ORDER BY region_code ASC, hour_utc ASC, gpu_tier ASC
                """
            ).fetchall()
        )


def _best_region_hour(stats_rows: list[dict[str, Any]], region_code: str) -> dict[str, Any] | None:
    buckets: dict[int, list[float]] = {}
    for row in stats_rows:
        if str(row.get("region_code") or "") != region_code:
            continue
        hour = int(row.get("hour_utc") or 0)
        attempts = max(0, int(row.get("attempts") or 0))
        hits = max(0, min(attempts, int(row.get("hits") or 0)))
        bucket = buckets.setdefault(hour, [0.0, 0.0])
        bucket[0] += attempts
        bucket[1] += hits
    if not buckets:
        return None
    ranked = []
    for hour, (attempts, hits) in buckets.items():
        if attempts <= 0:
            continue
        rate = hits / attempts
        confidence = attempts / (attempts + 5.0)
        ranked.append((rate * confidence, rate, attempts, hits, hour))
    if not ranked:
        return None
    ranked.sort(key=lambda x: (-x[0], -x[1], -x[2], x[4]))
    score, rate, attempts, hits, hour = ranked[0]
    return {
        "hour_utc": hour,
        "region_code": region_code,
        "attempts": int(attempts),
        "hits": int(hits),
        "hit_rate": round(rate, 4),
        "score": round(score, 4),
    }


def _score_account(
    account: dict[str, Any],
    *,
    rate_limit_count: int,
    fail_count: int,
    consecutive_failures: int,
    cooldown_remaining_sec: int,
    oauth_days_remaining: int,
    cu_balance: float,
    active_runtime_count: int,
    earliest_batch_expiry_days: int | None,
    best_slot: dict[str, Any] | None,
) -> tuple[int, str, list[str]]:
    score = 100.0
    suggestions: list[str] = []
    status = str(account.get("status") or "active")

    if status != "active":
        score -= 35
        suggestions.append(f"账号当前状态为「{status}」，建议检查状态并确认是否恢复启用。")
    if cooldown_remaining_sec > 0:
        score -= 20
        suggestions.append(f"账号处于限流冷却中，预计还需 {cooldown_remaining_sec} 秒，期间优先切换其他账号。")
    if rate_limit_count > 0:
        score -= min(30, rate_limit_count * 8)
        if rate_limit_count >= 2:
            suggestions.append(f"近 24 小时触发限流 {rate_limit_count} 次，建议降低单账号并发并错峰出卡。")
    if fail_count > 0:
        score -= min(25, fail_count * 5)
        if fail_count >= 3:
            suggestions.append(f"近 24 小时出现 {fail_count} 次失败，建议检查代理质量和账号登录态。")
    if consecutive_failures > 0:
        score -= min(30, consecutive_failures * 8)
        if consecutive_failures >= 2:
            suggestions.append(f"账号已连续失败 {consecutive_failures} 次，建议先暂停参与该账号的抢卡。")
    if oauth_days_remaining <= 0:
        score -= 35
        suggestions.append("OAuth 授权已过期或缺少有效期，请重新完成 Google 授权。")
    elif oauth_days_remaining <= 3:
        score -= 20
        suggestions.append(f"OAuth 授权仅剩 {oauth_days_remaining} 天，请立即续期。")
    elif oauth_days_remaining <= 7:
        score -= 12
        suggestions.append(f"OAuth 授权剩余 {oauth_days_remaining} 天，建议近期续期。")
    elif oauth_days_remaining <= 15:
        score -= 5
        suggestions.append(f"OAuth 授权剩余 {oauth_days_remaining} 天，可提前安排续期。")
    if cu_balance <= 0:
        score -= 20
        suggestions.append("CU 余额不足，建议补充余额或切换其他账号。")
    elif cu_balance < 1:
        score -= 12
        suggestions.append("CU 余额极低，建议补充或优先保留给关键任务。")
    elif cu_balance < 5:
        score -= 6
        suggestions.append("CU 余额偏低，请关注额度消耗。")
    if earliest_batch_expiry_days is not None:
        if earliest_batch_expiry_days <= 3:
            score -= 8
            suggestions.append(f"最早到期的 CU 批次仅剩 {earliest_batch_expiry_days} 天，建议优先消耗即将过期额度。")
        elif earliest_batch_expiry_days <= 7:
            score -= 4
            suggestions.append(f"最早到期的 CU 批次剩余 {earliest_batch_expiry_days} 天，注意安排使用顺序。")
    if active_runtime_count == 0 and status == "active" and cooldown_remaining_sec <= 0:
        suggestions.append("当前没有运行中的算力卡，可结合时段×区域热力图选择推荐时段出卡。")
    if best_slot and active_runtime_count == 0:
        suggestions.append(
            f"偏好区域 {best_slot['region_code']} 在 UTC {best_slot['hour_utc']} 时段命中率最高"
            f"（{best_slot['hits']}/{best_slot['attempts']}），可作为出卡参考。"
        )

    score = max(0, min(100, int(round(score))))
    if score >= 80:
        risk_level = "healthy"
    elif score >= 55:
        risk_level = "warn"
    else:
        risk_level = "critical"
    if not suggestions:
        suggestions.append("账号状态健康，可继续参与抢卡。")
    return score, risk_level, suggestions


def compute_accounts_health() -> list[dict[str, Any]]:
    """Compute per-account health metrics from existing tables."""
    now = _now_utc()
    with db_cursor() as cur:
        accounts = rows_to_dicts(
            cur.execute("SELECT * FROM accounts ORDER BY alias ASC").fetchall()
        )
    log_stats = _load_account_log_stats(now)
    runtime_counts = _load_active_runtime_counts()
    batch_expiry = _load_batch_expiry(now)
    stats_rows = _region_stats_rows()

    results: list[dict[str, Any]] = []
    for account in accounts:
        account_id = str(account.get("id") or "")
        alias = str(account.get("alias") or "")
        stats = log_stats.get(alias) or {"rate_limit": 0, "fail": 0}
        batch = batch_expiry.get(account_id) or {}
        earliest_days = batch.get("earliest_days")
        cu_balance = round(float(account.get("cu_balance") or 0.0), 4)
        cooldown_sec = _cooldown_remaining_seconds(account.get("cooldown_until"), now)
        oauth_days = _days_remaining(account.get("expires_at"), now)
        consecutive = max(0, int(account.get("consecutive_failures") or 0))
        active_count = int(runtime_counts.get(account_id, 0))
        preferred_region = str(account.get("preferred_region") or "")
        best_slot = _best_region_hour(stats_rows, preferred_region) if preferred_region else None

        score, risk_level, suggestions = _score_account(
            account,
            rate_limit_count=int(stats.get("rate_limit", 0)),
            fail_count=int(stats.get("fail", 0)),
            consecutive_failures=consecutive,
            cooldown_remaining_sec=cooldown_sec,
            oauth_days_remaining=oauth_days,
            cu_balance=cu_balance,
            active_runtime_count=active_count,
            earliest_batch_expiry_days=earliest_days,
            best_slot=best_slot,
        )
        results.append(
            {
                "account_id": account_id,
                "alias": alias,
                "email": str(account.get("email") or ""),
                "status": str(account.get("status") or "active"),
                "health_score": score,
                "risk_level": risk_level,
                "rate_limit_count_24h": int(stats.get("rate_limit", 0)),
                "fail_count_24h": int(stats.get("fail", 0)),
                "consecutive_failures": consecutive,
                "cooldown_remaining_sec": cooldown_sec,
                "oauth_days_remaining": oauth_days,
                "cu_balance": cu_balance,
                "active_runtime_count": active_count,
                "earliest_batch_expiry_days": earliest_days,
                "earliest_batch_expires_at": (
                    batch["earliest_expires_at"].isoformat().replace("+00:00", "Z")
                    if batch.get("earliest_expires_at")
                    else ""
                ),
                "active_batch_cu": round(float(batch.get("active_batch_cu") or 0.0), 4),
                "suggestions": suggestions,
            }
        )
    return results


def _region_order(extra_regions: set[str]) -> list[str]:
    known = list(REGION_MAP.keys())
    order = [code for code in known if code in extra_regions or not extra_regions]
    for code in sorted(extra_regions):
        if code not in order:
            order.append(code)
    return order


def compute_region_hour_heatmap() -> dict[str, Any]:
    """Build a 24-hour × region hit-rate/attempt matrix and Top-5 time-region combos."""
    stats_rows = _region_stats_rows()
    data_regions = {
        str(row.get("region_code") or "").strip()
        for row in stats_rows
        if str(row.get("region_code") or "").strip()
    }
    regions = _region_order(data_regions)
    region_index = {code: idx for idx, code in enumerate(regions)}
    n_hours = 24
    n_regions = len(regions)
    attempts_cells = [[0 for _ in range(n_regions)] for _ in range(n_hours)]
    hits_cells = [[0 for _ in range(n_regions)] for _ in range(n_hours)]
    gpu_cells: dict[tuple[int, str], dict[str, dict[str, Any]]] = {}

    for row in stats_rows:
        region = str(row.get("region_code") or "").strip()
        if region not in region_index:
            continue
        try:
            hour = int(row.get("hour_utc"))
        except (TypeError, ValueError):
            continue
        hour = hour % 24 if hour < 0 or hour > 23 else hour
        attempts = max(0, int(row.get("attempts") or 0))
        hits = max(0, min(attempts, int(row.get("hits") or 0)))
        idx = region_index[region]
        attempts_cells[hour][idx] += attempts
        hits_cells[hour][idx] += hits
        tier = str(row.get("gpu_tier") or "未知")
        gpu_slot = gpu_cells.setdefault((hour, region), {}).setdefault(
            tier, {"gpu_tier": tier, "attempts": 0, "hits": 0, "rounds_weighted": 0.0}
        )
        gpu_slot["attempts"] += attempts
        gpu_slot["hits"] += hits
        gpu_slot["rounds_weighted"] += float(row.get("avg_rounds") or 0.0) * attempts

    matrix: list[list[float]] = []
    for hour in range(n_hours):
        row_rates: list[float] = []
        for idx in range(n_regions):
            attempts = attempts_cells[hour][idx]
            hits = hits_cells[hour][idx]
            row_rates.append(round(hits / attempts, 4) if attempts > 0 else 0.0)
        matrix.append(row_rates)

    rates_by_region = {
        region: [matrix[h][idx] for h in range(n_hours)]
        for region, idx in region_index.items()
    }
    attempts_by_region = {
        region: [attempts_cells[h][idx] for h in range(n_hours)]
        for region, idx in region_index.items()
    }
    hits_by_region = {
        region: [hits_cells[h][idx] for h in range(n_hours)]
        for region, idx in region_index.items()
    }

    cells: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    for hour in range(n_hours):
        for idx, region in enumerate(regions):
            attempts = attempts_cells[hour][idx]
            hits = hits_cells[hour][idx]
            rate = matrix[hour][idx]
            tiers = sorted(
                (gpu_cells.get((hour, region)) or {}).values(),
                key=lambda item: (
                    -(item["hits"] / item["attempts"] if item["attempts"] > 0 else 0.0),
                    -item["attempts"],
                    item["gpu_tier"],
                ),
            )
            gpu_breakdown = []
            best_tier = ""
            for tier_item in tiers:
                t_attempts = int(tier_item["attempts"])
                t_hits = int(tier_item["hits"])
                t_rate = round(t_hits / t_attempts, 4) if t_attempts > 0 else 0.0
                gpu_breakdown.append(
                    {
                        "gpu_tier": tier_item["gpu_tier"],
                        "attempts": t_attempts,
                        "hits": t_hits,
                        "hit_rate": t_rate,
                        "avg_rounds": round(
                            tier_item["rounds_weighted"] / t_attempts, 2
                        )
                        if t_attempts > 0
                        else 0.0,
                    }
                )
                if not best_tier and t_attempts > 0:
                    best_tier = str(tier_item["gpu_tier"])
            cell = {
                "hour": hour,
                "hour_utc": hour,
                "region": region,
                "region_code": region,
                "region_name": (REGION_MAP.get(region) or {}).get("name", region),
                "attempts": attempts,
                "samples": attempts,
                "hits": hits,
                "hit_rate": rate,
                "hit_rate_pct": round(rate * 100.0, 2),
                "hit_rate_ci_low": round(
                    max(0.0, rate - 1.96 * math.sqrt(max(rate * (1 - rate), 0.0) / attempts)), 4
                )
                if attempts > 0
                else 0.0,
                "gpu_tier": best_tier,
                "gpus": gpu_breakdown,
            }
            cells.append(cell)
            if attempts > 0:
                confidence = attempts / (attempts + 5.0)
                score = rate * confidence
                candidates.append(
                    {
                        "hour": hour,
                        "hour_utc": hour,
                        "region": region,
                        "region_code": region,
                        "region_name": cell["region_name"],
                        "gpu_tier": best_tier,
                        "gpu_tiers": [item["gpu_tier"] for item in gpu_breakdown],
                        "attempts": attempts,
                        "samples": attempts,
                        "hits": hits,
                        "hit_rate": rate,
                        "hit_rate_pct": cell["hit_rate_pct"],
                        "score": round(score, 4),
                    }
                )

    candidates.sort(
        key=lambda item: (
            -item["score"],
            -item["hit_rate"],
            -item["attempts"],
            item["hour"],
            item["region"],
        )
    )
    top5 = []
    for rank, item in enumerate(candidates[:5], start=1):
        top5.append({"rank": rank, **item})

    total_attempts = sum(sum(row) for row in attempts_cells)
    total_hits = sum(min(h, a) for h_row, a_row in zip(hits_cells, attempts_cells) for h, a in zip(h_row, a_row))
    return {
        "generated_at": utc_now_iso(),
        "hours": list(range(n_hours)),
        "hours_utc": list(range(n_hours)),
        "regions": regions,
        "region_names": {
            code: (REGION_MAP.get(code) or {}).get("name", code) for code in regions
        },
        "matrix": matrix,
        "heatmap": matrix,
        "hit_rate_matrix": matrix,
        "attempts_matrix": attempts_cells,
        "sample_matrix": attempts_cells,
        "samples": attempts_cells,
        "hits_matrix": hits_cells,
        "rates_by_region": rates_by_region,
        "attempts_by_region": attempts_by_region,
        "hits_by_region": hits_by_region,
        "cells": cells,
        "samples_count": total_attempts,
        "total_attempts": total_attempts,
        "total_hits": total_hits,
        "overall_hit_rate": round(total_hits / total_attempts, 4) if total_attempts > 0 else 0.0,
        "top5": top5,
        "recommendations": top5,
    }


def compute_health_matrix() -> dict[str, Any]:
    """Aggregate per-account health, the region-hour heatmap and a global summary."""
    now_iso = utc_now_iso()
    accounts = compute_accounts_health()
    heatmap = compute_region_hour_heatmap()

    risk_counts = {"healthy": 0, "warn": 0, "critical": 0}
    for account in accounts:
        risk = account.get("risk_level", "healthy")
        risk_counts[risk] = risk_counts.get(risk, 0) + 1
    avg_score = round(
        sum(int(a.get("health_score") or 0) for a in accounts) / len(accounts), 1
    ) if accounts else 0.0
    total_cu = round(sum(float(a.get("cu_balance") or 0.0) for a in accounts), 2)
    active_runtimes = sum(int(a.get("active_runtime_count") or 0) for a in accounts)
    cooldown_accounts = sum(1 for a in accounts if int(a.get("cooldown_remaining_sec") or 0) > 0)
    expiring_batches_7d = sum(
        1
        for a in accounts
        if a.get("earliest_batch_expiry_days") is not None
        and int(a["earliest_batch_expiry_days"]) <= 7
    )
    oauth_expiring_7d = sum(
        1 for a in accounts if 0 < int(a.get("oauth_days_remaining") or 0) <= 7
    )
    at_risk_alias = [
        str(a.get("alias") or "")
        for a in accounts
        if a.get("risk_level") in {"warn", "critical"}
    ]
    global_suggestions: list[str] = []
    if risk_counts["critical"] > 0:
        global_suggestions.append(f"有 {risk_counts['critical']} 个账号处于 critical 风险，请优先处理授权、冷却或余额问题。")
    elif risk_counts["warn"] > 0:
        global_suggestions.append(f"有 {risk_counts['warn']} 个账号处于 warn 状态，建议检查限流和失败记录。")
    else:
        global_suggestions.append("全部账号健康状态良好。")
    if cooldown_accounts > 0:
        global_suggestions.append(f"当前有 {cooldown_accounts} 个账号处于冷却中。")
    if expiring_batches_7d > 0:
        global_suggestions.append(f"有 {expiring_batches_7d} 个账号存在 7 天内到期的 CU 批次。")
    top_rec = (heatmap.get("top5") or [None])[0]
    if top_rec:
        global_suggestions.append(
            f"推荐出卡组合：UTC {top_rec['hour_utc']} 时段 / {top_rec['region_code']} 区域"
            f" / {top_rec.get('gpu_tier') or '任意显卡'}（命中率 {round(float(top_rec['hit_rate']) * 100, 1)}%）。"
        )

    summary = {
        "generated_at": now_iso,
        "total_accounts": len(accounts),
        "healthy_accounts": risk_counts["healthy"],
        "warn_accounts": risk_counts["warn"],
        "critical_accounts": risk_counts["critical"],
        "risk_counts": risk_counts,
        "average_health_score": avg_score,
        "total_cu_balance": total_cu,
        "active_runtime_count": active_runtimes,
        "cooldown_accounts": cooldown_accounts,
        "expiring_batches_7d": expiring_batches_7d,
        "oauth_expiring_7d": oauth_expiring_7d,
        "at_risk_accounts": at_risk_alias,
        "top_recommendation": top_rec,
        "suggestions": global_suggestions,
    }
    return {
        "generated_at": now_iso,
        "accounts": accounts,
        "heatmap": heatmap,
        "summary": summary,
        "global": summary,
        "risk_counts": risk_counts,
    }
