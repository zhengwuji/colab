"""Global configuration, GPU tier catalog, and regional definitions for 魔鬼colab辅助."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

APP_NAME = "魔鬼colab辅助"
APP_VERSION = "1.0.0"

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DEVIL_COLAB_DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("DEVIL_COLAB_DB", str(DATA_DIR / "devil_colab.db")))
BACKUP_DIR = DATA_DIR / "backups"
BACKUP_DIR.mkdir(parents=True, exist_ok=True)
NOTEBOOKS_DIR = DATA_DIR / "notebooks"
NOTEBOOKS_DIR.mkdir(parents=True, exist_ok=True)
DOWNLOADS_DIR = DATA_DIR / "downloads"
DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
BIN_DIR = BASE_DIR / "bin"
BIN_DIR.mkdir(parents=True, exist_ok=True)
FRONTEND_DIST = BASE_DIR / "frontend" / "dist"

GPU_TIERS: list[dict[str, Any]] = [
    {
        "id": "G4-Blackwell-96GB",
        "label": "G4-Blackwell",
        "vram_gb": 96.0,
        "category": "GPU",
        "badge": "旗舰",
        "cu_per_hour": 12.35,
        "cu_per_hour_standard": 8.90,
        "cu_per_hour_high_ram": 12.35,
        "ram_standard": "~90 GB",
        "ram_high_ram": "~180 GB",
        "supports_high_ram": True,
        "fixed_high_ram": False,
        "colab_shape": "g4-blackwell-96g",
        "colab_variant": "GPU",
        "colab_accel": "G4",
        "colab_ram_shape": "HIGH_RAM",
        "description": "96GB 显存 · Blackwell 旗舰，超大参数模型与视频生成首选",
    },
    {
        "id": "H100-80GB",
        "label": "H100",
        "vram_gb": 80.0,
        "category": "GPU",
        "badge": "算力王",
        "cu_per_hour": 18.05,
        "cu_per_hour_standard": 18.05,
        "cu_per_hour_high_ram": 18.05,
        "ram_standard": "~167 GB",
        "ram_high_ram": "~167 GB",
        "supports_high_ram": True,
        "fixed_high_ram": True,
        "colab_shape": "h100-80g",
        "colab_variant": "GPU",
        "colab_accel": "H100",
        "colab_ram_shape": "HIGH_RAM",
        "description": "80GB HBM3 · 标配 ~167GB 高内存，FP8 极致吞吐",
    },
    {
        "id": "A100-80GB",
        "label": "A100-80G",
        "vram_gb": 80.0,
        "category": "GPU",
        "badge": "大显存",
        "cu_per_hour": 6.77,
        "cu_per_hour_standard": 6.77,
        "cu_per_hour_high_ram": 6.77,
        "ram_standard": "~167 GB",
        "ram_high_ram": "~167 GB",
        "supports_high_ram": True,
        "fixed_high_ram": True,
        "colab_shape": "a100-80g",
        "colab_variant": "GPU",
        "colab_accel": "A100",
        "colab_ram_shape": "HIGH_RAM",
        "description": "80GB HBM2e · 标配 ~167GB 高内存，稳定训练与长上下文",
    },
    {
        "id": "A100-40GB",
        "label": "A100-40G",
        "vram_gb": 40.0,
        "category": "GPU",
        "badge": "均衡",
        "cu_per_hour": 6.77,
        "cu_per_hour_standard": 5.30,
        "cu_per_hour_high_ram": 6.77,
        "ram_standard": "~83.5 GB",
        "ram_high_ram": "~167 GB",
        "supports_high_ram": True,
        "fixed_high_ram": False,
        "colab_shape": "a100-40g",
        "colab_variant": "GPU",
        "colab_accel": "A100",
        "colab_ram_shape": "HIGH_RAM",
        "description": "40GB HBM2 · 支持切换 ~83.5G 标准 / ~167G 高内存",
    },
    {
        "id": "L4-24GB",
        "label": "L4",
        "vram_gb": 24.0,
        "category": "GPU",
        "badge": "高频",
        "cu_per_hour": 1.54,
        "cu_per_hour_standard": 1.54,
        "cu_per_hour_high_ram": 1.54,
        "ram_standard": "~53 GB",
        "ram_high_ram": "~53 GB",
        "supports_high_ram": False,
        "fixed_high_ram": True,
        "colab_shape": "l4-24g",
        "colab_variant": "GPU",
        "colab_accel": "L4",
        "colab_ram_shape": "STANDARD",
        "description": "24GB GDDR6 · 固定 ~53GB 高内存，ComfyUI 高性价比主力",
    },
    {
        "id": "T4-16GB",
        "label": "T4",
        "vram_gb": 16.0,
        "category": "GPU",
        "badge": "入门",
        "cu_per_hour": 1.27,
        "cu_per_hour_standard": 1.07,
        "cu_per_hour_high_ram": 1.27,
        "ram_standard": "~12.7 GB",
        "ram_high_ram": "~51 GB",
        "supports_high_ram": True,
        "fixed_high_ram": False,
        "colab_shape": "t4-16g",
        "colab_variant": "GPU",
        "colab_accel": "T4",
        "colab_ram_shape": "HIGH_RAM",
        "description": "16GB GDDR6 · 支持 ~12.7G 标准 (1.07点/h) 或 ~51G 高内存 (1.27点/h)",
    },
    {
        "id": "TPU-v6e-1",
        "label": "TPU v6e-1",
        "vram_gb": 32.0,
        "category": "TPU",
        "badge": "TPU旗舰",
        "cu_per_hour": 4.08,
        "cu_per_hour_standard": 4.08,
        "cu_per_hour_high_ram": 4.08,
        "ram_standard": "~170 GB",
        "ram_high_ram": "~170 GB",
        "supports_high_ram": False,
        "fixed_high_ram": True,
        "colab_shape": "tpu-v6e-1",
        "colab_variant": "TPU",
        "colab_accel": "V6E1",
        "colab_ram_shape": "STANDARD",
        "description": "32GB HBM · 固定 ~170GB 超大内存 Trillium TPU",
    },
    {
        "id": "TPU-v5e-1",
        "label": "TPU v5e-1",
        "vram_gb": 16.0,
        "category": "TPU",
        "badge": "TPU轻量",
        "cu_per_hour": 2.92,
        "cu_per_hour_standard": 2.92,
        "cu_per_hour_high_ram": 2.92,
        "ram_standard": "~47 GB",
        "ram_high_ram": "~47 GB",
        "supports_high_ram": False,
        "fixed_high_ram": True,
        "colab_shape": "tpu-v5e-1",
        "colab_variant": "TPU",
        "colab_accel": "V5E1",
        "colab_ram_shape": "STANDARD",
        "description": "16GB HBM · 固定 ~47GB 内存，JAX / PyTorch XLA",
    },
    {
        "id": "CPU-HighRAM",
        "label": "CPU",
        "vram_gb": 51.0,
        "category": "CPU",
        "badge": "大内存",
        "cu_per_hour": 0.14,
        "cu_per_hour_standard": 0.07,
        "cu_per_hour_high_ram": 0.14,
        "ram_standard": "~12.7 GB",
        "ram_high_ram": "~51 GB",
        "supports_high_ram": True,
        "fixed_high_ram": False,
        "colab_shape": "cpu-highram",
        "colab_variant": "DEFAULT",
        "colab_accel": "NONE",
        "colab_ram_shape": "HIGH_RAM",
        "description": "支持 ~12.7G 标准 (0.07点/h) 或 ~51G 高内存 (0.14点/h)",
    },
]

GPU_TIER_MAP: dict[str, dict[str, Any]] = {g["id"]: g for g in GPU_TIERS}

REGIONS: list[dict[str, Any]] = [
    {"code": "SE", "name": "瑞典", "flag": "SE", "recommended": True, "base_hit_rate": 0.42},
    {"code": "US", "name": "美国", "flag": "US", "recommended": True, "base_hit_rate": 0.36},
    {"code": "JP", "name": "日本", "flag": "JP", "recommended": True, "base_hit_rate": 0.28},
    {"code": "SG", "name": "新加坡", "flag": "SG", "recommended": True, "base_hit_rate": 0.22},
    {"code": "KR", "name": "韩国", "flag": "KR", "recommended": False, "base_hit_rate": 0.18},
    {"code": "DE", "name": "德国", "flag": "DE", "recommended": True, "base_hit_rate": 0.31},
    {"code": "GB", "name": "英国", "flag": "GB", "recommended": False, "base_hit_rate": 0.25},
    {"code": "NL", "name": "荷兰", "flag": "NL", "recommended": True, "base_hit_rate": 0.34},
]

REGION_MAP: dict[str, dict[str, Any]] = {r["code"]: r for r in REGIONS}

# Colab single-session soft max duration (hours) for countdown alerts
COLAB_MAX_SESSION_HOURS = 24.0
DEFAULT_USD_PER_100_CU = 9.99
DEFAULT_CNY_RATE = 7.25
