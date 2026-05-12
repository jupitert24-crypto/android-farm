"""
Docker manager — Redroid + sing-box TUN sidecar.
Config written to host bind-mount path, not volume (reliable).
"""
import asyncio, docker, logging, os, json, random, string, re
from datetime import datetime
from typing import Optional
from app.database import AsyncSessionLocal
from app.models import Device, DeviceProfile

logger = logging.getLogger(__name__)

DOCKER_NETWORK  = os.getenv("DOCKER_NETWORK",   "android-farm-net")
REDROID_IMAGE   = "redroid/redroid:12.0.0-latest"
SINGBOX_IMAGE   = "ghcr.io/sagernet/sing-box:latest"
ADB_PORT_START  = int(os.getenv("ADB_PORT_START", "5560"))
DEVICE_PREFIX   = "redroid"
# Host paths (bind-mounted into backend container via docker-compose)
DATA_BASE       = os.getenv("DATA_BASE", "/data")           # /data/db, /data/apks
SINGBOX_CFG_DIR = os.getenv("SINGBOX_CFG_DIR", "/data/singbox-configs")
ANDROID_DATA_DIR= os.getenv("ANDROID_DATA_DIR", "/data/android-data")


def _ensure_dir(path: str):
    os.makedirs(path, exist_ok=True)


# ── sing-box config ───────────────────────────────────────────
def _singbox_config(proxy_type: str, host: str, port: int,
                    user: Optional[str], pwd: Optional[str]) -> dict:
    tag = "proxy-out"
    if proxy_type == "socks5":
        outbound = {"type": "socks", "tag": tag, "server": host, "server_port": port,
                    "version": "5", "username": user or "", "password": pwd or ""}
    elif proxy_type == "http":
        outbound = {"type": "http", "tag": tag, "server": host, "server_port": port,
                    "username": user or "", "password": pwd or ""}
    elif proxy_type == "vmess":
        outbound = {"type": "vmess", "tag": tag, "server": host, "server_port": port,
                    "uuid": user or "", "security": "auto", "alter_id": 0}
    elif proxy_type == "trojan":
        outbound = {"type": "trojan", "tag": tag, "server": host, "server_port": port,
                    "password": pwd or "", "tls": {"enabled": True, "insecure": True}}
    else:
        raise ValueError(f"Unknown proxy_type: {proxy_type}")

    return {
        "log": {"level": "warn"},
        "dns": {
            "servers": [
                {"tag": "proxy-dns", "address": "tls://8.8.8.8", "detour": tag},
                {"tag": "local-dns", "address": "223.5.5.5",      "detour": "direct"},
            ],
            "rules":  [{"outbound": "any", "server": "local-dns"}],
            "final":  "proxy-dns",
            "independent_cache": True,
        },
        "inbounds": [{
            "type": "tun", "tag": "tun-in",
            "interface_name": "tun0",
            "inet4_address": "172.19.0.1/30",
            "auto_route":    True,
            "strict_route":  False,
            "sniff":         True,
            "sniff_override_destination": True,
            "mtu": 9000,
        }],
        "outbounds": [
            outbound,
            {"type": "direct", "tag": "direct"},
            {"type": "block",  "tag": "block"},
            {"type": "dns",    "tag": "dns-out"},
        ],
        "route": {
            "rules": [
                {"protocol": "dns",                  "outbound": "dns-out"},
                {"geoip":    ["private"],             "outbound": "direct"},
            ],
            "final": tag,
            "auto_detect_interface": True,
        },
    }


# ── identity helpers ─────────────────────────────────────────
def _rand_android_id() -> str:
    return ''.join(random.choices('0123456789abcdef', k=16))

def _rand_mac() -> str:
    h = [random.randint(0, 255) for _ in range(6)]
    h[0] = (h[0] & 0xfc)   # locally administered, unicast
    return ':'.join(f'{b:02x}' for b in h)

def _rand_imei() -> str:
    b = [random.randint(0, 9) for _ in range(14)]
    t = sum((n*2 - 9 if n*2 > 9 else n*2) if i%2==1 else n for i,n in enumerate(reversed(b)))
    b.append((10 - t%10) % 10)
    return ''.join(map(str, b))


# ── geo lookup ───────────────────────────────────────────────
GEO_MAP = {
    "vn": ("Asia/Ho_Chi_Minh", "vi_VN"),
    "us": ("America/New_York",  "en_US"),
    "gb": ("Europe/London",     "en_GB"),
    "de": ("Europe/Berlin",     "de_DE"),
    "jp": ("Asia/Tokyo",        "ja_JP"),
    "kr": ("Asia/Seoul",        "ko_KR"),
    "cn": ("Asia/Shanghai",     "zh_CN"),
    "sg": ("Asia/Singapore",    "en_SG"),
    "th": ("Asia/Bangkok",      "th_TH"),
    "id": ("Asia/Jakarta",      "id_ID"),
    "fr": ("Europe/Paris",      "fr_FR"),
    "br": ("America/Sao_Paulo", "pt_BR"),
    "ru": ("Europe/Moscow",     "ru_RU"),
    "au": ("Australia/Sydney",  "en_AU"),
    "ca": ("America/Toronto",   "en_CA"),
}

async def _geo_from_host(host: str) -> tuple[str, str]:
    # skip if host is an IP belonging to private ranges
    try:
        import httpx
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"http://ip-api.com/json/{host}?fields=countryCode,timezone")
            d = r.json()
            cc = d.get("countryCode", "").lower()
            tz = d.get("timezone", "UTC") or "UTC"
            _, locale = GEO_MAP.get(cc, ("UTC", "en_US"))
            return tz, locale
    except Exception:
        return "UTC", "en_US"


class DockerManager:
    def __init__(self):
        self.client = None
        self._used_ports: set = set()
        self._health_task: Optional[asyncio.Task] = None

    async def init(self):
        self.client = docker.from_env()
        self.client.ping()

        # Ensure Docker network
        try:
            self.client.networks.get(DOCKER_NETWORK)
        except docker.errors.NotFound:
            self.client.networks.create(DOCKER_NETWORK, driver="bridge")

        # Ensure host dirs exist
        _ensure_dir(SINGBOX_CFG_DIR)
        _ensure_dir(ANDROID_DATA_DIR)

        # Load in-use ports
        async with AsyncSessionLocal() as s:
            from sqlalchemy import select
            r = await s.execute(select(Device.adb_port).where(Device.adb_port.isnot(None)))
            for (p,) in r:
                self._used_ports.add(p)

        asyncio.create_task(self._pull_image(SINGBOX_IMAGE))
        self._health_task = asyncio.create_task(self._health_loop())
        asyncio.create_task(self._restore_running())
        logger.info(f"DockerManager ready — KVM={os.path.exists('/dev/kvm')}")

    async def _pull_image(self, image: str):
        try:
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, lambda: self.client.images.pull(image))
            logger.info(f"Pulled {image}")
        except Exception as e:
            logger.warning(f"Pull {image}: {e}")

    def _alloc_port(self) -> int:
        p = ADB_PORT_START
        while p in self._used_ports:
            p += 1
        self._used_ports.add(p)
        return p

    # ── Restore ADB after backend restart ────────────────────
    async def _restore_running(self):
        await asyncio.sleep(5)
        async with AsyncSessionLocal() as s:
            from sqlalchemy import select
            r = await s.execute(select(Device).where(Device.status == "running"))
            devs = list(r.scalars())
        for d in devs:
            if d.adb_port:
                asyncio.create_task(
                    self._register_adb(d.adb_port, f"{DEVICE_PREFIX}-{d.id[:8]}")
                )

    # ── Health monitor ────────────────────────────────────────
    async def _health_loop(self):
        while True:
            await asyncio.sleep(30)
            try:
                await self._check_health()
            except Exception as e:
                logger.debug(f"health_loop: {e}")

    async def _check_health(self):
        from sqlalchemy import select
        async with AsyncSessionLocal() as s:
            r = await s.execute(select(Device).where(Device.status == "running"))
            devs = list(r.scalars())

        loop = asyncio.get_event_loop()
        for d in devs:
            if not d.container_id:
                continue
            try:
                c = self.client.containers.get(d.container_id)
                await loop.run_in_executor(None, c.reload)
                alive = c.status == "running"
            except docker.errors.NotFound:
                alive = False
            except Exception:
                continue

            if not alive:
                async with AsyncSessionLocal() as s:
                    dev = await s.get(Device, d.id)
                    if not dev:
                        continue
                    dev.health_fails = (dev.health_fails or 0) + 1
                    if dev.health_fails >= 3:
                        logger.warning(f"Auto-restart {dev.name} (fails={dev.health_fails})")
                        dev.health_fails = 0
                        await s.commit()
                        asyncio.create_task(self._auto_restart(d.id))
                    else:
                        await s.commit()
            else:
                if d.health_fails:
                    async with AsyncSessionLocal() as s:
                        dev = await s.get(Device, d.id)
                        if dev:
                            dev.health_fails = 0
                            await s.commit()

    async def _auto_restart(self, device_id: str):
        try:
            await self.stop_device(device_id)
            await asyncio.sleep(3)
            await self.start_device(device_id)
        except Exception as e:
            logger.error(f"auto_restart {device_id}: {e}")

    # ── Start ─────────────────────────────────────────────────
    async def start_device(self, device_id: str):
        loop = asyncio.get_event_loop()

        async with AsyncSessionLocal() as s:
            d = await s.get(Device, device_id)
            if not d:
                raise ValueError("Device not found")
            if d.status == "running":
                return

            # Stable identity
            if not d.android_id:  d.android_id  = _rand_android_id()
            if not d.imei:        d.imei         = _rand_imei()
            if not d.mac_address: d.mac_address  = _rand_mac()

            # Geo sync
            if d.proxy_enabled and d.proxy_host:
                tz, locale = await _geo_from_host(d.proxy_host)
                d.timezone = tz
                d.locale   = locale

            d.status = "starting"
            await s.commit()

            cfg = {k: getattr(d, k) for k in [
                "id", "name", "width", "height", "dpi", "fps",
                "ram_mb", "cpu_cores", "android_id", "imei", "mac_address",
                "locale", "timezone", "profile_id",
                "proxy_enabled", "proxy_type", "proxy_host",
                "proxy_port", "proxy_user", "proxy_pass",
            ]}

        # Load profile args
        profile_args = []
        if cfg["profile_id"]:
            async with AsyncSessionLocal() as s:
                p = await s.get(DeviceProfile, cfg["profile_id"])
                if p:
                    profile_args = [
                        f"ro.product.manufacturer={p.manufacturer}",
                        f"ro.product.brand={p.brand}",
                        f"ro.product.model={p.model}",
                        f"ro.product.device={p.device}",
                        f"ro.product.name={p.product}",
                        f"ro.product.system.manufacturer={p.manufacturer}",
                        f"ro.product.system.brand={p.brand}",
                        f"ro.product.system.model={p.model}",
                        f"ro.build.version.release={p.release}",
                        f"ro.build.version.sdk={p.sdk}",
                    ]
                    if p.fingerprint:
                        profile_args.append(f"ro.build.fingerprint={p.fingerprint}")
                    if p.build_id:
                        profile_args.append(f"ro.build.id={p.build_id}")
                    if p.hardware:
                        profile_args.append(f"ro.hardware={p.hardware}")
                    if p.extra_props:
                        for line in p.extra_props.splitlines():
                            line = line.strip()
                            if "=" in line and not line.startswith("#"):
                                profile_args.append(line)

        adb_port  = self._alloc_port()
        cname     = f"{DEVICE_PREFIX}-{device_id[:8]}"
        data_path = os.path.join(ANDROID_DATA_DIR, device_id)
        _ensure_dir(data_path)

        # Remove stale containers
        for n in [cname, f"{cname}-tun"]:
            try:
                old = self.client.containers.get(n)
                await loop.run_in_executor(None, lambda c=old: c.remove(force=True))
            except docker.errors.NotFound:
                pass

        devices_list = ["/dev/net/tun:/dev/net/tun"]
        if os.path.exists("/dev/kvm"):
            devices_list.insert(0, "/dev/kvm:/dev/kvm")

        redroid_cmd = [
            f"androidboot.redroid_width={cfg['width']}",
            f"androidboot.redroid_height={cfg['height']}",
            f"androidboot.redroid_dpi={cfg['dpi']}",
            f"androidboot.redroid_fps={cfg['fps']}",
            "androidboot.redroid_gpu_mode=guest",
            "androidboot.use_memfd=true",
            f"ro.serialno={cfg['android_id']}",
            f"ro.boot.serialno={cfg['android_id']}",
            f"persist.sys.locale={cfg['locale']}",
            f"persist.sys.timezone={cfg['timezone']}",
        ] + profile_args

        # Map host data path → container /data for persistence
        # NOTE: host path must be accessible from docker daemon
        host_data = data_path   # e.g. /data/android-data/<device_id>

        try:
            container = await loop.run_in_executor(
                None,
                lambda: self.client.containers.run(
                    image=REDROID_IMAGE,
                    name=cname,
                    detach=True,
                    privileged=True,
                    cap_add=["NET_ADMIN", "SYS_ADMIN"],
                    devices=devices_list,
                    network=DOCKER_NETWORK,
                    ports={"5555/tcp": adb_port},
                    mem_limit=f"{cfg['ram_mb']}m",
                    nano_cpus=cfg["cpu_cores"] * 1_000_000_000,
                    restart_policy={"Name": "unless-stopped"},
                    volumes={host_data: {"bind": "/data", "mode": "rw"}},
                    command=redroid_cmd,
                    labels={
                        "android-farm.device": device_id,
                        "android-farm.name":   cfg["name"],
                    },
                )
            )

            async with AsyncSessionLocal() as s:
                dev = await s.get(Device, device_id)
                if dev:
                    dev.container_id = container.id
                    dev.adb_port     = adb_port
                    dev.adb_serial   = f"localhost:{adb_port}"
                    dev.data_volume  = host_data
                    dev.status       = "running"
                    dev.started_at   = datetime.utcnow()
                    dev.health_fails = 0
                    await s.commit()

            # Start sing-box sidecar
            tun_id = None
            if cfg["proxy_enabled"] and cfg["proxy_host"]:
                tun_id = await self._start_singbox(
                    cname, device_id,
                    cfg["proxy_type"], cfg["proxy_host"],
                    cfg["proxy_port"], cfg["proxy_user"], cfg["proxy_pass"],
                )

            async with AsyncSessionLocal() as s:
                dev = await s.get(Device, device_id)
                if dev:
                    dev.tun_container_id = tun_id
                    await s.commit()

            asyncio.create_task(self._register_adb(adb_port, cname))
            logger.info(f"Started {cfg['name']} adb={adb_port} tz={cfg['timezone']} locale={cfg['locale']}")

        except Exception as e:
            self._used_ports.discard(adb_port)
            async with AsyncSessionLocal() as s:
                dev = await s.get(Device, device_id)
                if dev:
                    dev.status = "error"
                    await s.commit()
            logger.error(f"start_device {device_id}: {e}", exc_info=True)
            raise

    # ── sing-box sidecar ──────────────────────────────────────
    async def _start_singbox(
        self, redroid_name: str, device_id: str,
        proxy_type: str, host: str, port: int,
        user: Optional[str], pwd: Optional[str],
    ) -> Optional[str]:
        loop = asyncio.get_event_loop()
        tun_name = f"{redroid_name}-tun"

        try:
            config = _singbox_config(proxy_type, host, port, user, pwd)
        except ValueError as e:
            logger.error(f"singbox config: {e}")
            return None

        # Write config to host path (bind-mounted into sing-box container)
        cfg_dir = os.path.join(SINGBOX_CFG_DIR, device_id[:8])
        _ensure_dir(cfg_dir)
        cfg_file = os.path.join(cfg_dir, "config.json")
        with open(cfg_file, "w") as f:
            json.dump(config, f, indent=2)

        # Remove stale tun container
        try:
            old = self.client.containers.get(tun_name)
            await loop.run_in_executor(None, lambda: old.remove(force=True))
        except docker.errors.NotFound:
            pass

        try:
            tun = await loop.run_in_executor(
                None,
                lambda: self.client.containers.run(
                    image=SINGBOX_IMAGE,
                    name=tun_name,
                    detach=True,
                    # Share network namespace with Redroid — TUN intercepts all Android traffic
                    network_mode=f"container:{redroid_name}",
                    cap_add=["NET_ADMIN", "SYS_PTRACE"],
                    devices=["/dev/net/tun:/dev/net/tun"],
                    restart_policy={"Name": "unless-stopped"},
                    # Bind-mount config dir from host (path must match what host sees)
                    volumes={cfg_dir: {"bind": "/etc/sing-box", "mode": "ro"}},
                    command=["run", "-c", "/etc/sing-box/config.json"],
                    labels={"android-farm.tun-for": redroid_name},
                )
            )
            logger.info(f"sing-box started for {redroid_name} via {proxy_type}://{host}:{port}")
            return tun.id
        except Exception as e:
            logger.error(f"sing-box start {redroid_name}: {e}")
            return None

    # ── Apply proxy live ──────────────────────────────────────
    async def apply_proxy(self, device_id: str):
        async with AsyncSessionLocal() as s:
            d = await s.get(Device, device_id)
            if not d or d.status != "running":
                raise ValueError("Device not running")
            cname            = f"{DEVICE_PREFIX}-{d.id[:8]}"
            tun_container_id = d.tun_container_id
            proxy_enabled    = d.proxy_enabled
            proxy_type       = d.proxy_type
            host, port       = d.proxy_host, d.proxy_port
            user, pwd        = d.proxy_user, d.proxy_pass

            if proxy_enabled and host:
                tz, locale = await _geo_from_host(host)
                d.timezone = tz
                d.locale   = locale
                await s.commit()

        await self._stop_tun(tun_container_id, cname)

        tun_id = None
        if proxy_enabled and host:
            tun_id = await self._start_singbox(cname, device_id, proxy_type, host, port, user, pwd)
            asyncio.create_task(self._apply_tz_locale(device_id))
        else:
            await self._restore_routing(cname)

        async with AsyncSessionLocal() as s:
            d = await s.get(Device, device_id)
            if d:
                d.tun_container_id = tun_id
                await s.commit()

    async def _apply_tz_locale(self, device_id: str, delay: float = 8.0):
        await asyncio.sleep(delay)
        async with AsyncSessionLocal() as s:
            d = await s.get(Device, device_id)
            if not d or not d.adb_port:
                return
            port, tz, locale = d.adb_port, d.timezone, d.locale

        serial = f"localhost:{port}"
        for cmd in [
            f"setprop persist.sys.timezone {tz}",
            f"setprop persist.sys.locale {locale}",
            "am broadcast -a android.intent.action.TIMEZONE_CHANGED",
            "am broadcast -a android.intent.action.LOCALE_CHANGED",
        ]:
            try:
                p = await asyncio.create_subprocess_exec(
                    "adb", "-s", serial, "shell", cmd,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
                await asyncio.wait_for(p.communicate(), timeout=10)
            except Exception:
                pass

    async def _stop_tun(self, tun_id: Optional[str], cname: str):
        loop = asyncio.get_event_loop()
        for ref in filter(None, [tun_id, f"{cname}-tun"]):
            try:
                c = self.client.containers.get(ref)
                await loop.run_in_executor(None, lambda x=c: x.remove(force=True))
                break
            except docker.errors.NotFound:
                pass

    async def _restore_routing(self, cname: str):
        loop = asyncio.get_event_loop()
        try:
            c = self.client.containers.get(cname)
            await loop.run_in_executor(
                None,
                lambda: c.exec_run(
                    ["sh", "-c", "ip route replace default dev eth0 2>/dev/null || true"],
                    privileged=True,
                )
            )
        except Exception as e:
            logger.debug(f"restore_routing {cname}: {e}")

    async def test_proxy(self, device_id: str) -> dict:
        import time
        loop = asyncio.get_event_loop()
        async with AsyncSessionLocal() as s:
            d = await s.get(Device, device_id)
            if not d or not d.container_id:
                return {"success": False, "error": "Device not running"}
            cname = f"{DEVICE_PREFIX}-{d.id[:8]}"
        try:
            c  = self.client.containers.get(cname)
            t0 = time.monotonic()
            r  = await loop.run_in_executor(
                None,
                lambda: c.exec_run([
                    "sh", "-c",
                    "curl -s -o /dev/null -w '%{http_code}' --max-time 10 "
                    "https://connectivitycheck.gstatic.com/generate_204"
                ])
            )
            ms   = int((time.monotonic() - t0) * 1000)
            code = r.output.decode(errors="replace").strip()
            return {"success": code == "204", "http_code": code, "latency_ms": ms}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ── Stop / Delete ─────────────────────────────────────────
    async def stop_device(self, device_id: str):
        loop = asyncio.get_event_loop()
        async with AsyncSessionLocal() as s:
            d = await s.get(Device, device_id)
            if not d:
                raise ValueError("Device not found")
            cname            = f"{DEVICE_PREFIX}-{device_id[:8]}"
            container_id     = d.container_id
            tun_container_id = d.tun_container_id
            adb_port         = d.adb_port
            serial           = d.adb_serial
            d.status             = "stopped"
            d.container_id       = None
            d.tun_container_id   = None
            d.adb_port           = None
            d.adb_serial         = None
            await s.commit()

        await self._stop_tun(tun_container_id, cname)

        if container_id:
            try:
                c = self.client.containers.get(container_id)
                await loop.run_in_executor(None, lambda: c.stop(timeout=15))
                await loop.run_in_executor(None, c.remove)
            except docker.errors.NotFound:
                pass

        if adb_port:
            self._used_ports.discard(adb_port)

        if serial:
            try:
                sw = self.client.containers.get("scrcpy-web")
                await loop.run_in_executor(
                    None, lambda: sw.exec_run(["adb", "disconnect", serial])
                )
            except Exception:
                pass

        logger.info(f"Stopped {device_id}")

    async def delete_device(self, device_id: str, delete_data: bool = False):
        # Snapshot data path before stopping
        async with AsyncSessionLocal() as s:
            d = await s.get(Device, device_id)
            data_path = d.data_volume if d else None
            cfg_dir   = os.path.join(SINGBOX_CFG_DIR, device_id[:8])

        try:
            await self.stop_device(device_id)
        except Exception:
            pass

        async with AsyncSessionLocal() as s:
            d = await s.get(Device, device_id)
            if d:
                await s.delete(d)
                await s.commit()

        if delete_data:
            import shutil
            for path in [data_path, cfg_dir]:
                if path and os.path.exists(path):
                    try:
                        shutil.rmtree(path)
                    except Exception as e:
                        logger.warning(f"delete_data {path}: {e}")

    # ── ADB registration ──────────────────────────────────────
    async def _register_adb(self, adb_port: int, cname: str, retries: int = 18):
        host_serial  = f"localhost:{adb_port}"
        inner_serial = f"{cname}:5555"
        for i in range(retries):
            await asyncio.sleep(10)
            try:
                p = await asyncio.create_subprocess_exec(
                    "adb", "connect", host_serial,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
                out, _ = await asyncio.wait_for(p.communicate(), timeout=10)
                if b"connected" in out.lower() or b"already" in out.lower():
                    logger.info(f"ADB ready: {host_serial}")
                    await self._scrcpy_connect(inner_serial)
                    return
            except Exception as e:
                logger.debug(f"ADB attempt {i+1} for {host_serial}: {e}")
        logger.warning(f"ADB timeout: {host_serial}")

    async def _scrcpy_connect(self, serial: str):
        loop = asyncio.get_event_loop()
        try:
            sw = self.client.containers.get("scrcpy-web")
            await loop.run_in_executor(None, lambda: sw.exec_run(["adb", "connect", serial]))
            logger.info(f"scrcpy-web → {serial}")
        except Exception as e:
            logger.debug(f"scrcpy_connect {serial}: {e}")

    async def cleanup(self):
        if self._health_task:
            self._health_task.cancel()
        if self.client:
            self.client.close()


docker_manager = DockerManager()
