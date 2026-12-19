from fastapi import APIRouter, Depends, HTTPException
import asyncpg

from database import db
from dependencies import current_user
from schemas import CartIn
from services.maintenance import MaintenanceCart


router = APIRouter()


@router.get("/api/cart")
async def get_cart(currency: str = "BYN", u=Depends(current_user)):
    async with db.pool.acquire() as c:
        return await MaintenanceCart.quote(c, u["id"], currency)


@router.post("/api/cart")
async def add_to_cart(data: CartIn, u=Depends(current_user)):
    try:
        added = await db.pool.fetchval(
            "INSERT INTO cart_items (user_id,part_id,qty) "
            "SELECT $1,id,$3 FROM spare_parts WHERE id=$2 AND NOT archived FOR SHARE "
            "ON CONFLICT (user_id,part_id) DO UPDATE SET qty=cart_items.qty+EXCLUDED.qty RETURNING part_id",
            u["id"], data.part_id, data.qty)
        if added is None:
            raise HTTPException(404, "Нет такой запчасти")
    except asyncpg.ForeignKeyViolationError:
        raise HTTPException(404, "Нет такой запчасти")
    return {"ok": True}


@router.put("/api/cart")
async def set_cart_qty(data: CartIn, u=Depends(current_user)):
    await db.pool.execute("UPDATE cart_items SET qty=$3 WHERE user_id=$1 AND part_id=$2",
                          u["id"], data.part_id, data.qty)
    return {"ok": True}


@router.delete("/api/cart/{part_id}")
async def remove_from_cart(part_id: int, u=Depends(current_user)):
    await db.pool.execute("DELETE FROM cart_items WHERE user_id=$1 AND part_id=$2", u["id"], part_id)
    return {"ok": True}
