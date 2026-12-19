"""Scheduled encrypted backup runner and retention pruner for 魔鬼colab辅助."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .config import BACKUP_DIR
from .database import get_setting
from .security import create_encrypted_backup


def _parse_utc(value: str) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _float_setting(key: str, default: float) -> float:
    try:
        return float(get_setting(key, str(default)))
    except (TypeError, ValueError):
        return default


def _int_setting(key: str, default: int) -> int:
    try:
        return int(float(get_setting(key, str(default))))
    except (TypeError, ValueError):
        return default


def prune_old_backups(keep_last: int = 10) -> dict[str, Any]:
    """Keep the newest *.enc.json snapshots by mtime and delete older snapshots."""
    keep = max(0, int(keep_last))
    snapshots = list(BACKUP_DIR.glob("*.enc.json")) if BACKUP_DIR.exists() else []
    try:
        ordered = sorted(
            snapshots,
            key=lambda path: (path.stat().st_mtime, path.name),
            reverse=True,
        )
    except OSError:
        ordered = []

    kept_files = ordered[:keep]
    obsolete = ordered[keep:]
    deleted: list[str] = []
    failed: list[dict[str, str]] = []
    for path in obsolete:
        try:
            path.unlink()
            deleted.append(path.name)
        except OSError as exc:
            failed.append({"filename": path.name, "error": str(exc)})

    return {
        "keep_last": keep,
        "kept": [path.name for path in kept_files if path.exists()],
        "deleted": deleted,
        "kept_count": len([path for path in kept_files if path.exists()]),
        "deleted_count": len(deleted),
        "failed": failed,
        "backup_dir": str(BACKUP_DIR),
    }


def run_auto_backup_if_due() -> dict[str, Any]:
    """Create an encrypted snapshot when the configured interval has elapsed, then prune old snapshots."""
    enabled = get_setting("auto_backup_enabled", "false").strip().lower() in {"1", "true", "yes", "on"}
    if not enabled:
        return {
            "enabled": False,
            "due": False,
            "ran": False,
            "reason": "auto_backup_disabled",
        }

    interval_hours = max(0.0, _float_setting("auto_backup_interval_hours", 24.0))
    keep_last = max(1, _int_setting("auto_backup_keep_last", 10))
    now = datetime.now(timezone.utc)
    last_backup_at = (get_setting("last_backup_at", "") or "").strip()
    last_dt = _parse_utc(last_backup_at)

    if last_dt is not None:
        next_due = last_dt + timedelta(hours=interval_hours)
        if now < next_due:
            return {
                "enabled": True,
                "due": False,
                "ran": False,
                "reason": "not_due",
                "interval_hours": interval_hours,
                "keep_last": keep_last,
                "last_backup_at": last_backup_at,
                "next_due_at": next_due.isoformat().replace("+00:00", "Z"),
            }

    try:
        backup = create_encrypted_backup(note="定时自动快照")
    except Exception as exc:
        return {
            "enabled": True,
            "due": True,
            "ran": False,
            "error": str(exc),
            "interval_hours": interval_hours,
            "keep_last": keep_last,
        }

    pruned = prune_old_backups(keep_last=keep_last)
    return {
        "enabled": True,
        "due": True,
        "ran": True,
        "backup": backup,
        "pruned": pruned,
        "deleted_count": pruned["deleted_count"],
        "interval_hours": interval_hours,
        "keep_last": keep_last,
    }
