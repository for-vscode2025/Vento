from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import os
import time
import logging

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Load .env ONLY in development (not production)
if os.getenv("RAILWAY_ENVIRONMENT") is None:
    from dotenv import load_dotenv
    load_dotenv()
    logger.info("📂 Loaded .env file (local development)")
else:
    logger.info("☁️ Running on Railway - skipping .env file")

from db import get_pool, close_pool


@asynccontextmanager
async def lifespan(app):
    # DIAGNOSTIC LOGGING - Startup
    logger.info("=" * 60)
    logger.info("🚀 VENTO MINI APP BACKEND STARTING")
    logger.info("=" * 60)
    logger.info(f"🔧 PORT from env: {os.getenv('PORT', 'NOT SET')}")
    logger.info(f"🔧 DATABASE_URL set: {'YES' if os.getenv('DATABASE_URL') else 'NO'}")
    logger.info(f"🔧 BOT_TOKEN set: {'YES' if os.getenv('BOT_TOKEN') else 'NO'}")
    logger.info(f"🔧 VENTO_ALLOWED_ORIGINS: {os.getenv('VENTO_ALLOWED_ORIGINS', 'NOT SET')}")
    logger.info(f"🔧 DEV_MODE: {os.getenv('DEV_MODE', 'NOT SET')}")
    logger.info(f"🔧 RAILWAY_ENVIRONMENT: {os.getenv('RAILWAY_ENVIRONMENT', 'NOT SET')}")
    logger.info("=" * 60)
    
    await get_pool()
    logger.info("✅ Database pool initialized")
    yield
    await close_pool()
    logger.info("🛑 Database pool closed")


app = FastAPI(title="Vento Mini App API", version="1.0.0", lifespan=lifespan)

allowed_origins_env = os.getenv("VENTO_ALLOWED_ORIGINS", "")
if allowed_origins_env:
    allowed_origins = [o.strip() for o in allowed_origins_env.split(",") if o.strip()]
else:
    # Allow the new Railway domain for frontend-backend communication
    allowed_origins = ["https://vento-production-c29e.up.railway.app", "*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from routers import users, subscription, commands, admin, stats, login

app.include_router(users.router, prefix="/api/users", tags=["Users"])
app.include_router(subscription.router, prefix="/api/subscription", tags=["Subscription"])
app.include_router(commands.router, prefix="/api/commands", tags=["Commands"])
app.include_router(admin.router, prefix="/api/admin", tags=["Admin"])
app.include_router(stats.router, prefix="/api/stats", tags=["Stats"])
app.include_router(login.router, prefix="/api/login", tags=["Login"])


@app.get("/")
async def root():
    return {"status": "ok", "message": "Vento Mini App API is running"}


@app.get("/health")
async def health():
    return {"status": "healthy", "timestamp": int(time.time())}


@app.get("/debug")
async def debug():
    """Diagnostic endpoint to verify environment variables"""
    return {
        "port": os.getenv("PORT", "NOT SET"),
        "database_url_set": bool(os.getenv("DATABASE_URL")),
        "bot_token_set": bool(os.getenv("BOT_TOKEN")),
        "allowed_origins": os.getenv("VENTO_ALLOWED_ORIGINS", "NOT SET"),
        "dev_mode": os.getenv("DEV_MODE", "NOT SET"),
        "railway_env": os.getenv("RAILWAY_ENVIRONMENT", "NOT SET"),
    }


if __name__ == "__main__":
    import uvicorn
    logger.info("🚀 Starting Uvicorn strictly on port 8080")
    uvicorn.run("main:app", host="0.0.0.0", port=8080)
