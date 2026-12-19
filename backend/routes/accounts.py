"""Account pool routes: Google OAuth2 browser redirect login, CRUD, smart selection strategies, and live CU sync."""

from __future__ import annotations

import asyncio
import html
import json
import random
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from ..colab_oauth import (
    exchange_oauth_callback,
    get_oauth_session_status,
    mark_oauth_completed,
    mark_oauth_failed,
    start_browser_oauth,
    sync_live_cu_from_token_json,
)
from ..cu_batches import add_cu_batch, deduct_cu_fifo, delete_cu_batch, list_account_batches, load_all_batches_summary
from ..database import db_cursor, get_setting, new_id, rows_to_dicts, set_setting, utc_now_iso
from ..security import decrypt_secret, encrypt_secret

router = APIRouter(prefix="/api/accounts", tags=["accounts"])


class AccountCreate(BaseModel):
    alias: str = Field(..., min_length=1, max_length=24)
    email: str = Field(..., min_length=3)
    cu_balance: float = Field(0.0, ge=0)
    cu_unit_price_cny: float = Field(0.72, ge=0)
    mode: str = "CLI多区域"
    preferred_region: str = "US"
    tier_label: str = "Pro+"
    budget_limit_cu: float = Field(500.0, ge=0)
    expires_at: str = "2027-01-15"
    oauth_token: str = ""


class OAuthStartRequest(BaseModel):
    alias: str = ""
    login_hint: str = ""
    cu_unit_price_cny: float = Field(0.72, ge=0)
    mode: str = "CLI多区域"
    preferred_region: str = "US"
    budget_limit_cu: float = Field(500.0, ge=0)
    expires_at: str = "2027-01-15"


class AccountUpdate(BaseModel):
    cu_balance: float | None = None
    cu_unit_price_cny: float | None = None
    mode: str | None = None
    preferred_region: str | None = None
    tier_label: str | None = None
    status: str | None = None
    budget_limit_cu: float | None = None
    expires_at: str | None = None
    oauth_token: str | None = None


class PolicyUpdate(BaseModel):
    policy: str


class CuBatchCreateRequest(BaseModel):
    granted_cu: float = Field(..., gt=0, le=1_000_000)
    expires_days: int = Field(90, ge=1, le=365)
    expires_at: str | None = None
    note: str = ""
    sync_account_balance: bool = False


def _sanitize_account(a: dict[str, Any]) -> dict[str, Any]:
    out = dict(a)
    tok = out.pop("encrypted_token", "") or ""
    out["token_encrypted"] = tok.startswith("enc:v1:")
    out["has_token"] = bool(tok) and tok != "enc:v1:seeded_demo_token"
    out["is_demo_token"] = tok == "enc:v1:seeded_demo_token"
    return out


def _generate_next_alias(cur: Any, preferred: str, email: str) -> str:
    cleaned = preferred.strip()
    if cleaned:
        exists = cur.execute("SELECT 1 FROM accounts WHERE alias = ?", (cleaned,)).fetchone()
        if not exists:
            return cleaned
    existing_aliases = {r["alias"] for r in cur.execute("SELECT alias FROM accounts").fetchall()}
    for i in range(1, 100):
        cand = f"A{i}"
        if cand not in existing_aliases:
            return cand
    prefix = (email.split("@")[0] if "@" in email else "ACC")[:12]
    return f"{prefix}-{random.randint(10, 99)}"


def rank_accounts_by_policy(accounts: list[dict[str, Any]], policy: str) -> list[dict[str, Any]]:
    active = [a for a in accounts if a["status"] == "active"]
    if policy == "expiring_first":
        return sorted(active, key=lambda x: (x.get("expires_at") or "9999-99-99", -x["cu_balance"]))
    if policy == "exclude_primary":
        if len(active) <= 1:
            return active
        max_id = max(active, key=lambda x: x["cu_balance"])["id"]
        return sorted([a for a in active if a["id"] != max_id], key=lambda x: -x["cu_balance"])
    if policy == "balanced":
        return sorted(active, key=lambda x: (x.get("consecutive_failures", 0), -x["cu_balance"]))
    return sorted(active, key=lambda x: -x["cu_balance"])


@router.get("")
def list_accounts() -> dict[str, Any]:
    policy = get_setting("account_selection_policy", "most_balance")
    with db_cursor() as cur:
        rows = rows_to_dicts(cur.execute("SELECT * FROM accounts ORDER BY alias ASC").fetchall())
        active_rts = rows_to_dicts(cur.execute("SELECT account_id, gpu_tier, cu_per_hour FROM runtimes WHERE status = 'running'").fetchall())

    rt_by_acc: dict[str, list[dict[str, Any]]] = {}
    for rt in active_rts:
        rt_by_acc.setdefault(rt["account_id"], []).append(rt)

    batch_summary = load_all_batches_summary()
    total_expiring_soon_cu = 0.0

    sanitized = []
    for r in rows:
        item = _sanitize_account(r)
        item["active_runtimes"] = rt_by_acc.get(r["id"], [])
        bsum = batch_summary.get(r["id"]) or {}
        item["batch_count"] = bsum.get("batch_count", 0)
        item["active_batch_cu"] = bsum.get("active_batch_cu", 0.0)
        item["expiring_soon_cu"] = bsum.get("expiring_soon_cu", 0.0)
        item["earliest_expires_at"] = bsum.get("earliest_expires_at") or (r.get("expires_at") or "")
        item["earliest_days_left"] = bsum.get("earliest_days_left")
        item["batches"] = bsum.get("batches", [])
        total_expiring_soon_cu += float(item["expiring_soon_cu"])
        sanitized.append(item)

    ranked_ids = [a["id"] for a in rank_accounts_by_policy(rows, policy)]
    return {
        "accounts": sanitized,
        "selection_policy": policy,
        "recommended_order": ranked_ids,
        "total_cu": round(sum(float(a["cu_balance"]) for a in rows), 1),
        "expiring_soon_cu": round(total_expiring_soon_cu, 2),
    }


@router.post("/oauth/start")
def oauth_start(req: OAuthStartRequest, request: Request) -> dict[str, Any]:
    """Generate a Google OAuth 2.0 redirect URL that lets the user pick their Google account and auto-authorize."""
    base = str(request.base_url).rstrip("/")
    redirect_uri = f"{base}/api/accounts/oauth/callback"
    try:
        res = start_browser_oauth(
            redirect_uri=redirect_uri,
            meta=req.model_dump(),
            login_hint=req.login_hint,
        )
        return res
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"生成 Google 授权链接失败：{exc}") from exc


@router.get("/oauth/status/{state}")
def oauth_status(state: str) -> dict[str, Any]:
    return get_oauth_session_status(state)


@router.get("/oauth/callback", response_class=HTMLResponse)
async def oauth_callback(
    state: str = Query(""),
    code: str = Query(""),
    error: str = Query(""),
) -> HTMLResponse:
    """Automatic loopback OAuth callback from Google after the user selects an account and clicks Allow."""
    if error:
        msg = f"Google 授权已取消或被拒绝（{error}）"
        if state:
            mark_oauth_failed(state, msg)
        return HTMLResponse(_render_oauth_result_html(False, msg), status_code=200)

    if not state or not code:
        return HTMLResponse(_render_oauth_result_html(False, "回调参数不完整，请返回控制台重新发起授权。"), status_code=400)

    try:
        meta, creds, info = await asyncio.to_thread(exchange_oauth_callback, state, code)
        email = info["email"] or f"google-user-{state[:6]}@gmail.com"
        cu_balance = float(info.get("cu_balance", 0.0))
        tier_label = str(info.get("tier_label") or "Pro")
        encrypted_token = encrypt_secret(creds.to_json())
        now_iso = utc_now_iso()

        with db_cursor() as cur:
            existing = cur.execute("SELECT * FROM accounts WHERE email = ?", (email,)).fetchone()
            if existing:
                acc_id = existing["id"]
                cur.execute(
                    """
                    UPDATE accounts
                    SET cu_balance = ?, tier_label = ?, encrypted_token = ?, status = 'active', updated_at = ?
                    WHERE id = ?
                    """,
                    (cu_balance, tier_label, encrypted_token, now_iso, acc_id),
                )
                row = dict(cur.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone())
            else:
                acc_id = new_id("acc")
                alias = _generate_next_alias(cur, str(meta.get("alias") or ""), email)
                cur.execute(
                    """
                    INSERT INTO accounts (
                        id, alias, email, cu_balance, cu_unit_price_cny, mode, preferred_region,
                        tier_label, status, budget_limit_cu, expires_at, encrypted_token, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?)
                    """,
                    (
                        acc_id,
                        alias,
                        email,
                        cu_balance,
                        float(meta.get("cu_unit_price_cny", 0.72)),
                        str(meta.get("mode") or "CLI多区域"),
                        str(meta.get("preferred_region") or "US"),
                        tier_label,
                        float(meta.get("budget_limit_cu", 500.0)),
                        str(meta.get("expires_at") or "2027-01-15"),
                        encrypted_token,
                        now_iso,
                        now_iso,
                    ),
                )
                row = dict(cur.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone())

            cur.execute(
                """
                INSERT INTO security_events (event_type, severity, source_ip, detail, acknowledged, created_at)
                VALUES ('oauth_authorized', 'info', '127.0.0.1', ?, 1, ?)
                """,
                (f"Google OAuth 自动授权成功：账号 {row['alias']} ({email})，已 AES-256-GCM 加密入库", now_iso),
            )

        sanitized = _sanitize_account(row)
        mark_oauth_completed(state, sanitized)
        detail = f"账号 {sanitized['alias']} ({email}) 已自动授权入库，实时余额 {cu_balance} CU（{tier_label}）"
        return HTMLResponse(_render_oauth_result_html(True, detail, sanitized), status_code=200)
    except Exception as exc:
        err_msg = str(exc)
        mark_oauth_failed(state, err_msg)
        return HTMLResponse(_render_oauth_result_html(False, f"授权交换失败：{err_msg}"), status_code=200)


def _render_oauth_result_html(ok: bool, message: str, account: dict[str, Any] | None = None) -> str:
    safe_msg = html.escape(message)
    payload_json = json.dumps({"type": "devil-colab-oauth-done", "ok": ok, "message": message, "account": account}, ensure_ascii=False)
    badge = "✅ 授权成功" if ok else "❌ 授权未完成"
    color = "#10b981" if ok else "#ef4444"
    auto_close_script = "setTimeout(function(){ window.close(); }, 1500);" if ok else ""
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>魔鬼colab辅助 · Google 授权结果</title>
  <style>
    body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif; background:#0f172a; color:#f8fafc; display:flex; align-items:center; justify-content:center; min-height:100vh; }}
    .box {{ max-width:460px; width:90%; background:#1e293b; border:1px solid #334155; border-radius:18px; padding:28px; text-align:center; box-shadow:0 20px 50px rgba(0,0,0,.4); }}
    .badge {{ display:inline-block; padding:6px 14px; border-radius:999px; font-weight:700; font-size:14px; background:{color}22; color:{color}; margin-bottom:14px; }}
    p {{ font-size:14px; line-height:1.6; color:#cbd5e1; margin:0 0 18px; }}
    button {{ background:#2563eb; color:#fff; border:none; border-radius:10px; padding:10px 22px; font-size:13px; font-weight:600; cursor:pointer; }}
  </style>
</head>
<body>
  <div class="box">
    <div class="badge">{badge}</div>
    <h2 style="margin:0 0 10px;font-size:18px;">魔鬼colab辅助</h2>
    <p>{safe_msg}</p>
    <button type="button" onclick="window.close()">返回控制台</button>
  </div>
  <script>
    try {{
      if (window.opener) {{
        window.opener.postMessage({payload_json}, "*");
      }}
    }} catch (e) {{}}
    {auto_close_script}
  </script>
</body>
</html>"""


@router.post("")
def create_account(req: AccountCreate) -> dict[str, Any]:
    acc_id = new_id("acc")
    now_iso = utc_now_iso()
    enc = encrypt_secret(req.oauth_token.strip()) if req.oauth_token.strip() else ""
    try:
        with db_cursor() as cur:
            cur.execute(
                """
                INSERT INTO accounts (
                    id, alias, email, cu_balance, cu_unit_price_cny, mode, preferred_region,
                    tier_label, status, budget_limit_cu, expires_at, encrypted_token, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?)
                """,
                (
                    acc_id,
                    req.alias.strip(),
                    req.email.strip(),
                    req.cu_balance,
                    req.cu_unit_price_cny,
                    req.mode,
                    req.preferred_region,
                    req.tier_label,
                    req.budget_limit_cu,
                    req.expires_at,
                    enc,
                    now_iso,
                    now_iso,
                ),
            )
            row = dict(cur.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone())
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"创建账号失败（别名可能已存在）：{exc}") from exc
    return {"account": _sanitize_account(row)}


@router.patch("/{account_id}")
def update_account(account_id: str, req: AccountUpdate) -> dict[str, Any]:
    updates: list[str] = []
    params: list[Any] = []
    data = req.model_dump(exclude_none=True)
    if "oauth_token" in data:
        tok = data.pop("oauth_token")
        updates.append("encrypted_token = ?")
        params.append(encrypt_secret(tok))
    for k, v in data.items():
        updates.append(f"{k} = ?")
        params.append(v)
    if not updates:
        raise HTTPException(status_code=400, detail="没有需要更新的字段")
    updates.append("updated_at = ?")
    params.append(utc_now_iso())
    params.append(account_id)

    with db_cursor() as cur:
        cur.execute(f"UPDATE accounts SET {', '.join(updates)} WHERE id = ?", params)
        row = cur.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="账号不存在")
        return {"account": _sanitize_account(dict(row))}


@router.delete("/{account_id}")
def delete_account(account_id: str) -> dict[str, Any]:
    with db_cursor() as cur:
        active = cur.execute("SELECT COUNT(*) FROM runtimes WHERE account_id = ? AND status = 'running'", (account_id,)).fetchone()[0]
        if active > 0:
            raise HTTPException(status_code=400, detail="该账号仍有运行中的显卡实例，请先释放后再删除")
        cur.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="账号不存在")
    return {"deleted": True, "account_id": account_id}


@router.post("/{account_id}/sync-cu")
async def sync_account_cu(account_id: str) -> dict[str, Any]:
    with db_cursor() as cur:
        row = cur.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="账号不存在")
        row_d = dict(row)

    old_bal = float(row_d["cu_balance"])
    raw_enc = row_d.get("encrypted_token") or ""
    live_synced = False
    new_bal = old_bal
    new_tier = row_d["tier_label"]
    new_enc = raw_enc

    # If the account holds real Google OAuth JSON credentials, sync live from Colab API!
    if raw_enc:
        try:
            decrypted = decrypt_secret(raw_enc)
            if decrypted.strip().startswith("{") and "refresh_token" in decrypted:
                live = await asyncio.to_thread(sync_live_cu_from_token_json, decrypted)
                if not live.get("ccu_error"):
                    new_bal = float(live["cu_balance"])
                    new_tier = str(live["tier_label"])
                    new_enc = encrypt_secret(live["updated_token_json"])
                    live_synced = True
        except Exception:
            pass

    if not live_synced and get_setting("driver_mode", "real_cli") == "simulation":
        delta = round(random.uniform(-0.8, 0.0), 1)
        new_bal = round(max(0.0, old_bal + delta), 1)

    delta = round(new_bal - old_bal, 2)
    if delta < 0:
        deduct_cu_fifo(account_id, abs(delta))
    with db_cursor() as cur:
        cur.execute(
            "UPDATE accounts SET cu_balance = ?, tier_label = ?, encrypted_token = ?, updated_at = ? WHERE id = ?",
            (new_bal, new_tier, new_enc, utc_now_iso(), account_id),
        )
        updated = dict(cur.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone())
    return {"synced": True, "live_synced": live_synced, "delta": delta, "account": _sanitize_account(updated)}


@router.get("/{account_id}/cu-batches")
def api_list_cu_batches(account_id: str) -> dict[str, Any]:
    with db_cursor() as cur:
        exists = cur.execute("SELECT 1 FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not exists:
            raise HTTPException(status_code=404, detail="账号不存在")
    return list_account_batches(account_id)


@router.post("/{account_id}/cu-batches")
def api_add_cu_batch(account_id: str, req: CuBatchCreateRequest) -> dict[str, Any]:
    try:
        return add_cu_batch(
            account_id=account_id,
            granted_cu=req.granted_cu,
            expires_days=req.expires_days,
            expires_at=req.expires_at,
            note=req.note,
            sync_account_balance=req.sync_account_balance,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{account_id}/cu-batches/{batch_id}")
def api_delete_cu_batch(account_id: str, batch_id: str) -> dict[str, Any]:
    try:
        return delete_cu_batch(account_id, batch_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/policy")
def set_account_policy(req: PolicyUpdate) -> dict[str, Any]:
    if req.policy not in {"most_balance", "balanced", "expiring_first", "exclude_primary"}:
        raise HTTPException(status_code=400, detail="不支持的选号策略")
    set_setting("account_selection_policy", req.policy)
    return list_accounts()
