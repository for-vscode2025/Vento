# ---------- Stage 1: Mini App frontend build ----------
FROM node:20-slim AS frontend
WORKDIR /build/mini-app/frontend
COPY mini-app/frontend/package.json mini-app/frontend/package-lock.json ./
RUN npm ci
COPY mini-app/frontend/ ./
RUN npm run build

# ---------- Stage 2: Python services ----------
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000

WORKDIR /app

# Python dependencies (all three services share one environment)
COPY Vento/requirements.txt /tmp/req_vento.txt
COPY VentoGhost/requirements.txt /tmp/req_ventoghost.txt
COPY VentoAPI/requirements.txt /tmp/req_ventoapi.txt
RUN pip install --no-cache-dir -r /tmp/req_vento.txt -r /tmp/req_ventoghost.txt -r /tmp/req_ventoapi.txt aiohttp

# Application code
COPY . .

# Built frontend assets
COPY --from=frontend /build/mini-app/frontend/dist /app/mini-app/frontend/dist

EXPOSE 8000
CMD ["python", "railway_start.py"]
