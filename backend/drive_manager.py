"""Google Drive manager for browsing authorized accounts' Drive files/outputs, local downloads, and cache cleanup."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .colab_driver import build_authorized_session
from .config import DOWNLOADS_DIR
from .database import get_setting


def _resolve_quota_project(session: Any) -> str:
    """Return user-configured GCP quota project ID, or auto-discover the first ACTIVE GCP project if available."""
    configured = get_setting("drive_quota_project", "").strip()
    if configured:
        return configured
    try:
        r = session.get("https://cloudresourcemanager.googleapis.com/v1/projects", params={"pageSize": 10}, timeout=8)
        if r.ok:
            for p in r.json().get("projects", []):
                if p.get("lifecycleState") == "ACTIVE" and p.get("projectId"):
                    return str(p["projectId"])
    except Exception:
        pass
    return ""


def _drive_headers(session: Any) -> tuple[dict[str, str], str]:
    proj = _resolve_quota_project(session)
    headers: dict[str, str] = {}
    if proj:
        headers["X-Goog-User-Project"] = proj
    return headers, proj


def _scan_local_downloads() -> list[dict[str, Any]]:
    local_downloads: list[dict[str, Any]] = []
    if DOWNLOADS_DIR.exists():
        for lp in sorted(DOWNLOADS_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)[:30]:
            if lp.is_file():
                local_downloads.append({"name": lp.name, "size_bytes": lp.stat().st_size, "path": str(lp)})
    return local_downloads


def list_account_drive_files(account_id: str, query: str = "", page_size: int = 40) -> dict[str, Any]:
    built = build_authorized_session(account_id)
    if not built:
        raise ValueError("该账号尚未完成 Google OAuth 授权，请先在「账号与算力池」一键授权")
    acc, _, session = built
    headers, quota_project = _drive_headers(session)
    local_downloads = _scan_local_downloads()

    # 1. Storage quota
    quota = {"usage_gb": 0.0, "limit_gb": 0.0, "usage_pct": 0.0}
    try:
        about_resp = session.get(
            "https://www.googleapis.com/drive/v3/about",
            params={"fields": "storageQuota"},
            headers=headers,
            timeout=12,
        )
        if about_resp.ok:
            sq = about_resp.json().get("storageQuota", {})
            usage = int(sq.get("usage") or 0)
            limit = int(sq.get("limit") or 0)
            quota = {
                "usage_gb": round(usage / (1024**3), 2),
                "limit_gb": round(limit / (1024**3), 2),
                "usage_pct": round((usage / limit) * 100, 1) if limit > 0 else 0.0,
            }
    except Exception:
        pass

    # 2. Files list (all files accessible under drive.file / Drive API)
    q_parts = ["trashed = false"]
    if query.strip():
        safe_q = query.strip().replace("'", "\\'")
        q_parts.append(f"name contains '{safe_q}'")
    params = {
        "q": " and ".join(q_parts),
        "pageSize": min(100, max(5, page_size)),
        "orderBy": "modifiedTime desc",
        "fields": "files(id,name,mimeType,size,modifiedTime,webViewLink)",
    }
    resp = session.get("https://www.googleapis.com/drive/v3/files", params=params, headers=headers, timeout=15)

    if not resp.ok:
        err_txt = resp.text[:400]
        if resp.status_code == 403 and (
            "quota project" in err_txt.lower()
            or "user_project" in err_txt.lower()
            or "service_disabled" in err_txt.lower()
            or "accessnotconfigured" in err_txt.lower()
            or "has not been used in project" in err_txt.lower()
        ):
            notice = (
                "当前使用的是官方 Google Colab CLI 通用 OAuth 凭据，Google 要求直连 Drive REST API 时指定一个免费的 GCP 配额项目 ID（启用 Google Drive API）。"
                "你可以在下方填写任意已开启 Drive API 的免费 GCP 项目 ID 并保存即可实时列举/下载；"
                "或者直接点击右上角「打开 Google Drive 网页版」，或在运行中的 Colab 算力卡内通过 /content/drive/MyDrive 直接读写。"
            )
            return {
                "account_id": acc["id"],
                "account_alias": acc["alias"],
                "account_email": acc["email"],
                "drive_api_status": "quota_project_required",
                "drive_api_notice": notice,
                "quota_project_id": quota_project,
                "quota": quota,
                "files": [],
                "downloads_dir": str(DOWNLOADS_DIR),
                "local_downloads": local_downloads,
            }
        return {
            "account_id": acc["id"],
            "account_alias": acc["alias"],
            "account_email": acc["email"],
            "drive_api_status": "error",
            "drive_api_notice": f"读取 Google Drive 返回 HTTP {resp.status_code}，请确认该账号已完成最新 OAuth 授权且网络可达。",
            "quota_project_id": quota_project,
            "quota": quota,
            "files": [],
            "downloads_dir": str(DOWNLOADS_DIR),
            "local_downloads": local_downloads,
        }

    raw_files = resp.json().get("files", [])
    files = []
    for f in raw_files:
        sz = int(f.get("size") or 0)
        mt = str(f.get("mimeType") or "")
        kind = (
            "folder"
            if mt == "application/vnd.google-apps.folder"
            else (
                "notebook"
                if ("colab" in mt or str(f.get("name", "")).endswith(".ipynb"))
                else ("media" if mt.startswith(("image/", "video/")) else "file")
            )
        )
        files.append(
            {
                "id": f["id"],
                "name": f.get("name", ""),
                "mime_type": mt,
                "kind": kind,
                "size_bytes": sz,
                "modified_time": f.get("modifiedTime", ""),
                "web_view_link": f.get("webViewLink", ""),
                "colab_url": f"https://colab.research.google.com/drive/{f['id']}" if kind == "notebook" else "",
            }
        )

    return {
        "account_id": acc["id"],
        "account_alias": acc["alias"],
        "account_email": acc["email"],
        "drive_api_status": "ok",
        "drive_api_notice": "",
        "quota_project_id": quota_project,
        "quota": quota,
        "files": files,
        "downloads_dir": str(DOWNLOADS_DIR),
        "local_downloads": local_downloads,
    }


def download_drive_file_to_local(account_id: str, file_id: str, filename: str = "") -> dict[str, Any]:
    built = build_authorized_session(account_id)
    if not built:
        raise ValueError("该账号尚未完成 Google OAuth 授权")
    _, _, session = built
    headers, _ = _drive_headers(session)

    if not filename:
        meta = session.get(
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={"fields": "name"},
            headers=headers,
            timeout=10,
        )
        if meta.ok:
            filename = meta.json().get("name") or f"{file_id}.bin"
        else:
            filename = f"{file_id}.bin"

    safe_name = Path(filename).name
    DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = DOWNLOADS_DIR / safe_name

    resp = session.get(
        f"https://www.googleapis.com/drive/v3/files/{file_id}",
        params={"alt": "media"},
        headers=headers,
        timeout=120,
    )
    if not resp.ok:
        raise RuntimeError(f"下载失败（HTTP {resp.status_code}）：{resp.text[:200]}")

    out_path.write_bytes(resp.content)
    return {
        "downloaded": True,
        "filename": safe_name,
        "saved_path": str(out_path),
        "size_bytes": len(resp.content),
    }


def delete_drive_file(account_id: str, file_id: str) -> dict[str, Any]:
    built = build_authorized_session(account_id)
    if not built:
        raise ValueError("该账号尚未完成 Google OAuth 授权")
    _, _, session = built
    headers, _ = _drive_headers(session)

    resp = session.delete(f"https://www.googleapis.com/drive/v3/files/{file_id}", headers=headers, timeout=15)
    if resp.status_code not in (200, 204):
        raise RuntimeError(f"删除失败（HTTP {resp.status_code}）：{resp.text[:200]}")
    return {"deleted": True, "file_id": file_id}
