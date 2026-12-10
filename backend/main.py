"""FastAPI entrypoint for 魔鬼colab辅助 (Devil Colab Assistant)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import APP_NAME, APP_VERSION, FRONTEND_DIST
from .database import init_db
from .port_forwarder import port_forwarder
from .proxy_kernel import proxy_kernel_manager
from .routes import accounts, ai_bridge, drive, ledger, models, notebooks, overview, proxies, race, runtimes
from .routes.ai_bridge import sync_runtime_location_registry
from .runtime_monitor import background_monitor_loop, sync_cloud_runtimes_and_calibrate


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    sync_runtime_location_registry()
    # Non-blocking cloud assignment restore on startup (recovers live Colab GPUs after restart!)
    asyncio.create_task(sync_cloud_runtimes_and_calibrate())
    monitor_task = asyncio.create_task(background_monitor_loop())
    try:
        yield
    finally:
        monitor_task.cancel()
        try:
            await monitor_task
        except asyncio.CancelledError:
            pass
        await port_forwarder.stop_all()
        proxy_kernel_manager.stop()


app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8765",
        "http://localhost:8765",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(overview.router)
app.include_router(accounts.router)
app.include_router(race.router)
app.include_router(proxies.router)
app.include_router(runtimes.router)
app.include_router(models.router)
app.include_router(notebooks.router)
app.include_router(drive.router)
app.include_router(ledger.router)
app.include_router(ai_bridge.router)


@app.get("/api/health")
def health_check() -> dict[str, str]:
    return {"status": "ok", "app": APP_NAME, "version": APP_VERSION}


# Serve built frontend SPA when frontend/dist exists
if FRONTEND_DIST.exists():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        candidate = (FRONTEND_DIST / full_path).resolve()
        if full_path and candidate.exists() and candidate.is_file() and str(candidate).startswith(str(FRONTEND_DIST.resolve())):
            return FileResponse(str(candidate))
        index_file = FRONTEND_DIST / "index.html"
        if index_file.exists():
            return FileResponse(str(index_file))
        return {"message": f"{APP_NAME} API 运行中，前端尚未构建"}
