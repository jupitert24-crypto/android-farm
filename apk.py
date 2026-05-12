"""APK upload/list/delete endpoints."""
from fastapi import APIRouter, HTTPException, UploadFile, File
from pydantic import BaseModel
from typing import List, Optional
from datetime import datetime
from sqlalchemy import select
import os, hashlib, zipfile, subprocess, logging

from app.database import AsyncSessionLocal
from app.models import APK

router = APIRouter()
logger = logging.getLogger(__name__)

APK_DIR = os.getenv("APK_STORAGE_PATH", "/data/apks")


class APKOut(BaseModel):
    model_config = {"from_attributes": True}
    id: str
    filename: str
    package_name: str
    app_name: Optional[str]
    version: str
    size_bytes: int
    uploaded_at: datetime


def _parse_apk(path: str) -> dict:
    meta = {"package_name": os.path.splitext(os.path.basename(path))[0], "app_name": None, "version": "1.0"}
    # Try aapt
    try:
        out = subprocess.check_output(["aapt", "dump", "badging", path], stderr=subprocess.DEVNULL, timeout=10)
        for line in out.decode(errors="replace").splitlines():
            if line.startswith("package:"):
                parts = dict(t.split("=", 1) for t in line[8:].split() if "=" in t)
                meta["package_name"] = parts.get("name", meta["package_name"]).strip("'")
                meta["version"] = parts.get("versionName", "1.0").strip("'")
            if "application-label:" in line:
                meta["app_name"] = line.split(":", 1)[1].strip().strip("'")
        return meta
    except Exception:
        pass
    # Fallback: binary manifest
    try:
        with zipfile.ZipFile(path) as z:
            data = z.read("AndroidManifest.xml")
        # simple scan for null-terminated utf16 strings around "package"
        text = data.replace(b"\x00", b"").decode(errors="ignore")
        import re
        m = re.search(r'package[=\s]*([a-zA-Z][a-zA-Z0-9_.]+)', text)
        if m:
            meta["package_name"] = m.group(1)
    except Exception:
        pass
    return meta


@router.get("/", response_model=List[APKOut])
async def list_apks():
    async with AsyncSessionLocal() as s:
        result = await s.execute(select(APK).order_by(APK.uploaded_at.desc()))
        return [APKOut.model_validate(a) for a in result.scalars()]


@router.post("/upload", response_model=APKOut, status_code=201)
async def upload_apk(file: UploadFile = File(...)):
    if not file.filename or not file.filename.lower().endswith(".apk"):
        raise HTTPException(400, "Must be an .apk file")
    os.makedirs(APK_DIR, exist_ok=True)
    data = await file.read()
    if len(data) < 4 or data[:4] != b"PK\x03\x04":
        raise HTTPException(400, "Invalid APK (not a ZIP)")
    h = hashlib.md5(data).hexdigest()[:8]
    fname = f"{h}_{file.filename}"
    path = os.path.join(APK_DIR, fname)
    with open(path, "wb") as f:
        f.write(data)
    meta = _parse_apk(path)
    async with AsyncSessionLocal() as s:
        apk = APK(
            filename=file.filename,
            package_name=meta["package_name"],
            app_name=meta["app_name"],
            version=meta["version"],
            size_bytes=len(data),
            file_path=path,
        )
        s.add(apk)
        await s.commit()
        await s.refresh(apk)
        return APKOut.model_validate(apk)


@router.delete("/{apk_id}", status_code=204)
async def delete_apk(apk_id: str):
    async with AsyncSessionLocal() as s:
        apk = await s.get(APK, apk_id)
        if not apk:
            raise HTTPException(404, "APK not found")
        try:
            os.remove(apk.file_path)
        except FileNotFoundError:
            pass
        await s.delete(apk)
        await s.commit()
