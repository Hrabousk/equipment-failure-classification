import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException

from database import db, rows
from dependencies import current_user
from schemas import AckIn


router = APIRouter()


@router.get("/api/incidents")
async def list_incidents(status: str = "", order: Literal["asc", "desc"] = "desc", u=Depends(current_user)):
    items = rows(await db.pool.fetch(
        f"SELECT i.*, e.name AS equipment_name, us.full_name AS reviewer FROM incidents i "
        f"JOIN equipment e ON e.id=i.equipment_id LEFT JOIN users us ON us.id=i.reviewed_by "
        f"WHERE ($1='' OR i.status=$1) ORDER BY i.detected_at {order.upper()} LIMIT 300", status))
    for item in items:
        item['diagnostic_details'] = json.loads(item['diagnostic_details'])
    return items


@router.post("/api/incidents/{iid}/ack")
async def ack_incident(iid: int, data: AckIn, u=Depends(current_user)):
    async with db.pool.acquire() as c, c.transaction():
        await c.fetchrow("SELECT id FROM equipment WHERE id=(SELECT equipment_id FROM incidents WHERE id=$1) FOR UPDATE",iid)
        inc = await c.fetchrow("SELECT * FROM incidents WHERE id=$1 FOR UPDATE", iid)
        if not inc:
            raise HTTPException(404)
        if inc["status"] != "new":
            raise HTTPException(409, "Инцидент уже квитирован")
        if data.decision == 'reject' and inc['severity'] == 'critical' and await c.fetchval(
                'SELECT protection_latched FROM equipment WHERE id=$1', inc['equipment_id']):
            raise HTTPException(409, 'Аварийная остановка. Подтвердите инцидент и выполните ремонт для снятия защитной остановки.')
        new_status = "confirmed" if data.decision == "confirm" else "rejected"
        await c.execute("UPDATE incidents SET status=$2, reviewed_by=$3, reviewed_at=NOW() WHERE id=$1",
                        iid, new_status, u["id"])
        eid = inc['equipment_id']
        if new_status == 'confirmed':
            await c.execute("UPDATE equipment SET status='maintenance' WHERE id=$1",eid)
            await c.execute("UPDATE simulation_runs SET finished_at=now(),outcome='service' WHERE equipment_id=$1 AND finished_at IS NULL",eid)
        else:
            await c.execute("UPDATE equipment SET status='ok' WHERE id=$1",eid)
        await c.execute("UPDATE simulator_controls SET hits=0,clear_ticks=0 WHERE equipment_id=$1",eid)
    await db.audit(u["id"], new_status, "incidents", {"id": iid})
    return {"ok": True, "status": new_status}
