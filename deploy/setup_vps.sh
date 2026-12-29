#!/bin/bash
set -e

# ============================================================
# Vento Stack - one-script VPS setup (Ubuntu / Oracle Cloud)
# Services: vento (bot + Mini App :8080), ventoghost (bot),
#           ventoapi (bot + API Gateway :8095)
# Domain:   ventouz.duckdns.org (Nginx + Certbot)
#
# Usage:
#   1. Upload the repo to the VPS, e.g.:
#        scp -r Vento-final ventouser@<vps-ip>:/tmp/
#   2. Run:
#        ssh ventouser@<vps-ip>
#        cd /tmp/Vento-final/deploy
#        sudo bash setup_vps.sh /tmp/Vento-final
# ============================================================

APP_USER="ventouser"
APP_DIR="/home/${APP_USER}/Vento-final"
SRC_DIR="${1:-/tmp/Vento-final}"

if [ ! -d "$SRC_DIR/Vento" ] || [ ! -d "$SRC_DIR/VentoGhost" ] || [ ! -d "$SRC_DIR/VentoAPI" ]; then
    echo "ERROR: $SRC_DIR does not look like the Vento-final repo (missing Vento/VentoGhost/VentoAPI)."
    echo "Usage: sudo bash setup_vps.sh /path/to/Vento-final"
    exit 1
fi

echo "=== Vento Stack VPS Setup ==="
echo "Source: $SRC_DIR"
echo "Target: $APP_DIR"

# ---------- 1. System packages ----------
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3 python3-venv python3-pip nginx certbot python3-certbot-nginx git curl rsync

# Node.js 20 LTS (NodeSource) for the Mini App frontend build
if ! command -v node >/dev/null 2>&1 || [ "$(node -v | sed 's/v//' | cut -d. -f1)" -lt 18 ]; then
    echo "Installing Node.js 20 LTS..."
    curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
    sudo apt install -y nodejs
fi
node -v
npm -v

# ---------- 2. User & directories ----------
sudo useradd -m -s /bin/bash "$APP_USER" || true
sudo mkdir -p "$APP_DIR"
sudo chown -R "$APP_USER:$APP_USER" "/home/$APP_USER"

# ---------- 3. Copy code (exclude venvs, caches, tests, node_modules) ----------
echo "Copying code to $APP_DIR ..."
sudo -u "$APP_USER" rsync -a \
    --exclude='.venv' --exclude='venv' --exclude='__pycache__' \
    --exclude='.git' --exclude='tests' --exclude='*.pyc' \
    --exclude='node_modules' --exclude='.pytest_cache' \
    "$SRC_DIR/" "$APP_DIR/"

# ---------- 4. Python virtualenvs + dependencies ----------
for svc in Vento VentoGhost VentoAPI; do
    echo "--- $svc: creating .venv and installing requirements ---"
    if [ ! -d "$APP_DIR/$svc/.venv" ]; then
        sudo -u "$APP_USER" python3 -m venv "$APP_DIR/$svc/.venv"
    fi
    sudo -u "$APP_USER" "$APP_DIR/$svc/.venv/bin/pip" install --upgrade pip
    sudo -u "$APP_USER" "$APP_DIR/$svc/.venv/bin/pip" install -r "$APP_DIR/$svc/requirements.txt"
done

# ---------- 5. Mini App frontend build ----------
echo "--- mini-app/frontend: npm install && npm run build ---"
cd "$APP_DIR/mini-app/frontend"
sudo -u "$APP_USER" npm install
sudo -u "$APP_USER" npm run build

# ---------- 6. systemd services ----------
echo "--- Installing systemd units ---"
sudo cp "$APP_DIR/deploy/vento.service" /etc/systemd/system/vento.service
sudo cp "$APP_DIR/deploy/ventoghost.service" /etc/systemd/system/ventoghost.service
sudo cp "$APP_DIR/deploy/ventoapi.service" /etc/systemd/system/ventoapi.service
sudo systemctl daemon-reload
sudo systemctl enable vento ventoghost ventoapi
sudo systemctl restart vento ventoghost ventoapi

# ---------- 7. Nginx ----------
echo "--- Configuring Nginx ---"
sudo cp "$APP_DIR/deploy/nginx_ventouz.conf" /etc/nginx/sites-available/ventouz
sudo ln -sf /etc/nginx/sites-available/ventouz /etc/nginx/sites-enabled/ventouz
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl reload nginx

# ---------- 8. Status ----------
sleep 3
sudo systemctl --no-pager --full status vento ventoghost ventoapi || true

echo ""
echo "=== Setup Complete ==="
echo "Services: vento (bot + Mini App :8080), ventoghost (bot), ventoapi (bot + API :8095)"
echo ""
echo "Next steps:"
echo "  1. Review .env files if needed:"
echo "       nano $APP_DIR/Vento/.env"
echo "       nano $APP_DIR/VentoGhost/.env"
echo "       nano $APP_DIR/VentoAPI/.env"
echo "  2. Issue SSL certificate (after DNS points to this VPS):"
echo "       sudo certbot --nginx -d ventouz.duckdns.org"
echo "  3. Useful commands:"
echo "       sudo systemctl status vento ventoghost ventoapi"
echo "       sudo journalctl -u vento -f"
echo "       sudo journalctl -u ventoghost -f"
echo "       sudo journalctl -u ventoapi -f"
