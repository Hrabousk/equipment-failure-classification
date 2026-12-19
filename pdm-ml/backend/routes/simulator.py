import asyncio
from typing import Literal

from database import db, rows
from dependencies import admin_only
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from security import simulator_only
from services.monitoring import advance, equipment_types, telemetry_locks
from settings import DEMO_MODE, SIMULATED_IDS
from simulation import plan

router = APIRouter()


class Config(BaseModel):
    model: Literal["RF", "MLP"]
    target: Literal[70, 80, 90, 95]


class Start(BaseModel):
    scenario: Literal["temporary", "failure", "random", "repeat"]


@router.post("/api/simulator/tick")
async def tick(service=Depends(simulator_only)):
    for eid in SIMULATED_IDS:
        if eid in equipment_types:
            async with telemetry_locks.setdefault(eid, asyncio.Lock()):
                await advance(eid)
    return {"ok": True}


@router.get("/api/simulator")
async def simulator_list(u=Depends(admin_only)):
    machines = rows(
        await db.pool.fetch(
            """SELECT e.id,e.name,e.status,
        coalesce(c.heartbeat_at>now()-interval '8 seconds',false) AS online,
        r.id AS last_id,r.step,r.outcome,r.finished_at
        FROM equipment e LEFT JOIN simulator_controls c ON c.equipment_id=e.id
        LEFT JOIN LATERAL (SELECT * FROM simulation_runs WHERE equipment_id=e.id
        ORDER BY id DESC LIMIT 1) r ON true WHERE e.id=ANY($1::int[]) ORDER BY e.id""",
            SIMULATED_IDS,
        )
    )
    for m in machines:
        m["can_start"] = bool(
            m["online"] and m["status"] == "ok" and (not m["last_id"] or m["finished_at"])
        )
    return dict(
        enabled=DEMO_MODE,
        machines=machines,
        config=dict(await db.pool.fetchrow("SELECT * FROM ml_config")),
        runs=rows(await db.pool.fetch("SELECT * FROM simulation_runs ORDER BY id DESC LIMIT 10")),
    )


@router.post("/api/simulator/config")
async def configure(data: Config, u=Depends(admin_only)):
    if data.model == "RF" and data.target == 95:
        raise HTTPException(
            422,
            "При цели 95% порог Random Forest равен нулю. Тревога срабатывала бы на каждом замере.",
        )
    async with db.pool.acquire() as c, c.transaction():
        await c.fetchrow("SELECT * FROM ml_config FOR UPDATE")
        if await c.fetchval("SELECT EXISTS(SELECT FROM simulation_runs WHERE finished_at IS NULL)"):
            raise HTTPException(409, "Дождитесь окончания сценариев")
        await c.execute("UPDATE ml_config SET model=$1,target=$2", data.model, data.target)
        await c.execute("UPDATE simulator_controls SET hits=0,clear_ticks=0")
    await db.audit(u["id"], "ml_config", "ml_config", data.model_dump())
    return {"ok": True}


@router.post("/api/simulator/{eid}/start")
async def start(eid: int, data: Start, u=Depends(admin_only)):
    if not DEMO_MODE or eid not in SIMULATED_IDS:
        raise HTTPException(404)
    async with db.pool.acquire() as c, c.transaction():
        config = await c.fetchrow("SELECT * FROM ml_config FOR SHARE")
        ready = await c.fetchval(
            """SELECT e.status='ok' AND c.heartbeat_at>now()-interval '8 seconds'
            FROM equipment e JOIN simulator_controls c ON e.id=c.equipment_id WHERE e.id=$1 FOR UPDATE""",
            eid,
        )
        last = await c.fetchrow(
            "SELECT * FROM simulation_runs WHERE equipment_id=$1 ORDER BY id DESC LIMIT 1", eid
        )
        if not ready or (last and not last["finished_at"]):
            raise HTTPException(409, "Запуск недоступен")
        repeat = data.scenario == "repeat"
        if repeat and not last:
            raise HTTPException(409, "Нет предыдущего запуска")
        values = (
            [
                last[k]
                for k in ("scenario", "failure_type", "start_sample_id", "target_sample_id", "seed")
            ]
            if repeat
            else plan(data.scenario, config["model"], eid)
        )
        run_id = await c.fetchval(
            """INSERT INTO simulation_runs(equipment_id,scenario,failure_type,
            start_sample_id,target_sample_id,seed,model,target,replay_of)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) RETURNING id""",
            eid,
            *values,
            config["model"],
            config["target"],
            last["id"] if repeat else None,
        )
        await c.execute(
            "UPDATE simulator_controls SET hits=0,clear_ticks=0 WHERE equipment_id=$1", eid
        )
    await db.audit(u["id"], "start", "simulation_runs", {"id": run_id})
    return {"id": run_id}
