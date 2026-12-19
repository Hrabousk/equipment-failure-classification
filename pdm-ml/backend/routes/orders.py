from fastapi import APIRouter, Depends

from database import db, rows
from dependencies import current_user
from schemas import OrderIn, OrderStatusIn
from services.maintenance import WorkOrderManager


router = APIRouter()


@router.post("/api/orders")
async def create_order(data: OrderIn, u=Depends(current_user)):
    return await WorkOrderManager.checkout(u, data)


@router.get("/api/orders")
async def list_orders(u=Depends(current_user)):
    return rows(await db.pool.fetch(
        "SELECT w.*, u.full_name AS author, e.name AS equipment_name FROM work_orders w "
        "JOIN users u ON u.id=w.user_id LEFT JOIN incidents i ON i.id=w.incident_id "
        "LEFT JOIN equipment e ON e.id=i.equipment_id ORDER BY w.created_at DESC"))


@router.get("/api/orders/{oid}")
async def get_order(oid: int, u=Depends(current_user)):
    return await WorkOrderManager.get(oid)


@router.patch("/api/orders/{oid}")
async def set_order_status(oid: int, data: OrderStatusIn, u=Depends(current_user)):
    await WorkOrderManager.set_status(u, oid, data.status)
    return {"ok": True}
