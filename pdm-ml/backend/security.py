from pathlib import Path
import os
import secrets

from fastapi import HTTPException, Header
import bcrypt

from settings import DEMO_MODE


def hash_pw(p: str) -> str:
    if len(p.encode()) > 72:
        raise HTTPException(422, "Пароль должен занимать не более 72 байт в UTF-8")
    return bcrypt.hashpw(p.encode(), bcrypt.gensalt()).decode()


def check_pw(p: str, h: str) -> bool:
    try:
        return bcrypt.checkpw(p.encode(), h.encode())
    except ValueError:
        return False


def simulator_only(x_simulator_key: str = Header(default='')):
    if not DEMO_MODE:
        raise HTTPException(404)
    path = os.getenv('SIMULATOR_KEY_FILE', '')
    key = Path(path).read_text().strip() if path and Path(path).is_file() else ''
    if not key or not secrets.compare_digest(x_simulator_key, key):
        raise HTTPException(403, 'Служебный канал недоступен')
