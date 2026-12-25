"""REST endpoints for notebook presets/queues, environment snapshots and account health.

The router is self-contained and can be included by ``backend.main`` without touching
the existing notebook, runtime or account route modules.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import account_health, env_snapshot, notebook_presets
from ..notebook_manager import ParamValueError

router = APIRouter(prefix="/api", tags=["extras"])


class PresetSaveRequest(BaseModel):
    name: str = ""
    description: str = ""
    params: Any = None
    preset_id: str | None = None


class PresetApplyRequest(BaseModel):
    expected_revision: str | None = None


class QueueItemRequest(BaseModel):
    notebook_id: str = ""
    preset_id: str | None = None
    cell_indices: list[int] | None = None
    name: str | None = None


class QueueCreateRequest(BaseModel):
    runtime_id: str = ""
    items: list[QueueItemRequest] = Field(default_factory=list)
    auto_zip_outputs: bool = True
    notify_on_step: bool = True
    plan_revision: str | None = None


class SnapshotCreateRequest(BaseModel):
    name: str = ""
    include_paths: list[str] | None = None


class SnapshotRestoreRequest(BaseModel):
    target_runtime_id: str = ""


def _error_message(exc: Exception, fallback: str) -> str:
    if exc.args:
        first = exc.args[0]
        text = str(first).strip()
        if text:
            return text
    return fallback


def _raise_http(exc: Exception, fallback: str = "操作失败") -> None:
    """Translate module exceptions into Chinese REST errors (404/400/502)."""
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, (KeyError, FileNotFoundError)):
        raise HTTPException(status_code=404, detail=_error_message(exc, fallback)) from exc
    if isinstance(exc, notebook_presets.RevisionConflictError):
        raise HTTPException(status_code=409, detail=_error_message(exc, fallback)) from exc
    if isinstance(exc, ParamValueError):
        raise HTTPException(status_code=422, detail=_error_message(exc, fallback)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=_error_message(exc, fallback)) from exc
    raise HTTPException(status_code=502, detail=f"{fallback}：{_error_message(exc, '服务处理失败')}") from exc


@router.get("/notebooks/{notebook_id}/presets")
def get_notebook_presets(notebook_id: str) -> dict[str, Any]:
    try:
        presets = notebook_presets.list_presets(notebook_id)
    except Exception as exc:
        _raise_http(exc, "读取参数预设失败")
    return {"notebook_id": notebook_id, "presets": presets, "total": len(presets)}


@router.post("/notebooks/{notebook_id}/presets")
def create_notebook_preset(notebook_id: str, payload: PresetSaveRequest) -> dict[str, Any]:
    try:
        preset = notebook_presets.save_preset(
            notebook_id,
            payload.name,
            payload.params,
            description=payload.description,
            preset_id=payload.preset_id or None,
        )
    except Exception as exc:
        _raise_http(exc, "保存参数预设失败")
    return {**preset, "preset": preset}


@router.post("/notebooks/{notebook_id}/presets/{preset_id}/preview")
def preview_notebook_preset(notebook_id: str, preset_id: str) -> dict[str, Any]:
    try:
        return notebook_presets.preview_preset_application(notebook_id, preset_id)
    except Exception as exc:
        _raise_http(exc, "预览参数预设差异失败")


@router.post("/notebooks/{notebook_id}/presets/{preset_id}/apply")
def apply_notebook_preset(
    notebook_id: str,
    preset_id: str,
    payload: PresetApplyRequest | None = Body(default=None),
) -> dict[str, Any]:
    try:
        expected_revision = payload.expected_revision if payload else None
        result = notebook_presets.apply_preset_to_notebook(
            notebook_id,
            preset_id,
            expected_revision=expected_revision,
        )
    except Exception as exc:
        _raise_http(exc, "应用参数预设失败")
    return {**result, "notebook": result}


@router.delete("/notebooks/presets/{preset_id}")
def delete_notebook_preset(preset_id: str) -> dict[str, Any]:
    try:
        result = notebook_presets.delete_preset(preset_id)
    except Exception as exc:
        _raise_http(exc, "删除参数预设失败")
    return result


@router.get("/notebooks/queue")
def get_notebook_queue() -> dict[str, Any]:
    try:
        state = notebook_queue_runner_state()
    except Exception as exc:
        _raise_http(exc, "读取 Notebook 队列失败")
    return {**state, "queue": state}


def notebook_queue_runner_state() -> dict[str, Any]:
    """Indirection keeps the route function easy to override in local tests."""
    return notebook_presets.notebook_queue_runner.get_queue_state()


@router.post("/notebooks/queue/preflight")
def preflight_notebook_queue_job(payload: QueueCreateRequest) -> dict[str, Any]:
    try:
        items = [item.model_dump() for item in payload.items]
        return notebook_presets.notebook_queue_runner.preflight_queue(
            payload.runtime_id,
            items,
            auto_zip_outputs=payload.auto_zip_outputs,
            notify_on_step=payload.notify_on_step,
        )
    except Exception as exc:
        _raise_http(exc, "队列运行前检查失败")


@router.get("/notebooks/queue/{job_id}/report")
def get_notebook_queue_job_report(job_id: str) -> dict[str, Any]:
    try:
        return notebook_presets.build_queue_job_report(job_id)
    except Exception as exc:
        _raise_http(exc, "生成排障报告失败")


@router.post("/notebooks/queue")
def create_notebook_queue_job(payload: QueueCreateRequest) -> dict[str, Any]:
    try:
        items = [item.model_dump() for item in payload.items]
        job = notebook_presets.notebook_queue_runner.enqueue_job(
            payload.runtime_id,
            items,
            auto_zip_outputs=payload.auto_zip_outputs,
            notify_on_step=payload.notify_on_step,
            plan_revision=payload.plan_revision,
        )
    except Exception as exc:
        _raise_http(exc, "创建 Notebook 队列任务失败")
    return {**job, "job": job}


@router.post("/notebooks/queue/stop")
def stop_notebook_queue_job() -> dict[str, Any]:
    try:
        result = notebook_presets.notebook_queue_runner.stop_active_job()
    except Exception as exc:
        _raise_http(exc, "停止当前队列任务失败")
    return result


@router.delete("/notebooks/queue/{job_id}")
def delete_notebook_queue_job(job_id: str) -> dict[str, Any]:
    try:
        result = notebook_presets.notebook_queue_runner.delete_job(job_id)
    except Exception as exc:
        _raise_http(exc, "删除队列任务失败")
    return result


@router.get("/env-snapshots")
def get_env_snapshots() -> dict[str, Any]:
    try:
        snapshots = env_snapshot.list_env_snapshots()
    except Exception as exc:
        _raise_http(exc, "读取环境快照列表失败")
    return {"snapshots": snapshots, "total": len(snapshots)}


@router.post("/runtimes/{runtime_id}/env-snapshots")
def create_runtime_env_snapshot(runtime_id: str, payload: SnapshotCreateRequest) -> dict[str, Any]:
    try:
        snapshot = env_snapshot.create_env_snapshot(
            runtime_id,
            payload.name,
            include_paths=payload.include_paths,
        )
    except Exception as exc:
        _raise_http(exc, "创建环境快照失败")
    return {**snapshot, "snapshot": snapshot}


@router.post("/env-snapshots/{snapshot_id}/restore")
def restore_runtime_env_snapshot(snapshot_id: str, payload: SnapshotRestoreRequest) -> dict[str, Any]:
    try:
        result = env_snapshot.restore_env_snapshot(snapshot_id, payload.target_runtime_id)
    except Exception as exc:
        _raise_http(exc, "恢复环境快照失败")
    return result


@router.get("/env-snapshots/{snapshot_id}/download")
def download_env_snapshot(snapshot_id: str) -> FileResponse:
    try:
        path = env_snapshot.get_env_snapshot_path(snapshot_id)
    except Exception as exc:
        _raise_http(exc, "下载环境快照失败")
    return FileResponse(
        path=str(path),
        media_type="application/zip",
        filename=path.name,
    )


@router.delete("/env-snapshots/{snapshot_id}")
def delete_runtime_env_snapshot(snapshot_id: str) -> dict[str, Any]:
    try:
        result = env_snapshot.delete_env_snapshot(snapshot_id)
    except Exception as exc:
        _raise_http(exc, "删除环境快照失败")
    return result


@router.get("/accounts/health-matrix")
def get_accounts_health_matrix() -> dict[str, Any]:
    try:
        return account_health.compute_health_matrix()
    except Exception as exc:
        _raise_http(exc, "计算账号健康矩阵失败")
