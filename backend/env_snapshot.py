"""Local notebook environment snapshots for real Colab runtimes and offline demo cards.

Snapshots are ZIP archives stored under ``DATA_DIR/env_snapshots``.  Real Colab snapshots
collect ComfyUI workflows, a custom-node directory manifest, key pip packages and custom
environment-variable names (never values).  Offline demo snapshots package the runtime's
``workbench_files`` so the complete create/list/restore/delete flow is testable locally.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import posixpath
import shlex
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from .colab_driver import exec_python_on_real_colab_runtime_sync
from .config import DATA_DIR
from .database import db_cursor, new_id, rows_to_dicts, utc_now_iso

ENV_SNAPSHOTS_DIR = DATA_DIR / "env_snapshots"
_TABLE = "env_snapshots"
MAX_SNAPSHOT_FILES = 200
MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024


def ensure_tables() -> None:
    """Create the module-owned snapshot table and local storage directory."""
    ENV_SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    with db_cursor() as cur:
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS env_snapshots (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                source_runtime_id TEXT NOT NULL,
                account_alias TEXT NOT NULL DEFAULT '',
                gpu_tier TEXT NOT NULL DEFAULT '',
                snapshot_type TEXT NOT NULL DEFAULT 'offline_demo',
                file_path TEXT NOT NULL,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                summary_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_env_snapshots_created
                ON env_snapshots(created_at DESC);
            """
        )


def _json_loads(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return default


def _is_real_runtime(rt: dict[str, Any]) -> bool:
    return bool(
        str(rt.get("id") or "")
        and rt.get("encrypted_proxy_url")
        and rt.get("encrypted_proxy_token")
    )


def _normalize_include_paths(include_paths: Any) -> list[str]:
    if include_paths is None:
        return []
    if isinstance(include_paths, str):
        raw_paths = [include_paths]
    elif isinstance(include_paths, (list, tuple)):
        raw_paths = list(include_paths)
    else:
        raise ValueError("include_paths 必须是路径字符串列表")

    cleaned: list[str] = []
    for raw in raw_paths[:50]:
        if not isinstance(raw, str):
            raise ValueError("include_paths 只能包含字符串路径")
        value = raw.strip().replace("\\", "/")
        if not value:
            continue
        if not value.startswith("/"):
            raise ValueError(f"include_paths 必须使用绝对路径：{raw}")
        normalized = posixpath.normpath(value)
        if normalized == "/":
            raise ValueError("不允许将根目录 / 作为快照范围")
        if normalized not in cleaned:
            cleaned.append(normalized)
    return cleaned


def _path_matches(path: str, prefixes: list[str]) -> bool:
    norm = posixpath.normpath(str(path).replace("\\", "/"))
    for prefix in prefixes:
        p = posixpath.normpath(prefix)
        if norm == p or norm.startswith(p.rstrip("/") + "/"):
            return True
    return False


_REAL_COLLECT_TEMPLATE = r'''
import base64, hashlib, io, json, os, re, subprocess, sys, zipfile
from datetime import datetime, timezone

INCLUDE_PATHS = __INCLUDE_PATHS__
MAX_FILES = 200
MAX_BYTES = 32 * 1024 * 1024
DEFAULT_WORKFLOW_DIR = "/content/ComfyUI/user/default/workflows"
DEFAULT_CUSTOM_NODE_DIR = "/content/ComfyUI/custom_nodes"

def _norm_abs(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or not value.startswith("/"):
        return None
    value = os.path.normpath(value)
    if value == "/":
        return None
    return value

def _is_under(path, root):
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False

def _collect_custom_nodes(directory):
    nodes = []
    if not directory or not os.path.isdir(directory):
        return nodes
    try:
        entries = sorted(os.listdir(directory))
    except OSError:
        return nodes
    for name in entries:
        if name.startswith("."):
            continue
        full = os.path.join(directory, name)
        if not os.path.isdir(full):
            continue
        item = {"name": name}
        cfg = os.path.join(full, ".git", "config")
        try:
            if os.path.isfile(cfg):
                with open(cfg, "r", encoding="utf-8", errors="ignore") as fh:
                    txt = fh.read(200000)
                match = re.search(r"^\s*url\s*=\s*(\S+)\s*$", txt, re.M)
                if match:
                    item["git_url"] = match.group(1)
        except OSError:
            pass
        nodes.append(item)
    return nodes

try:
    requested = []
    for raw in (INCLUDE_PATHS or []):
        p = _norm_abs(raw)
        if p and p not in requested:
            requested.append(p)

    if not requested:
        scan_dirs = [DEFAULT_WORKFLOW_DIR]
        custom_dirs = [DEFAULT_CUSTOM_NODE_DIR]
    else:
        scan_dirs = []
        custom_dirs = []
        for p in requested:
            if os.path.basename(p.rstrip("/")) == "custom_nodes":
                custom_dirs.append(p)
            else:
                scan_dirs.append(p)

    include_paths = list(scan_dirs) + list(custom_dirs)
    manifest = {
        "version": 1,
        "snapshot_type": "real_colab",
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "include_paths": include_paths,
        "files": [],
        "directories": [],
        "workflows": [],
        "custom_nodes": [],
        "pip_packages": [],
        "env_keys": [],
        "sensitive_env_key_count": 0,
        "truncated": False,
        "limits": {"max_files": MAX_FILES, "max_bytes": MAX_BYTES},
    }

    buf = io.BytesIO()
    file_count = 0
    total_bytes = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for raw_path in scan_dirs:
            candidates = []
            if os.path.isfile(raw_path):
                candidates.append((raw_path, os.path.basename(raw_path)))
            elif os.path.isdir(raw_path):
                root_real = os.path.realpath(raw_path)
                for r, dirs, files in os.walk(raw_path):
                    dirs.sort()
                    files.sort()
                    for fn in files:
                        ap = os.path.join(r, fn)
                        rp = os.path.realpath(ap)
                        if not _is_under(rp, root_real):
                            continue
                        candidates.append((ap, os.path.relpath(ap, raw_path)))
            else:
                continue

            for ap, _rel in candidates:
                if file_count >= MAX_FILES or total_bytes >= MAX_BYTES:
                    manifest["truncated"] = True
                    break
                try:
                    st = os.stat(ap)
                    if not os.path.isfile(ap) or st.st_size < 0:
                        continue
                    if st.st_size > 8 * 1024 * 1024:
                        manifest["truncated"] = True
                        continue
                    if total_bytes + st.st_size > MAX_BYTES:
                        manifest["truncated"] = True
                        break
                    with open(ap, "rb") as fh:
                        data = fh.read()
                except OSError:
                    continue
                norm_ap = os.path.normpath(ap)
                archive_path = "files/" + norm_ap.lstrip("/")
                zf.writestr(archive_path, data)
                manifest["files"].append(
                    {
                        "path": norm_ap,
                        "archive_path": archive_path,
                        "size_bytes": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    }
                )
                file_count += 1
                total_bytes += len(data)
            if file_count >= MAX_FILES or total_bytes >= MAX_BYTES:
                manifest["truncated"] = True
                break

        for custom_dir in custom_dirs:
            for node in _collect_custom_nodes(custom_dir):
                if node["name"] not in [n["name"] for n in manifest["custom_nodes"]]:
                    manifest["custom_nodes"].append(node)

        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "freeze"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            freeze = proc.stdout or ""
        except Exception:
            freeze = ""

        key_names = (
            "torch", "diffusers", "transformers", "accelerate", "xformers",
            "safetensors", "numpy", "pillow", "gradio", "huggingface", "peft",
            "bitsandbytes", "triton", "vllm", "sglang", "opencv", "comfyui",
            "einops", "scipy", "tokenizers",
        )
        for line in freeze.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            pkg = line.split("==", 1)[0].split("@", 1)[0].strip().lower().replace("_", "-")
            if any(
                pkg == key or pkg.startswith(key + "-") or pkg.startswith(key + ".")
                for key in key_names
            ):
                if line not in manifest["pip_packages"]:
                    manifest["pip_packages"].append(line)
        manifest["pip_packages"] = manifest["pip_packages"][:120]

        baseline_env = {
            "PATH", "HOME", "PWD", "OLDPWD", "USER", "LOGNAME", "SHELL", "TERM",
            "HOSTNAME", "LANG", "LANGUAGE", "SHLVL", "_", "TMPDIR", "TEMP", "TMP",
            "LD_LIBRARY_PATH", "CUDA_VISIBLE_DEVICES", "NVIDIA_VISIBLE_DEVICES",
        }
        sensitive_markers = (
            "TOKEN", "KEY", "SECRET", "PASS", "PASSWORD", "AUTH", "COOKIE", "CREDENTIAL",
        )
        env_keys = []
        sensitive_count = 0
        for key in sorted(os.environ):
            upper_key = key.upper()
            if any(marker in upper_key for marker in sensitive_markers):
                sensitive_count += 1
                continue
            if key in baseline_env or upper_key.startswith(
                ("LC_", "JUPYTER", "JPY_", "COLAB_", "PYTHON", "PIP_", "CONDA_", "LD_", "DYLD_", "MKL_", "OMP_")
            ):
                continue
            env_keys.append(key)
        manifest["env_keys"] = env_keys[:200]
        manifest["sensitive_env_key_count"] = sensitive_count

        workflow_paths = []
        for item in manifest["files"]:
            p = item["path"]
            if p.startswith(DEFAULT_WORKFLOW_DIR + "/") or "/workflows/" in p:
                workflow_paths.append(p)
        manifest["workflows"] = workflow_paths[:300]
        manifest["file_count"] = file_count
        manifest["total_bytes"] = total_bytes
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))

    print(
        json.dumps(
            {"ok": True, "zip_b64": base64.b64encode(buf.getvalue()).decode("ascii")},
            ensure_ascii=False,
        )
    )
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
'''


def _summary_from_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    files = manifest.get("files") or []
    dirs = manifest.get("directories") or []
    total_bytes = manifest.get("total_bytes")
    if not isinstance(total_bytes, int):
        total_bytes = sum(int(f.get("size_bytes") or 0) for f in files if isinstance(f, dict))
    return {
        "snapshot_type": manifest.get("snapshot_type", ""),
        "file_count": len(files),
        "directory_count": len(dirs),
        "total_bytes": total_bytes,
        "include_paths": manifest.get("include_paths") or [],
        "workflows": manifest.get("workflows") or [],
        "custom_nodes": manifest.get("custom_nodes") or [],
        "pip_packages": manifest.get("pip_packages") or [],
        "env_keys": manifest.get("env_keys") or [],
        "sensitive_env_key_count": int(manifest.get("sensitive_env_key_count") or 0),
        "truncated": bool(manifest.get("truncated")),
        "runtime_meta": manifest.get("runtime_meta") or {},
    }


def _snapshot_from_row(row: Any) -> dict[str, Any]:
    item = dict(row)
    summary = _json_loads(item.get("summary_json"), {})
    item["summary"] = summary
    item["download_url"] = f"/api/env-snapshots/{item['id']}/download"
    item["file_exists"] = Path(str(item.get("file_path") or "")).is_file()
    return item


def _write_snapshot_archive(
    name: str,
    rt: dict[str, Any],
    snapshot_type: str,
    zip_bytes: bytes,
    manifest: dict[str, Any],
) -> dict[str, Any]:
    ensure_tables()
    snapshot_id = new_id("envsnap")
    zip_path = (ENV_SNAPSHOTS_DIR / f"{snapshot_id}.zip").resolve()
    snapshot_root = ENV_SNAPSHOTS_DIR.resolve()
    if zip_path.parent != snapshot_root:
        raise ValueError("快照存储路径异常")

    ENV_SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(ENV_SNAPSHOTS_DIR), prefix=f".{snapshot_id}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(zip_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, zip_path)
    except Exception:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass
        raise

    now_iso = utc_now_iso()
    summary = _summary_from_manifest(manifest)
    try:
        with db_cursor() as cur:
            cur.execute(
                """
                INSERT INTO env_snapshots (
                    id, name, source_runtime_id, account_alias, gpu_tier,
                    snapshot_type, file_path, size_bytes, summary_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot_id,
                    name,
                    str(rt.get("id") or ""),
                    str(rt.get("account_alias") or ""),
                    str(rt.get("gpu_tier") or ""),
                    snapshot_type,
                    str(zip_path),
                    len(zip_bytes),
                    json.dumps(summary, ensure_ascii=False),
                    now_iso,
                ),
            )
            row = cur.execute("SELECT * FROM env_snapshots WHERE id = ?", (snapshot_id,)).fetchone()
    except Exception:
        try:
            zip_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return _snapshot_from_row(row)


def _parse_last_json_object(text: str) -> dict[str, Any]:
    value = (text or "").strip()
    if not value:
        raise RuntimeError("远端未返回有效数据")
    for line in reversed(value.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
    start = value.find("{")
    end = value.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(value[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    raise RuntimeError("无法解析远端 Colab 返回的 JSON 数据")


def _build_offline_snapshot(
    rt: dict[str, Any],
    name: str,
    include_paths: list[str],
) -> tuple[bytes, dict[str, Any]]:
    runtime_id = str(rt["id"])
    with db_cursor() as cur:
        all_rows = rows_to_dicts(
            cur.execute(
                "SELECT path, size_bytes, content, is_dir, updated_at FROM workbench_files WHERE runtime_id = ? ORDER BY path ASC",
                (runtime_id,),
            ).fetchall()
        )

    selected = []
    for row in all_rows:
        path = posixpath.normpath(str(row["path"]).replace("\\", "/"))
        if not path.startswith("/"):
            path = "/" + path
        if include_paths and not _path_matches(path, include_paths):
            continue
        selected.append({**row, "path": path})

    manifest: dict[str, Any] = {
        "version": 1,
        "snapshot_type": "offline_demo",
        "name": name,
        "source_runtime_id": runtime_id,
        "created_at": utc_now_iso(),
        "include_paths": include_paths or [],
        "files": [],
        "directories": [],
        "workflows": [],
        "custom_nodes": [],
        "pip_packages": [],
        "env_keys": [],
        "sensitive_env_key_count": 0,
        "truncated": False,
        "runtime_meta": {
            "account_alias": rt.get("account_alias") or "",
            "gpu_tier": rt.get("gpu_tier") or "",
            "status": rt.get("status") or "",
            "region_code": rt.get("region_code") or "",
            "region_name": rt.get("region_name") or "",
            "vram_total_gb": rt.get("vram_total_gb"),
        },
    }

    buf = io.BytesIO()
    total_bytes = 0
    file_count = 0
    custom_nodes: list[str] = []
    workflow_paths: list[str] = []

    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for item in selected:
            path = str(item["path"])
            if path == "/":
                continue
            if int(item.get("is_dir") or 0):
                manifest["directories"].append({"path": path})
                if "/custom_nodes/" in path:
                    rest = path.split("/custom_nodes/", 1)[1]
                    node_name = rest.split("/", 1)[0]
                    if node_name and node_name not in custom_nodes:
                        custom_nodes.append(node_name)
                continue

            if file_count >= MAX_SNAPSHOT_FILES or total_bytes >= MAX_SNAPSHOT_BYTES:
                manifest["truncated"] = True
                break
            data = str(item.get("content") or "").encode("utf-8")
            if total_bytes + len(data) > MAX_SNAPSHOT_BYTES:
                manifest["truncated"] = True
                break
            archive_path = "files/" + path.lstrip("/")
            zf.writestr(archive_path, data)
            manifest["files"].append(
                {
                    "path": path,
                    "archive_path": archive_path,
                    "size_bytes": len(data),
                    "declared_size_bytes": int(item.get("size_bytes") or 0),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "updated_at": item.get("updated_at") or "",
                }
            )
            total_bytes += len(data)
            file_count += 1
            if "/workflows/" in path:
                workflow_paths.append(path)
            if "/custom_nodes/" in path:
                rest = path.split("/custom_nodes/", 1)[1]
                node_name = rest.split("/", 1)[0]
                if node_name and node_name not in custom_nodes:
                    custom_nodes.append(node_name)

        manifest["workflows"] = workflow_paths
        manifest["custom_nodes"] = [{"name": node_name} for node_name in custom_nodes]
        manifest["file_count"] = file_count
        manifest["directory_count"] = len(manifest["directories"])
        manifest["total_bytes"] = total_bytes
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
    return buf.getvalue(), manifest


def _normalize_remote_zip(zip_bytes: bytes, remote_data: dict[str, Any], fallback_manifest: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            names = set(zf.namelist())
            if "manifest.json" in names:
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
                if not isinstance(manifest, dict):
                    raise ValueError("manifest.json 内容不是对象")
                return zip_bytes, manifest
    except zipfile.BadZipFile as exc:
        raise RuntimeError("真实 Colab 返回的快照不是有效 ZIP") from exc
    except (ValueError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"真实 Colab 快照清单解析失败：{exc}") from exc

    manifest = remote_data.get("manifest")
    if not isinstance(manifest, dict):
        manifest = fallback_manifest
    manifest = {**manifest, "snapshot_type": "real_colab"}
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            dst.writestr(info.filename, src.read(info.filename))
        dst.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
    return out.getvalue(), manifest


def create_env_snapshot(
    runtime_id: str,
    name: str,
    include_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Create a snapshot for a real Colab card or an offline demo runtime."""
    ensure_tables()
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("快照名称不能为空")
    if len(clean_name) > 120:
        raise ValueError("快照名称不能超过 120 个字符")

    with db_cursor() as cur:
        rt_row = cur.execute("SELECT * FROM runtimes WHERE id = ?", (runtime_id,)).fetchone()
    if not rt_row:
        raise KeyError("未找到目标显卡实例")
    rt = dict(rt_row)
    clean_paths = _normalize_include_paths(include_paths)

    if _is_real_runtime(rt):
        script = _REAL_COLLECT_TEMPLATE.replace("__INCLUDE_PATHS__", repr(clean_paths))
        raw = exec_python_on_real_colab_runtime_sync(rt, script, 120.0)
        if raw is None:
            raise RuntimeError("真实 Colab 环境收集失败：远端内核未返回数据")
        remote_data = _parse_last_json_object(raw)
        if not remote_data.get("ok"):
            raise RuntimeError(f"真实 Colab 环境收集失败：{remote_data.get('error') or '未知错误'}")
        zip_b64 = remote_data.get("zip_b64")
        if not isinstance(zip_b64, str) or not zip_b64:
            raise RuntimeError("真实 Colab 环境收集失败：远端未返回 ZIP 数据")
        try:
            zip_bytes = base64.b64decode(zip_b64, validate=True)
        except Exception as exc:
            raise RuntimeError(f"真实 Colab 快照 ZIP 解码失败：{exc}") from exc
        fallback_manifest = {
            "version": 1,
            "snapshot_type": "real_colab",
            "name": clean_name,
            "source_runtime_id": runtime_id,
            "created_at": utc_now_iso(),
            "include_paths": clean_paths,
            "files": [],
            "directories": [],
            "workflows": [],
            "custom_nodes": [],
            "pip_packages": [],
            "env_keys": [],
        }
        zip_bytes, manifest = _normalize_remote_zip(zip_bytes, remote_data, fallback_manifest)
        manifest["name"] = clean_name
        manifest["source_runtime_id"] = runtime_id
        manifest["snapshot_type"] = "real_colab"
        return _write_snapshot_archive(clean_name, rt, "real_colab", zip_bytes, manifest)

    zip_bytes, manifest = _build_offline_snapshot(rt, clean_name, clean_paths)
    manifest["name"] = clean_name
    manifest["source_runtime_id"] = runtime_id
    return _write_snapshot_archive(clean_name, rt, "offline_demo", zip_bytes, manifest)


def list_env_snapshots() -> list[dict[str, Any]]:
    """Return all environment snapshots, newest first."""
    ensure_tables()
    with db_cursor() as cur:
        rows = cur.execute(
            "SELECT * FROM env_snapshots ORDER BY created_at DESC, rowid DESC"
        ).fetchall()
    return [_snapshot_from_row(row) for row in rows]


def get_env_snapshot_path(snapshot_id: str) -> Path:
    """Resolve an existing snapshot archive path inside the managed snapshot directory."""
    ensure_tables()
    with db_cursor() as cur:
        row = cur.execute(
            "SELECT file_path FROM env_snapshots WHERE id = ?",
            (snapshot_id,),
        ).fetchone()
    if not row:
        raise KeyError("环境快照不存在")
    root = ENV_SNAPSHOTS_DIR.resolve()
    path = Path(str(row["file_path"])).resolve()
    if path.parent != root:
        raise FileNotFoundError("快照文件路径异常")
    if not path.is_file():
        raise FileNotFoundError("快照文件已丢失")
    return path


def delete_env_snapshot(snapshot_id: str) -> dict[str, Any]:
    """Delete a snapshot record and its local archive."""
    ensure_tables()
    with db_cursor() as cur:
        row = cur.execute(
            "SELECT file_path FROM env_snapshots WHERE id = ?",
            (snapshot_id,),
        ).fetchone()
        if not row:
            raise KeyError("环境快照不存在")
        cur.execute("DELETE FROM env_snapshots WHERE id = ?", (snapshot_id,))
    file_path = Path(str(row["file_path"]))
    try:
        root = ENV_SNAPSHOTS_DIR.resolve()
        resolved = file_path.resolve()
        if resolved.parent == root and resolved.is_file():
            resolved.unlink()
    except OSError:
        pass
    return {"deleted": True, "snapshot_id": snapshot_id}


def _load_snapshot_manifest_and_entries(snapshot_id: str) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    path = get_env_snapshot_path(snapshot_id)
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            if "manifest.json" not in names:
                raise ValueError("快照缺少 manifest.json")
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            if not isinstance(manifest, dict):
                raise ValueError("快照清单格式无效")
            files: list[dict[str, Any]] = []
            for item in manifest.get("files") or []:
                if not isinstance(item, dict):
                    continue
                archive_path = str(item.get("archive_path") or "")
                file_path = str(item.get("path") or "")
                if not archive_path or archive_path not in names or not file_path:
                    continue
                files.append(
                    {
                        "path": posixpath.normpath(file_path.replace("\\", "/")),
                        "content": zf.read(archive_path),
                    }
                )
            dirs: list[dict[str, Any]] = []
            for item in manifest.get("directories") or []:
                if isinstance(item, dict) and item.get("path"):
                    dirs.append({"path": posixpath.normpath(str(item["path"]).replace("\\", "/"))})
                elif isinstance(item, str):
                    dirs.append({"path": posixpath.normpath(item.replace("\\", "/"))})
    except zipfile.BadZipFile as exc:
        raise ValueError("环境快照归档已损坏") from exc
    return manifest, files, dirs


def _normalize_custom_nodes(raw_nodes: Any) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    if not isinstance(raw_nodes, list):
        return nodes
    seen: set[str] = set()
    for raw in raw_nodes:
        if isinstance(raw, str):
            node = {"name": raw}
        elif isinstance(raw, dict):
            node = dict(raw)
        else:
            continue
        name = str(node.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        clean = {"name": name}
        git_url = node.get("git_url")
        if isinstance(git_url, str) and git_url.strip():
            clean["git_url"] = git_url.strip()
        nodes.append(clean)
    return nodes


def _build_node_suggestions(
    manifest: dict[str, Any],
    existing_names: set[str],
    custom_nodes_dir: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    nodes = _normalize_custom_nodes(manifest.get("custom_nodes") or [])
    enriched: list[dict[str, Any]] = []
    commands: list[str] = []
    for node in nodes:
        name = node["name"]
        item = dict(node)
        item["already_present"] = name in existing_names
        if not item["already_present"]:
            git_url = node.get("git_url")
            if isinstance(git_url, str) and git_url.strip():
                url_token = shlex.quote(git_url.strip())
            else:
                url_token = "<CUSTOM_NODE_REPO_URL>"
            command = (
                f"cd {shlex.quote(custom_nodes_dir)} && "
                f"git clone {url_token} {shlex.quote(name)}"
            )
            item["suggested_command"] = command
            commands.append(command)
        enriched.append(item)
    return enriched, commands


def _existing_custom_nodes_from_offline(runtime_id: str) -> set[str]:
    with db_cursor() as cur:
        rows = rows_to_dicts(
            cur.execute(
                "SELECT path FROM workbench_files WHERE runtime_id = ?",
                (runtime_id,),
            ).fetchall()
        )
    names: set[str] = set()
    for row in rows:
        path = str(row.get("path") or "")
        if "/custom_nodes/" in path:
            rest = path.split("/custom_nodes/", 1)[1]
            name = rest.split("/", 1)[0]
            if name:
                names.add(name)
    return names


def _map_path_for_offline(path: str) -> str:
    norm = posixpath.normpath("/" + str(path).replace("\\", "/").lstrip("/"))
    if norm == "/workspace":
        return norm
    if norm.startswith("/workspace/"):
        return norm
    if norm.startswith("/content/"):
        return "/workspace/" + norm[len("/content/") :]
    if norm == "/content":
        return "/workspace"
    return "/workspace/" + norm.lstrip("/")


_REAL_RESTORE_TEMPLATE = r'''
import base64, json, os, tempfile

payload_raw = base64.b64decode("__PAYLOAD_B64__").decode("utf-8")
payload = json.loads(payload_raw)
files = payload.get("files") or []
dirs = payload.get("directories") or []
allowed_roots = ("/content", "/workspace")
custom_nodes_dir = "/content/ComfyUI/custom_nodes"

def _allowed(path):
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    norm = os.path.normpath(path)
    if norm in allowed_roots:
        return None
    try:
        real = os.path.realpath(norm)
    except OSError:
        return None
    for root in allowed_roots:
        if real.startswith(root + os.sep):
            return norm
    return None

restored_files = []
restored_dirs = []
skipped = []

for item in dirs:
    path = _allowed(item.get("path"))
    if not path:
        skipped.append({"path": item.get("path"), "reason": "路径不在允许范围"})
        continue
    try:
        os.makedirs(path, exist_ok=True)
        restored_dirs.append(path)
    except OSError as exc:
        skipped.append({"path": path, "reason": str(exc)})

for item in files:
    path = _allowed(item.get("path"))
    if not path:
        skipped.append({"path": item.get("path"), "reason": "路径不在允许范围"})
        continue
    try:
        data = base64.b64decode(item.get("content_b64") or "")
        parent = os.path.dirname(path)
        os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=".devil-env-restore-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        restored_files.append(path)
    except Exception as exc:
        skipped.append({"path": path, "reason": str(exc)})

existing_nodes = []
try:
    if os.path.isdir(custom_nodes_dir):
        existing_nodes = sorted(
            name for name in os.listdir(custom_nodes_dir)
            if not name.startswith(".") and os.path.isdir(os.path.join(custom_nodes_dir, name))
        )
except OSError:
    pass

print(json.dumps({
    "ok": True,
    "restored_files": restored_files,
    "restored_dirs": restored_dirs,
    "skipped": skipped,
    "existing_custom_nodes": existing_nodes,
}, ensure_ascii=False))
'''


def restore_env_snapshot(snapshot_id: str, target_runtime_id: str) -> dict[str, Any]:
    """Restore snapshot files to a target runtime without altering existing custom nodes."""
    ensure_tables()
    with db_cursor() as cur:
        snap_row = cur.execute("SELECT * FROM env_snapshots WHERE id = ?", (snapshot_id,)).fetchone()
        rt_row = cur.execute("SELECT * FROM runtimes WHERE id = ?", (target_runtime_id,)).fetchone()
    if not snap_row:
        raise KeyError("环境快照不存在")
    if not rt_row:
        raise KeyError("未找到目标显卡实例")
    target_rt = dict(rt_row)
    manifest, files, dirs = _load_snapshot_manifest_and_entries(snapshot_id)
    snapshot_type = str(manifest.get("snapshot_type") or snap_row["snapshot_type"] or "")

    if _is_real_runtime(target_rt):
        if target_rt.get("status") != "running":
            raise ValueError("目标显卡实例未在运行，无法恢复环境快照")
        payload_files = [
            {
                "path": item["path"],
                "content_b64": base64.b64encode(item["content"]).decode("ascii"),
            }
            for item in files
        ]
        payload = {"files": payload_files, "directories": dirs}
        payload_b64 = base64.b64encode(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).decode("ascii")
        if len(payload_b64) > 64 * 1024 * 1024:
            raise ValueError("快照恢复载荷过大")
        script = _REAL_RESTORE_TEMPLATE.replace("__PAYLOAD_B64__", payload_b64)
        raw = exec_python_on_real_colab_runtime_sync(target_rt, script, 120.0)
        if raw is None:
            raise RuntimeError("真实 Colab 环境恢复失败：远端内核未返回数据")
        result = _parse_last_json_object(raw)
        if not result.get("ok"):
            raise RuntimeError(f"真实 Colab 环境恢复失败：{result.get('error') or '未知错误'}")
        existing = set(str(x) for x in (result.get("existing_custom_nodes") or []))
        nodes, commands = _build_node_suggestions(
            manifest,
            existing,
            "/content/ComfyUI/custom_nodes",
        )
        return {
            "restored": True,
            "snapshot_id": snapshot_id,
            "target_runtime_id": target_runtime_id,
            "snapshot_type": snapshot_type,
            "mode": "real_colab",
            "files_restored": len(result.get("restored_files") or []),
            "directories_restored": len(result.get("restored_dirs") or []),
            "restored_files": result.get("restored_files") or [],
            "restored_directories": result.get("restored_dirs") or [],
            "skipped": result.get("skipped") or [],
            "custom_nodes": nodes,
            "suggested_install_commands": commands,
            "message": "已写回快照文件；自定义节点仅返回建议安装命令，未改动既有环境",
        }

    now_iso = utc_now_iso()
    restored_paths: list[str] = []
    restored_dirs: list[str] = []
    skipped: list[dict[str, Any]] = []
    with db_cursor() as cur:
        for item in dirs:
            mapped = _map_path_for_offline(item["path"])
            cur.execute(
                """
                INSERT INTO workbench_files (runtime_id, path, size_bytes, content, is_dir, updated_at)
                VALUES (?, ?, 0, '', 1, ?)
                ON CONFLICT(runtime_id, path) DO UPDATE SET
                    size_bytes = 0, content = '', is_dir = 1, updated_at = excluded.updated_at
                """,
                (target_runtime_id, mapped, now_iso),
            )
            restored_dirs.append(mapped)
        for item in files:
            mapped = _map_path_for_offline(item["path"])
            content = item["content"].decode("utf-8", errors="replace")
            cur.execute(
                """
                INSERT INTO workbench_files (runtime_id, path, size_bytes, content, is_dir, updated_at)
                VALUES (?, ?, ?, ?, 0, ?)
                ON CONFLICT(runtime_id, path) DO UPDATE SET
                    size_bytes = excluded.size_bytes,
                    content = excluded.content,
                    is_dir = 0,
                    updated_at = excluded.updated_at
                """,
                (target_runtime_id, mapped, len(item["content"]), content, now_iso),
            )
            restored_paths.append(mapped)

    existing = _existing_custom_nodes_from_offline(target_runtime_id)
    nodes, commands = _build_node_suggestions(
        manifest,
        existing,
        "/workspace/ComfyUI/custom_nodes",
    )
    return {
        "restored": True,
        "snapshot_id": snapshot_id,
        "target_runtime_id": target_runtime_id,
        "snapshot_type": snapshot_type,
        "mode": "offline_demo",
        "files_restored": len(restored_paths),
        "directories_restored": len(restored_dirs),
        "restored_files": restored_paths,
        "restored_directories": restored_dirs,
        "skipped": skipped,
        "custom_nodes": nodes,
        "suggested_install_commands": commands,
        "message": "已写入目标演示卡工作区；自定义节点仅返回建议安装命令，未改动既有环境",
    }
