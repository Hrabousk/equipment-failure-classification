from datetime import datetime
from decimal import Decimal
import asyncio

from fastapi import HTTPException

from database import db, rows

from schemas import OrderIn
from services.monitoring import latest, telemetry_locks
from settings import APP_TZ


class MaintenanceCart:
    DISCOUNT_TIERS = [(50, Decimal("15")), (25, Decimal("10")), (10, Decimal("5"))]

    @staticmethod
    def discount_for(qty: int) -> Decimal:
        for limit, pct in MaintenanceCart.DISCOUNT_TIERS:
            if qty >= limit:
                return pct
        return Decimal("0")

    @staticmethod
    async def items(conn, user_id):
        return await conn.fetch(
            "SELECT c.part_id, c.qty, p.sku, p.name, p.base_price, p.stock "
            "FROM cart_items c JOIN spare_parts p ON p.id=c.part_id WHERE c.user_id=$1 ORDER BY c.added_at",
            user_id)

    @staticmethod
    async def quote(conn, user_id, currency):
        items = await MaintenanceCart.items(conn, user_id)
        rate = await conn.fetchval("SELECT rate_to_byn FROM currencies WHERE code=$1", currency)
        if rate is None:
            raise HTTPException(400, "Неизвестная валюта")
        subtotal = sum((i["base_price"] * i["qty"] for i in items), Decimal("0"))
        qty = sum(i["qty"] for i in items)
        disc = MaintenanceCart.discount_for(qty)
        total_byn = (subtotal * (100 - disc) / 100).quantize(Decimal("0.01"))
        return {
            "items": rows(items), "total_qty": qty, "subtotal_byn": subtotal, "discount_pct": disc,
            "total_byn": total_byn, "currency": currency, "rate_to_byn": rate,
            "total": (total_byn / rate).quantize(Decimal("0.01")),
        }


class WorkOrderManager:
    @staticmethod
    async def checkout(user, data: OrderIn):
        async with db.pool.acquire() as c, c.transaction():
            await c.execute("SELECT id FROM users WHERE id=$1 FOR UPDATE", user["id"])
            q = await MaintenanceCart.quote(c, user["id"], data.currency)
            if not q["items"]:
                raise HTTPException(400, "Корзина пуста")
            for it in q["items"]:
                left = await c.fetchval(
                    "UPDATE spare_parts SET stock=stock-$2 WHERE id=$1 AND NOT archived AND stock>=$2 RETURNING stock",
                    it["part_id"], it["qty"])
                if left is None:
                    raise HTTPException(409, f"Недостаточно на складе: {it['name']}")
            if data.incident_id is not None:
                st = await c.fetchval("SELECT status FROM incidents WHERE id=$1 FOR UPDATE", data.incident_id)
                if st != "confirmed":
                    raise HTTPException(400, "Наряд можно привязать только к подтверждённому инциденту")
                if await c.fetchval("SELECT EXISTS(SELECT 1 FROM work_orders WHERE incident_id=$1 AND status != 'cancelled')", data.incident_id):
                    raise HTTPException(409, "По инциденту уже оформлен наряд")
            seq = await c.fetchval("SELECT nextval(pg_get_serial_sequence('work_orders','id'))")
            number = f"WO-{datetime.now(APP_TZ):%Y}-{seq:04d}"
            oid = await c.fetchval(
                "INSERT INTO work_orders (id,number,incident_id,user_id,currency,rate_to_byn,discount_pct,total_byn,total) "
                "VALUES ($9,$1,$2,$3,$4,$5,$6,$7,$8) RETURNING id",
                number, data.incident_id, user["id"], data.currency, q["rate_to_byn"],
                q["discount_pct"], q["total_byn"], q["total"], seq)
            await c.executemany("INSERT INTO order_items (order_id,part_id,qty,price_fixed) VALUES ($1,$2,$3,$4)",
                                [(oid, i["part_id"], i["qty"], i["base_price"]) for i in q["items"]])
            await c.execute("DELETE FROM cart_items WHERE user_id=$1", user["id"])
        await db.audit(user["id"], "create", "work_orders", {"id": oid, "number": number, "total": q["total"],
                                                             "currency": data.currency})
        return {"id": oid, "number": number}

    @staticmethod
    async def get(oid):
        o = await db.pool.fetchrow(
            "SELECT w.*, u.full_name AS author, i.failure_type, i.risk, i.detected_at, "
            "e.name AS equipment_name, e.id AS equipment_id "
            "FROM work_orders w JOIN users u ON u.id=w.user_id "
            "LEFT JOIN incidents i ON i.id=w.incident_id LEFT JOIN equipment e ON e.id=i.equipment_id "
            "WHERE w.id=$1", oid)
        if not o:
            raise HTTPException(404)
        items = await db.pool.fetch(
            "SELECT oi.*, p.sku, p.name FROM order_items oi JOIN spare_parts p ON p.id=oi.part_id "
            "WHERE oi.order_id=$1", oid)
        return {**dict(o), "items": rows(items)}

    @staticmethod
    async def set_status(user, oid, status):
        eid = await db.pool.fetchval('SELECT i.equipment_id FROM work_orders w JOIN incidents i ON i.id=w.incident_id WHERE w.id=$1', oid)
        # Serialize repair completion with measurement ingestion for this machine.
        async with telemetry_locks.setdefault(eid, asyncio.Lock()):
            await WorkOrderManager._set_status_locked(user, oid, status)

    @staticmethod
    async def _set_status_locked(user, oid, status):
        async with db.pool.acquire() as c, c.transaction():
            o = await c.fetchrow("SELECT * FROM work_orders WHERE id=$1 FOR UPDATE", oid)
            if not o:
                raise HTTPException(404)
            if o["status"] in ("done", "cancelled"):
                raise HTTPException(409, "Наряд уже закрыт")
            allowed = {'new': {'in_progress','cancelled'}, 'in_progress': {'done','cancelled'}}
            if status not in allowed[o['status']]:
                raise HTTPException(409, 'Сначала переведите наряд в работу; обратные переходы недоступны')
            await c.execute("UPDATE work_orders SET status=$2 WHERE id=$1", oid, status)
            if status == 'in_progress' and o['incident_id']:
                await c.execute("UPDATE equipment SET status='maintenance' WHERE id=(SELECT equipment_id FROM incidents WHERE id=$1)",o['incident_id'])
            if status == "cancelled":
                await c.execute(
                    "UPDATE spare_parts p SET stock=p.stock+oi.qty FROM order_items oi "
                    "WHERE oi.order_id=$1 AND oi.part_id=p.id", oid)
                if o['status']=='in_progress' and o['incident_id']:
                    await c.execute("UPDATE equipment SET status='alarm',protection_latched=TRUE WHERE id="
                                    "(SELECT equipment_id FROM incidents WHERE id=$1)",o['incident_id'])
            if status == "done" and o["incident_id"]:
                eid = await c.fetchval("UPDATE incidents SET status='closed' WHERE id=$1 RETURNING equipment_id",
                                       o["incident_id"])
                await c.execute("UPDATE equipment SET status='ok',protection_latched=FALSE,repair_seq=repair_seq+1 WHERE id=$1",eid)
                latest.pop(eid, None)
                await c.execute('UPDATE simulator_controls SET hits=0,clear_ticks=0 WHERE equipment_id=$1',eid)
        await db.audit(user["id"], "status", "work_orders", {"id": oid, "status": status})
