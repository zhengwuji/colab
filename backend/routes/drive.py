"""Google Drive manager REST routes."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from ..drive_manager import delete_drive_file, download_drive_file_to_local, list_account_drive_files

router = APIRouter(prefix="/api/drive", tags=["drive"])


class DriveDownloadRequest(BaseModel):
    account_id: str
    file_id: str
    filename: str = ""


@router.get("/files")
async def api_list_drive_files(account_id: str = Query(...), q: str = Query("")) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(list_account_drive_files, account_id, q)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/download")
async def api_download_drive_file(req: DriveDownloadRequest) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(download_drive_file_to_local, req.account_id, req.file_id, req.filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.delete("/files/{file_id}")
async def api_delete_drive_file(file_id: str, account_id: str = Query(...)) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(delete_drive_file, account_id, file_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
