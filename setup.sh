#!/bin/bash
set -e
RED='\033[0;31m';GREEN='\033[0;32m';YELLOW='\033[1;33m';CYAN='\033[0;36m';NC='\033[0m'
log(){ echo -e "${CYAN}[farm]${NC} $1"; }
ok(){  echo -e "${GREEN}[ok]${NC} $1"; }
warn(){echo -e "${YELLOW}[warn]${NC} $1"; }
err(){echo -e "${RED}[err]${NC} $1";exit 1;}

log "Android Farm v2 — Setup"
echo ""

command -v docker &>/dev/null || err "Docker not installed"
docker info &>/dev/null       || err "Docker daemon not running"
ok "Docker OK"

# KVM
if [ -e /dev/kvm ]; then ok "KVM found — hardware acceleration enabled"
else warn "/dev/kvm not found — emulator will be slow. Install: sudo apt install linux-modules-extra-\$(uname -r)"; fi

# Kernel modules (required for Redroid)
log "Loading kernel modules…"
if sudo modprobe binder_linux devices="binder,hwbinder,vndbinder" 2>/dev/null; then
    ok "binder_linux loaded"
else
    warn "binder_linux load failed — try: sudo apt install linux-modules-extra-\$(uname -r)"
fi

# Make persistent
if [ ! -f /etc/modules-load.d/redroid.conf ]; then
    echo "binder_linux" | sudo tee /etc/modules-load.d/redroid.conf > /dev/null
    echo 'options binder_linux devices=binder,hwbinder,vndbinder' | sudo tee /etc/modprobe.d/binder.conf > /dev/null
    ok "Kernel modules configured for boot"
fi

# Data dirs
mkdir -p data/db data/apks data/singbox-configs data/android-data
ok "Data directories ready"

# Pull images
log "Pulling Docker images…"
docker pull redroid/redroid:12.0.0-latest &
docker pull scavin/ws-scrcpy &
docker pull ghcr.io/sagernet/sing-box:latest &
wait
ok "Images pulled"

# Build + start
log "Building and starting…"
cd docker
docker compose up -d --build

echo ""
echo -e "${GREEN}══════════════════════════════════════${NC}"
echo -e "${GREEN}  Android Farm is running!${NC}"
echo -e "${GREEN}══════════════════════════════════════${NC}"
echo ""
echo -e "  Web UI    →  ${CYAN}http://localhost:3000${NC}"
echo -e "  API Docs  →  ${CYAN}http://localhost:8000/docs${NC}"
echo -e "  scrcpy-web→  ${CYAN}http://localhost:8080${NC}"
echo ""
echo -e "  Logs:   ${YELLOW}docker compose -f docker/docker-compose.yml logs -f backend${NC}"
echo -e "  Stop:   ${YELLOW}docker compose -f docker/docker-compose.yml down${NC}"
echo ""
