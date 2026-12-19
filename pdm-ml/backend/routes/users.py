from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
import asyncpg

from database import db, rows
from dependencies import admin_only
from schemas import UserCreate, UserUpdate
from security import hash_pw


router = APIRouter()


@router.get("/api/users")
async def list_users(u=Depends(admin_only)):
    return rows(await db.pool.fetch(
        "SELECT id,login,email,full_name,role,is_active,created_at FROM users ORDER BY id"))


@router.post("/api/users")
async def create_user(data: UserCreate, u=Depends(admin_only)):
    try:
        uid = await db.pool.fetchval(
            "INSERT INTO users (login,password_hash,full_name,role) VALUES ($1,$2,$3,$4) RETURNING id",
            data.login, hash_pw(data.password), data.full_name, data.role)
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, "Такой логин уже существует")
    await db.audit(u["id"], "create", "users", {"id": uid, "login": data.login})
    return {"id": uid}


@router.put("/api/users/{uid}")
async def update_user(uid: int, data: UserUpdate, u=Depends(admin_only)):
    if uid == u["id"] and (data.is_active is False or data.role == "engineer"):
        raise HTTPException(400, "Нельзя отключить собственную учётную запись администратора")
    hashed = await run_in_threadpool(hash_pw, data.password) if data.password else None
    try:
        async with db.pool.acquire() as c, c.transaction():
            result = await c.execute("""
                UPDATE users SET full_name=COALESCE($2,full_name), role=COALESCE($3,role),
                password_hash=COALESCE($4,password_hash), is_active=COALESCE($5,is_active),
                email=COALESCE($6,email) WHERE id=$1
            """, uid, data.full_name, data.role, hashed, data.is_active, data.email)
            if result == "UPDATE 0":
                raise HTTPException(404)
            if hashed or data.is_active is False or data.role is not None:
                await c.execute("DELETE FROM sessions WHERE user_id=$1", uid)
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, "Адрес уже занят")
    await db.audit(u["id"], "update", "users", {"id": uid, **data.model_dump(exclude={"password"}, exclude_none=True)})
    return {"ok": True}


@router.delete("/api/users/{uid}")
async def block_user(uid: int, u=Depends(admin_only)):
    if uid == u["id"]:
        raise HTTPException(400, "Нельзя заблокировать самого себя")
    await db.pool.execute("UPDATE users SET is_active=FALSE WHERE id=$1", uid)
    await db.pool.execute("DELETE FROM sessions WHERE user_id=$1", uid)
    await db.audit(u["id"], "soft_delete", "users", {"id": uid})
    return {"ok": True}



@router.get("/api/audit")
async def list_audit(limit: int = 200, u=Depends(admin_only)):
    return rows(await db.pool.fetch(
        "SELECT a.id, a.time, a.action, a.table_name, a.details::text AS details, us.login "
        "FROM audit_logs a LEFT JOIN users us ON us.id=a.user_id ORDER BY a.id DESC LIMIT $1", min(limit, 2000)))
