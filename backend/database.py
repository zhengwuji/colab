"""SQLite database layer with WAL mode, schema migration, and realistic initial seed data."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from .config import DB_PATH

_LOCK = threading.RLock()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_hm() -> str:
    return datetime.now().strftime("%H:%M:%S")


def get_connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def db_cursor() -> Iterator[sqlite3.Cursor]:
    with _LOCK:
        conn = get_connection()
        try:
            cur = conn.cursor()
            yield cur
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]


def init_db() -> None:
    with db_cursor() as cur:
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS accounts (
                id TEXT PRIMARY KEY,
                alias TEXT NOT NULL UNIQUE,
                email TEXT NOT NULL,
                cu_balance REAL NOT NULL DEFAULT 0.0,
                cu_unit_price_cny REAL NOT NULL DEFAULT 0.72,
                mode TEXT NOT NULL DEFAULT '多区域',
                preferred_region TEXT NOT NULL DEFAULT 'US',
                tier_label TEXT NOT NULL DEFAULT 'Pro+',
                status TEXT NOT NULL DEFAULT 'active',
                cooldown_until TEXT,
                consecutive_failures INTEGER NOT NULL DEFAULT 0,
                budget_limit_cu REAL NOT NULL DEFAULT 0.0,
                expires_at TEXT,
                encrypted_token TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS proxy_subscriptions (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                format TEXT NOT NULL DEFAULT 'clash',
                node_count INTEGER NOT NULL DEFAULT 0,
                last_synced_at TEXT,
                enabled INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS proxy_nodes (
                id TEXT PRIMARY KEY,
                subscription_id TEXT,
                name TEXT NOT NULL,
                protocol TEXT NOT NULL DEFAULT 'vmess',
                country_code TEXT NOT NULL,
                country_name TEXT NOT NULL,
                host TEXT NOT NULL,
                port INTEGER NOT NULL,
                local_port INTEGER NOT NULL DEFAULT 17890,
                health_score INTEGER NOT NULL DEFAULT 85,
                latency_ms INTEGER NOT NULL DEFAULT 120,
                status TEXT NOT NULL DEFAULT 'healthy',
                circuit_state TEXT NOT NULL DEFAULT 'closed',
                circuit_opened_at TEXT,
                fail_count INTEGER NOT NULL DEFAULT 0,
                success_count INTEGER NOT NULL DEFAULT 5,
                last_checked_at TEXT,
                raw_uri TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS runtimes (
                id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                account_alias TEXT NOT NULL,
                gpu_tier TEXT NOT NULL,
                vram_total_gb REAL NOT NULL,
                vram_used_gb REAL NOT NULL DEFAULT 0.0,
                gpu_util_pct REAL NOT NULL DEFAULT 0.0,
                region_code TEXT NOT NULL,
                region_name TEXT NOT NULL,
                cu_per_hour REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'running',
                source_label TEXT NOT NULL DEFAULT '竞速胜出',
                keepalive_count INTEGER NOT NULL DEFAULT 0,
                last_heartbeat_at TEXT NOT NULL,
                idle_seconds INTEGER NOT NULL DEFAULT 0,
                auto_shutdown_idle_min INTEGER NOT NULL DEFAULT 0,
                started_at TEXT NOT NULL,
                endpoint_url TEXT DEFAULT '',
                encrypted_proxy_url TEXT DEFAULT '',
                encrypted_proxy_token TEXT DEFAULT '',
                token_expires_at TEXT DEFAULT '',
                high_ram INTEGER NOT NULL DEFAULT 1,
                live_rate_calibrated INTEGER NOT NULL DEFAULT 0,
                local_forward_port INTEGER NOT NULL DEFAULT 0,
                remote_forward_port INTEGER NOT NULL DEFAULT 0,
                is_orphan INTEGER NOT NULL DEFAULT 0,
                relay_target_id TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS race_tasks (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'running',
                gpu_priorities TEXT NOT NULL,
                account_ids TEXT NOT NULL,
                regions TEXT NOT NULL,
                poll_interval_sec INTEGER NOT NULL DEFAULT 5,
                max_rounds INTEGER NOT NULL DEFAULT 0,
                current_round INTEGER NOT NULL DEFAULT 0,
                fallback_mode TEXT NOT NULL DEFAULT 'timeout_downgrade',
                downgrade_after_rounds INTEGER NOT NULL DEFAULT 6,
                sticky_geo INTEGER NOT NULL DEFAULT 1,
                jitter_enabled INTEGER NOT NULL DEFAULT 1,
                winner_account_alias TEXT DEFAULT '',
                winner_gpu TEXT DEFAULT '',
                winner_vram_gb REAL DEFAULT 0.0,
                winner_region_code TEXT DEFAULT '',
                winner_region_name TEXT DEFAULT '',
                winner_runtime_id TEXT DEFAULT '',
                total_probes INTEGER NOT NULL DEFAULT 0,
                proxy_failures INTEGER NOT NULL DEFAULT 0,
                alert_acknowledged INTEGER NOT NULL DEFAULT 1,
                started_at TEXT NOT NULL,
                finished_at TEXT
            );

            CREATE TABLE IF NOT EXISTS race_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                ts TEXT NOT NULL,
                round_num INTEGER NOT NULL DEFAULT 0,
                level TEXT NOT NULL DEFAULT 'info',
                event_type TEXT NOT NULL DEFAULT 'probe',
                account_alias TEXT DEFAULT '',
                country_code TEXT DEFAULT '',
                country_name TEXT DEFAULT '',
                message TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS region_hit_stats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                region_code TEXT NOT NULL,
                gpu_tier TEXT NOT NULL,
                hour_utc INTEGER NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                hits INTEGER NOT NULL DEFAULT 0,
                avg_rounds REAL NOT NULL DEFAULT 0.0,
                UNIQUE(region_code, gpu_tier, hour_utc)
            );

            CREATE TABLE IF NOT EXISTS model_recipes (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                repo_id TEXT NOT NULL,
                category TEXT NOT NULL,
                engine TEXT NOT NULL,
                params_b REAL NOT NULL DEFAULT 7.0,
                quantization TEXT NOT NULL DEFAULT 'FP8',
                min_vram_gb REAL NOT NULL DEFAULT 16.0,
                recommended_gpu TEXT NOT NULL DEFAULT 'L4-24GB',
                default_port INTEGER NOT NULL DEFAULT 8000,
                startup_script TEXT NOT NULL,
                description TEXT NOT NULL,
                supports_cohost INTEGER NOT NULL DEFAULT 0,
                benchmark_tps REAL NOT NULL DEFAULT 0.0,
                benchmark_ttft_ms REAL NOT NULL DEFAULT 0.0,
                deploy_count INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS deployed_models (
                id TEXT PRIMARY KEY,
                recipe_id TEXT NOT NULL,
                model_name TEXT NOT NULL,
                category TEXT NOT NULL,
                engine TEXT NOT NULL,
                runtime_id TEXT NOT NULL,
                account_alias TEXT NOT NULL,
                gpu_tier TEXT NOT NULL,
                vram_allocated_gb REAL NOT NULL DEFAULT 20.0,
                status TEXT NOT NULL DEFAULT 'running',
                endpoint_url TEXT NOT NULL,
                health TEXT NOT NULL DEFAULT 'healthy',
                latency_ms INTEGER NOT NULL DEFAULT 42,
                tokens_per_sec REAL NOT NULL DEFAULT 68.5,
                active_concurrency INTEGER NOT NULL DEFAULT 0,
                total_requests INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                deployed_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS gateway_keys (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                api_key TEXT NOT NULL UNIQUE,
                rate_limit_rpm INTEGER NOT NULL DEFAULT 60,
                monthly_quota_tokens INTEGER NOT NULL DEFAULT 10000000,
                used_tokens INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS ledger_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                utc_date TEXT NOT NULL,
                utc_hour INTEGER NOT NULL DEFAULT 0,
                account_id TEXT NOT NULL,
                account_alias TEXT NOT NULL,
                gpu_tier TEXT NOT NULL,
                runtime_id TEXT DEFAULT '',
                cu_used REAL NOT NULL,
                duration_minutes REAL NOT NULL,
                cost_cny REAL NOT NULL,
                commercial_equiv_cny REAL NOT NULL DEFAULT 0.0,
                tokens_served INTEGER NOT NULL DEFAULT 0,
                videos_generated INTEGER NOT NULL DEFAULT 0,
                note TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS security_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                severity TEXT NOT NULL DEFAULT 'info',
                source_ip TEXT DEFAULT '127.0.0.1',
                detail TEXT NOT NULL,
                acknowledged INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS workbench_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                runtime_id TEXT NOT NULL,
                path TEXT NOT NULL,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                content TEXT NOT NULL DEFAULT '',
                is_dir INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                UNIQUE(runtime_id, path)
            );

            CREATE TABLE IF NOT EXISTS notebooks (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                filename TEXT NOT NULL,
                source_path TEXT DEFAULT '',
                stored_path TEXT NOT NULL,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                cell_count INTEGER NOT NULL DEFAULT 0,
                code_cell_count INTEGER NOT NULL DEFAULT 0,
                param_count INTEGER NOT NULL DEFAULT 0,
                detected_port INTEGER NOT NULL DEFAULT 8188,
                has_drive_mount INTEGER NOT NULL DEFAULT 0,
                description TEXT DEFAULT '',
                drive_file_id TEXT DEFAULT '',
                drive_account_alias TEXT DEFAULT '',
                colab_url TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS notebook_runs (
                id TEXT PRIMARY KEY,
                notebook_id TEXT NOT NULL,
                runtime_id TEXT DEFAULT '',
                account_alias TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'running',
                selected_cells TEXT NOT NULL DEFAULT '[]',
                current_cell INTEGER NOT NULL DEFAULT -1,
                detected_urls TEXT NOT NULL DEFAULT '[]',
                started_at TEXT NOT NULL,
                finished_at TEXT
            );

            CREATE TABLE IF NOT EXISTS cu_batches (
                id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                granted_cu REAL NOT NULL,
                remaining_cu REAL NOT NULL,
                granted_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                note TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS racer_presets (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                description TEXT DEFAULT '',
                gpu_priorities TEXT NOT NULL,
                min_vram_gb REAL NOT NULL DEFAULT 0.0,
                account_ids TEXT NOT NULL DEFAULT '[]',
                regions TEXT NOT NULL DEFAULT '[]',
                poll_interval_sec INTEGER NOT NULL DEFAULT 5,
                max_rounds INTEGER NOT NULL DEFAULT 0,
                fallback_mode TEXT NOT NULL DEFAULT 'timeout_downgrade',
                downgrade_after_rounds INTEGER NOT NULL DEFAULT 4,
                sticky_geo INTEGER NOT NULL DEFAULT 1,
                jitter_enabled INTEGER NOT NULL DEFAULT 1,
                concurrency INTEGER NOT NULL DEFAULT 3,
                use_proxy INTEGER NOT NULL DEFAULT 1,
                high_ram INTEGER NOT NULL DEFAULT 1,
                target_win_count INTEGER NOT NULL DEFAULT 1,
                post_win_notebook_id TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS workbench_sessions (
                runtime_id TEXT PRIMARY KEY,
                cwd TEXT NOT NULL DEFAULT '/content',
                updated_at TEXT NOT NULL
            );
            """
        )

        # Idempotent column migrations for existing DBs
        race_cols = {r["name"] for r in cur.execute("PRAGMA table_info(race_tasks)").fetchall()}
        if "alert_acknowledged" not in race_cols:
            cur.execute("ALTER TABLE race_tasks ADD COLUMN alert_acknowledged INTEGER NOT NULL DEFAULT 1")
        if "target_win_count" not in race_cols:
            cur.execute("ALTER TABLE race_tasks ADD COLUMN target_win_count INTEGER NOT NULL DEFAULT 1")
        if "won_count" not in race_cols:
            cur.execute("ALTER TABLE race_tasks ADD COLUMN won_count INTEGER NOT NULL DEFAULT 0")
        if "post_win_notebook_id" not in race_cols:
            cur.execute("ALTER TABLE race_tasks ADD COLUMN post_win_notebook_id TEXT DEFAULT ''")
        if "min_vram_gb" not in race_cols:
            cur.execute("ALTER TABLE race_tasks ADD COLUMN min_vram_gb REAL NOT NULL DEFAULT 0.0")

        rt_cols = {r["name"] for r in cur.execute("PRAGMA table_info(runtimes)").fetchall()}
        for col_name, col_def in [
            ("encrypted_proxy_url", "TEXT DEFAULT ''"),
            ("encrypted_proxy_token", "TEXT DEFAULT ''"),
            ("token_expires_at", "TEXT DEFAULT ''"),
            ("high_ram", "INTEGER NOT NULL DEFAULT 1"),
            ("live_rate_calibrated", "INTEGER NOT NULL DEFAULT 0"),
            ("local_forward_port", "INTEGER NOT NULL DEFAULT 0"),
            ("remote_forward_port", "INTEGER NOT NULL DEFAULT 0"),
        ]:
            if col_name not in rt_cols:
                cur.execute(f"ALTER TABLE runtimes ADD COLUMN {col_name} {col_def}")

        # Always ensure default settings and reusable model recipe templates exist
        _ensure_base_defaults(cur)

        # Only populate demo test data when explicitly requested (e.g., automated tests)
        if os.environ.get("DEVIL_COLAB_SEED_DEMO") == "1":
            count = cur.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
            if count == 0:
                _seed_initial_data(cur)


def _ensure_base_defaults(cur: sqlite3.Cursor) -> None:
    """Initialize clean production defaults (settings + reusable deployment recipe templates, zero fake accounts/data)."""
    now_iso = utc_now_iso()
    default_settings = {
        "app_name": "魔鬼colab辅助",
        "driver_mode": "real_cli",  # real_cli | simulation
        "colab_cli_path": "colab",
        "proxy_kernel": "mihomo",  # mihomo | sing-box
        "auto_reaper_enabled": "true",
        "auto_reaper_interval_sec": "120",
        "auto_health_check_enabled": "true",
        "scale_to_zero_enabled": "false",
        "scale_to_zero_idle_min": "0",
        "auto_relay_enabled": "false",
        "auto_relay_threshold_min": "30",
        "account_selection_policy": "most_balance",
        "webhook_provider": "feishu",
        "webhook_url": "",
        "webhook_events": json.dumps(["race_won", "model_ready", "low_cu", "orphan_found", "runtime_down"]),
        "desktop_notify_enabled": "true",
        "webhook_auto_push_on_win": "true",
        "mihomo_binary_path": "",
        "drive_quota_project": "",
        "cny_per_cu": "0.72",
        "usd_per_100_cu": "9.99",
        "cny_rate": "7.25",
        "two_fa_enabled": "false",
        "encryption_enabled": "true",
        "last_backup_at": "",
        "forward_use_local_proxy": "true",
        "gateway_use_local_proxy": "true",
        "gateway_require_api_key": "false",
        "local_access_token_enabled": "false",
        "allowed_hosts": "",
        "auto_backup_enabled": "false",
        "auto_backup_interval_hours": "24",
        "auto_backup_keep_last": "10",
        "alert_low_cu_threshold": "50",
        "alert_low_ttl_hours": "2.0",
        "alert_expiry_days": "3",
        "mihomo_download_proxy": "",
    }
    for k, v in default_settings.items():
        cur.execute(
            "INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
            (k, v, now_iso),
        )

    rec_count = cur.execute("SELECT COUNT(*) FROM model_recipes").fetchone()[0]
    if rec_count == 0:
        templates = [
            (
                "rec-qwen4",
                "OpenUncensored/Qwen4-35B-A3B-Uncensored",
                "OpenUncensored/Qwen4-35B-A3B-Uncensored",
                "chat",
                "vLLM 高性能对话引擎",
                35.0,
                "FP8",
                42.0,
                "G4-Blackwell-96GB",
                8000,
                "vllm serve OpenUncensored/Qwen4-35B-A3B-Uncensored --quantization fp8 --max-model-len 32768 --port 8000",
                "35B MoE 稀疏激活旗舰对话模型，支持 32K 上下文与工具调用。",
                1,
                0.0,
                0.0,
                0,
            ),
            (
                "rec-minimax-h3",
                "MiniMaxAI/MiniMax-H3",
                "MiniMaxAI/MiniMax-H3",
                "video",
                "视频生成引擎",
                28.0,
                "BF16",
                64.0,
                "G4-Blackwell-96GB",
                8188,
                "python -m minimax_video.serve --model MiniMaxAI/MiniMax-H3 --dtype bf16 --port 8188",
                "高一致性 1080p 视频生成引擎，支持文生视频与图生视频。",
                0,
                0.0,
                0.0,
                0,
            ),
            (
                "rec-deepseek-r1",
                "deepseek-ai/DeepSeek-R1-Distill-Qwen-32B",
                "deepseek-ai/DeepSeek-R1-Distill-Qwen-32B",
                "chat",
                "SGLang 推理加速引擎",
                32.0,
                "AWQ-INT4",
                22.0,
                "L4-24GB",
                8001,
                "python -m sglang.launch_server --model-path deepseek-ai/DeepSeek-R1-Distill-Qwen-32B --quantization awq --port 8001",
                "强逻辑推理蒸馏模型，AWQ 量化后单张 L4/A100-40G 即可高速运行。",
                1,
                0.0,
                0.0,
                0,
            ),
            (
                "rec-comfyui-flux",
                "ComfyUI + FLUX.1-dev FP8",
                "black-forest-labs/FLUX.1-dev",
                "image",
                "ComfyUI 生图工作流",
                12.0,
                "FP8",
                16.0,
                "L4-24GB",
                8188,
                "python ComfyUI/main.py --listen 127.0.0.1 --port 8188 --fp8_e4m3fn-unet",
                "内置 FLUX.1-dev FP8 与常用 ControlNet/LoRA 节点，即开即画。",
                1,
                0.0,
                0.0,
                0,
            ),
            (
                "rec-bge-rerank",
                "BAAI/bge-m3 + bge-reranker-v2-m3",
                "BAAI/bge-m3",
                "embedding",
                "TEI 向量混部服务",
                1.2,
                "FP16",
                3.5,
                "T4-16GB",
                8080,
                "text-embeddings-router --model-id BAAI/bge-m3 --port 8080",
                "轻量级多语言向量与重排服务，适合与大语言模型一卡混部吃满显存。",
                1,
                0.0,
                0.0,
                0,
            ),
            (
                "rec-llama-factory",
                "LLaMA-Factory + Unsloth 微调环境",
                "hiyouga/LLaMA-Factory",
                "training",
                "Unsloth 2x 微调套件",
                14.0,
                "QLoRA",
                24.0,
                "A100-40GB",
                7860,
                "llamafactory-cli webui --server_name 127.0.0.1 --server_port 7860",
                "可视化 SFT/DPO/GRPO 微调工作台，内置自动 Checkpoint 同步脚本。",
                0,
                0.0,
                0.0,
                0,
            ),
        ]
        for r in templates:
            cur.execute(
                """
                INSERT OR IGNORE INTO model_recipes (
                    id, name, repo_id, category, engine, params_b, quantization,
                    min_vram_gb, recommended_gpu, default_port, startup_script, description,
                    supports_cohost, benchmark_tps, benchmark_ttft_ms, deploy_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                r,
            )


def _seed_initial_data(cur: sqlite3.Cursor) -> None:
    now = datetime.now(timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    # Default settings
    default_settings = {
        "app_name": "魔鬼colab辅助",
        "driver_mode": "simulation",  # simulation | real_cli
        "colab_cli_path": "colab",
        "proxy_kernel": "mihomo",  # mihomo | sing-box
        "auto_reaper_enabled": "true",
        "auto_reaper_interval_sec": "120",
        "auto_health_check_enabled": "true",
        "scale_to_zero_enabled": "false",
        "scale_to_zero_idle_min": "0",
        "auto_relay_enabled": "false",
        "auto_relay_threshold_min": "30",
        "account_selection_policy": "most_balance",  # most_balance | balanced | expiring_first | exclude_primary
        "webhook_provider": "feishu",
        "webhook_url": "",
        "webhook_events": json.dumps(["race_won", "model_ready", "low_cu", "orphan_found", "runtime_down"]),
        "desktop_notify_enabled": "true",
        "webhook_auto_push_on_win": "true",
        "mihomo_binary_path": "",
        "drive_quota_project": "",
        "cny_per_cu": "0.72",
        "usd_per_100_cu": "9.99",
        "cny_rate": "7.25",
        "two_fa_enabled": "false",
        "encryption_enabled": "true",
        "last_backup_at": (now - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    for k, v in default_settings.items():
        cur.execute(
            """
            INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (k, v, now_iso),
        )

    # 5 Accounts matching screenshot 1 & 2 (total = 4837.3 CU!)
    # 194.0 + 2508.3 + 385.0 + 885.0 + 865.0 = 4837.3
    accounts = [
        ("acc-a1", "A1", "a1.demo@example.com", 194.0, 0.72, "多区域", "SG", "Pro", "active", 300.0, (now + timedelta(days=9)).strftime("%Y-%m-%d")),
        ("acc-a2", "A2", "a2.demo@example.com", 2508.3, 0.68, "多区域", "US", "Pro+", "active", 1000.0, (now + timedelta(days=28)).strftime("%Y-%m-%d")),
        ("acc-a4", "A4", "a4.demo@example.com", 385.0, 0.72, "多区域", "JP", "Pro", "active", 400.0, (now + timedelta(days=14)).strftime("%Y-%m-%d")),
        ("acc-a5", "A5", "a5.demo@example.com", 885.0, 0.70, "CLI多区域", "SE", "Pro+", "active", 600.0, (now + timedelta(days=21)).strftime("%Y-%m-%d")),
        ("acc-a6", "A6", "a6.demo@example.com", 865.0, 0.71, "CLI多区域", "DE", "Pro+", "active", 600.0, (now + timedelta(days=25)).strftime("%Y-%m-%d")),
    ]
    for acc_id, alias, email, cu, price, mode, pref_reg, tier, status, budget, exp in accounts:
        cur.execute(
            """
            INSERT INTO accounts (
                id, alias, email, cu_balance, cu_unit_price_cny, mode, preferred_region,
                tier_label, status, budget_limit_cu, expires_at, encrypted_token, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (acc_id, alias, email, cu, price, mode, pref_reg, tier, status, budget, exp, "enc:v1:seeded_demo_token", now_iso, now_iso),
        )

    # Proxy subscriptions & 38 realistic regional nodes (badge shows 38)
    cur.execute(
        """
        INSERT INTO proxy_subscriptions (id, name, url, format, node_count, last_synced_at, enabled)
        VALUES (?, ?, ?, ?, ?, ?, 1)
        """,
        ("sub-1", "星穹高速专线订阅 (IEPL)", "https://sub.example.local/clash/starforge.yaml", "clash", 24, now_iso),
    )
    cur.execute(
        """
        INSERT INTO proxy_subscriptions (id, name, url, format, node_count, last_synced_at, enabled)
        VALUES (?, ?, ?, ?, ?, ?, 1)
        """,
        ("sub-2", "欧美北欧住宅备用订阅", "https://sub.example.local/v2ray/nordic.txt", "v2ray", 14, now_iso),
    )

    seed_nodes = [
        ("SE", "瑞典", "瑞典-斯德哥尔摩-VLESS-01", "vless", 96, 138, "healthy", "closed", 0, 28),
        ("SE", "瑞典", "瑞典-斯德哥尔摩", "trojan", 91, 152, "healthy", "closed", 1, 19),
        ("SE", "瑞典", "瑞典-斯德哥尔摩-VMess", "vmess", 42, 390, "degraded", "half_open", 4, 8),
        ("SE", "瑞典", "瑞典-哥德堡-02", "vless", 89, 160, "healthy", "closed", 0, 15),
        ("SE", "瑞典", "瑞典-马尔默-备用", "ss", 84, 175, "healthy", "closed", 1, 11),
        ("US", "美国", "美国-哥伦布", "vless", 95, 145, "healthy", "closed", 0, 34),
        ("US", "美国", "哥伦布-AWSa", "vmess", 55, 310, "degraded", "half_open", 3, 12),
        ("US", "美国", "美国-圣何塞-IEPL", "trojan", 97, 118, "healthy", "closed", 0, 41),
        ("US", "美国", "美国-洛杉矶-CN2", "vless", 93, 126, "healthy", "closed", 0, 29),
        ("US", "美国", "美国-西雅图-01", "trojan", 90, 132, "healthy", "closed", 0, 22),
        ("US", "美国", "美国-弗吉尼亚-02", "vless", 88, 168, "healthy", "closed", 1, 17),
        ("US", "美国", "美国-达拉斯-备用", "ss", 82, 184, "healthy", "closed", 1, 10),
        ("JP", "日本", "日本-东京-IEPL", "vless", 94, 58, "healthy", "closed", 0, 38),
        ("JP", "日本", "日本-东京a", "vmess", 48, 280, "degraded", "open", 5, 9),
        ("JP", "日本", "日本-东京b", "trojan", 91, 64, "healthy", "closed", 0, 27),
        ("JP", "日本", "日本-大阪-01", "vless", 89, 72, "healthy", "closed", 0, 21),
        ("JP", "日本", "日本-大阪-02", "ss", 86, 79, "healthy", "closed", 1, 14),
        ("SG", "新加坡", "新加坡-新加坡-01", "vless", 93, 76, "healthy", "closed", 0, 31),
        ("SG", "新加坡", "新加坡-新加坡", "vmess", 45, 340, "degraded", "open", 4, 7),
        ("SG", "新加坡", "新加坡-樟宜-IEPL", "trojan", 95, 68, "healthy", "closed", 0, 29),
        ("SG", "新加坡", "新加坡-裕廊-02", "vless", 88, 84, "healthy", "closed", 0, 18),
        ("SG", "新加坡", "新加坡-备用-03", "ss", 83, 95, "healthy", "closed", 1, 12),
        ("KR", "韩国", "韩国-首尔-01", "vless", 90, 62, "healthy", "closed", 0, 23),
        ("KR", "韩国", "韩国-首尔a", "vmess", 38, 410, "offline", "open", 6, 4),
        ("KR", "韩国", "韩国-首尔-KT", "trojan", 87, 69, "healthy", "closed", 1, 16),
        ("KR", "韩国", "韩国-仁川-备用", "ss", 81, 82, "healthy", "closed", 1, 11),
        ("DE", "德国", "德国-法兰克福-01", "vless", 94, 142, "healthy", "closed", 0, 26),
        ("DE", "德国", "德国-法兰克福-02", "trojan", 91, 149, "healthy", "closed", 0, 20),
        ("DE", "德国", "德国-慕尼黑-03", "vless", 87, 163, "healthy", "closed", 1, 13),
        ("DE", "德国", "德国-柏林-备用", "ss", 85, 171, "healthy", "closed", 0, 12),
        ("NL", "荷兰", "荷兰-阿姆斯特丹-01", "vless", 93, 146, "healthy", "closed", 0, 25),
        ("NL", "荷兰", "荷兰-阿姆斯特丹-02", "trojan", 90, 154, "healthy", "closed", 0, 19),
        ("NL", "荷兰", "荷兰-鹿特丹-03", "vless", 86, 162, "healthy", "closed", 1, 14),
        ("NL", "荷兰", "荷兰-备用-04", "ss", 80, 179, "healthy", "closed", 1, 9),
        ("GB", "英国", "英国-伦敦-01", "vless", 91, 151, "healthy", "closed", 0, 22),
        ("GB", "英国", "英国-伦敦-02", "trojan", 88, 158, "healthy", "closed", 0, 17),
        ("GB", "英国", "英国-曼彻斯特-03", "vless", 84, 169, "healthy", "closed", 1, 11),
        ("GB", "英国", "英国-备用-04", "ss", 79, 188, "healthy", "closed", 2, 8),
    ]
    for idx, (cc, cn, name, proto, score, lat, st, circ, fails, succ) in enumerate(seed_nodes):
        sub_id = "sub-1" if idx < 24 else "sub-2"
        cur.execute(
            """
            INSERT INTO proxy_nodes (
                id, subscription_id, name, protocol, country_code, country_name,
                host, port, local_port, health_score, latency_ms, status,
                circuit_state, circuit_opened_at, fail_count, success_count, last_checked_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"node-{idx+1:02d}",
                sub_id,
                name,
                proto,
                cc,
                cn,
                f"{cc.lower()}-{idx+1:02d}.edge.local",
                443 if proto != "ss" else 8388,
                17900 + idx,
                score,
                lat,
                st,
                circ,
                (now - timedelta(minutes=8)).strftime("%Y-%m-%dT%H:%M:%SZ") if circ != "closed" else None,
                fails,
                succ,
                now_iso,
            ),
        )

    # 2 Active G4-Blackwell-96GB runtimes matching screenshot 2!
    rt_a5_start = (now - timedelta(hours=7, minutes=35)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rt_a2_start = (now - timedelta(hours=18, minutes=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cur.execute(
        """
        INSERT INTO runtimes (
            id, account_id, account_alias, gpu_tier, vram_total_gb, vram_used_gb,
            gpu_util_pct, region_code, region_name, cu_per_hour, status, source_label,
            keepalive_count, last_heartbeat_at, idle_seconds, auto_shutdown_idle_min,
            started_at, endpoint_url, is_orphan
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', '竞速胜出', ?, ?, 0, 30, ?, ?, 0)
        """,
        ("rt-a5-bw", "acc-a5", "A5", "G4-Blackwell-96GB", 95.6, 89.5, 18.0, "SE", "瑞典", 12.35, 110, now_iso, rt_a5_start, "http://127.0.0.1:8765/runtime/rt-a5-bw"),
    )
    cur.execute(
        """
        INSERT INTO runtimes (
            id, account_id, account_alias, gpu_tier, vram_total_gb, vram_used_gb,
            gpu_util_pct, region_code, region_name, cu_per_hour, status, source_label,
            keepalive_count, last_heartbeat_at, idle_seconds, auto_shutdown_idle_min,
            started_at, endpoint_url, is_orphan
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', '竞速胜出', ?, ?, 0, 30, ?, ?, 0)
        """,
        ("rt-a2-bw", "acc-a2", "A2", "G4-Blackwell-96GB", 95.6, 69.1, 18.0, "US", "美国", 12.35, 257, now_iso, rt_a2_start, "http://127.0.0.1:8765/runtime/rt-a2-bw"),
    )

    # Seed workbench files on active runtimes
    for rt_id in ("rt-a5-bw", "rt-a2-bw"):
        files = [
            ("/workspace", 0, "", 1),
            ("/workspace/launch.sh", 328, "#!/usr/bin/env bash\nset -e\necho 'Starting model server on Blackwell 96GB...'\nnvidia-smi\n", 0),
            ("/workspace/config.yaml", 214, "gpu_memory_utilization: 0.92\nmax_model_len: 32768\nquantization: fp8\n", 0),
            ("/workspace/serve.log", 460, "[INFO] CUDA 12.8 initialized\n[INFO] Loaded weights in 14.2s\n[INFO] OpenAI API ready on :8000\n", 0),
        ]
        for path, size, content, is_dir in files:
            cur.execute(
                """
                INSERT INTO workbench_files (runtime_id, path, size_bytes, content, is_dir, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (rt_id, path, size, content, is_dir, now_iso),
            )

    # Model recipes (模型配方广场)
    recipes = [
        (
            "rec-qwen4",
            "OpenUncensored/Qwen4-35B-A3B-Uncensored",
            "OpenUncensored/Qwen4-35B-A3B-Uncensored",
            "chat",
            "vLLM 高性能对话引擎",
            35.0,
            "FP8",
            42.0,
            "G4-Blackwell-96GB",
            8000,
            "vllm serve OpenUncensored/Qwen4-35B-A3B-Uncensored --quantization fp8 --max-model-len 32768 --port 8000",
            "35B MoE 稀疏激活旗舰对话模型，支持 32K 上下文与工具调用。",
            1,
            84.6,
            210.0,
            21,
        ),
        (
            "rec-minimax-h3",
            "MiniMaxAI/MiniMax-H3",
            "MiniMaxAI/MiniMax-H3",
            "video",
            "视频生成引擎",
            28.0,
            "BF16",
            64.0,
            "G4-Blackwell-96GB",
            8188,
            "python -m minimax_video.serve --model MiniMaxAI/MiniMax-H3 --dtype bf16 --port 8188",
            "高一致性 1080p 视频生成引擎，支持文生视频与图生视频。",
            0,
            12.4,
            1850.0,
            14,
        ),
        (
            "rec-deepseek-r1",
            "deepseek-ai/DeepSeek-R1-Distill-Qwen-32B",
            "deepseek-ai/DeepSeek-R1-Distill-Qwen-32B",
            "chat",
            "SGLang 推理加速引擎",
            32.0,
            "AWQ-INT4",
            22.0,
            "L4-24GB",
            8001,
            "python -m sglang.launch_server --model-path deepseek-ai/DeepSeek-R1-Distill-Qwen-32B --quantization awq --port 8001",
            "强逻辑推理蒸馏模型，AWQ 量化后单张 L4/A100-40G 即可高速运行。",
            1,
            61.2,
            260.0,
            11,
        ),
        (
            "rec-comfyui-flux",
            "ComfyUI + FLUX.1-dev FP8",
            "black-forest-labs/FLUX.1-dev",
            "image",
            "ComfyUI 生图工作流",
            12.0,
            "FP8",
            16.0,
            "L4-24GB",
            8188,
            "python ComfyUI/main.py --listen 0.0.0.0 --port 8188 --fp8_e4m3fn-unet",
            "内置 FLUX.1-dev FP8 与常用 ControlNet/LoRA 节点，即开即画。",
            1,
            2.8,
            1200.0,
            7,
        ),
        (
            "rec-bge-rerank",
            "BAAI/bge-m3 + bge-reranker-v2-m3",
            "BAAI/bge-m3",
            "embedding",
            "TEI 向量混部服务",
            1.2,
            "FP16",
            3.5,
            "T4-16GB",
            8080,
            "text-embeddings-router --model-id BAAI/bge-m3 --port 8080",
            "轻量级多语言向量与重排服务，适合与大语言模型一卡混部吃满显存。",
            1,
            420.0,
            28.0,
            3,
        ),
        (
            "rec-llama-factory",
            "LLaMA-Factory + Unsloth 微调环境",
            "hiyouga/LLaMA-Factory",
            "training",
            "Unsloth 2x 微调套件",
            14.0,
            "QLoRA",
            24.0,
            "A100-40GB",
            7860,
            "llamafactory-cli webui --server_name 0.0.0.0 --server_port 7860",
            "可视化 SFT/DPO/GRPO 微调工作台，内置自动 Checkpoint 同步脚本。",
            0,
            0.0,
            0.0,
            0,
        ),
    ]
    for r in recipes:
        cur.execute(
            """
            INSERT OR REPLACE INTO model_recipes (
                id, name, repo_id, category, engine, params_b, quantization,
                min_vram_gb, recommended_gpu, default_port, startup_script, description,
                supports_cohost, benchmark_tps, benchmark_ttft_ms, deploy_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            r,
        )

    # 2 Online Models matching screenshot 2! (total deploy count = 56)
    cur.execute(
        """
        INSERT INTO deployed_models (
            id, recipe_id, model_name, category, engine, runtime_id, account_alias,
            gpu_tier, vram_allocated_gb, status, endpoint_url, health, latency_ms,
            tokens_per_sec, active_concurrency, total_requests, total_tokens, deployed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, 'healthy', ?, ?, ?, ?, ?, ?)
        """,
        (
            "mdl-qwen4",
            "rec-qwen4",
            "OpenUncensored/Qwen4-35B-A3B-Uncensored",
            "chat",
            "高性能对话引擎",
            "rt-a5-bw",
            "A5",
            "G4-Blackwell-96GB",
            89.5,
            "http://127.0.0.1:8765/v1",
            36,
            88.4,
            3,
            1482,
            4820400,
            (now - timedelta(hours=7, minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        ),
    )
    cur.execute(
        """
        INSERT INTO deployed_models (
            id, recipe_id, model_name, category, engine, runtime_id, account_alias,
            gpu_tier, vram_allocated_gb, status, endpoint_url, health, latency_ms,
            tokens_per_sec, active_concurrency, total_requests, total_tokens, deployed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, 'healthy', ?, ?, ?, ?, ?, ?)
        """,
        (
            "mdl-minimax",
            "rec-minimax-h3",
            "MiniMaxAI/MiniMax-H3",
            "video",
            "视频生成引擎",
            "rt-a2-bw",
            "A2",
            "G4-Blackwell-96GB",
            69.1,
            "http://127.0.0.1:8765/v1/videos/generations",
            148,
            14.2,
            1,
            216,
            0,
            (now - timedelta(hours=17, minutes=40)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        ),
    )

    # Default Gateway API Key
    cur.execute(
        """
        INSERT INTO gateway_keys (id, name, api_key, rate_limit_rpm, monthly_quota_tokens, used_tokens, enabled, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 1, ?)
        """,
        ("key-default", "默认主控网关 Key (Cursor / Cherry Studio)", f"local-demo-key-{uuid.uuid4().hex[:16]}", 120, 50000000, 4820400, now_iso),
    )

    # Historical race task & logs matching screenshot 1!
    hist_task_id = "race-hist-001"
    hist_start = (now - timedelta(hours=9, minutes=35)).strftime("%Y-%m-%dT%H:%M:%SZ")
    hist_end = (now - timedelta(hours=9, minutes=17)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cur.execute(
        """
        INSERT INTO race_tasks (
            id, title, status, gpu_priorities, account_ids, regions,
            poll_interval_sec, max_rounds, current_round, fallback_mode,
            downgrade_after_rounds, sticky_geo, jitter_enabled,
            winner_account_alias, winner_gpu, winner_vram_gb, winner_region_code,
            winner_region_name, winner_runtime_id, total_probes, proxy_failures,
            started_at, finished_at
        ) VALUES (?, ?, 'won', ?, ?, ?, 5, 0, 11, 'timeout_downgrade', 6, 1, 1, 'A5', 'G4-Blackwell-96GB', 96.0, 'SE', '瑞典', 'rt-a5-bw', 33, 6, ?, ?)
        """,
        (
            hist_task_id,
            "多区域并发抢卡",
            json.dumps(["G4-Blackwell-96GB", "A100-40GB", "L4-24GB"]),
            json.dumps(["acc-a1", "acc-a2", "acc-a4", "acc-a5", "acc-a6"]),
            json.dumps(["SE", "US", "JP", "SG", "DE", "NL"]),
            hist_start,
            hist_end,
        ),
    )
    hist_logs = [
        ("09:10:01", 10, "warn", "proxy_failover", "A5", "SE", "瑞典", "区域 SE 瑞典 代理「瑞典-斯德哥尔摩-VMess」异常（官方 Colab CLI 经由区域代理连接失败），已熔断并立即热切同国备胎「瑞典-斯德哥尔摩」"),
        ("09:10:03", 10, "error", "proxy_circuit", "A4", "KR", "韩国", "区域 KR 韩国 代理节点「韩国-首尔a」异常已任务内熔断：官方 Colab CLI 经由区域代理连接失败"),
        ("09:10:04", 10, "error", "proxy_circuit", "A1", "SG", "新加坡", "区域 SG 新加坡 代理节点「新加坡-新加坡」异常已任务内熔断：官方 Colab CLI 经由区域代理连接失败"),
        ("09:10:39", 11, "info", "dispatch", "A5", "", "", "第 11 轮：同时派发 3 路并发探测协程（A2-us 美国 / A4-jp 日本 / A5-se 瑞典 -> G4-Blackwell-96GB）"),
        ("09:11:13", 11, "warn", "proxy_failover", "A5", "SE", "瑞典", "区域 SE 瑞典 代理「瑞典-斯德哥尔摩-VMess」异常，已自动跳过并路由至高健康度节点「瑞典-斯德哥尔摩-VLESS-01」"),
        ("09:11:21", 11, "info", "cancel", "", "", "", "已有达标显卡胜出，已执行两阶段安全取消 2 个在途并发探测协程并校验无残留实例"),
        ("09:11:21", 11, "success", "won", "A5", "SE", "瑞典", "第 11 轮抢卡成功！账号「A5」锁定 G4-Blackwell-96GB (96.0GB，区域：SE 瑞典)"),
    ]
    for ts, rnd, lvl, etype, acc, cc, cn, msg in hist_logs:
        cur.execute(
            """
            INSERT INTO race_logs (task_id, ts, round_num, level, event_type, account_alias, country_code, country_name, message)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (hist_task_id, ts, rnd, lvl, etype, acc, cc, cn, msg),
        )

    # Region hit rate heatmap stats
    hit_seeds = [
        ("SE", "G4-Blackwell-96GB", 1, 24, 11, 6.2),
        ("SE", "G4-Blackwell-96GB", 9, 18, 7, 8.4),
        ("US", "G4-Blackwell-96GB", 1, 30, 10, 9.1),
        ("US", "G4-Blackwell-96GB", 14, 22, 9, 7.3),
        ("NL", "G4-Blackwell-96GB", 2, 16, 6, 8.0),
        ("DE", "A100-40GB", 10, 20, 11, 4.5),
        ("JP", "A100-40GB", 6, 25, 10, 6.8),
        ("SG", "L4-24GB", 8, 28, 17, 3.2),
        ("KR", "L4-24GB", 7, 15, 6, 7.1),
        ("GB", "H100-80GB", 3, 14, 3, 14.5),
    ]
    for cc, gpu, hr, att, hits, avgr in hit_seeds:
        cur.execute(
            """
            INSERT INTO region_hit_stats (region_code, gpu_tier, hour_utc, attempts, hits, avg_rounds)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (cc, gpu, hr, att, hits, avgr),
        )

    # Ledger entries for recent days (today = 241.24 CU, 30d total = 524.54 CU, peak day = 264.89 CU)
    today_utc = now.date()
    ledger_seed = [
        # (days_ago, utc_hour, acc_id, alias, gpu, cu, mins, cny, commercial_cny, tokens, videos, note)
        (2, 16, "acc-a6", "A6", "L4-24GB", 18.41, 229, 13.07, 46.0, 620000, 0, "常规模型调试"),
        (1, 4, "acc-a2", "A2", "G4-Blackwell-96GB", 148.20, 720, 100.78, 398.0, 0, 128, "MiniMax-H3 视频批生成"),
        (1, 14, "acc-a5", "A5", "G4-Blackwell-96GB", 116.69, 567, 81.68, 342.0, 4120000, 0, "Qwen4-35B 压测与对话服务"),
        (0, 2, "acc-a2", "A2", "G4-Blackwell-96GB", 123.50, 600, 83.98, 336.0, 0, 88, "MiniMax-H3 在线推理"),
        (0, 9, "acc-a5", "A5", "G4-Blackwell-96GB", 93.64, 455, 65.55, 295.0, 3180000, 0, "Qwen4-35B 统一网关服务"),
        (0, 12, "acc-a4", "A4", "A100-40GB", 24.10, 209, 17.35, 68.0, 890000, 0, "DeepSeek-R1 32B 校验"),
    ]
    for d_ago, hr, acc_id, alias, gpu, cu, mins, cny, comm, toks, vids, note in ledger_seed:
        d_str = (today_utc - timedelta(days=d_ago)).strftime("%Y-%m-%d")
        cur.execute(
            """
            INSERT INTO ledger_entries (
                utc_date, utc_hour, account_id, account_alias, gpu_tier, cu_used,
                duration_minutes, cost_cny, commercial_equiv_cny, tokens_served,
                videos_generated, note, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (d_str, hr, acc_id, alias, gpu, cu, mins, cny, comm, toks, vids, note, now_iso),
        )

    # Security events — 1 failed login matching screenshot 2, properly linked to security score!
    cur.execute(
        """
        INSERT INTO security_events (event_type, severity, source_ip, detail, acknowledged, created_at)
        VALUES (?, ?, ?, ?, 0, ?)
        """,
        ("failed_login", "warning", "192.168.1.42", "控制台管理口令校验失败（1 次），已触发来源 IP 速率限制记录", (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")),
    )
    cur.execute(
        """
        INSERT INTO security_events (event_type, severity, source_ip, detail, acknowledged, created_at)
        VALUES (?, ?, ?, ?, 1, ?)
        """,
        ("backup_completed", "info", "127.0.0.1", "已完成本地 AES-256-GCM 加密配置与账本快照备份", (now - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")),
    )


def get_setting(key: str, default: str = "") -> str:
    with db_cursor() as cur:
        row = cur.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, value, utc_now_iso()),
        )


def get_all_settings() -> dict[str, str]:
    with db_cursor() as cur:
        rows = cur.execute("SELECT key, value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows}


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"
