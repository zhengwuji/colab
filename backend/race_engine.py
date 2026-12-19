"""Multi-region concurrent GPU race engine with SSE streaming, sticky geo, fallback strategies, and two-phase cancellation."""

from __future__ import annotations

import asyncio
import json
import random
from datetime import datetime, timezone
from typing import Any

from .colab_driver import (
    ProbeResult,
    check_allocation_rejection,
    format_probe_error_cn,
    probe_colab_gpu,
    release_with_guard,
)
from .config import GPU_TIER_MAP, REGION_MAP
from .database import db_cursor, get_setting, local_hm, new_id, rows_to_dicts, utc_now_iso
from .notifier import notify_race_won
from .proxy_manager import pick_best_node_for_region, record_node_success, trip_circuit
from .security import encrypt_secret


class RaceEngine:
    def __init__(self) -> None:
        self._active_task_id: str | None = None
        self._runner: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    @property
    def active_task_id(self) -> str | None:
        if self._runner and self._runner.done():
            self._active_task_id = None
        return self._active_task_id

    def is_running(self) -> bool:
        return self._runner is not None and not self._runner.done()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=300)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def _broadcast(self, event: dict[str, Any]) -> None:
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)

    def emit_log(
        self,
        task_id: str,
        message: str,
        *,
        round_num: int = 0,
        level: str = "info",
        event_type: str = "info",
        account_alias: str = "",
        country_code: str = "",
        country_name: str = "",
    ) -> dict[str, Any]:
        ts = local_hm()
        with db_cursor() as cur:
            cur.execute(
                """
                INSERT INTO race_logs (task_id, ts, round_num, level, event_type, account_alias, country_code, country_name, message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (task_id, ts, round_num, level, event_type, account_alias, country_code, country_name, message),
            )
            log_id = cur.lastrowid

        payload = {
            "kind": "log",
            "id": log_id,
            "task_id": task_id,
            "ts": ts,
            "round_num": round_num,
            "level": level,
            "event_type": event_type,
            "account_alias": account_alias,
            "country_code": country_code,
            "country_name": country_name,
            "message": message,
        }
        self._broadcast(payload)
        return payload

    def emit_status(self, task_id: str, status: str, extra: dict[str, Any] | None = None) -> None:
        evt = {"kind": "status", "task_id": task_id, "status": status, **(extra or {})}
        self._broadcast(evt)

    async def start_race(self, config: dict[str, Any]) -> dict[str, Any]:
        if self.is_running():
            raise RuntimeError("已有竞速抢卡任务正在运行，请先停止或等待本轮结束")

        gpu_priorities: list[str] = config.get("gpu_priorities") or ["G4-Blackwell-96GB", "A100-40GB", "L4-24GB"]
        account_ids: list[str] = config.get("account_ids") or []
        regions: list[str] = config.get("regions") or ["SE", "US", "JP"]
        poll_interval_sec: int = max(1, int(config.get("poll_interval_sec", 5)))
        max_rounds: int = max(0, int(config.get("max_rounds", 0)))
        fallback_mode: str = config.get("fallback_mode", "timeout_downgrade")
        downgrade_after_rounds: int = max(1, int(config.get("downgrade_after_rounds", 4)))
        sticky_geo: bool = bool(config.get("sticky_geo", True))
        jitter_enabled: bool = bool(config.get("jitter_enabled", True))
        concurrency: int = max(1, min(8, int(config.get("concurrency", 3))))

        use_proxy: bool = bool(config.get("use_proxy", True))
        high_ram: bool = bool(config.get("high_ram", True))
        target_win_count: int = max(1, min(5, int(config.get("target_win_count", 1))))
        post_win_notebook_id: str = str(config.get("post_win_notebook_id") or "").strip()
        min_vram_gb: float = max(0.0, float(config.get("min_vram_gb") or 0.0))

        with db_cursor() as cur:
            if account_ids:
                ph = ",".join(["?"] * len(account_ids))
                accounts = rows_to_dicts(
                    cur.execute(f"SELECT * FROM accounts WHERE id IN ({ph}) AND status = 'active'", account_ids).fetchall()
                )
            else:
                accounts = rows_to_dicts(
                    cur.execute("SELECT * FROM accounts WHERE status = 'active' ORDER BY cu_balance DESC").fetchall()
                )

        if not accounts:
            raise ValueError("没有可用的活跃算力账号，请先在「账号与算力池」授权至少一个 Google 账号")

        task_id = new_id("race")
        now_iso = utc_now_iso()
        with db_cursor() as cur:
            cur.execute(
                """
                INSERT INTO race_tasks (
                    id, title, status, gpu_priorities, account_ids, regions,
                    poll_interval_sec, max_rounds, current_round, fallback_mode,
                    downgrade_after_rounds, sticky_geo, jitter_enabled,
                    target_win_count, won_count, post_win_notebook_id, min_vram_gb, started_at
                ) VALUES (?, '多区域并发抢卡', 'running', ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    task_id,
                    json.dumps(gpu_priorities),
                    json.dumps([a["id"] for a in accounts]),
                    json.dumps(regions),
                    poll_interval_sec,
                    max_rounds,
                    fallback_mode,
                    downgrade_after_rounds,
                    1 if sticky_geo else 0,
                    1 if jitter_enabled else 0,
                    target_win_count,
                    post_win_notebook_id,
                    min_vram_gb,
                    now_iso,
                ),
            )

        self._active_task_id = task_id
        self._stop_event.clear()
        self._runner = asyncio.create_task(
            self._run_loop(
                task_id=task_id,
                gpu_priorities=gpu_priorities,
                accounts=accounts,
                regions=regions,
                poll_interval_sec=poll_interval_sec,
                max_rounds=max_rounds,
                fallback_mode=fallback_mode,
                downgrade_after_rounds=downgrade_after_rounds,
                sticky_geo=sticky_geo,
                jitter_enabled=jitter_enabled,
                concurrency=concurrency,
                use_proxy=use_proxy,
                high_ram=high_ram,
                target_win_count=target_win_count,
                post_win_notebook_id=post_win_notebook_id,
                min_vram_gb=min_vram_gb,
            )
        )
        return {"task_id": task_id, "status": "running"}

    async def stop_race(self) -> dict[str, Any]:
        if not self.is_running():
            return {"stopped": False, "message": "当前没有运行中的抢卡任务"}
        self._stop_event.set()
        if self._runner:
            try:
                await asyncio.wait_for(self._runner, timeout=5)
            except asyncio.TimeoutError:
                self._runner.cancel()
        return {"stopped": True, "task_id": self._active_task_id}

    def _choose_target_gpu(self, gpu_priorities: list[str], round_num: int, fallback_mode: str, downgrade_after_rounds: int) -> str:
        if len(gpu_priorities) == 1:
            return gpu_priorities[0]
        if fallback_mode == "timeout_downgrade":
            # Stay on #1 for first N rounds, then step down progressively
            idx = min(len(gpu_priorities) - 1, (round_num - 1) // downgrade_after_rounds)
            return gpu_priorities[idx]
        # hold_and_upgrade / round_robin: alternate prioritizing #1
        if round_num % 2 == 1:
            return gpu_priorities[0]
        return gpu_priorities[min(len(gpu_priorities) - 1, (round_num // 2) % len(gpu_priorities))]

    def _build_pairs(
        self,
        accounts: list[dict[str, Any]],
        regions: list[str],
        sticky_geo: bool,
        concurrency: int,
    ) -> list[tuple[dict[str, Any], str]]:
        pairs: list[tuple[dict[str, Any], str]] = []
        if sticky_geo:
            # Anti-impossible-travel: bind 1 distinct account per region whenever possible
            used_acc: set[str] = set()
            for reg in regions:
                chosen = None
                for a in accounts:
                    if a["id"] not in used_acc and a.get("preferred_region") == reg:
                        chosen = a
                        break
                if chosen is None:
                    for a in accounts:
                        if a["id"] not in used_acc:
                            chosen = a
                            break
                if chosen is not None:
                    used_acc.add(chosen["id"])
                    pairs.append((chosen, reg))
                if len(pairs) >= concurrency:
                    break
            # If regions > accounts and still slots left, reuse highest-CU account only when explicit
            if not pairs and accounts and regions:
                pairs.append((accounts[0], regions[0]))
        else:
            for idx, reg in enumerate(regions[:concurrency]):
                acc = accounts[idx % len(accounts)]
                pairs.append((acc, reg))
        return pairs

    async def _probe_with_failover(
        self,
        task_id: str,
        round_num: int,
        account: dict[str, Any],
        region_code: str,
        target_gpu: str,
        use_proxy: bool = True,
        high_ram: bool = True,
    ) -> tuple[dict[str, Any], str, str, ProbeResult]:
        region_name = REGION_MAP.get(region_code, {}).get("name", region_code)
        tried_nodes: set[str] = set()

        # If proxy mode is off OR no regional proxy nodes exist at all, fall back seamlessly to direct official OAuth channel!
        if not use_proxy or pick_best_node_for_region(region_code) is None:
            res = await probe_colab_gpu(account, target_gpu, region_code, None, round_num, high_ram=high_ram)
            if not res.ok:
                self.emit_log(
                    task_id,
                    f"直连探测（账号 {account['alias']} · {target_gpu} · {'高内存' if high_ram else '标准内存'}）：{format_probe_error_cn(res.error)}",
                    round_num=round_num,
                    level="warn",
                    event_type="probe_miss",
                    account_alias=account["alias"],
                    country_code=region_code,
                    country_name=region_name,
                )
            return account, region_code, target_gpu, res

        for attempt in range(2):
            node = pick_best_node_for_region(region_code, exclude_ids=tried_nodes)
            if not node:
                self.emit_log(
                    task_id,
                    f"区域 {region_code} {region_name} 暂无可用健康代理节点，跳过本路探测",
                    round_num=round_num,
                    level="error",
                    event_type="proxy_empty",
                    account_alias=account["alias"],
                    country_code=region_code,
                    country_name=region_name,
                )
                return account, region_code, target_gpu, ProbeResult(ok=False, proxy_failed=True, error="无可用健康代理节点")

            tried_nodes.add(node["id"])
            res = await probe_colab_gpu(account, target_gpu, region_code, node, round_num, high_ram=high_ram)

            if res.proxy_failed:
                trip_circuit(node["id"])
                with db_cursor() as cur:
                    cur.execute("UPDATE race_tasks SET proxy_failures = proxy_failures + 1 WHERE id = ?", (task_id,))
                backup = pick_best_node_for_region(region_code, exclude_ids=tried_nodes)
                if backup and attempt == 0:
                    self.emit_log(
                        task_id,
                        f"区域 {region_code} {region_name} 代理「{node['name']}」异常（{res.error}），已熔断并立即热切同国备胎「{backup['name']}」",
                        round_num=round_num,
                        level="warn",
                        event_type="proxy_failover",
                        account_alias=account["alias"],
                        country_code=region_code,
                        country_name=region_name,
                    )
                    continue
                self.emit_log(
                    task_id,
                    f"区域 {region_code} {region_name} 代理节点「{node['name']}」异常已任务内熔断：{res.error}",
                    round_num=round_num,
                    level="error",
                    event_type="proxy_circuit",
                    account_alias=account["alias"],
                    country_code=region_code,
                    country_name=region_name,
                )
                return account, region_code, target_gpu, res

            record_node_success(node["id"], res.latency_ms)
            return account, region_code, target_gpu, res

        return account, region_code, target_gpu, ProbeResult(ok=False, proxy_failed=True, error="热切备胎均失败")

    async def _run_loop(
        self,
        task_id: str,
        gpu_priorities: list[str],
        accounts: list[dict[str, Any]],
        regions: list[str],
        poll_interval_sec: int,
        max_rounds: int,
        fallback_mode: str,
        downgrade_after_rounds: int,
        sticky_geo: bool,
        jitter_enabled: bool,
        concurrency: int,
        use_proxy: bool = True,
        high_ram: bool = True,
        target_win_count: int = 1,
        post_win_notebook_id: str = "",
        min_vram_gb: float = 0.0,
    ) -> None:
        vram_note = f"，最低显存：≥{min_vram_gb:.0f}GB" if min_vram_gb > 0 else ""
        self.emit_log(
            task_id,
            f"已建立魔鬼colab辅助并发抢卡实时事件流（目标抢卡：{target_win_count} 张，内存规格：{'高内存 High-RAM' if high_ram else '标准内存'}{vram_note}，亲和防跨洲：{'开启' if sticky_geo else '关闭'}）",
            round_num=0,
            level="info",
            event_type="init",
        )
        self.emit_status(task_id, "running", {"current_round": 0})

        round_num = 0
        won_count = 0
        won_account_ids: set[str] = set()
        account_cooldown_until: dict[str, float] = {}

        try:
            while not self._stop_event.is_set():
                round_num += 1
                if max_rounds > 0 and round_num > max_rounds:
                    break

                now_ts = asyncio.get_running_loop().time()
                eligible_accounts = [
                    a
                    for a in accounts
                    if a["id"] not in won_account_ids and account_cooldown_until.get(a["id"], 0.0) <= now_ts
                ]
                if not eligible_accounts:
                    # If all remaining accounts are temporarily in cooldown, wait briefly or recycle if target > accounts
                    if len(won_account_ids) >= len(accounts):
                        eligible_accounts = list(accounts)
                    else:
                        self.emit_log(task_id, f"第 {round_num} 轮：剩余账号处于限流冷却中，等待 5 秒后自动轮换重试", round_num=round_num, level="warn", event_type="cooldown")
                        try:
                            await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
                        except asyncio.TimeoutError:
                            pass
                        continue

                target_gpu = self._choose_target_gpu(gpu_priorities, round_num, fallback_mode, downgrade_after_rounds)
                pairs = self._build_pairs(eligible_accounts, regions, sticky_geo, concurrency)
                pair_desc = " / ".join(
                    f"{acc['alias']}-{reg.lower()} {REGION_MAP.get(reg, {}).get('name', reg)}" for acc, reg in pairs
                )

                with db_cursor() as cur:
                    cur.execute(
                        "UPDATE race_tasks SET current_round = ?, total_probes = total_probes + ? WHERE id = ?",
                        (round_num, len(pairs), task_id),
                    )

                self.emit_log(
                    task_id,
                    f"第 {round_num} 轮：同时派发 {len(pairs)} 路并发探测协程（{pair_desc} -> {target_gpu}）",
                    round_num=round_num,
                    level="info",
                    event_type="dispatch",
                )
                self.emit_status(task_id, "running", {"current_round": round_num, "target_gpu": target_gpu})

                probe_tasks = [
                    asyncio.create_task(self._probe_with_failover(task_id, round_num, acc, reg, target_gpu, use_proxy=use_proxy, high_ram=high_ram))
                    for acc, reg in pairs
                ]

                winner: tuple[dict[str, Any], str, str, ProbeResult] | None = None
                pending = set(probe_tasks)
                extra_allocated: list[str] = []

                while pending:
                    done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                    for t in done:
                        if t.cancelled():
                            continue
                        acc, reg, gpu, res = t.result()
                        self._record_hit_stat(reg, gpu, res.ok, round_num)
                        if res.rate_limited:
                            account_cooldown_until[acc["id"]] = asyncio.get_running_loop().time() + 90.0
                            self.emit_log(
                                task_id,
                                f"账号「{acc['alias']}」触发 Colab 临时限流，已自动冷却 90 秒并无缝切至其他账号继续抢卡",
                                round_num=round_num,
                                level="warn",
                                event_type="account_cooldown",
                                account_alias=acc["alias"],
                                country_code=reg,
                            )
                        if res.ok:
                            rejection = check_allocation_rejection(gpu_priorities, min_vram_gb, res.allocated_gpu or gpu, res.allocated_vram_gb)
                            if rejection:
                                await release_with_guard(res.runtime_id, account_id=acc["id"])
                                self.emit_log(
                                    task_id,
                                    f"账号「{acc['alias']}」探测到 {res.allocated_gpu or gpu}，{rejection}",
                                    round_num=round_num,
                                    level="warn",
                                    event_type="hardware_rejected",
                                    account_alias=acc["alias"],
                                    country_code=reg,
                                    country_name=REGION_MAP.get(reg, {}).get("name", reg),
                                )
                                continue
                            if winner is None:
                                winner = (acc, reg, res.allocated_gpu or gpu, res)
                            else:
                                extra_allocated.append((res.runtime_id, acc["id"]))

                    if winner is not None and pending:
                        cancel_count = len(pending)
                        for pt in pending:
                            pt.cancel()
                        results = await asyncio.gather(*pending, return_exceptions=True)
                        for r in results:
                            if isinstance(r, tuple) and len(r) == 4 and r[3].ok:
                                extra_allocated.append((r[3].runtime_id, r[0]["id"]))
                        for redundant_rt, redundant_acc in extra_allocated:
                            await release_with_guard(redundant_rt, account_id=redundant_acc)
                        self.emit_log(
                            task_id,
                            f"已有达标显卡胜出，已执行两阶段安全取消 {cancel_count} 个在途并发探测协程"
                            + (f"（并回收 {len(extra_allocated)} 个同刻冗余实例）" if extra_allocated else "并校验无残留计费实例"),
                            round_num=round_num,
                            level="info",
                            event_type="cancel",
                        )
                        break

                if winner is not None:
                    acc, reg, gpu, res = winner
                    reg_name = REGION_MAP.get(reg, {}).get("name", reg)
                    tier = GPU_TIER_MAP.get(gpu, GPU_TIER_MAP["L4-24GB"])
                    rate_hr = float(tier["cu_per_hour_high_ram"] if high_ram else tier["cu_per_hour_standard"])
                    ram_tag = "高内存" if (high_ram or tier.get("fixed_high_ram")) else "标准内存"
                    source_lbl = f"竞速胜出 · {ram_tag}"
                    now_iso = utc_now_iso()
                    won_count += 1
                    won_account_ids.add(acc["id"])

                    enc_p_url = encrypt_secret(res.proxy_url) if res.proxy_url else ""
                    enc_p_tok = encrypt_secret(res.proxy_token) if res.proxy_token else ""

                    # Persist the won runtime with real encrypted proxy credentials & permanent keepalive (0)
                    with db_cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO runtimes (
                                id, account_id, account_alias, gpu_tier, vram_total_gb, vram_used_gb,
                                gpu_util_pct, region_code, region_name, cu_per_hour, status, source_label,
                                keepalive_count, last_heartbeat_at, idle_seconds, auto_shutdown_idle_min,
                                started_at, endpoint_url, encrypted_proxy_url, encrypted_proxy_token,
                                token_expires_at, high_ram, is_orphan
                            ) VALUES (?, ?, ?, ?, ?, 1.4, 3.0, ?, ?, ?, 'running', ?, 1, ?, 0, 0, ?, ?, ?, ?, ?, ?, 0)
                            """,
                            (
                                res.runtime_id,
                                acc["id"],
                                acc["alias"],
                                gpu,
                                res.allocated_vram_gb,
                                reg,
                                reg_name,
                                rate_hr,
                                source_lbl,
                                now_iso,
                                now_iso,
                                res.endpoint_url,
                                enc_p_url,
                                enc_p_tok,
                                res.token_expires_at,
                                1 if high_ram else 0,
                            ),
                        )
                        cur.execute(
                            """
                            INSERT OR IGNORE INTO workbench_files (runtime_id, path, size_bytes, content, is_dir, updated_at)
                            VALUES (?, '/workspace', 0, '', 1, ?),
                                   (?, '/workspace/init.sh', 120, '#!/usr/bin/env bash\nnvidia-smi\n', 0, ?)
                            """,
                            (res.runtime_id, now_iso, res.runtime_id, now_iso),
                        )
                        is_all_done = won_count >= target_win_count
                        cur.execute(
                            """
                            UPDATE race_tasks
                            SET status = ?,
                                won_count = ?,
                                winner_account_alias = ?,
                                winner_gpu = ?,
                                winner_vram_gb = ?,
                                winner_region_code = ?,
                                winner_region_name = ?,
                                winner_runtime_id = ?,
                                alert_acknowledged = 0,
                                finished_at = CASE WHEN ? THEN ? ELSE finished_at END
                            WHERE id = ?
                            """,
                            (
                                "won" if is_all_done else "running",
                                won_count,
                                acc["alias"],
                                gpu,
                                res.allocated_vram_gb,
                                reg,
                                reg_name,
                                res.runtime_id,
                                1 if is_all_done else 0,
                                now_iso,
                                task_id,
                            ),
                        )

                    self.emit_log(
                        task_id,
                        f"第 {round_num} 轮抢卡成功 ({won_count}/{target_win_count})！账号「{acc['alias']}」锁定 {gpu} ({res.allocated_vram_gb:.1f}GB · {ram_tag}，区域：{reg} {reg_name})",
                        round_num=round_num,
                        level="success",
                        event_type="won",
                        account_alias=acc["alias"],
                        country_code=reg,
                        country_name=reg_name,
                    )
                    self.emit_status(
                        task_id,
                        "won",
                        {
                            "current_round": round_num,
                            "won_count": won_count,
                            "target_win_count": target_win_count,
                            "winner_account_alias": acc["alias"],
                            "winner_gpu": gpu,
                            "winner_vram_gb": res.allocated_vram_gb,
                            "winner_region_code": reg,
                            "winner_region_name": reg_name,
                            "winner_runtime_id": res.runtime_id,
                        },
                    )

                    # Fire desktop notification + Webhook asynchronously
                    asyncio.create_task(notify_race_won(acc["alias"], gpu, res.allocated_vram_gb, reg, reg_name, high_ram))

                    # Auto-Post-Win Pipeline: automatically run configured .ipynb on this exact won runtime!
                    if post_win_notebook_id:
                        from .notebook_manager import notebook_runner

                        exec_m = "colab_kernel" if (res.proxy_url and res.proxy_token) else "dry_run"
                        self.emit_log(
                            task_id,
                            f"🚀 触发抢卡后自动连招：正在已抢算力卡 {res.runtime_id} 上自动预热剧本 {post_win_notebook_id}（模式：{exec_m}，持续保活不释放）",
                            round_num=round_num,
                            level="success",
                            event_type="post_win_notebook",
                        )
                        try:
                            await notebook_runner.start_run(
                                notebook_id=post_win_notebook_id,
                                cell_indices=[],
                                runtime_id=res.runtime_id,
                                exec_mode=exec_m,
                                account_id=acc["id"],
                                accelerator=tier.get("colab_accel", "T4"),
                                high_ram=high_ram,
                                auto_stop_runtime=False,
                            )
                        except Exception as nb_exc:
                            self.emit_log(task_id, f"自动连招启动提示：{nb_exc}", round_num=round_num, level="warn", event_type="post_win_warn")

                    if won_count >= target_win_count:
                        break

                # 等待下一轮：模拟模式保留轻量加速；真机模式严格尊重用户的轮询配置（仅做 >=1s 下限保护）。
                wait_sec = float(poll_interval_sec)
                if jitter_enabled:
                    wait_sec = round(wait_sec * random.uniform(0.8, 1.35), 2)
                driver_mode = get_setting("driver_mode", "real_cli").strip().lower()
                if driver_mode == "simulation":
                    effective_wait = min(wait_sec, 2.2)
                else:
                    effective_wait = max(wait_sec, 1.0)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=effective_wait)
                except asyncio.TimeoutError:
                    pass

        finally:
            if won_count == 0:
                final_status = "stopped" if self._stop_event.is_set() else "exhausted"
                with db_cursor() as cur:
                    cur.execute(
                        "UPDATE race_tasks SET status = ?, finished_at = ? WHERE id = ?",
                        (final_status, utc_now_iso(), task_id),
                    )
                self.emit_log(
                    task_id,
                    "竞速抢卡任务已手动中止" if final_status == "stopped" else f"已达到最大轮数 ({max_rounds})，本轮未命中目标显卡",
                    round_num=round_num,
                    level="warn",
                    event_type=final_status,
                )
                self.emit_status(task_id, final_status, {"current_round": round_num})
            elif won_count < target_win_count:
                with db_cursor() as cur:
                    cur.execute("UPDATE race_tasks SET status = 'won', finished_at = ? WHERE id = ?", (utc_now_iso(), task_id))
            self._active_task_id = None

    def _record_hit_stat(self, region_code: str, gpu_tier: str, hit: bool, round_num: int) -> None:
        hr = datetime.now(timezone.utc).hour
        with db_cursor() as cur:
            row = cur.execute(
                "SELECT id, attempts, hits, avg_rounds FROM region_hit_stats WHERE region_code = ? AND gpu_tier = ? AND hour_utc = ?",
                (region_code, gpu_tier, hr),
            ).fetchone()
            if row:
                new_att = row["attempts"] + 1
                new_hits = row["hits"] + (1 if hit else 0)
                new_avg = ((row["avg_rounds"] * row["hits"]) + round_num) / new_hits if (hit and new_hits > 0) else row["avg_rounds"]
                cur.execute(
                    "UPDATE region_hit_stats SET attempts = ?, hits = ?, avg_rounds = ? WHERE id = ?",
                    (new_att, new_hits, round(new_avg, 2), row["id"]),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO region_hit_stats (region_code, gpu_tier, hour_utc, attempts, hits, avg_rounds)
                    VALUES (?, ?, ?, 1, ?, ?)
                    """,
                    (region_code, gpu_tier, hr, 1 if hit else 0, float(round_num) if hit else 0.0),
                )


race_engine = RaceEngine()
