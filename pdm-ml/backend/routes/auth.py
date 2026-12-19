import hashlib
import http.client
import logging
import os
import secrets
import smtplib

from fastapi import APIRouter, Depends, HTTPException, Header
from fastapi.concurrency import run_in_threadpool

from database import db
from dependencies import current_user
from schemas import EmailConfirm, EmailRequest, LoginIn
from security import check_pw, hash_pw
from services.mail import send_email_code
import gmail_mail


router = APIRouter()


@router.post("/api/auth/email-code")
async def request_email_code(data: EmailRequest):
    code = f"{secrets.randbelow(100000000):08d}"
    salt = secrets.token_hex(16)
    digest = hashlib.sha256((salt + code).encode()).hexdigest()
    async with db.pool.acquire() as c, c.transaction():
        account = await c.fetchrow("SELECT is_active FROM users WHERE LOWER(email)=$1", data.email)
        eligible = (not account if data.purpose == "register" else account and account["is_active"])
        if not eligible:
            if data.purpose == 'register':
                raise HTTPException(409, 'Этот email уже зарегистрирован. Войдите или восстановите пароль.')
            if account:
                raise HTTPException(403, 'Учётная запись заблокирована. Обратитесь к администратору.')
            raise HTTPException(404, 'Пользователь с таким email не найден. Проверьте адрес или зарегистрируйтесь.')
        if eligible:
            saved = await c.fetchval("""
                INSERT INTO email_codes(email,purpose,salt,digest) VALUES ($1,$2,$3,$4)
                ON CONFLICT (email,purpose) DO UPDATE SET salt=$3,digest=$4,sent_at=NOW(),attempts=0
                WHERE email_codes.sent_at <= NOW()-INTERVAL '1 minute' RETURNING email
            """, data.email, data.purpose, salt, digest)
            if saved:
                try:
                    await run_in_threadpool(send_email_code, data.email, data.purpose, code)
                    logging.getLogger("uvicorn.error").info("Mail accepted purpose=%s transport=%s", data.purpose,
                                                            "Gmail HTTPS" if gmail_mail.TOKEN.is_file() else
                                                            "Brevo HTTPS" if os.getenv("BREVO_API_KEY") else "SMTP")
                except (OSError, http.client.HTTPException, ValueError, RuntimeError, KeyError) as exc:
                    if gmail_mail.TOKEN.is_file():
                        logging.getLogger("uvicorn.error").error("Gmail HTTPS failed: %s", str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__)
                        if isinstance(exc, gmail_mail.GmailError) and exc.reason in ('invalid_grant', 'invalid_client', 'unauthorized_client', 'access_denied'):
                            raise HTTPException(503, 'Не удалось отправить код: нужно повторно подключить почту отправителя. Обратитесь к администратору.')
                        raise HTTPException(503, "Не удалось отправить код. Почтовый сервис недоступен — повторите попытку позже.")
                    if os.getenv("BREVO_API_KEY"):
                        logging.getLogger("uvicorn.error").error("Brevo failed: %s", str(exc) if type(exc) is RuntimeError else type(exc).__name__)
                        raise HTTPException(503, "Сервис доставки не подтвердил отправку письма.")
                    logging.getLogger("uvicorn.error").error(
                        "SMTP failed purpose=%s host=%s port=%s error=%s smtp_code=%s errno=%s",
                        data.purpose, os.getenv("SMTP_HOST"), os.getenv("SMTP_PORT"),
                        type(exc).__name__, getattr(exc, "smtp_code", None), getattr(exc, "errno", None))
                    if isinstance(exc, (smtplib.SMTPServerDisconnected, TimeoutError, ConnectionError)):
                        raise HTTPException(503, "Соединение с почтовым сервером прервалось. Код не подтверждён к отправке.")
                    raise HTTPException(503, "Не удалось отправить письмо. Проверьте настройки SMTP.")
            else:
                logging.getLogger("uvicorn.error").info("SMTP skipped purpose=%s reason=resend_cooldown", data.purpose)
                raise HTTPException(429, 'Код уже запрошен. Повторная отправка доступна через минуту.')
        else:
            logging.getLogger("uvicorn.error").info("SMTP skipped purpose=%s reason=account_state", data.purpose)
    return {"ok": True, "sent": True}


@router.post("/api/auth/confirm")
async def confirm_email(data: EmailConfirm):
    name = data.full_name.strip()
    if data.purpose == "register" and not name:
        raise HTTPException(422, "Введите ФИО")
    success = False
    async with db.pool.acquire() as c, c.transaction():
        row = await c.fetchrow("""
            UPDATE email_codes SET attempts=attempts+1 WHERE email=$1 AND purpose=$2
            AND attempts<5 AND sent_at>NOW()-INTERVAL '10 minutes' RETURNING salt,digest
        """, data.email, data.purpose)
        if row and secrets.compare_digest(row["digest"], hashlib.sha256((row["salt"] + data.code).encode()).hexdigest()):
            hashed = await run_in_threadpool(hash_pw, data.password)
            if data.purpose == "register":
                uid = await c.fetchval("""
                    INSERT INTO users(login,email,password_hash,full_name,role)
                    VALUES ($1,$2,$3,$4,'engineer') ON CONFLICT DO NOTHING RETURNING id
                """, "eng-" + secrets.token_hex(12), data.email, hashed, name)
            else:
                uid = await c.fetchval("UPDATE users SET password_hash=$2 WHERE LOWER(email)=$1 AND is_active RETURNING id",
                                       data.email, hashed)
                if uid:
                    await c.execute("DELETE FROM sessions WHERE user_id=$1", uid)
            await c.execute("DELETE FROM email_codes WHERE email=$1 AND purpose=$2", data.email, data.purpose)
            if uid:
                await c.execute("INSERT INTO audit_logs(user_id,action,table_name) VALUES ($1,$2,'users')", uid, data.purpose)
                success = True
    if not success:
        raise HTTPException(400, "Код недействителен или истёк")
    return {"ok": True}


@router.post("/api/login")
async def login(data: LoginIn):
    async with db.pool.acquire() as c, c.transaction():
        u = await c.fetchrow("SELECT * FROM users WHERE login=$1 OR LOWER(email)=LOWER($1) FOR UPDATE", data.login.strip())
        if not u or not await run_in_threadpool(check_pw, data.password, u["password_hash"]):
            raise HTTPException(401, "Неверный логин или пароль")
        if not u["is_active"]:
            raise HTTPException(403, "Учётная запись заблокирована")
        token = secrets.token_urlsafe(32)
        await c.execute("INSERT INTO sessions (token,user_id) VALUES ($1,$2)", token, u["id"])
    await db.audit(u["id"], "login", "users")
    return {"token": token, "user": {k: u[k] for k in ("id", "login", "full_name", "role")}}


@router.post("/api/logout")
async def logout(authorization: str = Header(default=""), u=Depends(current_user)):
    await db.pool.execute("DELETE FROM sessions WHERE token=$1", authorization.removeprefix("Bearer ").strip())
    await db.audit(u["id"], "logout", "users")
    return {"ok": True}


@router.get("/api/me")
async def me(u=Depends(current_user)):
    return u
