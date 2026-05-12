from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime
from sqlalchemy import select
import random, logging

from app.database import AsyncSessionLocal
from app.models import DeviceProfile

router = APIRouter()
logger = logging.getLogger(__name__)

PRESETS = [
    {"name":"Samsung Galaxy S22","manufacturer":"Samsung","brand":"samsung","model":"SM-S901B","device":"b0q","product":"b0qxx","release":"12","sdk":"31","hardware":"qcom","build_id":"SP1A.210812.016","fingerprint":"samsung/b0qxx/b0q:12/SP1A.210812.016/S901BXXU2AVB5:user/release-keys"},
    {"name":"Samsung Galaxy A80","manufacturer":"Samsung","brand":"samsung","model":"SM-A805N","device":"a80q","product":"a80qnsw","release":"11","sdk":"30","hardware":"qcom","build_id":"RP1A.200720.012","fingerprint":"samsung/a80qnsw/a80q:11/RP1A.200720.012/A805NKSU3DUG1:user/release-keys"},
    {"name":"Samsung Galaxy S21","manufacturer":"Samsung","brand":"samsung","model":"SM-G991B","device":"r8q","product":"r8qxx","release":"12","sdk":"31","hardware":"qcom","build_id":"SP1A.210812.016","fingerprint":"samsung/r8qxx/r8q:12/SP1A.210812.016/G991BXXU5CVF3:user/release-keys"},
    {"name":"Google Pixel 6","manufacturer":"Google","brand":"google","model":"Pixel 6","device":"oriole","product":"oriole","release":"12","sdk":"31","hardware":"gs101","build_id":"SP2A.220505.002","fingerprint":"google/oriole/oriole:12/SP2A.220505.002/8353555:user/release-keys"},
    {"name":"Google Pixel 5","manufacturer":"Google","brand":"google","model":"Pixel 5","device":"redfin","product":"redfin","release":"12","sdk":"31","hardware":"sm7250","build_id":"SP2A.220505.008","fingerprint":"google/redfin/redfin:12/SP2A.220505.008/8353555:user/release-keys"},
    {"name":"Xiaomi Redmi Note 11","manufacturer":"Xiaomi","brand":"Redmi","model":"Redmi Note 11","device":"spes","product":"spes","release":"11","sdk":"30","hardware":"qcom","build_id":"RP1A.200720.011","fingerprint":"Redmi/spes/spes:11/RP1A.200720.011/V13.0.1.0.SGWINXM:user/release-keys"},
    {"name":"Xiaomi Mi 11","manufacturer":"Xiaomi","brand":"xiaomi","model":"M2011K2G","device":"venus","product":"venus","release":"11","sdk":"30","hardware":"kona","build_id":"RKQ1.200826.002","fingerprint":"xiaomi/venus/venus:11/RKQ1.200826.002/V12.5.6.0.RKBCNXM:user/release-keys"},
    {"name":"OnePlus 9","manufacturer":"OnePlus","brand":"OnePlus","model":"LE2113","device":"OnePlus9","product":"OnePlus9","release":"11","sdk":"30","hardware":"kona","build_id":"RKQ1.201105.002","fingerprint":"OnePlus/OnePlus9/OnePlus9:11/RKQ1.201105.002/2105251840:user/release-keys"},
    {"name":"Oppo Find X3","manufacturer":"OPPO","brand":"OPPO","model":"CPH2173","device":"OP4F7F","product":"OP4F7F","release":"11","sdk":"30","hardware":"kona","build_id":"RP1A.200720.011","fingerprint":"OPPO/CPH2173/OP4F7F:11/RP1A.200720.011/1614072028:user/release-keys"},
    {"name":"Vivo Y73","manufacturer":"vivo","brand":"vivo","model":"V2061","device":"V2061","product":"V2061","release":"11","sdk":"30","hardware":"mt6873","build_id":"RP1A.200720.011","fingerprint":"vivo/V2061/V2061:11/RP1A.200720.011/compiler07081735:user/release-keys"},
    {"name":"Realme GT","manufacturer":"realme","brand":"realme","model":"RMX2202","device":"RMX2202","product":"RMX2202","release":"11","sdk":"30","hardware":"kona","build_id":"RKQ1.201112.002","fingerprint":"realme/RMX2202/RMX2202:11/RKQ1.201112.002/1624523500:user/release-keys"},
    {"name":"Huawei P40","manufacturer":"HUAWEI","brand":"HUAWEI","model":"ANA-NX9","device":"HWANA","product":"ANA","release":"10","sdk":"29","hardware":"kirin990","build_id":"HUAWEIANA-NX9","fingerprint":"HUAWEI/ANA/HWANA:10/HUAWEIANA-NX9/102.0.0.210C00:user/release-keys"},
]

async def seed_presets():
    async with AsyncSessionLocal() as s:
        for p in PRESETS:
            ex = await s.execute(select(DeviceProfile).where(DeviceProfile.name == p["name"]))
            if not ex.scalar_one_or_none():
                s.add(DeviceProfile(**p, is_builtin=True))
        await s.commit()


class ProfileCreate(BaseModel):
    name:         str
    manufacturer: str = "Samsung"
    brand:        str = "samsung"
    model:        str = "SM-A000"
    device:       str = "generic"
    product:      str = "generic"
    release:      str = "12"
    sdk:          str = "31"
    hardware:     Optional[str] = None
    fingerprint:  Optional[str] = None
    build_id:     Optional[str] = None
    extra_props:  Optional[str] = None


class ProfileOut(BaseModel):
    model_config = {"from_attributes": True}
    id: str; name: str; manufacturer: str; brand: str; model: str
    device: str; product: str; release: str; sdk: str
    hardware: Optional[str]; fingerprint: Optional[str]
    build_id: Optional[str]; extra_props: Optional[str]
    is_builtin: bool; created_at: datetime


@router.get("/", response_model=List[ProfileOut])
async def list_profiles():
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(DeviceProfile).order_by(DeviceProfile.is_builtin.desc(), DeviceProfile.name))
        return [ProfileOut.model_validate(p) for p in r.scalars()]


@router.post("/", response_model=ProfileOut, status_code=201)
async def create_profile(data: ProfileCreate):
    async with AsyncSessionLocal() as s:
        ex = await s.execute(select(DeviceProfile).where(DeviceProfile.name == data.name))
        if ex.scalar_one_or_none():
            raise HTTPException(400, f"Profile '{data.name}' already exists")
        p = DeviceProfile(**data.model_dump(), is_builtin=False)
        s.add(p); await s.commit(); await s.refresh(p)
        return ProfileOut.model_validate(p)


@router.delete("/{pid}", status_code=204)
async def delete_profile(pid: str):
    async with AsyncSessionLocal() as s:
        p = await s.get(DeviceProfile, pid)
        if not p: raise HTTPException(404, "Not found")
        if p.is_builtin: raise HTTPException(400, "Cannot delete built-in profile")
        await s.delete(p); await s.commit()


@router.get("/random-imei")
async def random_imei():
    def luhn_check(d):
        t = 0
        for i, c in enumerate(reversed(d)):
            n = int(c)
            if i % 2 == 1:
                n *= 2
                if n > 9: n -= 9
            t += n
        return str((10 - t % 10) % 10)
    b = [str(random.randint(0,9)) for _ in range(14)]
    b.append(luhn_check(b))
    return {"imei": "".join(b)}
