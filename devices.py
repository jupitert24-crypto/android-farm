from fastapi import APIRouter, HTTPException, BackgroundTasks
from pydantic import BaseModel, Field
from typing import Optional, List
from datetime import datetime
from sqlalchemy import select
import asyncio, logging

from app.database import AsyncSessionLocal
from app.models import Device
from app.docker_manager import docker_manager

router = APIRouter()
logger = logging.getLogger(__name__)


class DeviceCreate(BaseModel):
    name:       str = Field(..., min_length=1, max_length=50)
    profile_id: Optional[str] = None
    width:      int = Field(720,  ge=480,  le=1920)
    height:     int = Field(1280, ge=800,  le=3200)
    dpi:        int = Field(320,  ge=160,  le=560)
    fps:        int = Field(30,   ge=15,   le=60)
    ram_mb:     int = Field(2048, ge=512,  le=8192)
    cpu_cores:  int = Field(2,    ge=1,    le=8)
    # Identity (auto-generated if blank)
    android_id:  Optional[str] = None
    imei:        Optional[str] = None
    mac_address: Optional[str] = None
    locale:      str = "en_US"
    timezone:    str = "UTC"
    # Proxy
    proxy_enabled: bool = False
    proxy_type:    Optional[str] = "socks5"
    proxy_host:    Optional[str] = None
    proxy_port:    Optional[int] = None
    proxy_user:    Optional[str] = None
    proxy_pass:    Optional[str] = None


class ProxyConfig(BaseModel):
    enabled:    bool            = False
    proxy_type: Optional[str]  = "socks5"
    host:       Optional[str]  = None
    port:       Optional[int]  = None
    username:   Optional[str]  = None
    password:   Optional[str]  = None


class DeviceOut(BaseModel):
    model_config = {"from_attributes": True}
    id: str; name: str; status: str
    profile_id:  Optional[str]
    adb_port:    Optional[int]
    adb_serial:  Optional[str]
    android_id:  Optional[str]
    imei:        Optional[str]
    mac_address: Optional[str]
    locale:      str; timezone: str
    width: int; height: int; dpi: int; fps: int
    ram_mb: int; cpu_cores: int
    proxy_enabled: bool
    proxy_type:  Optional[str]
    proxy_host:  Optional[str]
    proxy_port:  Optional[int]
    proxy_user:  Optional[str]
    health_fails: int
    data_volume: Optional[str]
    created_at: datetime; started_at: Optional[datetime]


@router.get("/", response_model=List[DeviceOut])
async def list_devices():
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Device).order_by(Device.created_at))
        return [DeviceOut.model_validate(d) for d in r.scalars()]


@router.post("/", response_model=DeviceOut, status_code=201)
async def create_device(data: DeviceCreate):
    async with AsyncSessionLocal() as s:
        ex = await s.execute(select(Device).where(Device.name == data.name))
        if ex.scalar_one_or_none():
            raise HTTPException(400, f"Name '{data.name}' already exists")
        d = Device(**data.model_dump())
        s.add(d); await s.commit(); await s.refresh(d)
        return DeviceOut.model_validate(d)


@router.delete("/{device_id}", status_code=204)
async def delete_device(device_id: str, delete_data: bool = False):
    await docker_manager.delete_device(device_id, delete_data=delete_data)


@router.post("/{device_id}/start")
async def start_device(device_id: str, bt: BackgroundTasks):
    async with AsyncSessionLocal() as s:
        d = await s.get(Device, device_id)
        if not d: raise HTTPException(404, "Not found")
        if d.status == "running": return {"status": "already running"}
    bt.add_task(docker_manager.start_device, device_id)
    return {"status": "starting"}


@router.post("/{device_id}/stop")
async def stop_device(device_id: str, bt: BackgroundTasks):
    async with AsyncSessionLocal() as s:
        d = await s.get(Device, device_id)
        if not d: raise HTTPException(404, "Not found")
    bt.add_task(docker_manager.stop_device, device_id)
    return {"status": "stopping"}


@router.post("/{device_id}/restart")
async def restart_device(device_id: str, bt: BackgroundTasks):
    async def _r():
        await docker_manager.stop_device(device_id)
        await asyncio.sleep(2)
        await docker_manager.start_device(device_id)
    bt.add_task(_r)
    return {"status": "restarting"}


@router.get("/{device_id}/proxy")
async def get_proxy(device_id: str):
    async with AsyncSessionLocal() as s:
        d = await s.get(Device, device_id)
        if not d: raise HTTPException(404, "Not found")
        return {"enabled": d.proxy_enabled, "proxy_type": d.proxy_type,
                "host": d.proxy_host, "port": d.proxy_port, "username": d.proxy_user}


@router.post("/{device_id}/proxy")
async def set_proxy(device_id: str, cfg: ProxyConfig, bt: BackgroundTasks):
    async with AsyncSessionLocal() as s:
        d = await s.get(Device, device_id)
        if not d: raise HTTPException(404, "Not found")
        if cfg.enabled and not cfg.host: raise HTTPException(400, "host required")
        if cfg.enabled and not cfg.port: raise HTTPException(400, "port required")
        if cfg.enabled and cfg.proxy_type not in ("socks5","http","vmess","trojan"):
            raise HTTPException(400, "proxy_type must be socks5/http/vmess/trojan")
        d.proxy_enabled = cfg.enabled
        d.proxy_type    = cfg.proxy_type  if cfg.enabled else None
        d.proxy_host    = cfg.host        if cfg.enabled else None
        d.proxy_port    = cfg.port        if cfg.enabled else None
        d.proxy_user    = cfg.username    if cfg.enabled else None
        d.proxy_pass    = cfg.password    if cfg.enabled else None
        was_running = d.status == "running"
        await s.commit()
    if was_running:
        bt.add_task(docker_manager.apply_proxy, device_id)
        return {"status":"saved","applying":True}
    return {"status":"saved","applying":False}


@router.post("/{device_id}/proxy/test")
async def test_proxy(device_id: str):
    return await docker_manager.test_proxy(device_id)


@router.post("/{device_id}/adb")
async def run_adb(device_id: str, body: dict):
    async with AsyncSessionLocal() as s:
        d = await s.get(Device, device_id)
        if not d or not d.adb_port: raise HTTPException(400, "Device not running")
    serial = f"localhost:{d.adb_port}"
    cmd    = body.get("command", "")
    try:
        proc = await asyncio.create_subprocess_exec("adb","connect",serial,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        await proc.communicate()
        proc = await asyncio.create_subprocess_exec("adb","-s",serial,"shell",cmd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(), timeout=30)
        return {"return_code":proc.returncode,
                "stdout":out.decode(errors="replace"),
                "stderr":err.decode(errors="replace")}
    except asyncio.TimeoutError:
        return {"return_code":-1,"stdout":"","stderr":"Timeout"}
    except Exception as e:
        raise HTTPException(500, str(e))


@router.post("/{device_id}/install")
async def install_apk(device_id: str, body: dict, bt: BackgroundTasks):
    from app.models import APK
    apk_id = body.get("apk_id")
    async with AsyncSessionLocal() as s:
        d   = await s.get(Device, device_id)
        apk = await s.get(APK, apk_id)
        if not d or d.status != "running": raise HTTPException(400, "Device not running")
        if not apk: raise HTTPException(404, "APK not found")
        serial = f"localhost:{d.adb_port}"; fpath = apk.file_path

    async def _install():
        p = await asyncio.create_subprocess_exec("adb","connect",serial,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        await p.communicate()
        p = await asyncio.create_subprocess_exec("adb","-s",serial,"install","-r",fpath,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out,_ = await asyncio.wait_for(p.communicate(), timeout=300)
        logger.info(f"Install {fpath} on {serial}: {out.decode()[:100]}")

    bt.add_task(_install)
    return {"status": "installing"}
