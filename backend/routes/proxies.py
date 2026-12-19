"""Proxy pool routes: subscriptions, node health pre-flight checks, circuit breaker control, and mihomo YAML export."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from ..database import db_cursor, rows_to_dicts
from ..proxy_kernel import proxy_kernel_manager
from ..proxy_manager import (
    generate_mihomo_config,
    get_region_summary,
    import_subscription_nodes,
    preflight_check_nodes,
    recover_half_open_circuits,
)

router = APIRouter(prefix="/api/proxies", tags=["proxies"])


class ImportSubscriptionRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    url: str = ""
    content: str = ""
    format: str = "clash"


class KernelDownloadRequest(BaseModel):
    proxy_url: str = ""


class PreflightRequest(BaseModel):
    node_ids: list[str] | None = None


@router.get("")
def list_proxies(country: str = "") -> dict[str, Any]:
    recover_half_open_circuits()
    with db_cursor() as cur:
        subs = rows_to_dicts(cur.execute("SELECT * FROM proxy_subscriptions ORDER BY id ASC").fetchall())
        if country:
            nodes = rows_to_dicts(
                cur.execute("SELECT * FROM proxy_nodes WHERE country_code = ? ORDER BY health_score DESC, latency_ms ASC", (country.upper(),)).fetchall()
            )
        else:
            nodes = rows_to_dicts(
                cur.execute("SELECT * FROM proxy_nodes ORDER BY country_code ASC, health_score DESC, latency_ms ASC").fetchall()
            )
    return {
        "subscriptions": subs,
        "nodes": nodes,
        "regions": get_region_summary(),
        "total_nodes": len(nodes),
        "healthy_nodes": sum(1 for n in nodes if n["status"] == "healthy" and n["circuit_state"] == "closed"),
        "open_circuits": sum(1 for n in nodes if n["circuit_state"] == "open"),
    }


@router.post("/subscriptions")
def add_subscription(req: ImportSubscriptionRequest) -> dict[str, Any]:
    try:
        res = import_subscription_nodes(req.name.strip(), req.url.strip(), req.content, req.format)
        return {"ok": True, **res}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/subscriptions/{sub_id}")
def delete_subscription(sub_id: str) -> dict[str, Any]:
    with db_cursor() as cur:
        cur.execute("DELETE FROM proxy_nodes WHERE subscription_id = ?", (sub_id,))
        cur.execute("DELETE FROM proxy_subscriptions WHERE id = ?", (sub_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="订阅不存在")
    return {"deleted": True, "subscription_id": sub_id}


@router.post("/preflight")
async def run_preflight(req: PreflightRequest) -> dict[str, Any]:
    return await preflight_check_nodes(req.node_ids)


@router.post("/reset-circuits")
def reset_all_circuits() -> dict[str, Any]:
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE proxy_nodes
            SET circuit_state = 'closed', circuit_opened_at = NULL, status = 'healthy',
                health_score = MAX(health_score, 80)
            WHERE circuit_state != 'closed'
            """
        )
        reset_count = cur.rowcount
    return {"reset_count": reset_count}


@router.get("/mihomo-config", response_class=PlainTextResponse)
def get_mihomo_config() -> str:
    return generate_mihomo_config()


@router.get("/kernel/status")
def get_proxy_kernel_status() -> dict[str, Any]:
    return proxy_kernel_manager.status()


@router.post("/kernel/start")
def start_proxy_kernel() -> dict[str, Any]:
    return proxy_kernel_manager.start()


@router.post("/kernel/stop")
def stop_proxy_kernel() -> dict[str, Any]:
    return proxy_kernel_manager.stop()


@router.post("/kernel/download")
async def download_proxy_kernel(req: KernelDownloadRequest | None = None) -> dict[str, Any]:
    proxy_url = (req.proxy_url if req else "") or ""
    return await asyncio.to_thread(proxy_kernel_manager.download_official_binary, proxy_url=proxy_url)
