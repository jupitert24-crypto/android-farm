import asyncio, logging, psutil
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.database import init_db
from app.docker_manager import docker_manager
from app.api import devices, apk, profiles
from sqlalchemy import select, func

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    await profiles.seed_presets()
    try:
        await docker_manager.init()
    except Exception as e:
        logger.error(f"Docker init: {e}")
    yield
    await docker_manager.cleanup()


app = FastAPI(title="Android Farm", version="2.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.include_router(devices.router,  prefix="/api/devices",  tags=["devices"])
app.include_router(apk.router,      prefix="/api/apk",      tags=["apk"])
app.include_router(profiles.router, prefix="/api/profiles", tags=["profiles"])


@app.get("/health")
async def health(): return {"status": "ok"}


@app.get("/api/stats")
async def stats():
    from app.database import AsyncSessionLocal
    from app.models import Device
    async with AsyncSessionLocal() as s:
        total   = (await s.execute(select(func.count()).select_from(Device))).scalar()
        running = (await s.execute(select(func.count()).select_from(Device).where(Device.status=="running"))).scalar()
    return {"total": total, "running": running, "stopped": total-running,
            "host_cpu": psutil.cpu_percent(interval=0.1),
            "host_ram": psutil.virtual_memory().percent}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000, log_config=None)
