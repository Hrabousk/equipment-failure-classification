from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool

from database import db, rows
from dependencies import current_user
from responses import file_resp
from services.maintenance import WorkOrderManager
from services.reports import ReportGenerator


router = APIRouter()


@router.get("/api/reports/incident/{iid}.pdf")
async def report_incident(iid: int, u=Depends(current_user)):
    inc = await db.pool.fetchrow(
        "SELECT i.*, us.full_name AS reviewer FROM incidents i LEFT JOIN users us ON us.id=i.reviewed_by "
        "WHERE i.id=$1", iid)
    if not inc:
        raise HTTPException(404)
    eq = await db.pool.fetchrow("SELECT * FROM equipment WHERE id=$1", inc["equipment_id"])
    snap = await db.pool.fetchrow(
        "SELECT * FROM telemetry WHERE equipment_id=$1 AND time <= $2::timestamptz "
        "ORDER BY time DESC LIMIT 1", inc["equipment_id"], inc["detected_at"])
    pdf = await run_in_threadpool(ReportGenerator.defect_act_pdf, dict(inc), dict(eq),
                                  dict(snap) if snap else None, inc["reviewer"])
    await db.audit(u["id"], "export_pdf", "incidents", {"id": iid})
    return file_resp(pdf, f"defect_act_{iid}.pdf", "application/pdf")


@router.get("/api/reports/runtime.xlsx")
async def report_runtime(u=Depends(current_user)):
    data = await db.pool.fetch("""
        WITH samples AS (
            SELECT *, LEAD(time) OVER (PARTITION BY equipment_id ORDER BY time) AS next_time FROM telemetry
        )
        SELECT e.id, e.name, e.machine_type, e.status,
               ROUND(COALESCE(t.seconds,0)/3600.0, 4) AS hours,
               ROUND(t.avg_proc::numeric, 2)::float AS avg_proc,
               ROUND(t.avg_rpm::numeric, 0)::float AS avg_rpm,
               ROUND(t.max_wear::numeric, 0)::float AS max_wear,
               COALESCE(i.total,0) AS incidents, COALESCE(i.confirmed,0) AS confirmed,
               ROUND(COALESCE(t.seconds,0)/3600.0 / NULLIF(i.confirmed,0), 4) AS mtbf
        FROM equipment e
        LEFT JOIN (SELECT equipment_id,
                          SUM(CASE WHEN operating_state='running' AND rpm>0
                               AND next_time-time <= INTERVAL '5 seconds'
                               THEN EXTRACT(EPOCH FROM next_time-time) ELSE 0 END) AS seconds,
                          AVG(process_temp) avg_proc, AVG(rpm) avg_rpm,
                          MAX(tool_wear) max_wear FROM samples GROUP BY equipment_id) t ON t.equipment_id=e.id
        LEFT JOIN (SELECT equipment_id, COUNT(*) total,
                          COUNT(*) FILTER (WHERE status IN ('confirmed','closed')) confirmed
                   FROM incidents GROUP BY equipment_id) i ON i.equipment_id=e.id
        ORDER BY e.id""")
    x = await run_in_threadpool(ReportGenerator.runtime_xlsx, rows(data))
    await db.audit(u["id"], "export_xlsx", "telemetry")
    return file_resp(x, "runtime_report.xlsx",
                     "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.get("/api/reports/order/{oid}.docx")
async def report_order(oid: int, u=Depends(current_user)):
    o = await WorkOrderManager.get(oid)
    x = await run_in_threadpool(ReportGenerator.work_permit_docx, o)
    await db.audit(u["id"], "export_docx", "work_orders", {"id": oid})
    return file_resp(x, f"work_permit_{o['number']}.docx",
                     "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
