"""Multi-region concurrent GPU sniper routes, SSE real-time event stream, history replay, and hit-rate heatmap."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..config import GPU_TIERS, REGIONS
from ..database import db_cursor, local_hm, new_id, rows_to_dicts, utc_now_iso
from ..proxy_manager import get_region_summary
from ..race_engine import race_engine

router = APIRouter(prefix="/api/race", tags=["race"])


class StartRaceRequest(BaseModel):
    gpu_priorities: list[str] = Field(default_factory=lambda: ["G4-Blackwell-96GB", "A100-40GB", "L4-24GB"])
    account_ids: list[str] = Field(default_factory=list)
    regions: list[str] = Field(default_factory=lambda: ["SE", "US", "JP", "SG", "DE", "NL"])
    poll_interval_sec: int = Field(5, ge=1, le=300)
    max_rounds: int = Field(0, ge=0, le=1000)
    fallback_mode: str = "timeout_downgrade"  # timeout_downgrade | hold_and_upgrade
    downgrade_after_rounds: int = Field(4, ge=1, le=50)
    sticky_geo: bool = True
    jitter_enabled: bool = True
    concurrency: int = Field(3, ge=1, le=8)
    use_proxy: bool = True
    high_ram: bool = True
    target_win_count: int = Field(1, ge=1, le=5)
    post_win_notebook_id: str = ""
    min_vram_gb: float = Field(0.0, ge=0.0, le=256.0)


class RacerPresetCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    description: str = ""
    gpu_priorities: list[str] = Field(default_factory=lambda: ["G4-Blackwell-96GB", "A100-40GB", "L4-24GB"])
    min_vram_gb: float = Field(0.0, ge=0.0, le=256.0)
    account_ids: list[str] = Field(default_factory=list)
    regions: list[str] = Field(default_factory=lambda: ["SE", "US", "JP", "SG", "DE", "NL"])
    poll_interval_sec: int = Field(5, ge=1, le=300)
    max_rounds: int = Field(0, ge=0, le=1000)
    fallback_mode: str = "timeout_downgrade"
    downgrade_after_rounds: int = Field(4, ge=1, le=50)
    sticky_geo: bool = True
    jitter_enabled: bool = True
    concurrency: int = Field(3, ge=1, le=8)
    use_proxy: bool = True
    high_ram: bool = True
    target_win_count: int = Field(1, ge=1, le=5)
    post_win_notebook_id: str = ""


def _compute_heatmap_and_recommendations() -> tuple[list[dict[str, Any]], list[str]]:
    with db_cursor() as cur:
        rows = rows_to_dicts(cur.execute("SELECT * FROM region_hit_stats").fetchall())

    agg: dict[str, dict[str, Any]] = {}
    for r in REGIONS:
        agg[r["code"]] = {
            "region_code": r["code"],
            "region_name": r["name"],
            "attempts": 0,
            "hits": 0,
            "hit_rate_pct": round(r["base_hit_rate"] * 100, 1),
            "avg_rounds": 0.0,
            "by_gpu": {},
        }
    for row in rows:
        cc = row["region_code"]
        if cc not in agg:
            continue
        item = agg[cc]
        item["attempts"] += int(row["attempts"])
        item["hits"] += int(row["hits"])
        gpu = row["gpu_tier"]
        gslot = item["by_gpu"].setdefault(gpu, {"attempts": 0, "hits": 0, "hit_rate_pct": 0.0})
        gslot["attempts"] += int(row["attempts"])
        gslot["hits"] += int(row["hits"])
        gslot["hit_rate_pct"] = round((gslot["hits"] / max(1, gslot["attempts"])) * 100, 1)

    heatmap = []
    for item in agg.values():
        if item["attempts"] > 0:
            item["hit_rate_pct"] = round((item["hits"] / item["attempts"]) * 100, 1)
        heatmap.append(item)

    heatmap.sort(key=lambda x: -x["hit_rate_pct"])
    recommended = [h["region_code"] for h in heatmap[:4]]
    return heatmap, recommended


@router.get("/state")
def get_race_state() -> dict[str, Any]:
    with db_cursor() as cur:
        tasks = rows_to_dicts(cur.execute("SELECT * FROM race_tasks ORDER BY started_at DESC LIMIT 20").fetchall())
        accounts = rows_to_dicts(cur.execute("SELECT id, alias, cu_balance, mode, preferred_region, status FROM accounts ORDER BY alias ASC").fetchall())
        notebooks = rows_to_dicts(cur.execute("SELECT id, name, filename FROM notebooks ORDER BY updated_at DESC").fetchall())
        for t in tasks:
            for col in ("gpu_priorities", "account_ids", "regions"):
                try:
                    t[col] = json.loads(t[col])
                except Exception:
                    t[col] = []

        active_id = race_engine.active_task_id
        latest_task_id = active_id or (tasks[0]["id"] if tasks else None)
        logs: list[dict[str, Any]] = []
        if latest_task_id:
            logs = rows_to_dicts(
                cur.execute("SELECT * FROM race_logs WHERE task_id = ? ORDER BY id ASC LIMIT 300", (latest_task_id,)).fetchall()
            )

        unacked_wins = [t for t in tasks if t["status"] == "won" and int(t.get("alert_acknowledged", 1)) == 0]
        presets = _load_presets(cur)

    heatmap, recommended_regions = _compute_heatmap_and_recommendations()
    return {
        "running": race_engine.is_running(),
        "active_task_id": race_engine.active_task_id,
        "gpu_tiers": GPU_TIERS,
        "regions": get_region_summary(),
        "accounts": accounts,
        "notebooks": notebooks,
        "tasks": tasks,
        "presets": presets,
        "unacknowledged_wins": unacked_wins,
        "latest_task_id": latest_task_id,
        "logs": logs,
        "heatmap": heatmap,
        "recommended_regions": recommended_regions,
    }


def _load_presets(cur: Any) -> list[dict[str, Any]]:
    rows = rows_to_dicts(cur.execute("SELECT * FROM racer_presets ORDER BY updated_at DESC, created_at DESC").fetchall())
    for p in rows:
        for col in ("gpu_priorities", "account_ids", "regions"):
            try:
                p[col] = json.loads(p[col])
            except Exception:
                p[col] = []
        p["sticky_geo"] = bool(p.get("sticky_geo", 1))
        p["jitter_enabled"] = bool(p.get("jitter_enabled", 1))
        p["use_proxy"] = bool(p.get("use_proxy", 1))
        p["high_ram"] = bool(p.get("high_ram", 1))
    return rows


@router.get("/presets")
def list_presets() -> dict[str, Any]:
    with db_cursor() as cur:
        return {"presets": _load_presets(cur)}


@router.post("/presets")
def create_preset(req: RacerPresetCreate) -> dict[str, Any]:
    name = req.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="预设名称不能为空")
    if not req.gpu_priorities:
        raise HTTPException(status_code=400, detail="请至少选择一个目标显卡档位")
    now_iso = utc_now_iso()
    preset_id = new_id("preset")
    with db_cursor() as cur:
        total = cur.execute("SELECT COUNT(1) FROM racer_presets").fetchone()[0]
        if total >= 50:
            raise HTTPException(status_code=400, detail="预设方案已达 50 套上限，请先清理旧预设")
        dup = cur.execute("SELECT id FROM racer_presets WHERE LOWER(name) = LOWER(?) LIMIT 1", (name,)).fetchone()
        if dup:
            raise HTTPException(status_code=409, detail=f"预设名称「{name}」已存在")
        cur.execute(
            """
            INSERT INTO racer_presets (
                id, name, description, gpu_priorities, min_vram_gb, account_ids, regions,
                poll_interval_sec, max_rounds, fallback_mode, downgrade_after_rounds,
                sticky_geo, jitter_enabled, concurrency, use_proxy, high_ram,
                target_win_count, post_win_notebook_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                preset_id,
                name,
                req.description.strip(),
                json.dumps(req.gpu_priorities),
                float(req.min_vram_gb),
                json.dumps(req.account_ids),
                json.dumps(req.regions),
                req.poll_interval_sec,
                req.max_rounds,
                req.fallback_mode,
                req.downgrade_after_rounds,
                1 if req.sticky_geo else 0,
                1 if req.jitter_enabled else 0,
                req.concurrency,
                1 if req.use_proxy else 0,
                1 if req.high_ram else 0,
                req.target_win_count,
                req.post_win_notebook_id.strip(),
                now_iso,
                now_iso,
            ),
        )
        presets = _load_presets(cur)
    created = next((p for p in presets if p["id"] == preset_id), None)
    return {"preset": created, "presets": presets}


@router.delete("/presets/{preset_id}")
def delete_preset(preset_id: str) -> dict[str, Any]:
    with db_cursor() as cur:
        cur.execute("DELETE FROM racer_presets WHERE id = ?", (preset_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="预设方案不存在")
        presets = _load_presets(cur)
    return {"deleted": True, "preset_id": preset_id, "presets": presets}


@router.post("/start")
async def start_race(req: StartRaceRequest) -> dict[str, Any]:
    try:
        return await race_engine.start_race(req.model_dump())
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/stop")
async def stop_race() -> dict[str, Any]:
    return await race_engine.stop_race()


@router.post("/tasks/{task_id}/acknowledge")
def acknowledge_win_alert(task_id: str) -> dict[str, Any]:
    """Mark a won race task as viewed by the user so the continuous alarm stops permanently."""
    with db_cursor() as cur:
        cur.execute("UPDATE race_tasks SET alert_acknowledged = 1 WHERE id = ?", (task_id,))
    return {"acknowledged": True, "task_id": task_id}


@router.post("/acknowledge-all")
def acknowledge_all_wins() -> dict[str, Any]:
    with db_cursor() as cur:
        cur.execute("UPDATE race_tasks SET alert_acknowledged = 1 WHERE status = 'won' AND alert_acknowledged = 0")
        cnt = cur.rowcount
    return {"acknowledged": cnt}


@router.get("/tasks/{task_id}/logs")
def get_task_logs(task_id: str) -> dict[str, Any]:
    with db_cursor() as cur:
        task = cur.execute("SELECT * FROM race_tasks WHERE id = ?", (task_id,)).fetchone()
        if not task:
            raise HTTPException(status_code=404, detail="竞速任务不存在")
        logs = rows_to_dicts(cur.execute("SELECT * FROM race_logs WHERE task_id = ? ORDER BY id ASC", (task_id,)).fetchall())
    return {"task_id": task_id, "logs": logs}


@router.delete("/tasks/{task_id}")
def delete_task(task_id: str) -> dict[str, Any]:
    if task_id == race_engine.active_task_id:
        raise HTTPException(status_code=400, detail="不能删除正在运行中的抢卡任务")
    with db_cursor() as cur:
        cur.execute("DELETE FROM race_logs WHERE task_id = ?", (task_id,))
        cur.execute("DELETE FROM race_tasks WHERE id = ?", (task_id,))
    return {"deleted": True, "task_id": task_id}


@router.delete("/tasks")
def clear_finished_tasks() -> dict[str, Any]:
    active_id = race_engine.active_task_id
    with db_cursor() as cur:
        if active_id:
            cur.execute("DELETE FROM race_logs WHERE task_id != ?", (active_id,))
            cur.execute("DELETE FROM race_tasks WHERE id != ?", (active_id,))
        else:
            cur.execute("DELETE FROM race_logs")
            cur.execute("DELETE FROM race_tasks")
    return {"cleared": True}


@router.get("/stream")
async def race_sse_stream() -> StreamingResponse:
    async def event_generator():
        q = race_engine.subscribe()
        try:
            hello = {
                "kind": "connected",
                "ts": local_hm(),
                "message": "已建立魔鬼colab辅助并发抢卡实时事件流",
                "running": race_engine.is_running(),
                "active_task_id": race_engine.active_task_id,
            }
            yield f"data: {json.dumps(hello, ensure_ascii=False)}\n\n"
            while True:
                try:
                    evt = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield f": heartbeat {local_hm()}\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            race_engine.unsubscribe(q)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
