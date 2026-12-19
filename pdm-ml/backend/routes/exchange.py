from typing import Literal, Optional
import csv
import io
import json

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

from database import DEFAULT_SENSORS, db, rows
from dependencies import admin_only, current_user
from responses import file_resp
from schemas import EquipmentIn, PartIn
from services.exchange import DataExchangeManager, jsonable
from services.monitoring import refresh_equipment_cache


router = APIRouter()


@router.post("/api/import/equipment")
async def import_equipment(file: UploadFile = File(...), u=Depends(admin_only)):
    try:
        items = [EquipmentIn(**{k: (v or "").strip() if isinstance(v, str) else v for k, v in r.items()
                                if k in ("name", "machine_type", "description")})
                 for r in DataExchangeManager.parse(file.filename, await file.read())]
    except Exception as e:
        raise HTTPException(400, f"Ошибка разбора файла: {e}")
    async with db.pool.acquire() as c, c.transaction():
        for it in items:
            eid = await c.fetchval("INSERT INTO equipment (name,machine_type,description) VALUES ($1,$2,$3) RETURNING id",
                                   it.name, it.machine_type, it.description)
            await c.executemany("INSERT INTO sensors (equipment_id,parameter,unit) VALUES ($1,$2,$3)",
                                [(eid, p, un) for p, un in DEFAULT_SENSORS])
    await refresh_equipment_cache()
    await db.audit(u["id"], "import", "equipment", {"file": file.filename, "count": len(items)})
    return {"imported": len(items)}


@router.post("/api/import/parts")
async def import_parts(file: UploadFile = File(...), u=Depends(admin_only)):
    try:
        items = [PartIn(**r) for r in DataExchangeManager.parse(file.filename, await file.read())]
    except Exception as e:
        raise HTTPException(400, f"Ошибка разбора файла: {e}")
    async with db.pool.acquire() as c, c.transaction():
        await c.executemany(
            "INSERT INTO spare_parts (sku,name,category,stock,base_price) VALUES ($1,$2,$3,$4,$5) "
            "ON CONFLICT (sku) DO UPDATE SET name=EXCLUDED.name, category=EXCLUDED.category, "
            "stock=EXCLUDED.stock, base_price=EXCLUDED.base_price, archived=FALSE",
            [(p.sku, p.name, p.category, p.stock, p.base_price) for p in items])
    await db.audit(u["id"], "import", "spare_parts", {"file": file.filename, "count": len(items)})
    return {"imported": len(items)}


@router.get("/api/export/incidents")
async def export_incidents(fmt: Literal["json", "xml"] = "json", u=Depends(current_user)):
    items = jsonable(rows(await db.pool.fetch(
        "SELECT i.id, i.equipment_id, e.name AS equipment, i.detected_at, i.failure_type, "
        "ROUND(i.risk::numeric,4) AS risk, i.status, i.reviewed_at, i.run_id, i.diagnostic_source, i.severity FROM incidents i "
        "JOIN equipment e ON e.id=i.equipment_id ORDER BY i.id")))
    await db.audit(u["id"], f"export_{fmt}", "incidents", {"count": len(items)})
    if fmt == "xml":
        return file_resp(DataExchangeManager.to_xml("incidents", "incident", items), "incidents.xml", "application/xml")
    return file_resp(json.dumps(items, ensure_ascii=False, indent=2).encode(), "incidents.json", "application/json")


@router.get("/api/export/audit")
async def export_audit(fmt: Literal["json", "xml"] = "json", u=Depends(admin_only)):
    items = jsonable(rows(await db.pool.fetch(
        "SELECT a.id, a.time, us.login, a.action, a.table_name, a.details::text AS details "
        "FROM audit_logs a LEFT JOIN users us ON us.id=a.user_id ORDER BY a.id")))
    if fmt == "xml":
        return file_resp(DataExchangeManager.to_xml("audit_logs", "entry", items), "audit.xml", "application/xml")
    return file_resp(json.dumps(items, ensure_ascii=False, indent=2).encode(), "audit.json", "application/json")


@router.get("/api/export/telemetry.csv")
@router.get("/api/export/telemetry")
async def export_telemetry(fmt: Literal["csv", "json", "xml"] = "csv", equipment_id: Optional[int] = None, limit: int = 5000, u=Depends(current_user)):
    rs = await db.pool.fetch(
        "SELECT time,equipment_id,air_temp,process_temp,rpm,torque,tool_wear,failure_prob,"
        "operating_state,simulation_scale,rule_alarm,production_model,diagnostic_level,risk_threshold,prediction,run_id,product_type "
        "FROM telemetry "
        "WHERE ($1::int IS NULL OR equipment_id=$1) ORDER BY time DESC LIMIT $2",
        equipment_id, max(1, min(limit, 100000)))
    if fmt != "csv":
        items = jsonable(rows(rs))
        await db.audit(u["id"], f"export_{fmt}", "telemetry", {"rows": len(items)})
        if fmt == "xml":
            return file_resp(DataExchangeManager.to_xml("telemetry", "sample", items), "telemetry.xml", "application/xml")
        return file_resp(json.dumps(items, ensure_ascii=False).encode(), "telemetry.json", "application/json")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["time", "equipment_id", "air_temp", "process_temp", "rpm", "torque", "tool_wear", "failure_prob",
                "operating_state", "simulation_scale", "rule_alarm", "production_model", "diagnostic_level", "risk_threshold", "prediction", "run_id", "product_type"])
    for r in rs:
        w.writerow(list(r.values()))
    await db.audit(u["id"], "export_csv", "telemetry", {"rows": len(rs)})
    return file_resp(buf.getvalue().encode(), "telemetry.csv", "text/csv")
