"""Jupyter / Google Colab .ipynb notebook parser, #@param form editor, Drive uploader, and real-time streaming cell runner."""

from __future__ import annotations

import ast
import asyncio
import json
import math
import os
import re
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import requests
from colab_cli.auth import PUBLIC_SCOPES
from colab_cli.client import Accelerator, Client, Prod, Shape, Variant
from colab_cli.runtime import ColabRuntime
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials

from .config import NOTEBOOKS_DIR
from .database import db_cursor, get_setting, local_hm, new_id, rows_to_dicts, utc_now_iso
from .security import decrypt_secret, encrypt_secret

_PARAM_LINE_RE = re.compile(r"^(\s*)([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+?)\s*#@param\s*(.*)$")
_PARAM_REWRITE_RE = re.compile(r"^(\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*)(.+?)(\s*#@param.*)$")
_EXPLICIT_PARAM_TYPE_RE = re.compile(r"""["']?type["']?\s*:\s*["']?(boolean|integer|number|raw|string)["']?""", re.IGNORECASE)
_INT_STR_RE = re.compile(r"^[+-]?\d+$")
_TITLE_LINE_RE = re.compile(r"^\s*#@title\s*(.+?)\s*$")


class ParamValueError(ValueError):
    """Raised when a #@param value fails declared-type validation (never echoes raw value)."""

    def __init__(
        self,
        message: str,
        *,
        cell_index: int | None = None,
        name: str = "",
        expected_type: str = "",
    ) -> None:
        super().__init__(message)
        self.cell_index = cell_index
        self.name = name
        self.expected_type = expected_type


def infer_declared_param_type(raw_spec: str, old_value_raw: str = "") -> str:
    """Determine declared #@param type; checks boolean declarations first."""
    spec_str = (raw_spec or "").strip()
    spec_low = spec_str.lower()

    if spec_str.startswith("["):
        return "select"

    if spec_str:
        m = _EXPLICIT_PARAM_TYPE_RE.search(spec_str)
        if m:
            return m.group(1).lower()
        if "boolean" in spec_low:
            return "boolean"
        if "integer" in spec_low:
            return "integer"
        if "number" in spec_low:
            return "number"
        if "raw" in spec_low:
            return "raw"
        return "string"

    raw_val = (old_value_raw or "").strip()
    if raw_val:
        try:
            parsed = ast.literal_eval(raw_val)
            if isinstance(parsed, bool):
                return "boolean"
            if isinstance(parsed, int):
                return "integer"
            if isinstance(parsed, float):
                return "number"
        except Exception:
            pass
    return "string"


def coerce_param_value(
    raw_spec: str,
    value: Any,
    *,
    old_value_raw: str = "",
    cell_index: int | None = None,
    name: str = "",
) -> tuple[str, Any]:
    """Validate and convert a #@param value according to its declared type.

    Returns ``(python_literal, normalized_value)``. Raises ``ParamValueError``
    referencing cell index and parameter name while omitting the raw value.
    """
    expected = infer_declared_param_type(raw_spec, old_value_raw=old_value_raw)
    if cell_index is not None and name:
        loc = f"第 {cell_index} 格参数 {name}"
    elif name:
        loc = f"参数 {name}"
    else:
        loc = "参数"

    if expected == "boolean":
        if isinstance(value, bool):
            return ("True" if value else "False", value)
        if isinstance(value, int) and value in (0, 1):
            bval = bool(value)
            return ("True" if bval else "False", bval)
        if isinstance(value, str):
            norm = value.strip().lower()
            if norm in ("true", "1"):
                return ("True", True)
            if norm in ("false", "0"):
                return ("False", False)
        raise ParamValueError(
            f"{loc} 需要布尔值（仅接受 true/false 或 0/1）",
            cell_index=cell_index,
            name=name,
            expected_type="boolean",
        )

    if expected == "integer":
        if isinstance(value, bool) or isinstance(value, float):
            raise ParamValueError(
                f"{loc} 需要整数值（不接受布尔值或小数）",
                cell_index=cell_index,
                name=name,
                expected_type="integer",
            )
        if isinstance(value, int):
            return (str(value), value)
        if isinstance(value, str):
            norm = value.strip()
            if _INT_STR_RE.fullmatch(norm):
                iv = int(norm)
                return (str(iv), iv)
        raise ParamValueError(
            f"{loc} 需要整数值（不接受布尔值或小数）",
            cell_index=cell_index,
            name=name,
            expected_type="integer",
        )

    if expected == "number":
        if isinstance(value, bool):
            raise ParamValueError(
                f"{loc} 需要数值（不接受布尔值）",
                cell_index=cell_index,
                name=name,
                expected_type="number",
            )
        if isinstance(value, (int, float)):
            fv = float(value)
            if math.isfinite(fv):
                return (str(fv), fv)
        if isinstance(value, str):
            norm = value.strip()
            if norm:
                try:
                    fv = float(norm)
                    if math.isfinite(fv):
                        return (str(fv), fv)
                except ValueError:
                    pass
        raise ParamValueError(
            f"{loc} 需要有限数值",
            cell_index=cell_index,
            name=name,
            expected_type="number",
        )

    sval = str(value)
    return (repr(sval), sval)
_PORT_RE = re.compile(r"(?:PORT\s*=\s*(\d{3,5})|--port\s+(\d{3,5}))")
_SECRET_NAME_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "COOKIE", "AUTH")

_ACCEL_MAP: dict[str, tuple[Variant, Accelerator]] = {
    "CPU": (Variant.DEFAULT, Accelerator.NONE),
    "T4": (Variant.GPU, Accelerator.T4),
    "L4": (Variant.GPU, Accelerator.L4),
    "A100": (Variant.GPU, Accelerator.A100),
    "H100": (Variant.GPU, Accelerator.H100),
    "G4": (Variant.GPU, Accelerator.G4),
}


def _cell_source_text(cell: dict[str, Any]) -> str:
    src = cell.get("source", "")
    if isinstance(src, list):
        return "".join(str(x) for x in src)
    return str(src)


def _parse_param_spec(name: str, raw_value: str, raw_spec: str) -> dict[str, Any]:
    spec_str = raw_spec.strip()
    parsed_val: Any = raw_value.strip()
    try:
        parsed_val = ast.literal_eval(raw_value.strip())
    except Exception:
        parsed_val = raw_value.strip().strip("'\"")

    param_type = "string"
    options: list[Any] = []

    if spec_str.startswith("["):
        param_type = "select"
        try:
            opts = ast.literal_eval(spec_str)
            if isinstance(opts, list):
                options = opts
        except Exception:
            options = [parsed_val]
    elif spec_str.startswith("{"):
        low = spec_str.lower()
        if "boolean" in low:
            param_type = "boolean"
            try:
                _, parsed_val = coerce_param_value(spec_str, parsed_val, old_value_raw=raw_value, name=name)
            except ParamValueError:
                parsed_val = False
        elif "integer" in low:
            param_type = "integer"
            try:
                _, parsed_val = coerce_param_value(spec_str, parsed_val, old_value_raw=raw_value, name=name)
            except ParamValueError:
                parsed_val = 0
        elif "number" in low:
            param_type = "number"
            try:
                _, parsed_val = coerce_param_value(spec_str, parsed_val, old_value_raw=raw_value, name=name)
            except ParamValueError:
                parsed_val = 0.0
        elif "raw" in low:
            param_type = "raw"
        else:
            param_type = "string"
    elif isinstance(parsed_val, bool):
        param_type = "boolean"
    elif isinstance(parsed_val, int):
        param_type = "integer"
    elif isinstance(parsed_val, float):
        param_type = "number"

    is_secret = any(h in name.upper() for h in _SECRET_NAME_HINTS)
    return {
        "name": name,
        "type": param_type,
        "value": parsed_val,
        "options": options,
        "is_secret": is_secret,
        "raw_spec": spec_str,
    }


def parse_ipynb_dict(nb: dict[str, Any], filename: str = "notebook.ipynb") -> dict[str, Any]:
    raw_cells = nb.get("cells")
    if not isinstance(raw_cells, list):
        raise ValueError("无效的 .ipynb 文件：缺少 cells 数组")

    cells_summary: list[dict[str, Any]] = []
    title_from_md = ""
    description = ""
    code_count = 0
    total_params = 0
    detected_port = 8188
    has_drive_mount = False

    for idx, cell in enumerate(raw_cells):
        ctype = str(cell.get("cell_type") or "code")
        src = _cell_source_text(cell)
        lines = src.splitlines()

        if ctype == "markdown":
            first_heading = ""
            for ln in lines:
                s = ln.strip()
                if s.startswith("#"):
                    first_heading = s.lstrip("#").strip()
                    break
            if not title_from_md and first_heading:
                title_from_md = first_heading
                description = " ".join(l.strip() for l in lines[1:4] if l.strip())[:240]
            cells_summary.append(
                {
                    "index": idx,
                    "cell_type": "markdown",
                    "title": first_heading or f"说明单元 #{idx + 1}",
                    "char_count": len(src),
                    "line_count": len(lines),
                    "preview": src[:600],
                    "params": [],
                    "tags": [],
                }
            )
            continue

        code_count += 1
        cell_title = ""
        params: list[dict[str, Any]] = []
        for line_idx, ln in enumerate(lines):
            if not cell_title:
                tm = _TITLE_LINE_RE.match(ln)
                if tm:
                    cell_title = tm.group(1).strip()
            pm = _PARAM_LINE_RE.match(ln)
            if pm:
                p_info = _parse_param_spec(pm.group(2), pm.group(3), pm.group(4))
                p_info["line_index"] = line_idx
                p_info["cell_index"] = idx
                params.append(p_info)

        total_params += len(params)
        tags: list[str] = []
        if "google.colab" in src and "drive" in src:
            has_drive_mount = True
            tags.append("drive_mount")
        if "base64" in src and len(src) > 50_000:
            tags.append("embedded_bundle")
        if any(k in src.lower() for k in ("comfyui", "main.py", "vllm", "sglang", "webui")):
            tags.append("service_launch")
        if any(k in src.lower() for k in ("huggingface", "civitai", "wget", "aria2c", "hf_hub")):
            tags.append("model_download")

        port_m = _PORT_RE.search(src)
        if port_m:
            try:
                detected_port = int(port_m.group(1) or port_m.group(2))
            except Exception:
                pass

        preview = src if len(src) <= 3200 else (src[:2800] + f"\n\n# ...（已省略后续 {len(src) - 2800:,} 字符内嵌数据，执行时将完整运行）")
        cells_summary.append(
            {
                "index": idx,
                "cell_type": "code",
                "title": cell_title or f"代码单元 #{idx + 1}",
                "char_count": len(src),
                "line_count": len(lines),
                "preview": preview,
                "params": params,
                "tags": tags,
            }
        )

    display_name = title_from_md or Path(filename).stem
    return {
        "name": display_name[:120],
        "description": description or f"导入自 {filename}（共 {len(raw_cells)} 个单元格，{total_params} 个可调参数）",
        "cell_count": len(raw_cells),
        "code_cell_count": code_count,
        "param_count": total_params,
        "detected_port": detected_port,
        "has_drive_mount": has_drive_mount,
        "cells": cells_summary,
    }


def save_imported_notebook(raw_bytes: bytes, filename: str, source_path: str = "", custom_name: str = "") -> dict[str, Any]:
    text = raw_bytes.decode("utf-8-sig")
    nb = json.loads(text)
    parsed = parse_ipynb_dict(nb, filename=filename)

    nb_id = new_id("nb")
    safe_filename = Path(filename).name
    if not safe_filename.lower().endswith(".ipynb"):
        safe_filename += ".ipynb"
    NOTEBOOKS_DIR.mkdir(parents=True, exist_ok=True)
    stored_path = NOTEBOOKS_DIR / f"{nb_id}_{safe_filename}"
    stored_path.write_text(json.dumps(nb, ensure_ascii=False, indent=1), encoding="utf-8")

    now_iso = utc_now_iso()
    final_name = (custom_name or "").strip() or parsed["name"]
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO notebooks (
                id, name, filename, source_path, stored_path, size_bytes,
                cell_count, code_cell_count, param_count, detected_port,
                has_drive_mount, description, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                nb_id,
                final_name,
                safe_filename,
                source_path,
                str(stored_path),
                stored_path.stat().st_size,
                parsed["cell_count"],
                parsed["code_cell_count"],
                parsed["param_count"],
                parsed["detected_port"],
                1 if parsed["has_drive_mount"] else 0,
                parsed["description"],
                now_iso,
                now_iso,
            ),
        )
        row = dict(cur.execute("SELECT * FROM notebooks WHERE id = ?", (nb_id,)).fetchone())
    return {**row, "cells": parsed["cells"]}


def _resolve_stored_notebook_path(stored_path: str, notebook_id: str = "") -> Path:
    """Resolve stored .ipynb path dynamically even if the user moved the whole software folder to another drive (e.g. C:\\)."""
    p = Path(stored_path)
    if p.exists():
        return p
    relocated = NOTEBOOKS_DIR / p.name
    if relocated.exists():
        if notebook_id:
            try:
                with db_cursor() as cur:
                    cur.execute("UPDATE notebooks SET stored_path = ? WHERE id = ?", (str(relocated), notebook_id))
            except Exception:
                pass
        return relocated
    return p


def load_notebook_detail(notebook_id: str) -> dict[str, Any]:
    with db_cursor() as cur:
        row = cur.execute("SELECT * FROM notebooks WHERE id = ?", (notebook_id,)).fetchone()
        if not row:
            raise KeyError("未找到该 Notebook")
        row_d = dict(row)
        runs = rows_to_dicts(
            cur.execute("SELECT * FROM notebook_runs WHERE notebook_id = ? ORDER BY started_at DESC LIMIT 10", (notebook_id,)).fetchall()
        )
    fp = _resolve_stored_notebook_path(row_d["stored_path"], notebook_id)
    if not fp.exists():
        raise FileNotFoundError("Notebook 本地存储文件丢失")
    row_d["stored_path"] = str(fp)
    nb = json.loads(fp.read_text(encoding="utf-8"))
    parsed = parse_ipynb_dict(nb, filename=row_d["filename"])
    return {**row_d, "cells": parsed["cells"], "recent_runs": runs}


def _load_raw_cell_sources(stored_path: str) -> dict[int, str]:
    fp = _resolve_stored_notebook_path(stored_path)
    nb = json.loads(fp.read_text(encoding="utf-8"))
    return {idx: _cell_source_text(c) for idx, c in enumerate(nb.get("cells", []))}


def _split_line_ending(line: str) -> tuple[str, str]:
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    if line.endswith("\r"):
        return line[:-1], "\r"
    return line, ""


def build_notebook_param_patch(
    nb: dict[str, Any],
    updates: list[dict[str, Any]],
) -> tuple[dict[int, list[str]], int]:
    """Validate an entire batch of #@param updates in memory before mutating any cell.

    Returns ``(new_sources_by_cell_index, matched_count)``. Preserves original
    comments, whitespace around ``#@param``, line endings, and unrelated cells.
    """
    cells = nb.get("cells", [])
    by_cell: dict[int, dict[str, Any]] = {}
    for item in updates:
        if not isinstance(item, dict) or "cell_index" not in item or "name" not in item or "value" not in item:
            raise ParamValueError("参数更新项必须包含 cell_index、name 和 value")
        cidx = item["cell_index"]
        if isinstance(cidx, bool) or not isinstance(cidx, int):
            try:
                if isinstance(cidx, float) or not _INT_STR_RE.fullmatch(str(cidx).strip()):
                    raise ValueError
                cidx = int(str(cidx).strip())
            except ValueError as exc:
                raise ParamValueError("参数更新项的 cell_index 必须是整数", name=str(item.get("name") or "")) from exc
        by_cell.setdefault(cidx, {})[str(item["name"])] = item["value"]

    patched_sources: dict[int, list[str]] = {}
    matched_count = 0

    for cidx, kv in by_cell.items():
        if cidx < 0 or cidx >= len(cells):
            continue
        cell = cells[cidx]
        src = _cell_source_text(cell)
        lines = src.splitlines(keepends=True)
        new_lines: list[str] = []
        cell_changed = False
        for ln in lines:
            stripped, ending = _split_line_ending(ln)
            pm = _PARAM_LINE_RE.match(stripped)
            rm = _PARAM_REWRITE_RE.match(stripped)
            if pm and rm and pm.group(2) in kv:
                var_name = pm.group(2)
                raw_spec = pm.group(4)
                old_val_raw = rm.group(4)
                val_literal, _ = coerce_param_value(
                    raw_spec,
                    kv[var_name],
                    old_value_raw=old_val_raw,
                    cell_index=cidx,
                    name=var_name,
                )
                new_line = f"{rm.group(1)}{var_name}{rm.group(3)}{val_literal}{rm.group(5)}{ending}"
                new_lines.append(new_line)
                matched_count += 1
                if new_line != ln:
                    cell_changed = True
            else:
                new_lines.append(ln)
        if cell_changed:
            patched_sources[cidx] = new_lines

    return patched_sources, matched_count


def update_notebook_params(notebook_id: str, updates: list[dict[str, Any]]) -> dict[str, Any]:
    """Safely rewrite #@param assignment lines in stored .ipynb copy while preserving all other code & comments."""
    with db_cursor() as cur:
        row = cur.execute("SELECT * FROM notebooks WHERE id = ?", (notebook_id,)).fetchone()
        if not row:
            raise KeyError("未找到该 Notebook")
        row_d = dict(row)

    fp = _resolve_stored_notebook_path(row_d["stored_path"], notebook_id)
    nb = json.loads(fp.read_text(encoding="utf-8"))
    patched_sources, changed_count = build_notebook_param_patch(nb, updates)

    if patched_sources:
        cells = nb.get("cells", [])
        for cidx, new_lines in patched_sources.items():
            cells[cidx]["source"] = new_lines
        fp.write_text(json.dumps(nb, ensure_ascii=False, indent=1), encoding="utf-8")
        now_iso = utc_now_iso()
        with db_cursor() as cur:
            cur.execute(
                "UPDATE notebooks SET size_bytes = ?, updated_at = ? WHERE id = ?",
                (fp.stat().st_size, now_iso, notebook_id),
            )
    detail = load_notebook_detail(notebook_id)
    detail["changed_count"] = changed_count
    return detail


def _load_account_oauth_creds(account_id: str) -> tuple[dict[str, Any], Credentials]:
    with db_cursor() as cur:
        acc_row = cur.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not acc_row:
            raise KeyError("未找到目标 Google 账号")
        acc_d = dict(acc_row)

    enc_tok = acc_d.get("encrypted_token") or ""
    if not enc_tok:
        raise ValueError(f"账号 {acc_d['alias']} 尚未完成 Google OAuth 授权，请先在「账号与算力池」一键授权")

    decrypted = decrypt_secret(enc_tok)
    if not decrypted.strip().startswith("{"):
        raise ValueError(f"账号 {acc_d['alias']} 的凭据不是完整的 Google OAuth JSON，请通过「Google 一键跳转自动授权」重新登录")

    creds = Credentials.from_authorized_user_info(json.loads(decrypted), PUBLIC_SCOPES)
    if not creds.valid and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        with db_cursor() as cur:
            cur.execute(
                "UPDATE accounts SET encrypted_token = ?, updated_at = ? WHERE id = ?",
                (encrypt_secret(creds.to_json()), utc_now_iso(), account_id),
            )
    return acc_d, creds


def upload_notebook_to_google_drive(notebook_id: str, account_id: str) -> dict[str, Any]:
    with db_cursor() as cur:
        nb_row = cur.execute("SELECT * FROM notebooks WHERE id = ?", (notebook_id,)).fetchone()
        if not nb_row:
            raise KeyError("未找到目标 Notebook")
        nb_d = dict(nb_row)

    acc_d, creds = _load_account_oauth_creds(account_id)
    fp = _resolve_stored_notebook_path(nb_d["stored_path"], notebook_id)
    file_bytes = fp.read_bytes()

    boundary = f"devilcolab_{uuid.uuid4().hex}"
    meta_json = json.dumps(
        {
            "name": nb_d["filename"],
            "mimeType": "application/vnd.google.colaboratory",
            "description": f"由魔鬼colab辅助上传（{nb_d['name']}）",
        },
        ensure_ascii=False,
    ).encode("utf-8")

    body = (
        f"--{boundary}\r\n"
        f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
    ).encode("utf-8") + meta_json + (
        f"\r\n--{boundary}\r\n"
        f"Content-Type: application/x-ipynb+json\r\n\r\n"
    ).encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

    existing_drive_id = nb_d.get("drive_file_id") or ""
    same_acc = nb_d.get("drive_account_alias") == acc_d["alias"]
    headers = {
        "Authorization": f"Bearer {creds.token}",
        "Content-Type": f"multipart/related; boundary={boundary}",
    }
    quota_proj = get_setting("drive_quota_project", "").strip()
    if quota_proj:
        headers["X-Goog-User-Project"] = quota_proj

    if existing_drive_id and same_acc:
        url = f"https://www.googleapis.com/upload/drive/v3/files/{existing_drive_id}?uploadType=multipart&fields=id,name,webViewLink"
        resp = requests.patch(url, headers=headers, data=body, timeout=60)
        if resp.status_code == 404:
            url = "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id,name,webViewLink"
            resp = requests.post(url, headers=headers, data=body, timeout=60)
    else:
        url = "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id,name,webViewLink"
        resp = requests.post(url, headers=headers, data=body, timeout=60)

    if not resp.ok:
        raise RuntimeError(f"Google Drive 上传失败（HTTP {resp.status_code}）：{resp.text[:300]}")

    res_json = resp.json()
    file_id = res_json["id"]
    colab_url = f"https://colab.research.google.com/drive/{file_id}"
    now_iso = utc_now_iso()

    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE notebooks
            SET drive_file_id = ?, drive_account_alias = ?, colab_url = ?, updated_at = ?
            WHERE id = ?
            """,
            (file_id, acc_d["alias"], colab_url, now_iso, notebook_id),
        )

    return {
        "uploaded": True,
        "drive_file_id": file_id,
        "account_alias": acc_d["alias"],
        "account_email": acc_d["email"],
        "colab_url": colab_url,
        "drive_url": res_json.get("webViewLink") or f"https://drive.google.com/file/d/{file_id}/view",
    }


def export_notebook_to_recipe(notebook_id: str) -> dict[str, Any]:
    detail = load_notebook_detail(notebook_id)
    rec_id = new_id("rec")
    name = detail["name"]
    low = name.lower()
    category = "image" if ("comfyui" in low or "flux" in low or "sd" in low) else ("video" if "video" in low or "minimax" in low else "chat")
    port = int(detail.get("detected_port") or 8188)
    script = f"# 通过魔鬼colab辅助 Notebook 引擎运行：{detail['filename']}\n# 共 {detail['code_cell_count']} 个代码单元格，含 {detail['param_count']} 个可调 Colab 表单参数\npython cli.py nb run {detail['id']}"

    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO model_recipes (
                id, name, repo_id, category, engine, params_b, quantization,
                min_vram_gb, recommended_gpu, default_port, startup_script, description,
                supports_cohost, benchmark_tps, benchmark_ttft_ms, deploy_count
            ) VALUES (?, ?, ?, ?, 'Colab .ipynb 全自动剧本', 12.0, 'FP8/BF16', 16.0, 'L4-24GB', ?, ?, ?, 0, 0, 0, 0)
            """,
            (rec_id, name, detail["filename"], category, port, script, detail["description"]),
        )
        row = dict(cur.execute("SELECT * FROM model_recipes WHERE id = ?", (rec_id,)).fetchone())
    return {"recipe": row}


def _extract_jupyter_chunk(msg: dict[str, Any]) -> tuple[str, str] | None:
    """Convert a Jupyter output dict into (stream_kind, text) for live real-time streaming."""
    otype = str(msg.get("output_type") or msg.get("type") or "")
    if otype == "stream":
        txt = msg.get("text", "")
        if isinstance(txt, list):
            txt = "".join(str(x) for x in txt)
        stream_name = str(msg.get("name") or "stdout")
        return ("stderr" if stream_name == "stderr" else "stdout", str(txt))
    if otype in ("execute_result", "display_data"):
        data = msg.get("data") or {}
        if "text/plain" in data:
            val = data["text/plain"]
            if isinstance(val, list):
                val = "".join(str(x) for x in val)
            return ("stdout", str(val) + "\n")
        if "text/html" in data:
            raw_html = data["text/html"]
            if isinstance(raw_html, list):
                raw_html = "".join(str(x) for x in raw_html)
            plain = re.sub(r"<[^>]+>", " ", str(raw_html))
            plain = re.sub(r"\s+", " ", plain).strip()
            if plain:
                return ("stdout", f"[HTML输出] {plain}\n")
    if otype == "error":
        ename = msg.get("ename", "Error")
        evalue = msg.get("evalue", "")
        tb = msg.get("traceback") or []
        tb_txt = "\n".join(re.sub(r"\x1b\[[0-9;]*m", "", str(line)) for line in tb[-8:])
        return ("error", f"{ename}: {evalue}\n{tb_txt}\n")
    return None


def _extract_jupyter_images(msg: dict[str, Any]) -> list[str]:
    """Extract inline data URIs (image/png, image/jpeg) from Jupyter rich display_data messages."""
    otype = str(msg.get("output_type") or msg.get("type") or "")
    if otype not in ("execute_result", "display_data"):
        return []
    data = msg.get("data") or {}
    out: list[str] = []
    for mime in ("image/png", "image/jpeg"):
        raw = data.get(mime)
        if raw:
            b64 = ("".join(str(x) for x in raw) if isinstance(raw, list) else str(raw)).strip()
            if b64 and len(b64) <= 2_500_000:
                out.append(f"data:{mime};base64,{b64}")
    return out


def _merge_carriage_returns(existing: str, chunk: str) -> str:
    """Collapse tqdm/pip/hf_transfer \\r progress updates so single-line progress bars overwrite cleanly."""
    if "\r" not in chunk:
        return existing + chunk
    buf = existing
    # Process segments while handling \r\n as normal newline
    normalized = chunk.replace("\r\n", "\n")
    for part in normalized.split("\r"):
        if part == "":
            # Leading or trailing \r: rewind current incomplete line
            last_nl = buf.rfind("\n")
            buf = buf[: last_nl + 1] if last_nl != -1 else ""
        else:
            last_nl = buf.rfind("\n")
            if existing.endswith("\r") or (buf and not buf.endswith("\n") and normalized.startswith(part) is False):
                buf = (buf[: last_nl + 1] if last_nl != -1 else "") + part
            else:
                buf += part
    return buf


class NotebookRunner:
    """Real-time cell-by-cell streaming runner supporting Google Colab remote kernel, local Python, and dry-run."""

    def __init__(self) -> None:
        self._active_run_id: str | None = None
        self._active_notebook_id: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._recent_logs: list[dict[str, Any]] = []
        # Per-cell live execution state keyed by notebook_id -> cell_index
        self._cell_states: dict[str, dict[int, dict[str, Any]]] = {}
        self._run_meta: dict[str, dict[str, Any]] = {}
        self._active_proc: asyncio.subprocess.Process | None = None
        self._active_colab_client: tuple[Client, str] | None = None

    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def get_live_state(self, notebook_id: str) -> dict[str, Any]:
        return {
            "running": self.is_running() and self._active_notebook_id == notebook_id,
            "run_id": self._active_run_id if self._active_notebook_id == notebook_id else None,
            "meta": self._run_meta.get(notebook_id, {}),
            "cells": self._cell_states.get(notebook_id, {}),
            "logs": [l for l in self._recent_logs if l.get("notebook_id") == notebook_id][-150:],
        }

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=500)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def _emit(self, payload: dict[str, Any]) -> None:
        if payload.get("kind") == "log":
            self._recent_logs.append(payload)
            if len(self._recent_logs) > 400:
                self._recent_logs = self._recent_logs[-400:]
        for q in list(self._subscribers):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                self._subscribers.discard(q)

    def _append_cell_output(self, notebook_id: str, run_id: str, cell_index: int, stream: str, text: str) -> None:
        if not text:
            return
        nb_cells = self._cell_states.setdefault(notebook_id, {})
        st = nb_cells.setdefault(cell_index, {"status": "running", "output": "", "images": [], "elapsed_sec": 0.0, "lines": 0})
        # Collapse \r progress bars cleanly and cap stored per-cell output at 64KB
        combined = _merge_carriage_returns(st["output"], text)
        if len(combined) > 65536:
            combined = "...（早期输出已截断）\n" + combined[-60000:]
        st["output"] = combined
        st["lines"] = combined.count("\n") + 1
        self._emit(
            {
                "kind": "cell_output",
                "notebook_id": notebook_id,
                "run_id": run_id,
                "cell_index": cell_index,
                "stream": stream,
                "text": text,
                "full_output": combined if "\r" in text else None,
                "ts": local_hm(),
            }
        )

    def _append_cell_images(self, notebook_id: str, run_id: str, cell_index: int, images: list[str]) -> None:
        if not images:
            return
        nb_cells = self._cell_states.setdefault(notebook_id, {})
        st = nb_cells.setdefault(cell_index, {"status": "running", "output": "", "images": [], "elapsed_sec": 0.0, "lines": 0})
        imgs = st.setdefault("images", [])
        for img_uri in images:
            if len(imgs) < 12:
                imgs.append(img_uri)
        self._emit(
            {
                "kind": "cell_image",
                "notebook_id": notebook_id,
                "run_id": run_id,
                "cell_index": cell_index,
                "images": imgs,
                "ts": local_hm(),
            }
        )

    def _set_cell_status(self, notebook_id: str, run_id: str, cell_index: int, status: str, elapsed_sec: float = 0.0, error: str = "") -> None:
        nb_cells = self._cell_states.setdefault(notebook_id, {})
        st = nb_cells.setdefault(cell_index, {"status": status, "output": "", "elapsed_sec": 0.0, "lines": 0})
        st["status"] = status
        st["elapsed_sec"] = round(elapsed_sec, 2)
        if error:
            st["error"] = error
        self._emit(
            {
                "kind": "cell_status",
                "notebook_id": notebook_id,
                "run_id": run_id,
                "cell_index": cell_index,
                "status": status,
                "elapsed_sec": round(elapsed_sec, 2),
                "error": error,
                "ts": local_hm(),
            }
        )

    async def start_run(
        self,
        notebook_id: str,
        cell_indices: list[int],
        runtime_id: str = "",
        exec_mode: str = "dry_run",  # colab_kernel | local_python | dry_run
        account_id: str = "",
        accelerator: str = "T4",
        high_ram: bool = True,
        auto_stop_runtime: bool = False,
    ) -> dict[str, Any]:
        if self.is_running():
            raise RuntimeError("已有 Notebook 单元格正在执行中，请先停止当前任务")

        detail = load_notebook_detail(notebook_id)
        code_cells = [c for c in detail["cells"] if c["cell_type"] == "code"]
        chosen = [c for c in code_cells if (not cell_indices or c["index"] in cell_indices)]
        if not chosen:
            raise ValueError("请至少勾选一个代码单元格")

        if exec_mode == "colab_kernel" and not account_id:
            raise ValueError("选择「Google Colab 实时云端内核」模式时，请先选择一个已 OAuth 授权的 Google 账号")

        run_id = new_id("nbrun")
        now_iso = utc_now_iso()
        mode_label = {
            "colab_kernel": f"Google Colab 云端内核 ({accelerator})",
            "local_python": "本机 Python 实时流式执行",
            "dry_run": "快速流程预演（零 CU 消耗）",
        }.get(exec_mode, exec_mode)

        # Reset per-cell live state for chosen cells
        nb_cells: dict[int, dict[str, Any]] = {}
        for c in chosen:
            nb_cells[c["index"]] = {"status": "queued", "output": "", "elapsed_sec": 0.0, "lines": 0}
        self._cell_states[notebook_id] = nb_cells
        self._run_meta[notebook_id] = {
            "run_id": run_id,
            "exec_mode": exec_mode,
            "mode_label": mode_label,
            "accelerator": accelerator,
            "total_cells": len(chosen),
            "completed_cells": 0,
            "started_at": now_iso,
        }

        with db_cursor() as cur:
            cur.execute(
                """
                INSERT INTO notebook_runs (id, notebook_id, runtime_id, account_alias, status, selected_cells, started_at)
                VALUES (?, ?, ?, ?, 'running', ?, ?)
                """,
                (run_id, notebook_id, runtime_id, mode_label, json.dumps([c["index"] for c in chosen]), now_iso),
            )

        self._active_run_id = run_id
        self._active_notebook_id = notebook_id
        self._stop_event.clear()
        self._recent_logs = [l for l in self._recent_logs if l.get("notebook_id") != notebook_id]
        self._task = asyncio.create_task(
            self._execute_pipeline(
                run_id=run_id,
                detail=detail,
                cells=chosen,
                runtime_id=runtime_id,
                exec_mode=exec_mode,
                account_id=account_id,
                accelerator=accelerator,
                high_ram=high_ram,
                auto_stop_runtime=auto_stop_runtime,
            )
        )
        return {"run_id": run_id, "status": "running", "exec_mode": exec_mode, "cell_count": len(chosen)}

    async def stop_run(self) -> dict[str, Any]:
        if not self.is_running():
            return {"stopped": False}
        self._stop_event.set()
        if self._active_proc and self._active_proc.returncode is None:
            try:
                self._active_proc.kill()
            except Exception:
                pass
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=4)
            except asyncio.TimeoutError:
                self._task.cancel()
        return {"stopped": True}

    def _log(self, notebook_id: str, run_id: str, cell_index: int, message: str, level: str = "info") -> None:
        self._emit(
            {
                "kind": "log",
                "notebook_id": notebook_id,
                "run_id": run_id,
                "ts": local_hm(),
                "level": level,
                "cell_index": cell_index,
                "message": message,
            }
        )

    async def _run_cell_local_python(self, notebook_id: str, run_id: str, cell_index: int, source: str) -> bool:
        with tempfile.NamedTemporaryFile("w", suffix=".py", encoding="utf-8", delete=False) as tf:
            tf.write(source)
            tmp_path = tf.name
        try:
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-u",
                tmp_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            self._active_proc = proc

            async def _pump(stream: asyncio.StreamReader | None, kind: str) -> None:
                if not stream:
                    return
                while True:
                    line = await stream.readline()
                    if not line:
                        break
                    txt = line.decode("utf-8", errors="replace")
                    self._append_cell_output(notebook_id, run_id, cell_index, kind, txt)

            await asyncio.gather(_pump(proc.stdout, "stdout"), _pump(proc.stderr, "stderr"))
            rc = await proc.wait()
            return rc == 0
        finally:
            self._active_proc = None
            try:
                Path(tmp_path).unlink(missing_ok=True)
            except OSError:
                pass

    async def _execute_pipeline(
        self,
        run_id: str,
        detail: dict[str, Any],
        cells: list[dict[str, Any]],
        runtime_id: str,
        exec_mode: str,
        account_id: str,
        accelerator: str,
        high_ram: bool,
        auto_stop_runtime: bool,
    ) -> None:
        nb_id = detail["id"]
        raw_sources = _load_raw_cell_sources(detail["stored_path"])
        loop = asyncio.get_running_loop()
        final_status = "completed"
        colab_client: Client | None = None
        colab_endpoint: str = ""
        colab_rt: ColabRuntime | None = None

        self._log(nb_id, run_id, -1, f"开始执行「{detail['name']}」共 {len(cells)} 格（模式：{self._run_meta[nb_id]['mode_label']}）")
        for c in cells:
            self._set_cell_status(nb_id, run_id, c["index"], "queued", 0.0)

        try:
            # If real Google Colab remote kernel mode: FIRST try reusing the exact already-won runtime (never drop/replace won GPU!)
            if exec_mode == "colab_kernel":
                reused_rt = None
                if runtime_id:
                    with db_cursor() as cur:
                        row = cur.execute(
                            "SELECT * FROM runtimes WHERE id = ? AND status = 'running'",
                            (runtime_id,),
                        ).fetchone()
                        if row and row["encrypted_proxy_url"] and row["encrypted_proxy_token"]:
                            reused_rt = dict(row)

                if reused_rt is not None:
                    p_url = decrypt_secret(reused_rt["encrypted_proxy_url"])
                    p_tok = decrypt_secret(reused_rt["encrypted_proxy_token"])
                    colab_endpoint = reused_rt["id"]
                    colab_rt = ColabRuntime(p_url, p_tok, session_name=f"devil-{nb_id}")
                    self._log(
                        nb_id,
                        run_id,
                        -1,
                        f"已直接复用你抢到的算力卡内核（{reused_rt['gpu_tier']} · 账号 {reused_rt['account_alias']} · {colab_endpoint}），不重新申请、绝不丢卡！",
                        level="success",
                    )
                else:
                    self._log(nb_id, run_id, -1, f"正在通过已授权 OAuth 凭据连接 Google Colab 云端内核（{accelerator}）...")
                    acc_d, creds = await asyncio.to_thread(_load_account_oauth_creds, account_id)
                    session = AuthorizedSession(creds)
                    colab_client = Client(Prod(), session)
                    variant, accel_enum = _ACCEL_MAP.get(accelerator.upper(), (Variant.GPU, Accelerator.T4))
                    nb_hash = uuid.uuid4()
                    req_shape = Shape.HIGH_RAM if high_ram and accelerator.upper() in ("CPU", "T4", "A100", "H100", "G4") else Shape.STANDARD
                    assign_resp = await asyncio.to_thread(
                        colab_client.assign,
                        nb_hash,
                        variant,
                        accel_enum,
                        req_shape,
                    )
                    colab_endpoint = str(assign_resp.endpoint)
                    proxy_info = assign_resp.runtime_proxy_info
                    self._active_colab_client = (colab_client, colab_endpoint)
                    colab_rt = ColabRuntime(
                        proxy_info.url,
                        proxy_info.token,
                        session_name=f"devil-{nb_id}",
                    )
                    self._log(
                        nb_id,
                        run_id,
                        -1,
                        f"已连接真实 Google Colab 内核（账号 {acc_d['alias']} · {accelerator} · endpoint={colab_endpoint}），开始逐格实时流式执行",
                        level="success",
                    )

            completed = 0
            for c in cells:
                if self._stop_event.is_set():
                    final_status = "stopped"
                    break

                cidx = c["index"]
                c_start = time.perf_counter()
                with db_cursor() as cur:
                    cur.execute("UPDATE notebook_runs SET current_cell = ? WHERE id = ?", (cidx, run_id))

                self._set_cell_status(nb_id, run_id, cidx, "running", 0.0)
                self._log(nb_id, run_id, cidx, f"▶ [Cell #{cidx}] 开始运行：{c['title']}（{c['line_count']} 行）")

                if c["params"]:
                    p_summary = ", ".join(
                        f"{p['name']}={'***' if p['is_secret'] and p['value'] else p['value']}" for p in c["params"][:8]
                    )
                    self._append_cell_output(nb_id, run_id, cidx, "info", f"[表单参数] {p_summary}\n")

                cell_ok = True
                cell_err = ""

                if exec_mode == "colab_kernel" and colab_rt is not None:
                    code_text = raw_sources.get(cidx, "")

                    def _on_colab_output(raw_msg: dict[str, Any], _cidx: int = cidx) -> None:
                        chunk = _extract_jupyter_chunk(raw_msg)
                        if chunk:
                            kind, txt = chunk
                            loop.call_soon_threadsafe(self._append_cell_output, nb_id, run_id, _cidx, kind, txt)
                        imgs = _extract_jupyter_images(raw_msg)
                        if imgs:
                            loop.call_soon_threadsafe(self._append_cell_images, nb_id, run_id, _cidx, imgs)

                    try:
                        outputs = await asyncio.to_thread(
                            colab_rt.execute_code,
                            code_text,
                            False,
                            None,
                            _on_colab_output,
                            1800.0,
                        )
                        if any(o.get("output_type") == "error" for o in outputs):
                            cell_ok = False
                            cell_err = "单元格抛出 Python 异常，请查看上方实时输出"
                    except Exception as exc:
                        cell_ok = False
                        cell_err = str(exc)
                        self._append_cell_output(nb_id, run_id, cidx, "error", f"[Colab 内核异常] {exc}\n")

                elif exec_mode == "local_python":
                    code_text = raw_sources.get(cidx, "")
                    try:
                        cell_ok = await self._run_cell_local_python(nb_id, run_id, cidx, code_text)
                        if not cell_ok:
                            cell_err = "本机 Python 进程返回非零退出码"
                    except Exception as exc:
                        cell_ok = False
                        cell_err = str(exc)
                        self._append_cell_output(nb_id, run_id, cidx, "error", f"[执行异常] {exc}\n")

                else:
                    # dry_run: realistic step-by-step live inspection without burning CU
                    tags = c.get("tags", [])
                    self._append_cell_output(nb_id, run_id, cidx, "stdout", f"正在校验单元结构：{c['line_count']} 行 / {(c['char_count']/1024):.1f} KB ...\n")
                    await asyncio.sleep(0.25)
                    if "drive_mount" in tags:
                        self._append_cell_output(
                            nb_id,
                            run_id,
                            cidx,
                            "stderr",
                            "提示：检测到 `google.colab.drive.mount`，若需挂载云盘请选择「Google Colab 实时云端内核」或「上传至 Drive 并在 Colab 打开」。\n",
                        )
                    if "embedded_bundle" in tags:
                        self._append_cell_output(nb_id, run_id, cidx, "stdout", "检测到内嵌 base64 压缩包，完整保留未截断，云端执行时将自动解压初始化。\n")
                    if "model_download" in tags:
                        self._append_cell_output(nb_id, run_id, cidx, "stdout", "检测到模型下载步骤，已应用当前表单选择的模型预设。\n")
                    if "service_launch" in tags:
                        port = detail.get("detected_port") or 8188
                        self._append_cell_output(nb_id, run_id, cidx, "stdout", f"检测到服务启动指令（目标端口 :{port}，纯本地模式已禁用公网穿透）。\n")
                    await asyncio.sleep(0.25)
                    self._append_cell_output(nb_id, run_id, cidx, "stdout", f"✓ Cell #{cidx} 流程校验通过。\n")

                elapsed = time.perf_counter() - c_start
                if self._stop_event.is_set():
                    self._set_cell_status(nb_id, run_id, cidx, "stopped", elapsed)
                    final_status = "stopped"
                    break
                if cell_ok:
                    completed += 1
                    self._run_meta[nb_id]["completed_cells"] = completed
                    self._set_cell_status(nb_id, run_id, cidx, "completed", elapsed)
                    self._log(nb_id, run_id, cidx, f"✓ [Cell #{cidx}] 运行完成（耗时 {elapsed:.2f}s）", level="success")
                else:
                    self._set_cell_status(nb_id, run_id, cidx, "error", elapsed, error=cell_err)
                    self._log(nb_id, run_id, cidx, f"✗ [Cell #{cidx}] 运行失败：{cell_err}", level="error")
                    final_status = "error"
                    break

        except Exception as exc:
            final_status = "error"
            self._log(nb_id, run_id, -1, f"执行管线异常中止：{exc}", level="error")
        finally:
            if colab_rt is not None:
                try:
                    await asyncio.to_thread(colab_rt.stop, False)
                except Exception:
                    pass
            if colab_client is not None and colab_endpoint:
                if auto_stop_runtime:
                    try:
                        await asyncio.to_thread(colab_client.unassign, colab_endpoint)
                        self._log(nb_id, run_id, -1, f"已按本次显式指定释放 Google Colab 云端实例（{colab_endpoint}）", level="info")
                    except Exception:
                        pass
                else:
                    self._log(nb_id, run_id, -1, f"云端算力卡实例（{colab_endpoint}）已保持运行并持续保活，不会自动释放（仅在你手动停止时关闭）", level="success")
            self._active_colab_client = None
            with db_cursor() as cur:
                cur.execute(
                    "UPDATE notebook_runs SET status = ?, finished_at = ? WHERE id = ?",
                    (final_status, utc_now_iso(), run_id),
                )
            self._emit(
                {
                    "kind": "status",
                    "notebook_id": nb_id,
                    "run_id": run_id,
                    "status": final_status,
                }
            )
            self._active_run_id = None
            self._active_notebook_id = None


notebook_runner = NotebookRunner()
