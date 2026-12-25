"""Notebook (.ipynb) import, #@param editing, Google Drive Colab launcher, and cell execution routes."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from ..database import db_cursor, local_hm, rows_to_dicts
from ..notebook_manager import (
    ParamValueError,
    _resolve_stored_notebook_path,
    export_notebook_to_recipe,
    load_notebook_detail,
    notebook_runner,
    save_imported_notebook,
    update_notebook_params,
    upload_notebook_to_google_drive,
)

router = APIRouter(prefix="/api/notebooks", tags=["notebooks"])


class LocalImportRequest(BaseModel):
    file_path: str = Field(..., min_length=3)
    custom_name: str = ""


class ParamUpdateItem(BaseModel):
    cell_index: int
    name: str
    value: Any


class UpdateParamsRequest(BaseModel):
    updates: list[ParamUpdateItem]


class DriveUploadRequest(BaseModel):
    account_id: str


class RunCellsRequest(BaseModel):
    cell_indices: list[int] = Field(default_factory=list)
    runtime_id: str = ""
    exec_mode: str = "dry_run"  # colab_kernel | local_python | dry_run
    account_id: str = ""
    accelerator: str = "T4"
    high_ram: bool = True
    auto_stop_runtime: bool = False


@router.get("")
def list_notebooks() -> dict[str, Any]:
    with db_cursor() as cur:
        items = rows_to_dicts(cur.execute("SELECT * FROM notebooks ORDER BY updated_at DESC").fetchall())
    return {"notebooks": items, "running": notebook_runner.is_running()}


@router.post("/import-upload")
async def import_upload(
    file: UploadFile = File(...),
    custom_name: str = Form(""),
) -> dict[str, Any]:
    fname = file.filename or "uploaded.ipynb"
    if not fname.lower().endswith(".ipynb"):
        raise HTTPException(status_code=400, detail="仅支持导入 .ipynb 格式的 Jupyter / Colab Notebook 文件")
    raw = await file.read()
    if len(raw) == 0:
        raise HTTPException(status_code=400, detail="上传文件为空")
    try:
        nb = save_imported_notebook(raw, filename=fname, custom_name=custom_name)
        return {"notebook": nb}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"解析 .ipynb 失败：{exc}") from exc


@router.post("/import-path")
def import_local_path(req: LocalImportRequest) -> dict[str, Any]:
    p = Path(req.file_path.strip().strip('"').strip("'"))
    if not p.exists() or not p.is_file():
        raise HTTPException(status_code=404, detail=f"本地文件不存在：{p}")
    if p.suffix.lower() != ".ipynb":
        raise HTTPException(status_code=400, detail="仅支持导入 .ipynb 后缀文件")
    try:
        raw = p.read_bytes()
        nb = save_imported_notebook(raw, filename=p.name, source_path=str(p), custom_name=req.custom_name)
        return {"notebook": nb}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"导入解析失败：{exc}") from exc


@router.get("/{notebook_id}")
def get_notebook(notebook_id: str) -> dict[str, Any]:
    try:
        return {"notebook": load_notebook_detail(notebook_id)}
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/{notebook_id}/params")
def patch_params(notebook_id: str, req: UpdateParamsRequest) -> dict[str, Any]:
    try:
        detail = update_notebook_params(notebook_id, [u.model_dump() for u in req.updates])
        return {"notebook": detail, "changed_count": detail.get("changed_count", 0)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ParamValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"保存参数失败：{exc}") from exc


@router.post("/{notebook_id}/upload-drive")
async def api_upload_drive(notebook_id: str, req: DriveUploadRequest) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(upload_notebook_to_google_drive, notebook_id, req.account_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/{notebook_id}/to-recipe")
def api_to_recipe(notebook_id: str) -> dict[str, Any]:
    try:
        return export_notebook_to_recipe(notebook_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{notebook_id}/download")
def download_notebook(notebook_id: str) -> FileResponse:
    with db_cursor() as cur:
        row = cur.execute("SELECT filename, stored_path FROM notebooks WHERE id = ?", (notebook_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Notebook 不存在")
    fp = _resolve_stored_notebook_path(row["stored_path"], notebook_id)
    if not fp.exists():
        raise HTTPException(status_code=404, detail="Notebook 文件不存在")
    return FileResponse(str(fp), filename=row["filename"], media_type="application/x-ipynb+json")


@router.delete("/{notebook_id}")
def delete_notebook(notebook_id: str) -> dict[str, Any]:
    with db_cursor() as cur:
        row = cur.execute("SELECT stored_path FROM notebooks WHERE id = ?", (notebook_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Notebook 不存在")
        stored = _resolve_stored_notebook_path(row["stored_path"], notebook_id)
        cur.execute("DELETE FROM notebook_runs WHERE notebook_id = ?", (notebook_id,))
        cur.execute("DELETE FROM notebooks WHERE id = ?", (notebook_id,))
    try:
        if stored.exists():
            stored.unlink()
    except OSError:
        pass
    return {"deleted": True, "notebook_id": notebook_id}


@router.get("/{notebook_id}/run-state")
def get_notebook_run_state(notebook_id: str) -> dict[str, Any]:
    return notebook_runner.get_live_state(notebook_id)


@router.post("/{notebook_id}/run")
async def run_notebook_cells(notebook_id: str, req: RunCellsRequest) -> dict[str, Any]:
    try:
        return await notebook_runner.start_run(
            notebook_id=notebook_id,
            cell_indices=req.cell_indices,
            runtime_id=req.runtime_id,
            exec_mode=req.exec_mode,
            account_id=req.account_id,
            accelerator=req.accelerator,
            high_ram=req.high_ram,
            auto_stop_runtime=req.auto_stop_runtime,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/run/stop")
async def stop_notebook_run() -> dict[str, Any]:
    return await notebook_runner.stop_run()


@router.get("/run/stream")
async def notebook_run_stream() -> StreamingResponse:
    async def gen():
        q = notebook_runner.subscribe()
        try:
            yield f"data: {json.dumps({'kind': 'connected', 'ts': local_hm(), 'running': notebook_runner.is_running()}, ensure_ascii=False)}\n\n"
            for old in notebook_runner._recent_logs:
                yield f"data: {json.dumps(old, ensure_ascii=False)}\n\n"
            while True:
                try:
                    evt = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield f": hb {local_hm()}\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            notebook_runner.unsubscribe(q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )
