from datetime import datetime
from sqlalchemy import Column, String, Integer, DateTime, Boolean, Text, ForeignKey
from sqlalchemy.orm import DeclarativeBase
import uuid


class Base(DeclarativeBase):
    pass


class DeviceProfile(Base):
    __tablename__ = "device_profiles"
    id           = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name         = Column(String(100), unique=True, nullable=False)
    manufacturer = Column(String(100), default="Google")
    brand        = Column(String(100), default="google")
    model        = Column(String(100), default="Pixel 5")
    device       = Column(String(100), default="redfin")
    product      = Column(String(100), default="redfin")
    fingerprint  = Column(String(300), nullable=True)
    build_id     = Column(String(50),  nullable=True)
    release      = Column(String(10),  default="12")
    sdk          = Column(String(5),   default="31")
    hardware     = Column(String(50),  nullable=True)
    extra_props  = Column(Text,        nullable=True)  # newline key=value
    created_at   = Column(DateTime,    default=datetime.utcnow)
    is_builtin   = Column(Boolean,     default=False)


class Device(Base):
    __tablename__ = "devices"
    id               = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name             = Column(String(100), unique=True, nullable=False)
    profile_id       = Column(String(36), ForeignKey("device_profiles.id", ondelete="SET NULL"), nullable=True)
    # Persistent identity (stable across restarts)
    android_id       = Column(String(16),  nullable=True)   # ro.serialno
    imei             = Column(String(15),  nullable=True)
    mac_address      = Column(String(17),  nullable=True)
    # Locale/timezone (synced from proxy geo when possible)
    locale           = Column(String(10),  default="en_US")
    timezone         = Column(String(50),  default="UTC")
    # Docker
    container_id     = Column(String(64),  nullable=True)
    tun_container_id = Column(String(64),  nullable=True)
    adb_port         = Column(Integer,     nullable=True)
    # Volume paths (persistent data)
    data_volume      = Column(String(200), nullable=True)   # docker volume name
    # Specs
    width     = Column(Integer, default=720)
    height    = Column(Integer, default=1280)
    dpi       = Column(Integer, default=320)
    fps       = Column(Integer, default=30)
    ram_mb    = Column(Integer, default=2048)
    cpu_cores = Column(Integer, default=2)
    # Status
    status       = Column(String(20), default="stopped")
    adb_serial   = Column(String(50), nullable=True)
    health_fails = Column(Integer, default=0)   # consecutive health check fails
    # Proxy
    proxy_enabled = Column(Boolean,     default=False)
    proxy_type    = Column(String(10),  nullable=True)  # socks5 | http | vmess | trojan
    proxy_host    = Column(String(255), nullable=True)
    proxy_port    = Column(Integer,     nullable=True)
    proxy_user    = Column(String(255), nullable=True)
    proxy_pass    = Column(String(255), nullable=True)
    # Timestamps
    created_at = Column(DateTime, default=datetime.utcnow)
    started_at = Column(DateTime, nullable=True)


class APK(Base):
    __tablename__ = "apks"
    id           = Column(String(36),  primary_key=True, default=lambda: str(uuid.uuid4()))
    filename     = Column(String(255), nullable=False)
    package_name = Column(String(255), nullable=False)
    app_name     = Column(String(255), nullable=True)
    version      = Column(String(50),  default="1.0")
    size_bytes   = Column(Integer,     default=0)
    file_path    = Column(String(500), nullable=False)
    uploaded_at  = Column(DateTime,    default=datetime.utcnow)
