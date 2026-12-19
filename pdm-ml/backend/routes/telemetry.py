import asyncio

from fastapi import APIRouter, Header

from schemas import TelemetryData
from security import simulator_only
from services.monitoring import ingest_locked, telemetry_locks
from settings import DEMO_MODE, SIMULATED_IDS


router = APIRouter()


@router.post("/telemetry")
async def ingest(t: TelemetryData, x_simulator_key: str = Header(default='')):
    if DEMO_MODE and t.equipment_id in SIMULATED_IDS:
        simulator_only(x_simulator_key)
    lock = telemetry_locks.setdefault(t.equipment_id, asyncio.Lock())
    async with lock:
        return await ingest_locked(t)
