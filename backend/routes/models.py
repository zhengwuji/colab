"""Model recipes, VRAM planner, deployed models, Arena, benchmarking, and OpenAI-compatible unified gateway."""

from __future__ import annotations

import asyncio
import secrets
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from ..database import db_cursor, new_id, rows_to_dicts, utc_now_iso
from ..model_gateway import (
    deploy_recipe_to_runtime,
    estimate_vram,
    handle_chat_completion,
    handle_video_generation,
    run_model_benchmark,
    undeploy_model,
)

router = APIRouter(tags=["models_and_gateway"])


class VramCalcRequest(BaseModel):
    params_b: float = Field(32.0, gt=0.1, le=1000)
    quantization: str = "FP8"
    context_k: int = Field(16, ge=1, le=256)
    batch_size: int = Field(1, ge=1, le=64)


class RecipeCreateRequest(BaseModel):
    name: str = Field(..., min_length=2)
    repo_id: str = Field(..., min_length=2)
    category: str = "chat"
    engine: str = "vLLM 高性能对话引擎"
    params_b: float = 14.0
    quantization: str = "FP8"
    min_vram_gb: float = 18.0
    recommended_gpu: str = "L4-24GB"
    default_port: int = 8000
    startup_script: str = "vllm serve $MODEL --port 8000"
    description: str = "自定义模型配方"
    supports_cohost: bool = True


class DeployRequest(BaseModel):
    recipe_id: str
    runtime_id: str
    allow_cohost: bool = True


class BenchmarkRequest(BaseModel):
    concurrency: int = Field(4, ge=1, le=32)
    prompt_tokens: int = Field(512, ge=32, le=32768)


class GatewayKeyCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    rate_limit_rpm: int = Field(60, ge=1, le=10000)
    monthly_quota_tokens: int = Field(10000000, ge=1000)


class ChatCompletionRequest(BaseModel):
    model: str | None = None
    messages: list[dict[str, Any]]
    temperature: float = 0.7


class VideoGenRequest(BaseModel):
    model: str | None = None
    prompt: str = Field(..., min_length=1)
    duration_sec: int = Field(5, ge=2, le=15)
    resolution: str = "1080p"


class ArenaRequest(BaseModel):
    prompt: str = Field(..., min_length=1)
    model_a: str | None = None
    model_b: str | None = None


@router.get("/api/recipes")
def list_recipes() -> dict[str, Any]:
    with db_cursor() as cur:
        recipes = rows_to_dicts(cur.execute("SELECT * FROM model_recipes ORDER BY deploy_count DESC, id ASC").fetchall())
    return {"recipes": recipes}


@router.post("/api/recipes")
def create_recipe(req: RecipeCreateRequest) -> dict[str, Any]:
    rec_id = new_id("rec")
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO model_recipes (
                id, name, repo_id, category, engine, params_b, quantization,
                min_vram_gb, recommended_gpu, default_port, startup_script, description,
                supports_cohost, benchmark_tps, benchmark_ttft_ms, deploy_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0)
            """,
            (
                rec_id,
                req.name.strip(),
                req.repo_id.strip(),
                req.category,
                req.engine,
                req.params_b,
                req.quantization,
                req.min_vram_gb,
                req.recommended_gpu,
                req.default_port,
                req.startup_script,
                req.description,
                1 if req.supports_cohost else 0,
            ),
        )
        row = dict(cur.execute("SELECT * FROM model_recipes WHERE id = ?", (rec_id,)).fetchone())
    return {"recipe": row}


@router.post("/api/recipes/vram-calc")
def api_vram_calc(req: VramCalcRequest) -> dict[str, Any]:
    return estimate_vram(req.params_b, req.quantization, req.context_k, req.batch_size)


@router.get("/api/models")
def list_models(include_stopped: bool = False) -> dict[str, Any]:
    with db_cursor() as cur:
        if include_stopped:
            models = rows_to_dicts(cur.execute("SELECT * FROM deployed_models ORDER BY deployed_at DESC").fetchall())
        else:
            models = rows_to_dicts(cur.execute("SELECT * FROM deployed_models WHERE status = 'running' ORDER BY deployed_at DESC").fetchall())
        keys = rows_to_dicts(cur.execute("SELECT * FROM gateway_keys ORDER BY created_at DESC").fetchall())
    return {"models": models, "gateway_keys": keys, "gateway_base_url": "http://127.0.0.1:8765/v1"}


@router.post("/api/models/deploy")
def api_deploy_model(req: DeployRequest) -> dict[str, Any]:
    try:
        return deploy_recipe_to_runtime(req.recipe_id, req.runtime_id, req.allow_cohost)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/models/{model_id}/stop")
def api_stop_model(model_id: str) -> dict[str, Any]:
    try:
        return undeploy_model(model_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/models/{model_id}/benchmark")
async def api_benchmark_model(model_id: str, req: BenchmarkRequest) -> dict[str, Any]:
    try:
        return await run_model_benchmark(model_id, req.concurrency, req.prompt_tokens)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/gateway/keys")
def list_gateway_keys() -> dict[str, Any]:
    with db_cursor() as cur:
        keys = rows_to_dicts(cur.execute("SELECT * FROM gateway_keys ORDER BY created_at DESC").fetchall())
    return {"keys": keys}


@router.post("/api/gateway/keys")
def create_gateway_key(req: GatewayKeyCreate) -> dict[str, Any]:
    key_id = new_id("key")
    api_key = "sk-devil-colab-" + secrets.token_hex(12)
    now_iso = utc_now_iso()
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO gateway_keys (id, name, api_key, rate_limit_rpm, monthly_quota_tokens, used_tokens, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, 0, 1, ?)
            """,
            (key_id, req.name.strip(), api_key, req.rate_limit_rpm, req.monthly_quota_tokens, now_iso),
        )
        row = dict(cur.execute("SELECT * FROM gateway_keys WHERE id = ?", (key_id,)).fetchone())
    return {"key": row}


@router.delete("/api/gateway/keys/{key_id}")
def delete_gateway_key(key_id: str) -> dict[str, Any]:
    with db_cursor() as cur:
        cur.execute("DELETE FROM gateway_keys WHERE id = ?", (key_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="API Key 不存在")
    return {"deleted": True, "key_id": key_id}


@router.post("/api/gateway/arena")
async def run_arena(req: ArenaRequest) -> dict[str, Any]:
    msgs = [{"role": "user", "content": req.prompt}]
    try:
        res_a, res_b = await asyncio.gather(
            handle_chat_completion(req.model_a, msgs, temperature=0.7),
            handle_chat_completion(req.model_b or req.model_a, msgs, temperature=0.85),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"prompt": req.prompt, "left": res_a, "right": res_b}


# --- Standard OpenAI-Compatible Unified Gateway Endpoints ---


@router.get("/v1/models")
def openai_list_models() -> dict[str, Any]:
    with db_cursor() as cur:
        rows = rows_to_dicts(cur.execute("SELECT * FROM deployed_models WHERE status = 'running'").fetchall())
    return {
        "object": "list",
        "data": [
            {
                "id": r["model_name"],
                "object": "model",
                "owned_by": f"devil-colab:{r['account_alias']}",
                "gpu_tier": r["gpu_tier"],
                "category": r["category"],
            }
            for r in rows
        ],
    }


@router.post("/v1/chat/completions")
async def openai_chat_completions(req: ChatCompletionRequest, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    api_key = None
    if authorization and authorization.lower().startswith("bearer "):
        api_key = authorization.split(" ", 1)[1].strip()
    try:
        return await handle_chat_completion(req.model, req.messages, req.temperature, api_key=api_key)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/v1/videos/generations")
async def openai_video_generations(req: VideoGenRequest) -> dict[str, Any]:
    try:
        return await handle_video_generation(req.model, req.prompt, req.duration_sec, req.resolution)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
