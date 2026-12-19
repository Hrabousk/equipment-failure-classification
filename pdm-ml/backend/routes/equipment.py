from typing import Literal

from fastapi import APIRouter, Depends, HTTPException

from database import DEFAULT_SENSORS, db, rows
from dependencies import admin_only, current_user
from schemas import EquipmentIn
from services.monitoring import latest, refresh_equipment_cache


router = APIRouter()


@router.get("/api/equipment")
async def list_equipment(q: str = "", sort: Literal["id", "name", "status"] = "id", u=Depends(current_user)):
    order = {"id": "e.id", "name": "e.name", "status": "e.status, e.id"}[sort]
    rs = await db.pool.fetch(
        f"SELECT e.*, (SELECT COUNT(*) FROM incidents i WHERE i.equipment_id=e.id "
        f"AND i.status IN ('new','confirmed')) AS open_incidents "
        f"FROM equipment e WHERE e.name ILIKE $1 OR e.description ILIKE $1 ORDER BY {order}",
        f"%{q}%")
    return [{**dict(r), "latest": latest.get(r["id"])} for r in rs]


@router.get("/api/equipment/{eid}")
async def get_equipment(eid: int, u=Depends(current_user)):
    e = await db.pool.fetchrow("SELECT * FROM equipment WHERE id=$1", eid)
    if not e:
        raise HTTPException(404)
    sensors = await db.pool.fetch("SELECT id,parameter,unit FROM sensors WHERE equipment_id=$1 ORDER BY id", eid)
    return {**dict(e), "sensors": rows(sensors), "latest": latest.get(eid)}


@router.post("/api/equipment")
async def create_equipment(data: EquipmentIn, u=Depends(admin_only)):
    async with db.pool.acquire() as c, c.transaction():
        eid = await c.fetchval("INSERT INTO equipment (name,machine_type,description) VALUES ($1,$2,$3) RETURNING id",
                               data.name, data.machine_type, data.description)
        await c.executemany("INSERT INTO sensors (equipment_id,parameter,unit) VALUES ($1,$2,$3)",
                            [(eid, p, un) for p, un in DEFAULT_SENSORS])
    await refresh_equipment_cache()
    await db.audit(u["id"], "create", "equipment", {"id": eid, **data.model_dump()})
    return {"id": eid}


@router.put("/api/equipment/{eid}")
async def update_equipment(eid: int, data: EquipmentIn, u=Depends(admin_only)):
    r = await db.pool.execute("UPDATE equipment SET name=$2, machine_type=$3, description=$4 WHERE id=$1",
                              eid, data.name, data.machine_type, data.description)
    if r.endswith(" 0"):
        raise HTTPException(404)
    await refresh_equipment_cache()
    await db.audit(u["id"], "update", "equipment", {"id": eid, **data.model_dump()})
    return {"ok": True}


@router.delete("/api/equipment/{eid}")
async def delete_equipment(eid: int, u=Depends(admin_only)):
    if await db.pool.fetchval('SELECT EXISTS(SELECT FROM simulation_runs WHERE equipment_id=$1)',eid):
        raise HTTPException(409, 'Станок используется в истории запусков')
    await db.pool.execute("DELETE FROM equipment WHERE id=$1", eid)
    await refresh_equipment_cache()
    await db.audit(u["id"], "delete", "equipment", {"id": eid})
    return {"ok": True}
