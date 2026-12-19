"""Notebook parameter presets and a lightweight persistent serial execution queue.

This module is intentionally self-contained and creates its own tables lazily.  It never
stops or releases a Colab GPU runtime: queue jobs only reuse an already acquired runtime
and always call the notebook runner with ``auto_stop_runtime=False``.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import posixpath
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from . import notebook_manager
from .config import DOWNLOADS_DIR
from .database import db_cursor, new_id, rows_to_dicts, utc_now_iso
from .notebook_manager import notebook_runner
from .notifier import send_windows_desktop_notification

_PRESETS_TABLE = "notebook_param_presets"
_QUEUE_TABLE = "notebook_queue_jobs"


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


def apply_preset_to_notebook(notebook_id: str, preset_id: str) -> dict[str, Any]:
    """Apply a preset to the notebook's managed copy via ``update_notebook_params``."""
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

    detail = notebook_manager.load_notebook_detail(notebook_id)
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
                if not rt_row:
                    raise KeyError(runtime_missing_error)
                rt = dict(rt_row)
                if rt.get("status") != "running":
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
                    result["error"] = "队列任务已手动停止"
                    # The notebook runner has been stopped, but the GPU/runtime remains alive.
                elif run_status == "completed":
                    result["status"] = "completed"
                elif run_status == "stopped":
                    result["status"] = "failed"
                    result["error"] = "Notebook 执行被外部停止"
                else:
                    result["status"] = "failed"
                    result["error"] = f"Notebook 执行未成功完成（状态：{run_status or 'unknown'}）"
            except _QueueStopped as exc:
                result["status"] = "stopped"
                result["error"] = str(exc)
            except Exception as exc:
                if self._stop_event.is_set():
                    result["status"] = "stopped"
                    result["error"] = "队列任务已手动停止"
                else:
                    result["status"] = "failed"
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

    def enqueue_job(
        self,
        runtime_id: str,
        items: list[dict[str, Any]],
        auto_zip_outputs: bool = True,
        notify_on_step: bool = True,
    ) -> dict[str, Any]:
        """Validate and enqueue a serial notebook job, then wake the background worker."""
        ensure_tables()
        clean_runtime_id = str(runtime_id or "").strip()
        if not clean_runtime_id:
            raise ValueError("runtime_id 不能为空")
        if not isinstance(items, list) or not items:
            raise ValueError("队列至少需要一个 Notebook 步骤")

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


notebook_queue_runner = NotebookQueueRunner()
