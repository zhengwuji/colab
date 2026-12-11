"""90-day rolling Compute Unit (CU) batch tracking, FIFO deduction, and 14-day expiry alerts."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from .database import db_cursor, new_id, rows_to_dicts, utc_now_iso

EXPIRING_SOON_DAYS = 14
MAX_SINGLE_BATCH_CU = 1_000_000.0


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _compute_days_left(expires_at: str | None, now: datetime) -> int:
    exp = _parse_iso_utc(expires_at)
    if not exp:
        return 0
    diff_sec = (exp - now).total_seconds()
    if diff_sec <= 0:
        return 0
    return max(1, int(math.ceil(diff_sec / 86400.0)))


def _sync_account_earliest_expiry(cur: Any, account_id: str, now_iso: str) -> None:
    row = cur.execute(
        """
        SELECT expires_at
        FROM cu_batches
        WHERE account_id = ? AND remaining_cu > 0 AND expires_at > ?
        ORDER BY expires_at ASC
        LIMIT 1
        """,
        (account_id, now_iso),
    ).fetchone()
    if row:
        cur.execute("UPDATE accounts SET expires_at = ?, updated_at = ? WHERE id = ?", (row["expires_at"], now_iso, account_id))


def list_account_batches(account_id: str) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    soon_cutoff = now + timedelta(days=EXPIRING_SOON_DAYS)

    with db_cursor() as cur:
        # Zero out expired remaining balances once expired
        cur.execute(
            "UPDATE cu_batches SET remaining_cu = 0.0 WHERE account_id = ? AND remaining_cu > 0 AND expires_at <= ?",
            (account_id, now_iso),
        )
        rows = rows_to_dicts(
            cur.execute(
                "SELECT * FROM cu_batches WHERE account_id = ? ORDER BY expires_at ASC, granted_at ASC",
                (account_id,),
            ).fetchall()
        )

    active_total = 0.0
    expiring_soon = 0.0
    earliest_exp: str | None = None
    earliest_days: int | None = None

    items: list[dict[str, Any]] = []
    for r in rows:
        rem = round(max(0.0, float(r["remaining_cu"])), 4)
        exp_dt = _parse_iso_utc(r["expires_at"])
        is_expired = bool(exp_dt and exp_dt <= now)
        days_left = _compute_days_left(r["expires_at"], now)
        is_soon = (not is_expired) and rem > 0 and bool(exp_dt and exp_dt <= soon_cutoff)
        if not is_expired and rem > 0:
            active_total += rem
            if earliest_exp is None:
                earliest_exp = r["expires_at"]
                earliest_days = days_left
        if is_soon:
            expiring_soon += rem
        items.append(
            {
                **r,
                "remaining_cu": rem,
                "days_left": days_left,
                "is_expired": is_expired,
                "expiring_soon": is_soon,
            }
        )

    return {
        "account_id": account_id,
        "batches": items,
        "active_total_cu": round(active_total, 2),
        "expiring_soon_cu": round(expiring_soon, 2),
        "earliest_expires_at": earliest_exp or "",
        "earliest_days_left": earliest_days,
    }


def load_all_batches_summary() -> dict[str, dict[str, Any]]:
    """Load per-account batch summary and global expiring-soon aggregate in one pass."""
    now = datetime.now(timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    soon_cutoff = now + timedelta(days=EXPIRING_SOON_DAYS)

    with db_cursor() as cur:
        cur.execute("UPDATE cu_batches SET remaining_cu = 0.0 WHERE remaining_cu > 0 AND expires_at <= ?", (now_iso,))
        rows = rows_to_dicts(
            cur.execute("SELECT * FROM cu_batches ORDER BY expires_at ASC, granted_at ASC").fetchall()
        )

    by_acc: dict[str, dict[str, Any]] = {}
    for r in rows:
        acc_id = r["account_id"]
        slot = by_acc.setdefault(
            acc_id,
            {
                "batches": [],
                "batch_count": 0,
                "active_batch_cu": 0.0,
                "expiring_soon_cu": 0.0,
                "earliest_expires_at": "",
                "earliest_days_left": None,
            },
        )
        rem = round(max(0.0, float(r["remaining_cu"])), 4)
        exp_dt = _parse_iso_utc(r["expires_at"])
        is_expired = bool(exp_dt and exp_dt <= now)
        days_left = _compute_days_left(r["expires_at"], now)
        is_soon = (not is_expired) and rem > 0 and bool(exp_dt and exp_dt <= soon_cutoff)
        if not is_expired and rem > 0:
            slot["active_batch_cu"] = round(slot["active_batch_cu"] + rem, 2)
            if not slot["earliest_expires_at"]:
                slot["earliest_expires_at"] = r["expires_at"]
                slot["earliest_days_left"] = days_left
        if is_soon:
            slot["expiring_soon_cu"] = round(slot["expiring_soon_cu"] + rem, 2)
        slot["batches"].append(
            {
                **r,
                "remaining_cu": rem,
                "days_left": days_left,
                "is_expired": is_expired,
                "expiring_soon": is_soon,
            }
        )
        slot["batch_count"] += 1
    return by_acc


def add_cu_batch(
    account_id: str,
    granted_cu: float,
    expires_days: int = 90,
    expires_at: str | None = None,
    note: str = "",
    sync_account_balance: bool = False,
) -> dict[str, Any]:
    if granted_cu <= 0 or granted_cu > MAX_SINGLE_BATCH_CU:
        raise ValueError(f"计算单元额度必须在 (0, {MAX_SINGLE_BATCH_CU:g}] 之间")

    now = datetime.now(timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    if expires_at and expires_at.strip():
        parsed = _parse_iso_utc(expires_at.strip())
        if not parsed:
            raise ValueError("到期时间格式无效，需为 ISO-8601 UTC 时间")
        exp_iso = parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
    else:
        days = max(1, min(365, int(expires_days)))
        exp_iso = (now + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    batch_id = new_id("cub")
    with db_cursor() as cur:
        acc = cur.execute("SELECT id, cu_balance FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not acc:
            raise LookupError("账号不存在")
        cur.execute(
            """
            INSERT INTO cu_batches (id, account_id, granted_cu, remaining_cu, granted_at, expires_at, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (batch_id, account_id, round(granted_cu, 4), round(granted_cu, 4), now_iso, exp_iso, note.strip() or "90天算力批次", now_iso),
        )
        if sync_account_balance:
            cur.execute(
                "UPDATE accounts SET cu_balance = ROUND(cu_balance + ?, 2), updated_at = ? WHERE id = ?",
                (granted_cu, now_iso, account_id),
            )
        _sync_account_earliest_expiry(cur, account_id, now_iso)
    return list_account_batches(account_id)


def deduct_cu_fifo(account_id: str, amount_cu: float) -> float:
    """Deduct consumed CU from active batches in FIFO order (earliest expiry first)."""
    if amount_cu <= 0:
        return 0.0
    now_iso = utc_now_iso()
    need = float(amount_cu)
    deducted = 0.0

    with db_cursor() as cur:
        cur.execute("UPDATE cu_batches SET remaining_cu = 0.0 WHERE account_id = ? AND remaining_cu > 0 AND expires_at <= ?", (account_id, now_iso))
        rows = rows_to_dicts(
            cur.execute(
                """
                SELECT id, remaining_cu FROM cu_batches
                WHERE account_id = ? AND remaining_cu > 0 AND expires_at > ?
                ORDER BY expires_at ASC, granted_at ASC
                """,
                (account_id, now_iso),
            ).fetchall()
        )
        for r in rows:
            if need <= 1e-6:
                break
            rem = float(r["remaining_cu"])
            take = min(rem, need)
            new_rem = round(max(0.0, rem - take), 4)
            cur.execute("UPDATE cu_batches SET remaining_cu = ? WHERE id = ?", (new_rem, r["id"]))
            need -= take
            deducted += take
        _sync_account_earliest_expiry(cur, account_id, now_iso)
    return round(deducted, 4)


def delete_cu_batch(account_id: str, batch_id: str) -> dict[str, Any]:
    now_iso = utc_now_iso()
    with db_cursor() as cur:
        cur.execute("DELETE FROM cu_batches WHERE id = ? AND account_id = ?", (batch_id, account_id))
        if cur.rowcount == 0:
            raise LookupError("计算单元批次不存在")
        _sync_account_earliest_expiry(cur, account_id, now_iso)
    return list_account_batches(account_id)
