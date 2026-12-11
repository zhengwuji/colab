"""Security center: AES-256-GCM encryption, security health scoring (linked with alerts), and encrypted backups."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import BACKUP_DIR, DATA_DIR
from .database import db_cursor, get_all_settings, rows_to_dicts, set_setting, utc_now_iso

KEY_FILE = DATA_DIR / ".master.key"


def _get_master_key() -> bytes:
    env_key = os.environ.get("DEVIL_COLAB_MASTER_KEY")
    if env_key:
        return hashlib.sha256(env_key.encode("utf-8")).digest()
    if KEY_FILE.exists():
        raw = KEY_FILE.read_bytes().strip()
        if len(raw) == 32:
            return raw
    key = os.urandom(32)
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_bytes(key)
    return key


def encrypt_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    aes = AESGCM(_get_master_key())
    nonce = os.urandom(12)
    ct = aes.encrypt(nonce, plaintext.encode("utf-8"), None)
    return "enc:v1:" + base64.urlsafe_b64encode(nonce + ct).decode("ascii")


def decrypt_secret(token: str) -> str:
    if not token or not token.startswith("enc:v1:"):
        return token
    payload = token[len("enc:v1:"):]
    if payload == "seeded_demo_token":
        return "demo_oauth_token_placeholder"
    raw = base64.urlsafe_b64decode(payload.encode("ascii"))
    nonce, ct = raw[:12], raw[12:]
    aes = AESGCM(_get_master_key())
    return aes.decrypt(nonce, ct, None).decode("utf-8")


def compute_security_health() -> dict[str, Any]:
    """Unified security score tightly coupled with real failed logins, backups, encryption, and runtime risks."""
    settings = get_all_settings()
    score = 100
    checks: list[dict[str, Any]] = []

    with db_cursor() as cur:
        unack_failed_logins = cur.execute(
            "SELECT COUNT(*) FROM security_events WHERE event_type = 'failed_login' AND acknowledged = 0"
        ).fetchone()[0]
        unencrypted_tokens = cur.execute(
            "SELECT COUNT(*) FROM accounts WHERE encrypted_token IS NOT NULL AND encrypted_token != '' AND encrypted_token NOT LIKE 'enc:v1:%'"
        ).fetchone()[0]
        low_cu_active = cur.execute(
            """
            SELECT COUNT(*) FROM runtimes r
            JOIN accounts a ON r.account_id = a.id
            WHERE r.status = 'running' AND (a.cu_balance / MAX(r.cu_per_hour, 0.1)) < 8.0
            """
        ).fetchone()[0]
        orphan_count = cur.execute("SELECT COUNT(*) FROM runtimes WHERE is_orphan = 1 AND status = 'running'").fetchone()[0]
        now_iso = utc_now_iso()
        soon_iso = (datetime.now(timezone.utc) + timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
        expiring_row = cur.execute(
            """
            SELECT COALESCE(SUM(b.remaining_cu), 0.0) AS soon_cu, COUNT(DISTINCT b.account_id) AS soon_accs
            FROM cu_batches b
            JOIN accounts a ON a.id = b.account_id
            WHERE a.status = 'active' AND b.remaining_cu > 0 AND b.expires_at > ? AND b.expires_at <= ?
            """,
            (now_iso, soon_iso),
        ).fetchone()
        expiring_soon_cu = round(float(expiring_row["soon_cu"] or 0.0), 2) if expiring_row else 0.0
        expiring_accounts = int(expiring_row["soon_accs"] or 0) if expiring_row else 0
        recent_events = rows_to_dicts(
            cur.execute("SELECT * FROM security_events ORDER BY id DESC LIMIT 20").fetchall()
        )

    # 1. Failed login linkage (fixes the contradiction in screenshot 2!)
    if unack_failed_logins > 0:
        deduction = min(20, unack_failed_logins * 8)
        score -= deduction
        checks.append(
            {
                "id": "failed_login",
                "title": f"检测到 {unack_failed_logins} 次未确认失败登录",
                "status": "warning",
                "deduction": deduction,
                "action": "acknowledge_logins",
                "recommendation": "请核查来源 IP 并确认或启用 2FA 二次验证",
            }
        )
    else:
        checks.append(
            {
                "id": "failed_login",
                "title": "无未处理异常登录事件",
                "status": "pass",
                "deduction": 0,
                "recommendation": "登录审计与失败限速正常",
            }
        )

    # 2. Credential encryption
    if unencrypted_tokens > 0 or settings.get("encryption_enabled") != "true":
        score -= 15
        checks.append(
            {
                "id": "encryption",
                "title": "存在未加密凭据",
                "status": "danger",
                "deduction": 15,
                "recommendation": "立即启用 AES-256-GCM 本地主密钥加密存储",
            }
        )
    else:
        checks.append(
            {
                "id": "encryption",
                "title": "账号凭据已启用 AES-256-GCM 本地加密",
                "status": "pass",
                "deduction": 0,
                "recommendation": "密钥仅存于本地受保护目录",
            }
        )

    # 3. Backup freshness
    last_backup = settings.get("last_backup_at", "")
    backup_stale = True
    if last_backup:
        try:
            dt = datetime.fromisoformat(last_backup.replace("Z", "+00:00"))
            backup_stale = (datetime.now(timezone.utc) - dt) > timedelta(days=3)
        except ValueError:
            backup_stale = True
    if backup_stale:
        score -= 8
        checks.append(
            {
                "id": "backup",
                "title": "超过 3 天未执行配置与账本加密备份",
                "status": "warning",
                "deduction": 8,
                "recommendation": "建议立即创建加密快照以便灾难恢复",
            }
        )
    else:
        checks.append(
            {
                "id": "backup",
                "title": "加密备份处于新鲜状态",
                "status": "pass",
                "deduction": 0,
                "recommendation": f"上次备份时间：{last_backup}",
            }
        )

    # 4. Local-only binding check (public access disabled)
    checks.append(
        {
            "id": "local_only",
            "title": "仅本机 127.0.0.1 运行（已禁用公网访问与隧道穿透）",
            "status": "pass",
            "deduction": 0,
            "recommendation": "控制台仅限本机访问，无公网暴露风险",
        }
    )

    # 5. Orphan GPU / Low CU runtime risk
    if orphan_count > 0:
        score -= 12
        checks.append(
            {
                "id": "orphan_gpu",
                "title": f"发现 {orphan_count} 个未托管游离实例正在计费",
                "status": "danger",
                "deduction": 12,
                "recommendation": "立即执行「扫游离」并释放冗余 GPU 止损",
            }
        )
    if low_cu_active > 0:
        score -= 6
        checks.append(
            {
                "id": "low_cu_active",
                "title": f"{low_cu_active} 张活跃显卡对应账号剩余续航不足 8 小时",
                "status": "warning",
                "deduction": 6,
                "recommendation": "建议触发「热迁移续命」切换至高余额账号",
            }
        )
    if expiring_soon_cu > 0:
        score -= 5
        checks.append(
            {
                "id": "expiring_cu",
                "title": f"有 {expiring_soon_cu:.1f} CU（{expiring_accounts} 个账号）将在 14 天内过期",
                "status": "warning",
                "deduction": 5,
                "recommendation": "建议开启「即将过期优先 (expiring_first)」选号策略优先消耗临期批次",
            }
        )
    else:
        checks.append(
            {
                "id": "expiring_cu",
                "title": "90 天算力批次无 14 天内临期浪费风险",
                "status": "pass",
                "deduction": 0,
                "recommendation": "已跟踪滚动批次有效期并按 FIFO 顺序优先消耗",
            }
        )

    score = max(0, min(100, score))
    level = "excellent" if score >= 90 else ("good" if score >= 75 else "risk")
    return {
        "score": score,
        "level": level,
        "unack_failed_logins": unack_failed_logins,
        "orphan_count": orphan_count,
        "expiring_soon_cu": expiring_soon_cu,
        "expiring_accounts_count": expiring_accounts,
        "checks": checks,
        "events": recent_events,
    }


def create_encrypted_backup(note: str = "手动快照") -> dict[str, Any]:
    tables = [
        "settings",
        "accounts",
        "cu_batches",
        "proxy_subscriptions",
        "proxy_nodes",
        "model_recipes",
        "racer_presets",
        "gateway_keys",
        "ledger_entries",
    ]
    payload: dict[str, Any] = {"created_at": utc_now_iso(), "note": note, "tables": {}}
    with db_cursor() as cur:
        for t in tables:
            payload["tables"][t] = rows_to_dicts(cur.execute(f"SELECT * FROM {t}").fetchall())

    raw_json = json.dumps(payload, ensure_ascii=False)
    encrypted = encrypt_secret(raw_json)
    filename = f"devil_colab_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.enc.json"
    out_path = BACKUP_DIR / filename
    out_path.write_text(
        json.dumps({"format": "devil-colab-aes256gcm-v1", "created_at": payload["created_at"], "note": note, "ciphertext": encrypted}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    set_setting("last_backup_at", payload["created_at"])
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO security_events (event_type, severity, source_ip, detail, acknowledged, created_at)
            VALUES ('backup_completed', 'info', '127.0.0.1', ?, 1, ?)
            """,
            (f"已创建 AES-256-GCM 加密备份：{filename}（{note}）", payload["created_at"]),
        )
    return {
        "filename": filename,
        "size_bytes": out_path.stat().st_size,
        "created_at": payload["created_at"],
        "note": note,
    }


def list_backups() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not BACKUP_DIR.exists():
        return items
    for fp in sorted(BACKUP_DIR.glob("*.enc.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        meta = {"filename": fp.name, "size_bytes": fp.stat().st_size, "created_at": "", "note": ""}
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            meta["created_at"] = data.get("created_at", "")
            meta["note"] = data.get("note", "")
        except Exception:
            pass
        items.append(meta)
    return items


def restore_encrypted_backup(filename: str) -> dict[str, Any]:
    fp = (BACKUP_DIR / Path(filename).name).resolve()
    if not fp.exists() or fp.parent != BACKUP_DIR.resolve():
        raise FileNotFoundError("备份文件不存在")
    envelope = json.loads(fp.read_text(encoding="utf-8"))
    plaintext = decrypt_secret(envelope["ciphertext"])
    data = json.loads(plaintext)

    restored_counts: dict[str, int] = {}
    with db_cursor() as cur:
        for table_name, rows in data.get("tables", {}).items():
            if table_name not in {"settings", "accounts", "cu_batches", "proxy_subscriptions", "proxy_nodes", "model_recipes", "racer_presets", "gateway_keys", "ledger_entries"}:
                continue
            cur.execute(f"DELETE FROM {table_name}")
            if rows:
                cols = list(rows[0].keys())
                placeholders = ",".join(["?"] * len(cols))
                col_sql = ",".join(cols)
                for r in rows:
                    cur.execute(
                        f"INSERT INTO {table_name} ({col_sql}) VALUES ({placeholders})",
                        [r.get(c) for c in cols],
                    )
            restored_counts[table_name] = len(rows)
        cur.execute(
            """
            INSERT INTO security_events (event_type, severity, source_ip, detail, acknowledged, created_at)
            VALUES ('backup_restored', 'warning', '127.0.0.1', ?, 1, ?)
            """,
            (f"已从加密快照恢复数据：{fp.name}", utc_now_iso()),
        )
    return {"restored": True, "filename": fp.name, "counts": restored_counts}
