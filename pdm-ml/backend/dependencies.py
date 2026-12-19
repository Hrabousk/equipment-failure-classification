from fastapi import Depends, HTTPException, Header

from database import db


async def current_user(authorization: str = Header(default="")):
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise HTTPException(401, "Требуется авторизация")
    u = await db.pool.fetchrow(
        "SELECT u.id,u.login,u.full_name,u.role FROM sessions s JOIN users u ON u.id=s.user_id "
        "WHERE s.token=$1 AND u.is_active", token)
    if not u:
        raise HTTPException(401, "Сессия недействительна")
    return dict(u)


async def admin_only(u=Depends(current_user)):
    if u["role"] != "admin":
        raise HTTPException(403, "Доступно только администратору")
    return u
