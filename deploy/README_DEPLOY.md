# Vento Stack Deployment Guide (Ubuntu VPS)

Services: **Vento** (main bot + Mini App FastAPI `:8080`), **VentoGhost** (anonim bot), **VentoAPI** (bot + API Gateway `:8095`).
Domain: `ventouz.duckdns.org` (Nginx + Certbot).

## Layout on the server

```
/home/ventouser/Vento-final/
├── Vento/          (.venv, main.py, requirements.txt)
├── VentoGhost/     (.venv, bot.py, requirements.txt)
├── VentoAPI/       (.venv, bot.py, api_server.py, requirements.txt)
├── mini-app/       (backend + frontend -> dist)
└── deploy/         (this folder: systemd units, nginx conf, setup script)
```

## One-command deploy

```bash
# 1. Upload the repo (from your Windows machine)
scp -r D:/Vento-final ventouser@<vps-ip>:/tmp/

# 2. Run the setup script on the VPS
ssh ventouser@<vps-ip>
cd /tmp/Vento-final/deploy
sudo bash setup_vps.sh /tmp/Vento-final
```

The script will:
- install system packages + Node.js 20 LTS,
- copy the repo to `/home/ventouser/Vento-final` (excluding `.venv`, `__pycache__`, `tests`, `node_modules`),
- create `Vento/.venv`, `VentoGhost/.venv`, `VentoAPI/.venv` and install requirements (`pyrotgfork`, `httpx`, ...),
- build `mini-app/frontend` (`npm install && npm run build`),
- install + enable + start `vento`, `ventoghost`, `ventoapi` systemd services,
- configure Nginx for `ventouz.duckdns.org`.

## SSL (Certbot)

After DNS for `ventouz.duckdns.org` points to the VPS:

```bash
sudo certbot --nginx -d ventouz.duckdns.org
```

Certbot edits the Nginx config to add HTTPS (443) + HTTP->HTTPS redirect automatically.

## Nginx routing

| Path | Backend |
|------|---------|
| `/v1/`, `/docs`, `/openapi.json`, `/redoc` | VentoAPI Gateway `127.0.0.1:8095` |
| `/`, `/api/`, `/vos/`, `/devil/`, `/ws/` | Vento Mini App `127.0.0.1:8080` |

## Service management

```bash
sudo systemctl status vento ventoghost ventoapi
sudo systemctl restart vento ventoghost ventoapi
sudo journalctl -u vento -f
sudo journalctl -u ventoghost -f
sudo journalctl -u ventoapi -f
```

## Notes

- API keys / bot tokens are read from the main Vento DB (`bot_settings`) and `.env` files — no credentials are hardcoded in `deploy/`.
- VentoGhost and VentoAPI both use **pyrotgfork** (stories API). Do not downgrade to `pyrogram` 2.0.x.
- Re-running `setup_vps.sh` is safe: it re-copies code and reinstalls deps; runtime data (`data/`, sessions) is preserved.
