"""FastAPI entry point. Run with uvicorn backend:app from this directory."""
from contextlib import asynccontextmanager
from pathlib import Path
import os
import secrets

from fastapi import FastAPI
from fastapi.responses import FileResponse

from database import db
from routes import (
    telemetry,
    simulator,
    auth,
    users,
    equipment,
    incidents,
    inventory,
    cart,
    orders,
    reports,
    exchange,
)
from services.diagnostics import predictor
from services.monitoring import refresh_equipment_cache, restore_monitoring
from settings import BASE_DIR, DEMO_MODE, GRAFANA_PUBLIC_URL


@asynccontextmanager
async def lifespan(app: FastAPI):
    if DEMO_MODE:
        key_path = Path(os.environ['SIMULATOR_KEY_FILE'])
        key_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with key_path.open('x') as key_file:
                key_file.write(secrets.token_hex(32))
            key_path.chmod(0o600)
        except FileExistsError:
            pass
    await db.connect()
    try:
        await refresh_equipment_cache()
        predictor.load()
        await restore_monitoring()
        yield
    finally:
        await db.close()


app = FastAPI(title="АИС диагностики AI4I", lifespan=lifespan)


@app.get("/")
async def index():
    return FileResponse(os.path.join(BASE_DIR, "static", "index.html"))


@app.get("/health")
async def health():
    return {"status": "ok", "timescaledb": db.timescale, "model": predictor.model is not None}


@app.get("/api/config")
async def config():
    return {"grafana_url": GRAFANA_PUBLIC_URL, "demo_mode": DEMO_MODE}

app.include_router(telemetry.router)
app.include_router(simulator.router)
app.include_router(auth.router)
app.include_router(users.router)
app.include_router(equipment.router)
app.include_router(incidents.router)
app.include_router(inventory.router)
app.include_router(cart.router)
app.include_router(orders.router)
app.include_router(reports.router)
app.include_router(exchange.router)
