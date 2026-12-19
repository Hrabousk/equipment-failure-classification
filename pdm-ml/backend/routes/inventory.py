from fastapi import APIRouter, Body, Depends, HTTPException
import asyncpg

from database import db, rows
from dependencies import admin_only, current_user
from schemas import PartIn, RateIn


router = APIRouter()


@router.get("/api/parts")
async def list_parts(q: str = "", u=Depends(current_user)):
    return rows(await db.pool.fetch(
        "SELECT * FROM spare_parts WHERE NOT archived AND "
        "(name ILIKE $1 OR sku ILIKE $1 OR category ILIKE $1) ORDER BY category, name",
        f"%{q}%"))


@router.post("/api/parts")
async def upsert_part(data: PartIn, u=Depends(admin_only)):
    pid = await db.pool.fetchval(
        "INSERT INTO spare_parts (sku,name,category,stock,base_price) VALUES ($1,$2,$3,$4,$5) "
        "ON CONFLICT (sku) DO UPDATE SET name=EXCLUDED.name, category=EXCLUDED.category, "
        "stock=EXCLUDED.stock, base_price=EXCLUDED.base_price, archived=FALSE RETURNING id",
        data.sku, data.name, data.category, data.stock, data.base_price)
    await db.audit(u["id"], "upsert", "spare_parts", data.model_dump())
    return {"id": pid}


@router.post("/api/parts/new", status_code=201)
async def create_part(data: PartIn, u=Depends(admin_only)):
    pid = await db.pool.fetchval(
        "INSERT INTO spare_parts (sku,name,category,stock,base_price) VALUES ($1,$2,$3,$4,$5) "
        "ON CONFLICT (sku) DO UPDATE SET archived=FALSE, name=EXCLUDED.name, category=EXCLUDED.category, "
        "stock=EXCLUDED.stock, base_price=EXCLUDED.base_price WHERE spare_parts.archived RETURNING id",
        data.sku, data.name, data.category, data.stock, data.base_price)
    if pid is None:
        raise HTTPException(409, "Артикул уже существует")
    await db.audit(u["id"], "create", "spare_parts", {"id": pid, **data.model_dump()})
    return {"id": pid}


@router.put("/api/parts/{pid}")
async def edit_part(pid: int, data: PartIn, expected_stock: int, u=Depends(admin_only)):
    try:
        updated = await db.pool.fetchval(
            "UPDATE spare_parts SET sku=$2,name=$3,category=$4,stock=$5,base_price=$6 "
            "WHERE id=$1 AND NOT archived AND stock=$7 RETURNING id",
            pid, data.sku, data.name, data.category, data.stock, data.base_price, expected_stock)
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, "Артикул уже существует")
    if updated is None:
        raise HTTPException(409, "Остаток изменился или позиция удалена. Откройте форму заново.")
    await db.audit(u["id"], "update", "spare_parts", {"id": pid, **data.model_dump()})
    return {"id": pid}


@router.post("/api/parts/{pid}/restock")
async def restock_part(pid: int, qty: int = Body(embed=True, gt=0, le=2147483647, strict=True),
                       u=Depends(admin_only)):
    stock = await db.pool.fetchval(
        "UPDATE spare_parts SET stock=stock+$2 WHERE id=$1 AND NOT archived AND stock<=2147483647-$2 RETURNING stock",
        pid, qty)
    if stock is None:
        raise HTTPException(409, "Позиция удалена или превышен допустимый остаток")
    await db.audit(u["id"], "restock", "spare_parts", {"id": pid, "qty": qty, "stock": stock})
    return {"stock": stock}


@router.delete("/api/parts/{pid}")
async def delete_part(pid: int, u=Depends(admin_only)):
    async with db.pool.acquire() as c, c.transaction():
        if not await c.fetchval("SELECT id FROM spare_parts WHERE id=$1 AND NOT archived FOR UPDATE", pid):
            raise HTTPException(404, "Нет такой запчасти")
        orders = await c.fetch(
            "SELECT w.number,w.status FROM order_items i JOIN work_orders w ON w.id=i.order_id "
            "WHERE i.part_id=$1 ORDER BY w.id", pid)
        active = [o["number"] for o in orders if o["status"] in ("new", "in_progress")]
        if active:
            raise HTTPException(409, "Запчасть нужна для активных нарядов: " + ", ".join(active))
        if orders:
            await c.execute("UPDATE spare_parts SET archived=TRUE WHERE id=$1", pid)
            await c.execute("DELETE FROM cart_items WHERE part_id=$1", pid)
        else:
            await c.execute("DELETE FROM spare_parts WHERE id=$1", pid)
    await db.audit(u["id"], "archive" if orders else "delete", "spare_parts", {"id": pid})
    return {"ok": True}



@router.get("/api/currencies")
async def list_currencies(u=Depends(current_user)):
    return rows(await db.pool.fetch("SELECT * FROM currencies ORDER BY code"))


@router.put("/api/currencies/{code}")
async def set_rate(code: str, data: RateIn, u=Depends(admin_only)):
    if code == "BYN":
        raise HTTPException(400, "BYN — базовая валюта")
    r = await db.pool.execute("UPDATE currencies SET rate_to_byn=$2, updated_at=NOW() WHERE code=$1",
                              code, data.rate_to_byn)
    if r.endswith(" 0"):
        raise HTTPException(404)
    await db.audit(u["id"], "update", "currencies", {"code": code, "rate": data.rate_to_byn})
    return {"ok": True}
