"""Notebook parameter presets and a lightweight persistent serial execution queue.

This module is intentionally self-contained and creates its own tables lazily.  It never
stops or releases a Colab GPU runtime: queue jobs only reuse an already acquired runtime
and always call the notebook runner with ``auto_stop_runtime=False``.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import io
import json
import posixpath
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import notebook_manager
from .config import APP_VERSION, DOWNLOADS_DIR
from .database import db_cursor, new_id, rows_to_dicts, utc_now_iso
from .notebook_manager import ParamValueError, notebook_runner
from .notifier import send_windows_desktop_notification

_PRESETS_TABLE = "notebook_param_presets"
_QUEUE_TABLE = "notebook_queue_jobs"
_APPLY_LOCK = threading.RLock()
_STALE_RUNTIME_MINUTES = 15

_PREVIEW_VISIBLE_PARAM_WHITELIST = frozenset(
    {
        "PORT",
        "WEBUI_PORT",
        "API_PORT",
        "SERVER_PORT",
        "HOST",
        "USE_CACHE",
        "ENABLE_CACHE",
        "CACHE",
        "VERBOSE",
        "DEBUG",
        "BATCH_SIZE",
        "STEPS",
        "NUM_STEPS",
        "SEED",
        "WIDTH",
        "HEIGHT",
        "CFG",
        "CFG_SCALE",
        "PRECISION",
        "DTYPE",
        "QUANTIZATION",
        "MODEL_NAME",
        "MODEL",
        "MODE",
        "THEME",
        "LANG",
        "TIMEOUT",
        "MAX_TOKENS",
        "TEMPERATURE",
        "TOP_P",
        "FPS",
        "DURATION",
        "HIGH_RAM",
        "GPU",
        "ACCELERATOR",
        "AUTO_DOWNLOAD",
    }
)
_SECRET_NAME_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "COOKIE", "AUTH", "CRED", "PASS")

ERROR_CODE_ADVICE: dict[str, str] = {
    "RUNTIME_MISSING": "目标显卡实例不存在，请重新选择在线实例。",
    "RUNTIME_NOT_RUNNING": "目标显卡实例未在运行，请确认实例状态后再执行。",
    "NOTEBOOK_MISSING": "目标剧本或受管副本文件缺失，请重新导入后再检查。",
    "PRESET_MISSING": "引用的参数预设不存在或已被删除，请重新选择预设。",
    "PRESET_MISMATCH": "参数预设不属于当前剧本，请检查预设归属。",
    "PARAM_MISSING": "请检查预设与当前参数是否匹配。",
    "PARAM_AMBIGUOUS": "多个单元格存在同名参数，请在预设中指定单元格序号。",
    "PARAM_INVALID": "参数值与声明类型不符，请修正后重新预览。",
    "INVALID_CELL_INDEX": "指定的单元格序号无效或超出范围，请检查步骤配置。",
    "QUEUE_STOPPED": "队列任务已手动停止，算力卡保持运行。",
    "STEP_RUN_FAILED": "剧本步骤执行未成功完成，请在本机核对该步骤状态。",
    "UNKNOWN": "发生未分类异常，请在本机核对步骤状态后再重试。",
}
_ALLOWED_REPORT_STATUSES = frozenset(
    {"queued", "running", "completed", "partial", "failed", "stopped", "skipped"}
)
_ALLOWED_REPORT_MODES = frozenset({"dry_run", "colab_kernel", "local_python"})


class RevisionConflictError(Exception):
    """Raised when expected revision / plan_revision does not match current state (HTTP 409)."""


def _sha256_prefix(data: bytes | str, length: int = 24) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()[:length]


def _is_preview_value_visible(param_name: str, is_secret: bool) -> bool:
    upper = (param_name or "").upper()
    if is_secret or any(hint in upper for hint in _SECRET_NAME_HINTS):
        return False
    return upper in _PREVIEW_VISIBLE_PARAM_WHITELIST


def _values_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return type(a) is type(b) and a == b
    return type(a) is type(b) and a == b


def _parse_iso_age_minutes(iso_str: str | None) -> float | None:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds() / 60.0
    except Exception:
        return None


def classify_error_code(raw_error: Any = None, explicit_code: Any = None) -> str:
    """Map an exception/message into a fixed, safe error code (never exposes raw text)."""
    code = str(explicit_code or "").strip().upper()
    if code in ERROR_CODE_ADVICE:
        return code
    text = str(raw_error or "").strip()
    if not text:
        return "UNKNOWN"
    low = text.lower()
    if "PARAM_MISSING" in text or "不匹配" in text or "未匹配" in text or "缺少参数" in text:
        return "PARAM_MISSING"
    if "PARAM_AMBIGUOUS" in text or "歧义" in text or "同名" in text:
        return "PARAM_AMBIGUOUS"
    if "PARAM_INVALID" in text or "需要布尔值" in text or "需要整数值" in text or "需要有限数值" in text:
        return "PARAM_INVALID"
    if "队列任务已手动停止" in text or "stopped" in low and "外部停止" not in text:
        return "QUEUE_STOPPED"
    if "显卡实例不存在" in text or "未找到目标显卡实例" in text:
        return "RUNTIME_MISSING"
    if "未在运行" in text:
        return "RUNTIME_NOT_RUNNING"
    if "预设不存在" in text:
        return "PRESET_MISSING"
    if "不属于该 notebook" in low or "不属于 notebook" in low:
        return "PRESET_MISMATCH"
    if "notebook 不存在" in low or "未找到该 notebook" in low or "存储文件丢失" in text or "副本文件缺失" in text:
        return "NOTEBOOK_MISSING"
    if "cell_indices" in low or "单元格序号" in text:
        return "INVALID_CELL_INDEX"
    if "notebook 执行未成功完成" in low or "notebook 执行被外部停止" in low:
        return "STEP_RUN_FAILED"
    return "UNKNOWN"


def ensure_tables() -> None:
    """Create module-owned tables if they do not exist yet."""
    with db_cursor() as cur:
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS notebook_param_presets (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                params_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_notebook_param_presets_notebook
                ON notebook_param_presets(notebook_id, updated_at DESC);

            CREATE TABLE IF NOT EXISTS notebook_queue_jobs (
                id TEXT PRIMARY KEY,
                runtime_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                items_json TEXT NOT NULL DEFAULT '[]',
                current_index INTEGER NOT NULL DEFAULT 0,
                auto_zip_outputs INTEGER NOT NULL DEFAULT 1,
                notify_on_step INTEGER NOT NULL DEFAULT 1,
                results_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_notebook_queue_jobs_status
                ON notebook_queue_jobs(status, created_at ASC);
            """
        )


def _json_loads(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (list, dict)):
        return raw
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return default


def _preset_from_row(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["params"] = _json_loads(item.get("params_json"), {})
    return item


def _job_from_row(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["items"] = _json_loads(item.get("items_json"), [])
    item["results"] = _json_loads(item.get("results_json"), [])
    item["auto_zip_outputs"] = bool(item.get("auto_zip_outputs"))
    item["notify_on_step"] = bool(item.get("notify_on_step"))
    return item


def _ensure_notebook(notebook_id: str) -> dict[str, Any]:
    with db_cursor() as cur:
        row = cur.execute("SELECT * FROM notebooks WHERE id = ?", (notebook_id,)).fetchone()
    if not row:
        raise KeyError("未找到该 Notebook")
    return dict(row)


def list_presets(notebook_id: str) -> list[dict[str, Any]]:
    """Return all parameter presets belonging to one notebook, newest first."""
    ensure_tables()
    _ensure_notebook(notebook_id)
    with db_cursor() as cur:
        rows = cur.execute(
            """
            SELECT * FROM notebook_param_presets
            WHERE notebook_id = ?
            ORDER BY updated_at DESC, created_at DESC, rowid DESC
            """,
            (notebook_id,),
        ).fetchall()
    return [_preset_from_row(row) for row in rows]


def save_preset(
    notebook_id: str,
    name: str,
    params: Any,
    description: str = "",
    preset_id: str | None = None,
) -> dict[str, Any]:
    """Create or update a parameter preset.

    ``params`` can be a plain ``{param_name: value}`` map or an explicit list of
    ``{cell_index, name, value}`` updates.  Only the stored notebook copy is touched
    later when the preset is applied; source files on the user's disk are never edited.
    """
    ensure_tables()
    _ensure_notebook(notebook_id)

    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("预设名称不能为空")
    if not isinstance(params, (dict, list)):
        raise ValueError("预设参数必须是 JSON 对象或参数更新列表")
    try:
        params_json = json.dumps(params, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"预设参数无法序列化为 JSON：{exc}") from exc

    clean_desc = (description or "").strip()
    now_iso = utc_now_iso()

    if preset_id:
        with db_cursor() as cur:
            existing = cur.execute(
                "SELECT * FROM notebook_param_presets WHERE id = ?",
                (preset_id,),
            ).fetchone()
            if not existing:
                raise KeyError("参数预设不存在")
            if existing["notebook_id"] != notebook_id:
                raise KeyError("参数预设不属于该 Notebook")
            cur.execute(
                """
                UPDATE notebook_param_presets
                SET name = ?, description = ?, params_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (clean_name, clean_desc, params_json, now_iso, preset_id),
            )
            row = cur.execute(
                "SELECT * FROM notebook_param_presets WHERE id = ?",
                (preset_id,),
            ).fetchone()
        return _preset_from_row(row)

    new_preset_id = new_id("nbp")
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO notebook_param_presets (
                id, notebook_id, name, description, params_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (new_preset_id, notebook_id, clean_name, clean_desc, params_json, now_iso, now_iso),
        )
        row = cur.execute(
            "SELECT * FROM notebook_param_presets WHERE id = ?",
            (new_preset_id,),
        ).fetchone()
    return _preset_from_row(row)


def delete_preset(preset_id: str) -> dict[str, Any]:
    """Delete one parameter preset."""
    ensure_tables()
    with db_cursor() as cur:
        cur.execute("DELETE FROM notebook_param_presets WHERE id = ?", (preset_id,))
        if cur.rowcount == 0:
            raise KeyError("参数预设不存在")
    return {"deleted": True, "preset_id": preset_id}


def _build_param_updates(params: Any, detail: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Resolve preset params into concrete ``update_notebook_params`` entries."""
    occurrences: dict[str, list[int]] = {}
    for cell in detail.get("cells", []):
        if cell.get("cell_type") != "code":
            continue
        cidx = int(cell.get("index", -1))
        for param in cell.get("params", []) or []:
            pname = str(param.get("name") or "")
            if pname:
                occurrences.setdefault(pname, []).append(cidx)

    updates: list[dict[str, Any]] = []
    missing: list[str] = []

    def add_by_name(pname: str, value: Any, cell_index: int | None = None) -> None:
        if cell_index is not None:
            updates.append({"cell_index": int(cell_index), "name": pname, "value": value})
            return
        matches = occurrences.get(pname, [])
        if not matches:
            if pname not in missing:
                missing.append(pname)
            return
        for cidx in matches:
            updates.append({"cell_index": cidx, "name": pname, "value": value})

    if isinstance(params, dict):
        for raw_key, raw_value in params.items():
            key = str(raw_key)
            if key.isdigit() and isinstance(raw_value, dict):
                cidx = int(key)
                for pname, value in raw_value.items():
                    add_by_name(str(pname), value, cidx)
            else:
                add_by_name(key, raw_value)
    elif isinstance(params, list):
        for raw_item in params:
            if not isinstance(raw_item, dict) or not raw_item.get("name"):
                missing.append(str(raw_item))
                continue
            pname = str(raw_item["name"])
            cidx_raw = raw_item.get("cell_index")
            cidx = int(cidx_raw) if cidx_raw is not None else None
            add_by_name(pname, raw_item.get("value"), cidx)
    else:
        raise ValueError("预设参数格式无效")

    # De-duplicate while keeping the last value for a given cell/name pair.
    deduped: dict[tuple[int, str], dict[str, Any]] = {}
    for item in updates:
        deduped[(int(item["cell_index"]), str(item["name"]))] = item
    return list(deduped.values()), missing


def _load_notebook_snapshot(notebook_id: str) -> tuple[dict[str, Any], dict[str, Any], Path, str]:
    """Read notebook DB row, managed .ipynb JSON, path, and bytes SHA-256 without modifying disk."""
    with db_cursor() as cur:
        row = cur.execute("SELECT * FROM notebooks WHERE id = ?", (notebook_id,)).fetchone()
        if not row:
            raise KeyError("未找到该 Notebook")
        row_d = dict(row)
    fp = notebook_manager._resolve_stored_notebook_path(row_d["stored_path"], notebook_id)
    if not fp.exists():
        raise FileNotFoundError("Notebook 本地存储文件丢失")
    raw_bytes = fp.read_bytes()
    nb = json.loads(raw_bytes.decode("utf-8"))
    detail = notebook_manager.parse_ipynb_dict(nb, filename=row_d["filename"])
    return nb, detail, fp, _sha256_prefix(raw_bytes)


def _compute_preset_revision(
    notebook_id: str,
    notebook_sha: str,
    preset: dict[str, Any],
) -> str:
    canonical_params = json.dumps(preset.get("params"), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    payload = "|".join(
        [
            notebook_id,
            notebook_sha,
            str(preset.get("id") or ""),
            str(preset.get("updated_at") or ""),
            canonical_params,
        ]
    )
    return _sha256_prefix(payload)


def _collect_param_entries(nb: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Collect all #@param occurrences across code cells in memory."""
    by_name: dict[str, list[dict[str, Any]]] = {}
    for cidx, cell in enumerate(nb.get("cells", [])):
        if cell.get("cell_type") != "code":
            continue
        src = notebook_manager._cell_source_text(cell)
        for ln in src.splitlines():
            stripped, _ = notebook_manager._split_line_ending(ln)
            pm = notebook_manager._PARAM_LINE_RE.match(stripped)
            rm = notebook_manager._PARAM_REWRITE_RE.match(stripped)
            if not pm or not rm:
                continue
            pname = pm.group(2)
            raw_spec = pm.group(4)
            old_val_raw = rm.group(4)
            meta = notebook_manager._parse_param_spec(pname, old_val_raw, raw_spec)
            declared_type = notebook_manager.infer_declared_param_type(raw_spec, old_value_raw=old_val_raw)
            by_name.setdefault(pname, []).append(
                {
                    "cell_index": cidx,
                    "name": pname,
                    "raw_spec": raw_spec,
                    "old_val_raw": old_val_raw,
                    "old_value": meta.get("value"),
                    "type": declared_type,
                    "is_secret": bool(meta.get("is_secret")),
                }
            )
    return by_name


def _extract_preset_requests(params: Any) -> list[tuple[str, Any, int | None]]:
    """Flatten preset payload into ``(name, value, optional_cell_index)`` preserving order."""
    items: list[tuple[str, Any, int | None]] = []
    if isinstance(params, dict):
        for raw_key, raw_value in params.items():
            key = str(raw_key)
            if key.isdigit() and isinstance(raw_value, dict):
                cidx = int(key)
                for pname, value in raw_value.items():
                    items.append((str(pname), value, cidx))
            else:
                items.append((key, raw_value, None))
    elif isinstance(params, list):
        for raw_item in params:
            if not isinstance(raw_item, dict) or not raw_item.get("name"):
                items.append((str(raw_item), None, -1))
                continue
            pname = str(raw_item["name"])
            cidx_raw = raw_item.get("cell_index")
            cidx: int | None
            if cidx_raw is None:
                cidx = None
            elif isinstance(cidx_raw, bool) or not isinstance(cidx_raw, int):
                try:
                    cidx = int(str(cidx_raw).strip())
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"参数 {pname} 的 cell_index 必须是整数") from exc
            else:
                cidx = cidx_raw
            items.append((pname, raw_item.get("value"), cidx))
    else:
        raise ValueError("预设参数格式无效")
    return items


def plan_preset_application(
    nb: dict[str, Any],
    notebook_id: str,
    preset: dict[str, Any],
    *,
    notebook_sha: str,
    strict_ambiguity: bool = True,
) -> dict[str, Any]:
    """Pure in-memory preset planner (zero disk/DB writes, masks non-whitelisted values)."""
    by_name = _collect_param_entries(nb)
    by_cell_name: dict[tuple[int, str], dict[str, Any]] = {
        (entry["cell_index"], entry["name"]): entry
        for entries in by_name.values()
        for entry in entries
    }

    requested = _extract_preset_requests(preset.get("params"))
    targets: dict[tuple[int, str], tuple[dict[str, Any], Any]] = {}
    missing: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []

    for pname, raw_val, cidx in requested:
        if cidx == -1:
            missing.append({"name": pname, "cell_index": None, "code": "PARAM_MISSING"})
            continue
        if cidx is not None:
            entry = by_cell_name.get((cidx, pname))
            if not entry:
                missing.append({"name": pname, "cell_index": cidx, "code": "PARAM_MISSING"})
                continue
            targets[(cidx, pname)] = (entry, raw_val)
            continue

        matches = by_name.get(pname, [])
        if not matches:
            missing.append({"name": pname, "cell_index": None, "code": "PARAM_MISSING"})
            continue
        if len(matches) > 1 and strict_ambiguity:
            ambiguous.append(
                {
                    "name": pname,
                    "cell_indices": [m["cell_index"] for m in matches],
                    "code": "PARAM_AMBIGUOUS",
                }
            )
            continue
        for entry in matches:
            targets[(entry["cell_index"], pname)] = (entry, raw_val)

    changes: list[dict[str, Any]] = []
    unchanged_count = 0
    valid_updates: list[dict[str, Any]] = []

    for (cidx, pname), (entry, raw_val) in targets.items():
        try:
            _, norm_val = notebook_manager.coerce_param_value(
                entry["raw_spec"],
                raw_val,
                old_value_raw=entry["old_val_raw"],
                cell_index=cidx,
                name=pname,
            )
        except ParamValueError as exc:
            invalid.append(
                {
                    "cell_index": cidx,
                    "name": pname,
                    "code": "PARAM_INVALID",
                    "expected_type": exc.expected_type,
                    "message": str(exc),
                }
            )
            continue

        valid_updates.append({"cell_index": cidx, "name": pname, "value": norm_val})
        if _values_equal(entry["old_value"], norm_val):
            unchanged_count += 1
            continue

        visible = _is_preview_value_visible(pname, entry["is_secret"])
        change_item: dict[str, Any] = {
            "cell_index": cidx,
            "name": pname,
            "type": entry["type"],
            "value_hidden": not visible,
        }
        if visible:
            change_item["old_value"] = entry["old_value"]
            change_item["new_value"] = norm_val
        changes.append(change_item)

    changes.sort(key=lambda x: (int(x["cell_index"]), str(x["name"])))
    revision = _compute_preset_revision(notebook_id, notebook_sha, preset)
    can_apply = not missing and not ambiguous and not invalid

    # Compute simulated in-memory notebook copy for T05 cumulative preflight.
    simulated_nb = copy.deepcopy(nb)
    if valid_updates:
        patched_sources, _ = notebook_manager.build_notebook_param_patch(simulated_nb, valid_updates)
        for cidx, new_lines in patched_sources.items():
            simulated_nb["cells"][cidx]["source"] = new_lines

    return {
        "notebook_id": notebook_id,
        "preset_id": str(preset.get("id") or ""),
        "preset_name": str(preset.get("name") or ""),
        "revision": revision,
        "can_apply": can_apply,
        "changes": changes,
        "changed_count": len(changes),
        "unchanged_count": unchanged_count,
        "missing": missing,
        "ambiguous": ambiguous,
        "invalid": invalid,
        "missing_count": len(missing),
        "ambiguous_count": len(ambiguous),
        "invalid_count": len(invalid),
        "_updates": valid_updates,
        "_simulated_nb": simulated_nb,
    }


def _strip_plan_internals(plan: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in plan.items() if not k.startswith("_")}


def preview_preset_application(notebook_id: str, preset_id: str) -> dict[str, Any]:
    """Read-only preview of applying a preset to a notebook's managed copy."""
    ensure_tables()
    with db_cursor() as cur:
        preset_row = cur.execute(
            "SELECT * FROM notebook_param_presets WHERE id = ?",
            (preset_id,),
        ).fetchone()
    if not preset_row:
        raise KeyError("参数预设不存在")
    preset = _preset_from_row(preset_row)
    if preset["notebook_id"] != notebook_id:
        raise KeyError("参数预设不属于该 Notebook")

    nb, _, _, nb_sha = _load_notebook_snapshot(notebook_id)
    plan = plan_preset_application(nb, notebook_id, preset, notebook_sha=nb_sha, strict_ambiguity=True)
    return _strip_plan_internals(plan)


def apply_preset_to_notebook(
    notebook_id: str,
    preset_id: str,
    expected_revision: str | None = None,
) -> dict[str, Any]:
    """Apply a preset to the notebook's managed copy via ``update_notebook_params``."""
    ensure_tables()
    with _APPLY_LOCK:
        with db_cursor() as cur:
            preset_row = cur.execute(
                "SELECT * FROM notebook_param_presets WHERE id = ?",
                (preset_id,),
            ).fetchone()
        if not preset_row:
            raise KeyError("参数预设不存在")
        preset = _preset_from_row(preset_row)
        if preset["notebook_id"] != notebook_id:
            raise KeyError("参数预设不属于该 Notebook")

        nb, detail, _, nb_sha = _load_notebook_snapshot(notebook_id)
        if expected_revision is not None:
            plan = plan_preset_application(nb, notebook_id, preset, notebook_sha=nb_sha, strict_ambiguity=True)
            if plan["revision"] != str(expected_revision).strip():
                raise RevisionConflictError("预设或剧本已发生变化，请重新预览差异后再确认应用")
            if plan["invalid"]:
                raise ParamValueError(str(plan["invalid"][0].get("message") or "预设参数值无效"))
            if plan["ambiguous"]:
                names = "、".join(str(item["name"]) for item in plan["ambiguous"])
                raise ValueError(f"PARAM_AMBIGUOUS: 存在同名歧义参数（{names}），请在预设中指定单元格序号")
            if plan["missing"]:
                names = "、".join(str(item["name"]) for item in plan["missing"])
                raise ValueError(f"PARAM_MISSING: 存在未匹配参数（{names}），请重新检查预设")
            updates = list(plan["_updates"])
            missing = [str(m["name"]) for m in plan["missing"]]
        else:
            updates, missing = _build_param_updates(preset.get("params"), detail)
            if not updates:
                if missing:
                    raise ValueError("预设参数与 Notebook 中的可调参数不匹配：" + "、".join(missing))
                raise ValueError("预设中没有可应用的参数")

        updated = notebook_manager.update_notebook_params(notebook_id, updates)
        updated["applied"] = True
        updated["preset_id"] = preset_id
        updated["preset_name"] = preset["name"]
        updated["applied_params"] = sorted({str(item["name"]) for item in updates})
        updated["missing_params"] = missing
        return updated


def _is_real_runtime(rt: dict[str, Any]) -> bool:
    return bool(
        str(rt.get("id") or "")
        and rt.get("encrypted_proxy_url")
        and rt.get("encrypted_proxy_token")
    )


def _accelerator_from_runtime(rt: dict[str, Any]) -> str:
    tier = str(rt.get("gpu_tier") or "").upper()
    for prefix in ("G4", "H100", "A100", "L4", "T4", "CPU"):
        if tier.startswith(prefix):
            return prefix
    return "T4"


def _package_runtime_outputs(runtime_id: str, job_id: str, item_index: int) -> dict[str, Any]:
    """Package runtime outputs into ``data/downloads``; raises on failure for the caller to record."""
    with db_cursor() as cur:
        rt_row = cur.execute("SELECT * FROM runtimes WHERE id = ?", (runtime_id,)).fetchone()
        if not rt_row:
            raise KeyError("未找到目标显卡实例")
        rt = dict(rt_row)

    DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"queue_{job_id}_{item_index}_{stamp}.zip"
    zip_path = (DOWNLOADS_DIR / filename).resolve()

    if _is_real_runtime(rt):
        from .colab_driver import exec_python_on_real_colab_runtime_sync

        py_pack = (
            "import base64, io, os, zipfile\n"
            "root = os.path.realpath('/content')\n"
            "target = os.path.realpath('/content/ComfyUI/output')\n"
            "buf = io.BytesIO()\n"
            "count = 0\n"
            "with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:\n"
            "    if os.path.isdir(target):\n"
            "        files = []\n"
            "        for r, _, fns in os.walk(target):\n"
            "            for fn in fns:\n"
            "                fp = os.path.join(r, fn)\n"
            "                try:\n"
            "                    files.append((os.path.getmtime(fp), fp, os.path.relpath(fp, target)))\n"
            "                except OSError:\n"
            "                    pass\n"
            "        files.sort(reverse=True)\n"
            "        total_b = 0\n"
            "        for _, fp, rel in files[:30]:\n"
            "            sz = os.path.getsize(fp)\n"
            "            if total_b + sz > 45 * 1024 * 1024:\n"
            "                continue\n"
            "            zf.write(fp, rel)\n"
            "            total_b += sz\n"
            "            count += 1\n"
            "print(str(count) + '|' + base64.b64encode(buf.getvalue()).decode('ascii'))\n"
        )
        raw = exec_python_on_real_colab_runtime_sync(rt, py_pack, 60.0)
        if not raw or "|" not in raw:
            raise RuntimeError("从远端 Colab 容器打包输出失败")
        count_str, b64_zip = raw.strip().splitlines()[-1].split("|", 1)
        zip_bytes = base64.b64decode(b64_zip)
        file_count = int(count_str)
        zip_path.write_bytes(zip_bytes)
    else:
        with db_cursor() as cur:
            wf = rows_to_dicts(
                cur.execute(
                    "SELECT path, content FROM workbench_files WHERE runtime_id = ? AND is_dir = 0",
                    (runtime_id,),
                ).fetchall()
            )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for item in wf:
                entry = str(item["path"]).lstrip("/")
                if not entry or ".." in Path(entry).parts:
                    continue
                zf.writestr(entry, item.get("content") or "")
        zip_path.write_bytes(buf.getvalue())
        file_count = len(wf)

    return {
        "packed": True,
        "filename": filename,
        "file_count": file_count,
        "size_bytes": zip_path.stat().st_size,
        "local_path": str(zip_path),
        "download_url": f"/api/runtimes/downloads/{filename}",
    }


async def _notify_queue_step(
    job_id: str,
    step_number: int,
    total_steps: int,
    item: dict[str, Any],
    status: str,
    error: str = "",
) -> dict[str, Any]:
    title = "魔鬼colab辅助 · Notebook 队列"
    label = item.get("name") or item.get("notebook_id") or "未命名剧本"
    status_cn = {
        "completed": "已完成",
        "failed": "执行失败",
        "stopped": "已停止",
        "skipped": "已跳过",
    }.get(status, status)
    message = f"队列 {job_id} · 步骤 {step_number}/{total_steps}「{label}」{status_cn}"
    if error:
        message += f"：{error[:180]}"
    try:
        result = await send_windows_desktop_notification(title, message)
        return result if isinstance(result, dict) else {"ok": bool(result)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


class NotebookQueueRunner:
    """Persistent, serial notebook queue worker.

    The worker owns a dedicated daemon event loop so jobs work both inside FastAPI and
    from plain sync test/client code.  A job never calls any runtime-stop API and always
    starts notebook code with ``auto_stop_runtime=False``.
    """

    def __init__(self) -> None:
        self._state_lock = threading.RLock()
        self._worker_thread: threading.Thread | None = None
        self._active_job_id: str | None = None
        self._stop_event = threading.Event()
        self._poll_interval_sec = 0.2

    def _worker_alive(self) -> bool:
        return self._worker_thread is not None and self._worker_thread.is_alive()

    def _start_worker_locked(self) -> None:
        if self._worker_alive():
            return
        thread = threading.Thread(
            target=self._thread_main,
            name="devil-colab-notebook-queue",
            daemon=True,
        )
        self._worker_thread = thread
        thread.start()

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._worker_loop())
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            try:
                loop.close()
            finally:
                with self._state_lock:
                    if self._worker_thread is threading.current_thread():
                        self._worker_thread = None
                    self._active_job_id = None

    def _claim_next_job_locked(self) -> dict[str, Any] | None:
        ensure_tables()
        with db_cursor() as cur:
            row = cur.execute(
                """
                SELECT * FROM notebook_queue_jobs
                WHERE status = 'queued'
                ORDER BY created_at ASC, rowid ASC
                LIMIT 1
                """
            ).fetchone()
            if not row:
                return None
            now_iso = utc_now_iso()
            cur.execute(
                """
                UPDATE notebook_queue_jobs
                SET status = 'running', current_index = 0, started_at = ?, finished_at = NULL,
                    results_json = '[]'
                WHERE id = ?
                """,
                (now_iso, row["id"]),
            )
            claimed = cur.execute(
                "SELECT * FROM notebook_queue_jobs WHERE id = ?",
                (row["id"],),
            ).fetchone()
        return _job_from_row(claimed)

    async def _worker_loop(self) -> None:
        while True:
            with self._state_lock:
                job = self._claim_next_job_locked()
                if job is None:
                    self._worker_thread = None
                    return
                self._active_job_id = job["id"]
                self._stop_event.clear()
            try:
                await self._run_job(job)
            except Exception as exc:
                self._mark_job_failed(job["id"], str(exc))
            finally:
                with self._state_lock:
                    self._active_job_id = None
                    self._stop_event.clear()

    def _mark_job_failed(self, job_id: str, error: str) -> None:
        now_iso = utc_now_iso()
        with db_cursor() as cur:
            row = cur.execute(
                "SELECT results_json FROM notebook_queue_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            results = _json_loads(row["results_json"], []) if row else []
            results.append(
                {
                    "status": "failed",
                    "stage": "queue_worker",
                    "error": error,
                    "finished_at": now_iso,
                }
            )
            cur.execute(
                """
                UPDATE notebook_queue_jobs
                SET status = 'failed', results_json = ?, finished_at = ?
                WHERE id = ?
                """,
                (json.dumps(results, ensure_ascii=False), now_iso, job_id),
            )

    def _save_progress(
        self,
        job_id: str,
        results: list[dict[str, Any]],
        current_index: int | None = None,
        status: str | None = None,
        finished_at: str | None = None,
    ) -> None:
        sets = ["results_json = ?"]
        vals: list[Any] = [json.dumps(results, ensure_ascii=False)]
        if current_index is not None:
            sets.append("current_index = ?")
            vals.append(int(current_index))
        if status is not None:
            sets.append("status = ?")
            vals.append(status)
        if finished_at is not None:
            sets.append("finished_at = ?")
            vals.append(finished_at)
        vals.append(job_id)
        with db_cursor() as cur:
            cur.execute(
                f"UPDATE notebook_queue_jobs SET {', '.join(sets)} WHERE id = ?",
                vals,
            )

    async def _wait_runner_idle(self, stop_requested: bool = True) -> bool:
        """Wait until the global notebook runner is free. Returns False when queue stop was requested."""
        while notebook_runner.is_running():
            if stop_requested and self._stop_event.is_set():
                return False
            await asyncio.sleep(self._poll_interval_sec)
        return not (stop_requested and self._stop_event.is_set())

    async def _run_job(self, job: dict[str, Any]) -> None:
        job_id = job["id"]
        runtime_id = job["runtime_id"]
        items: list[dict[str, Any]] = list(job.get("items") or [])
        results: list[dict[str, Any]] = []
        total = len(items)
        auto_zip = bool(job.get("auto_zip_outputs"))
        notify = bool(job.get("notify_on_step"))

        with db_cursor() as cur:
            rt_row = cur.execute("SELECT * FROM runtimes WHERE id = ?", (runtime_id,)).fetchone()
        runtime_missing_error = "" if rt_row else "目标显卡实例不存在"

        for index, item in enumerate(items):
            if self._stop_event.is_set():
                for rest_index in range(index, total):
                    rest_item = items[rest_index]
                    results.append(
                        {
                            "index": rest_index,
                            "notebook_id": rest_item.get("notebook_id", ""),
                            "name": rest_item.get("name") or rest_item.get("notebook_id", ""),
                            "preset_id": rest_item.get("preset_id"),
                            "status": "skipped",
                            "error": "队列任务已手动停止",
                            "finished_at": utc_now_iso(),
                        }
                    )
                self._save_progress(
                    job_id,
                    results,
                    current_index=index,
                    status="stopped",
                    finished_at=utc_now_iso(),
                )
                return

            self._save_progress(job_id, results, current_index=index)
            started_at = utc_now_iso()
            t0 = time.monotonic()
            item_label = str(item.get("name") or item.get("notebook_id") or "未命名剧本")
            result: dict[str, Any] = {
                "index": index,
                "notebook_id": item.get("notebook_id", ""),
                "name": item_label,
                "preset_id": item.get("preset_id"),
                "status": "running",
                "started_at": started_at,
            }

            run_id = ""
            try:
                with db_cursor() as cur:
                    rt_row = cur.execute("SELECT * FROM runtimes WHERE id = ?", (runtime_id,)).fetchone()
                if not rt_row:
                    result["error_code"] = "RUNTIME_MISSING"
                    raise KeyError(runtime_missing_error or "目标显卡实例不存在")
                rt = dict(rt_row)
                if rt.get("status") != "running":
                    result["error_code"] = "RUNTIME_NOT_RUNNING"
                    raise ValueError("目标显卡实例未在运行，无法继续执行队列步骤")

                notebook_id = str(item.get("notebook_id") or "")
                preset_id = item.get("preset_id")
                if preset_id:
                    applied = apply_preset_to_notebook(notebook_id, str(preset_id))
                    result["preset_applied"] = True
                    result["preset_changed_count"] = applied.get("changed_count", 0)
                    result["missing_params"] = applied.get("missing_params", [])

                detail = notebook_manager.load_notebook_detail(notebook_id)
                result["notebook_name"] = detail.get("name") or notebook_id
                result["name"] = item.get("name") or detail.get("name") or notebook_id

                if not await self._wait_runner_idle():
                    raise _QueueStopped("队列任务已手动停止")

                exec_mode = "colab_kernel" if _is_real_runtime(rt) else "dry_run"
                result["exec_mode"] = exec_mode
                cell_indices = [int(x) for x in (item.get("cell_indices") or [])]
                start_info = await notebook_runner.start_run(
                    notebook_id=notebook_id,
                    cell_indices=cell_indices,
                    runtime_id=runtime_id,
                    exec_mode=exec_mode,
                    account_id=str(rt.get("account_id") or ""),
                    accelerator=_accelerator_from_runtime(rt),
                    high_ram=bool(rt.get("high_ram", 1)),
                    auto_stop_runtime=False,
                )
                run_id = str((start_info or {}).get("run_id") or "")
                result["run_id"] = run_id

                while notebook_runner.is_running():
                    if self._stop_event.is_set():
                        try:
                            await notebook_runner.stop_run()
                        except Exception:
                            pass
                        break
                    await asyncio.sleep(self._poll_interval_sec)

                run_status = ""
                with db_cursor() as cur:
                    run_row = cur.execute(
                        "SELECT status FROM notebook_runs WHERE id = ?",
                        (run_id,),
                    ).fetchone()
                    if run_row:
                        run_status = str(run_row["status"])
                result["run_status"] = run_status

                if self._stop_event.is_set():
                    result["status"] = "stopped"
                    result["error_code"] = "QUEUE_STOPPED"
                    result["error"] = "队列任务已手动停止"
                    # The notebook runner has been stopped, but the GPU/runtime remains alive.
                elif run_status == "completed":
                    result["status"] = "completed"
                elif run_status == "stopped":
                    result["status"] = "failed"
                    result["error_code"] = "STEP_RUN_FAILED"
                    result["error"] = "Notebook 执行被外部停止"
                else:
                    result["status"] = "failed"
                    result["error_code"] = "STEP_RUN_FAILED"
                    result["error"] = f"Notebook 执行未成功完成（状态：{run_status or 'unknown'}）"
            except _QueueStopped as exc:
                result["status"] = "stopped"
                result["error_code"] = "QUEUE_STOPPED"
                result["error"] = str(exc)
            except Exception as exc:
                if self._stop_event.is_set():
                    result["status"] = "stopped"
                    result["error_code"] = "QUEUE_STOPPED"
                    result["error"] = "队列任务已手动停止"
                else:
                    result["status"] = "failed"
                    if "error_code" not in result:
                        result["error_code"] = classify_error_code(exc)
                    result["error"] = str(exc)

            result["finished_at"] = utc_now_iso()
            result["elapsed_sec"] = round(time.monotonic() - t0, 3)

            if result["status"] == "completed" and auto_zip:
                try:
                    result["output_zip"] = await asyncio.to_thread(
                        _package_runtime_outputs,
                        runtime_id,
                        job_id,
                        index,
                    )
                except Exception as exc:
                    result["output_zip_error"] = str(exc)

            if notify:
                try:
                    result["notification"] = await _notify_queue_step(
                        job_id,
                        index + 1,
                        total,
                        {"name": result.get("name"), "notebook_id": result.get("notebook_id")},
                        str(result["status"]),
                        str(result.get("error") or ""),
                    )
                except Exception as exc:
                    result["notification_error"] = str(exc)

            results.append(result)
            self._save_progress(job_id, results, current_index=index)

            if result["status"] == "stopped":
                for rest_index in range(index + 1, total):
                    rest_item = items[rest_index]
                    results.append(
                        {
                            "index": rest_index,
                            "notebook_id": rest_item.get("notebook_id", ""),
                            "name": rest_item.get("name") or rest_item.get("notebook_id", ""),
                            "preset_id": rest_item.get("preset_id"),
                            "status": "skipped",
                            "error": "队列任务已手动停止",
                            "finished_at": utc_now_iso(),
                        }
                    )
                self._save_progress(
                    job_id,
                    results,
                    current_index=index,
                    status="stopped",
                    finished_at=utc_now_iso(),
                )
                return

        completed_count = sum(1 for r in results if r.get("status") == "completed")
        if total and completed_count == total:
            final_status = "completed"
        elif completed_count == 0:
            final_status = "failed"
        else:
            final_status = "partial"

        self._save_progress(
            job_id,
            results,
            current_index=max(0, total - 1),
            status=final_status,
            finished_at=utc_now_iso(),
        )

    def preflight_queue(
        self,
        runtime_id: str,
        items: list[dict[str, Any]],
        auto_zip_outputs: bool = True,
        notify_on_step: bool = True,
    ) -> dict[str, Any]:
        """Strictly read-only preflight check for a serial queue (zero DB writes, zero cloud calls)."""
        ensure_tables()
        clean_runtime_id = str(runtime_id or "").strip()
        errors: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        step_summaries: list[dict[str, Any]] = []
        revision_parts: list[str] = [clean_runtime_id, str(bool(auto_zip_outputs)), str(bool(notify_on_step))]

        rt_dict: dict[str, Any] | None = None
        rt_is_real = False

        with db_cursor() as cur:
            if not clean_runtime_id:
                errors.append({"index": None, "code": "RUNTIME_MISSING", "severity": "error", "message": "未选择目标显卡实例"})
            else:
                rt_row = cur.execute("SELECT * FROM runtimes WHERE id = ?", (clean_runtime_id,)).fetchone()
                if not rt_row:
                    errors.append({"index": None, "code": "RUNTIME_MISSING", "severity": "error", "message": "未找到目标显卡实例"})
                else:
                    rt_dict = dict(rt_row)
                    rt_status = str(rt_dict.get("status") or "")
                    revision_parts.append(f"rt:{rt_status}:{rt_dict.get('updated_at') or ''}")
                    if rt_status != "running":
                        errors.append(
                            {
                                "index": None,
                                "code": "RUNTIME_NOT_RUNNING",
                                "severity": "error",
                                "message": "目标显卡实例未在运行，请先确认实例状态",
                            }
                        )
                    rt_is_real = _is_real_runtime(rt_dict)
                    if not rt_is_real:
                        warnings.append(
                            {
                                "index": None,
                                "code": "SIMULATED_RUNTIME",
                                "severity": "warning",
                                "message": "目标实例为本地模拟/干跑模式，不会连接云端内核",
                            }
                        )
                    age_min = _parse_iso_age_minutes(rt_dict.get("updated_at"))
                    if age_min is not None and age_min >= _STALE_RUNTIME_MINUTES:
                        warnings.append(
                            {
                                "index": None,
                                "code": "STALE_RUNTIME_STATE",
                                "severity": "warning",
                                "message": f"实例状态已超过 {int(age_min)} 分钟未刷新，建议核对后再启动",
                            }
                        )

            if not isinstance(items, list) or not items:
                errors.append({"index": None, "code": "NOTEBOOK_MISSING", "severity": "error", "message": "队列至少需要一个剧本步骤"})
                items = []

            sim_nb_states: dict[str, tuple[dict[str, Any], str]] = {}

            for index, raw_item in enumerate(items):
                step_errors: list[dict[str, Any]] = []
                step_warnings: list[dict[str, Any]] = []
                notebook_id = str((raw_item or {}).get("notebook_id") or "").strip() if isinstance(raw_item, dict) else ""
                preset_id_raw = (raw_item or {}).get("preset_id") if isinstance(raw_item, dict) else None
                preset_id = str(preset_id_raw).strip() if preset_id_raw else None
                cell_indices = (raw_item or {}).get("cell_indices") if isinstance(raw_item, dict) else None
                revision_parts.append(f"item:{index}:{notebook_id}:{preset_id or ''}:{cell_indices}")

                if not notebook_id:
                    err = {"index": index, "code": "NOTEBOOK_MISSING", "severity": "error", "message": f"第 {index + 1} 项缺少 notebook_id"}
                    step_errors.append(err)
                    errors.append(err)
                    step_summaries.append({"index": index, "notebook_id": "", "preset_id": preset_id, "ok": False, "errors": step_errors, "warnings": step_warnings})
                    continue

                if notebook_id not in sim_nb_states:
                    try:
                        nb_obj, _, _, nb_sha = _load_notebook_snapshot(notebook_id)
                        sim_nb_states[notebook_id] = (nb_obj, nb_sha)
                        revision_parts.append(f"nb:{notebook_id}:{nb_sha}")
                    except (KeyError, FileNotFoundError, ValueError, json.JSONDecodeError):
                        err = {"index": index, "code": "NOTEBOOK_MISSING", "severity": "error", "message": f"第 {index + 1} 项剧本或受管副本文件缺失"}
                        step_errors.append(err)
                        errors.append(err)
                        step_summaries.append({"index": index, "notebook_id": notebook_id, "preset_id": preset_id, "ok": False, "errors": step_errors, "warnings": step_warnings})
                        continue

                sim_nb, sim_sha = sim_nb_states[notebook_id]
                cell_count = len(sim_nb.get("cells") or [])
                if cell_indices is not None:
                    if not isinstance(cell_indices, list):
                        err = {"index": index, "code": "INVALID_CELL_INDEX", "severity": "error", "message": f"第 {index + 1} 项 cell_indices 必须是整数列表"}
                        step_errors.append(err)
                        errors.append(err)
                    else:
                        for raw_ci in cell_indices:
                            if isinstance(raw_ci, bool) or not isinstance(raw_ci, int) or raw_ci < 0 or raw_ci >= cell_count:
                                err = {"index": index, "code": "INVALID_CELL_INDEX", "severity": "error", "message": f"第 {index + 1} 项存在无效单元格序号"}
                                step_errors.append(err)
                                errors.append(err)
                                break

                changed_count = 0
                if preset_id:
                    p_row = cur.execute("SELECT * FROM notebook_param_presets WHERE id = ?", (preset_id,)).fetchone()
                    if not p_row:
                        err = {"index": index, "code": "PRESET_MISSING", "severity": "error", "message": f"第 {index + 1} 项引用的参数预设不存在"}
                        step_errors.append(err)
                        errors.append(err)
                    elif p_row["notebook_id"] != notebook_id:
                        err = {"index": index, "code": "PRESET_MISMATCH", "severity": "error", "message": f"第 {index + 1} 项参数预设不属于该剧本"}
                        step_errors.append(err)
                        errors.append(err)
                    else:
                        preset = _preset_from_row(p_row)
                        revision_parts.append(f"preset:{preset_id}:{preset.get('updated_at') or ''}:{json.dumps(preset.get('params'), ensure_ascii=False, sort_keys=True)}")
                        try:
                            plan = plan_preset_application(sim_nb, notebook_id, preset, notebook_sha=sim_sha, strict_ambiguity=True)
                            changed_count = int(plan["changed_count"])
                            for m in plan["missing"]:
                                err = {
                                    "index": index,
                                    "code": "PARAM_MISSING",
                                    "field": m["name"],
                                    "severity": "error",
                                    "message": f"第 {index + 1} 项缺少参数 {m['name']}",
                                }
                                step_errors.append(err)
                                errors.append(err)
                            for a in plan["ambiguous"]:
                                err = {
                                    "index": index,
                                    "code": "PARAM_AMBIGUOUS",
                                    "field": a["name"],
                                    "cell_indices": a["cell_indices"],
                                    "severity": "error",
                                    "message": f"第 {index + 1} 项参数 {a['name']} 存在多格歧义",
                                }
                                step_errors.append(err)
                                errors.append(err)
                            for inv in plan["invalid"]:
                                err = {
                                    "index": index,
                                    "code": "PARAM_INVALID",
                                    "field": inv["name"],
                                    "severity": "error",
                                    "message": f"第 {index + 1} 项：{inv.get('message') or '参数类型无效'}",
                                }
                                step_errors.append(err)
                                errors.append(err)
                            if plan["can_apply"]:
                                # Propagate simulated edits to subsequent steps targeting the same notebook.
                                sim_nb_states[notebook_id] = (plan["_simulated_nb"], sim_sha)
                        except ValueError as exc:
                            err = {"index": index, "code": "PARAM_INVALID", "severity": "error", "message": f"第 {index + 1} 项预设无效：{exc}"}
                            step_errors.append(err)
                            errors.append(err)

                step_summaries.append(
                    {
                        "index": index,
                        "notebook_id": notebook_id,
                        "preset_id": preset_id,
                        "changed_count": changed_count,
                        "ok": len(step_errors) == 0,
                        "errors": step_errors,
                        "warnings": step_warnings,
                    }
                )

        plan_revision = _sha256_prefix("|".join(revision_parts))
        return {
            "ok": len(errors) == 0,
            "plan_revision": plan_revision,
            "runtime_id": clean_runtime_id,
            "mode": "colab_kernel" if rt_is_real else "dry_run",
            "issues": errors,
            "errors": errors,
            "warnings": warnings,
            "steps": step_summaries,
        }

    def enqueue_job(
        self,
        runtime_id: str,
        items: list[dict[str, Any]],
        auto_zip_outputs: bool = True,
        notify_on_step: bool = True,
        plan_revision: str | None = None,
    ) -> dict[str, Any]:
        """Validate and enqueue a serial notebook job, then wake the background worker."""
        ensure_tables()
        clean_runtime_id = str(runtime_id or "").strip()
        if not clean_runtime_id:
            raise ValueError("runtime_id 不能为空")
        if not isinstance(items, list) or not items:
            raise ValueError("队列至少需要一个 Notebook 步骤")

        with self._state_lock:
            if plan_revision is not None:
                preflight = self.preflight_queue(
                    clean_runtime_id,
                    items,
                    auto_zip_outputs=auto_zip_outputs,
                    notify_on_step=notify_on_step,
                )
                if preflight["plan_revision"] != str(plan_revision).strip():
                    raise RevisionConflictError("队列预检结果已失效（实例、剧本或预设已变化），请重新检查队列")
                if not preflight["ok"]:
                    first = preflight["errors"][0]
                    raise ValueError(f"{first.get('code', 'PREFLIGHT_FAILED')}: {first.get('message', '队列检查未通过')}")

        with db_cursor() as cur:
            rt_row = cur.execute("SELECT * FROM runtimes WHERE id = ?", (clean_runtime_id,)).fetchone()
            if not rt_row:
                raise KeyError("未找到目标显卡实例")
            if rt_row["status"] != "running":
                raise ValueError("目标显卡实例未在运行，无法加入队列")

            normalized_items: list[dict[str, Any]] = []
            for raw_item in items:
                if not isinstance(raw_item, dict):
                    raise ValueError("队列步骤必须是对象")
                notebook_id = str(raw_item.get("notebook_id") or "").strip()
                if not notebook_id:
                    raise ValueError("队列步骤缺少 notebook_id")
                nb_row = cur.execute(
                    "SELECT id, name FROM notebooks WHERE id = ?",
                    (notebook_id,),
                ).fetchone()
                if not nb_row:
                    raise KeyError(f"Notebook 不存在：{notebook_id}")

                preset_id = raw_item.get("preset_id")
                preset_id = str(preset_id).strip() if preset_id else None
                if preset_id:
                    p_row = cur.execute(
                        "SELECT id, notebook_id FROM notebook_param_presets WHERE id = ?",
                        (preset_id,),
                    ).fetchone()
                    if not p_row:
                        raise KeyError(f"参数预设不存在：{preset_id}")
                    if p_row["notebook_id"] != notebook_id:
                        raise ValueError(f"参数预设 {preset_id} 不属于 Notebook {notebook_id}")

                cell_indices = raw_item.get("cell_indices")
                if cell_indices is None:
                    clean_cells: list[int] = []
                elif isinstance(cell_indices, list):
                    try:
                        clean_cells = [int(x) for x in cell_indices]
                    except (TypeError, ValueError) as exc:
                        raise ValueError("cell_indices 必须是整数列表") from exc
                    if any(x < 0 for x in clean_cells):
                        raise ValueError("cell_indices 不能包含负数")
                else:
                    raise ValueError("cell_indices 必须是整数列表")

                item_name = str(raw_item.get("name") or nb_row["name"] or notebook_id).strip()
                normalized_items.append(
                    {
                        "notebook_id": notebook_id,
                        "preset_id": preset_id,
                        "cell_indices": clean_cells,
                        "name": item_name,
                    }
                )

            job_id = new_id("nbq")
            now_iso = utc_now_iso()
            cur.execute(
                """
                INSERT INTO notebook_queue_jobs (
                    id, runtime_id, status, items_json, current_index,
                    auto_zip_outputs, notify_on_step, results_json,
                    created_at, started_at, finished_at
                ) VALUES (?, ?, 'queued', ?, 0, ?, ?, '[]', ?, NULL, NULL)
                """,
                (
                    job_id,
                    clean_runtime_id,
                    json.dumps(normalized_items, ensure_ascii=False),
                    1 if auto_zip_outputs else 0,
                    1 if notify_on_step else 0,
                    now_iso,
                ),
            )
            row = cur.execute(
                "SELECT * FROM notebook_queue_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()

        with self._state_lock:
            self._start_worker_locked()
        return _job_from_row(row)

    def get_queue_state(self) -> dict[str, Any]:
        """Return persisted jobs, active marker and status counts."""
        ensure_tables()
        with db_cursor() as cur:
            rows = cur.execute(
                "SELECT * FROM notebook_queue_jobs ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
        jobs = [_job_from_row(row) for row in rows]
        counts: dict[str, int] = {
            "queued": 0,
            "running": 0,
            "completed": 0,
            "partial": 0,
            "failed": 0,
            "stopped": 0,
        }
        for job in jobs:
            st = str(job.get("status") or "unknown")
            counts[st] = counts.get(st, 0) + 1
        with self._state_lock:
            active_job_id = self._active_job_id
            worker_running = self._worker_alive()
        active_job = next((j for j in jobs if j["id"] == active_job_id), None)
        return {
            "running": bool(active_job_id or worker_running),
            "worker_alive": worker_running,
            "active_job_id": active_job_id,
            "active_job": active_job,
            "jobs": jobs,
            "counts": counts,
            "total": len(jobs),
            "updated_at": utc_now_iso(),
        }

    def stop_active_job(self) -> dict[str, Any]:
        """Stop the active job and its notebook run without touching the GPU runtime."""
        ensure_tables()
        with self._state_lock:
            job_id = self._active_job_id
            if job_id:
                self._stop_event.set()
        if not job_id:
            return {
                "stopped": False,
                "stopping": False,
                "active_job_id": None,
                "message": "当前没有正在执行的队列任务",
            }

        # Let the worker observe the signal and finish its notebook-run cancellation.
        deadline = time.monotonic() + 8.0
        status = "running"
        while time.monotonic() < deadline:
            with db_cursor() as cur:
                row = cur.execute(
                    "SELECT status FROM notebook_queue_jobs WHERE id = ?",
                    (job_id,),
                ).fetchone()
            if not row:
                status = "missing"
                break
            status = str(row["status"])
            if status != "running":
                break
            time.sleep(0.1)

        return {
            "stopped": status == "stopped",
            "stopping": status == "running",
            "active_job_id": job_id,
            "status": status,
            "message": "队列步骤已停止；算力卡保持运行，未执行任何停止或释放操作",
        }

    def delete_job(self, job_id: str) -> dict[str, Any]:
        """Delete a non-running job record."""
        ensure_tables()
        with self._state_lock:
            if job_id == self._active_job_id:
                raise ValueError("正在执行中的队列任务不能直接删除，请先停止")
        with db_cursor() as cur:
            row = cur.execute(
                "SELECT status FROM notebook_queue_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if not row:
                raise KeyError("队列任务不存在")
            if row["status"] == "running":
                raise ValueError("正在执行中的队列任务不能直接删除，请先停止")
            cur.execute("DELETE FROM notebook_queue_jobs WHERE id = ?", (job_id,))
        return {"deleted": True, "job_id": job_id}


class _QueueStopped(Exception):
    pass


def build_queue_job_report(job_id: str) -> dict[str, Any]:
    """Generate a strict whitelist, anonymized troubleshooting report for a single queue job.

    Never serializes raw job rows, notebook names, file paths, parameter values, outputs,
    headers, or raw exception strings. Performs zero writes or cloud calls.
    """
    ensure_tables()
    clean_job_id = str(job_id or "").strip()
    with db_cursor() as cur:
        row = cur.execute(
            "SELECT id, status, items_json, results_json, started_at, finished_at FROM notebook_queue_jobs WHERE id = ?",
            (clean_job_id,),
        ).fetchone()
    if not row:
        raise KeyError("队列任务不存在")

    items = _json_loads(row["items_json"], [])
    if not isinstance(items, list):
        items = []
    results = _json_loads(row["results_json"], [])
    if not isinstance(results, list):
        results = []

    raw_job_status = str(row["status"] or "").strip().lower()
    job_status = raw_job_status if raw_job_status in _ALLOWED_REPORT_STATUSES else "unknown"

    nb_aliases: dict[str, str] = {}

    def alias_for(raw_nb_id: Any) -> str:
        key = str(raw_nb_id or "").strip()
        if not key:
            return "NB-00"
        if key not in nb_aliases:
            nb_aliases[key] = f"NB-{len(nb_aliases) + 1:02d}"
        return nb_aliases[key]

    by_index: dict[int, dict[str, Any]] = {}
    for res in results:
        if isinstance(res, dict) and isinstance(res.get("index"), int):
            by_index[res["index"]] = res

    step_count = max(len(items), len(results))
    steps: list[dict[str, Any]] = []
    total_elapsed = 0.0
    job_mode = "unknown"

    for idx in range(step_count):
        item = items[idx] if idx < len(items) and isinstance(items[idx], dict) else {}
        res = by_index.get(idx) or (results[idx] if idx < len(results) and isinstance(results[idx], dict) else {})
        nb_alias = alias_for(item.get("notebook_id") or res.get("notebook_id"))
        raw_step_status = str(res.get("status") or ("queued" if job_status == "queued" else "skipped")).strip().lower()
        step_status = raw_step_status if raw_step_status in _ALLOWED_REPORT_STATUSES else "unknown"

        raw_mode = str(res.get("exec_mode") or "").strip().lower()
        step_mode = raw_mode if raw_mode in _ALLOWED_REPORT_MODES else "unknown"
        if job_mode == "unknown" and step_mode != "unknown":
            job_mode = step_mode

        raw_elapsed = res.get("elapsed_sec")
        elapsed_sec = round(float(raw_elapsed), 2) if isinstance(raw_elapsed, (int, float)) and raw_elapsed >= 0 else 0.0
        total_elapsed += elapsed_sec

        error_code: str | None = None
        suggestion: str | None = None
        if step_status in {"failed", "stopped"} or res.get("error") or res.get("error_code"):
            error_code = classify_error_code(res.get("error"), explicit_code=res.get("error_code"))
            suggestion = ERROR_CODE_ADVICE.get(error_code, ERROR_CODE_ADVICE["UNKNOWN"])
        elif res.get("missing_params"):
            error_code = "PARAM_MISSING"
            suggestion = ERROR_CODE_ADVICE["PARAM_MISSING"]

        steps.append(
            {
                "step": idx + 1,
                "notebook_alias": nb_alias,
                "status": step_status,
                "elapsed_sec": elapsed_sec,
                "mode": step_mode,
                "error_code": error_code,
                "suggestion": suggestion,
            }
        )

    total_elapsed = round(total_elapsed, 2)
    job_error_code: str | None = None
    if job_status == "failed" and not any(s.get("error_code") for s in steps):
        job_error_code = "UNKNOWN"

    lines = [
        "# 魔鬼colab辅助 · 脱敏排障报告",
        "",
        f"- 应用版本：{APP_VERSION}",
        f"- 任务状态：{job_status}",
        f"- 执行模式：{job_mode}",
        f"- 步骤数：{len(steps)}",
        f"- 累计耗时：{total_elapsed:.2f}s",
    ]
    if job_error_code:
        lines.append(f"- 任务错误码：{job_error_code} · {ERROR_CODE_ADVICE.get(job_error_code, ERROR_CODE_ADVICE['UNKNOWN'])}")
    lines.append("")
    lines.append("## 步骤摘要")
    for s in steps:
        base = f"- 步骤 {s['step']:02d} · {s['notebook_alias']} · {s['status']} · {s['elapsed_sec']:.2f}s"
        if s["error_code"]:
            base += f" · {s['error_code']} · {s['suggestion']}"
        lines.append(base)
    markdown = "\n".join(lines)

    return {
        "app_version": APP_VERSION,
        "job_status": job_status,
        "mode": job_mode,
        "total_steps": len(steps),
        "elapsed_sec": total_elapsed,
        "error_code": job_error_code,
        "error_suggestion": ERROR_CODE_ADVICE.get(job_error_code) if job_error_code else None,
        "steps": steps,
        "markdown": markdown,
    }


notebook_queue_runner = NotebookQueueRunner()
