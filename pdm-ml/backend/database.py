from decimal import Decimal
from pathlib import Path
from typing import Optional
import json

import asyncpg

from security import hash_pw
from settings import DATABASE_URL


SCHEMA_SQL = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")

DEFAULT_SENSORS = [("air_temp", "K"), ("process_temp", "K"), ("rpm", "об/мин"),
                   ("torque", "Н·м"), ("tool_wear", "мин")]


class DatabaseManager:
    def __init__(self, dsn: str):
        self.dsn = dsn
        self.pool: Optional[asyncpg.Pool] = None
        self.timescale = False

    async def connect(self):
        self.pool = await asyncpg.create_pool(self.dsn, min_size=1, max_size=10)
        await self.init_db()

    async def close(self):
        if self.pool:
            await self.pool.close()

    async def init_db(self):
        async with self.pool.acquire() as c:
            await c.execute(SCHEMA_SQL)
            try:
                await c.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
                await c.execute("SELECT create_hypertable('telemetry','time', if_not_exists => TRUE, migrate_data => TRUE)")
                self.timescale = True
                try:
                    await c.execute("ALTER TABLE telemetry SET (timescaledb.compress, timescaledb.compress_segmentby = 'equipment_id')")
                    await c.execute("SELECT add_compression_policy('telemetry', INTERVAL '7 days', if_not_exists => TRUE)")
                except asyncpg.PostgresError:
                    pass
            except asyncpg.PostgresError as e:
                print(f"[WARN] TimescaleDB недоступен, telemetry остаётся обычной таблицей: {e}")
            await c.execute("""CREATE OR REPLACE VIEW sensor_readings AS
SELECT t.time, s.id AS sensor_id, s.equipment_id, s.parameter, s.unit,
       CASE s.parameter WHEN 'air_temp' THEN t.air_temp WHEN 'process_temp' THEN t.process_temp
       WHEN 'rpm' THEN t.rpm WHEN 'torque' THEN t.torque WHEN 'tool_wear' THEN t.tool_wear END AS value
FROM telemetry t JOIN sensors s ON s.equipment_id=t.equipment_id;
""")
            await c.execute("""
                DO $$ BEGIN
                    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='pdm_dashboard') THEN
                        CREATE ROLE pdm_dashboard LOGIN PASSWORD 'pdm_dashboard';
                    END IF;
                END $$;
                GRANT USAGE ON SCHEMA public TO pdm_dashboard;
                GRANT SELECT ON equipment, telemetry TO pdm_dashboard;
            """)
            await self.seed(c)

    async def seed(self, c):
        if await c.fetchval("SELECT COUNT(*) FROM users") == 0:
            await c.execute(
                "INSERT INTO users (login,password_hash,full_name,role) VALUES "
                "($1,$2,'Администратор системы','admin'),($3,$4,'Иванов И.И.','engineer')",
                "admin", hash_pw("admin123"), "engineer", hash_pw("engineer123"))
        if await c.fetchval("SELECT COUNT(*) FROM currencies") == 0:
            await c.executemany(
                "INSERT INTO currencies (code, rate_to_byn) VALUES ($1,$2)",
                [("BYN", Decimal("1")), ("USD", Decimal("3.00")),
                 ("RUB", Decimal("0.037")), ("CNY", Decimal("0.42"))])
        if await c.fetchval("SELECT COUNT(*) FROM equipment") == 0:
            for name, t, d in [
                ("Токарный станок 16К20 №1", "L", "Участок мехобработки, линия 1"),
                ("Фрезерный обрабатывающий центр DMU-50", "M", "Участок мехобработки, линия 2"),
                ("Токарный центр с ЧПУ HAAS ST-20", "H", "Участок мехобработки, линия 3"),
            ]:
                eid = await c.fetchval(
                    "INSERT INTO equipment (name,machine_type,description) VALUES ($1,$2,$3) RETURNING id", name, t, d)
                await c.executemany("INSERT INTO sensors (equipment_id,parameter,unit) VALUES ($1,$2,$3)",
                                    [(eid, p, u) for p, u in DEFAULT_SENSORS])
        if await c.fetchval("SELECT COUNT(*) FROM spare_parts") == 0:
            await c.executemany(
                "INSERT INTO spare_parts (sku,name,category,stock,base_price) VALUES ($1,$2,$3,$4,$5)",
                [("CUT-T15K6", "Резец проходной Т15К6", "Режущий инструмент", 40, Decimal("18.50")),
                 ("INS-CNMG12", "Пластина CNMG 120408", "Режущий инструмент", 120, Decimal("9.80")),
                 ("MILL-D12", "Фреза концевая D12 HSS", "Режущий инструмент", 25, Decimal("42.00")),
                 ("BRG-6205", "Подшипник 6205-2RS", "Подшипники", 60, Decimal("14.20")),
                 ("BRG-7206", "Подшипник шпинделя 7206 B", "Подшипники", 12, Decimal("96.00")),
                 ("OIL-ISO68", "Масло индустриальное И-40А, 20 л", "ГСМ", 15, Decimal("135.00")),
                 ("COOL-5L", "СОЖ эмульсол, 5 л", "ГСМ", 30, Decimal("38.00")),
                 ("FAN-120", "Вентилятор охлаждения шкафа 120 мм", "Электрика", 10, Decimal("27.50")),
                 ("BELT-SPA", "Ремень приводной SPA 1250", "Привод", 18, Decimal("31.00"))])

    async def audit(self, user_id, action, table, details=None):
        await self.pool.execute(
            "INSERT INTO audit_logs (user_id,action,table_name,details) VALUES ($1,$2,$3,$4::jsonb)",
            user_id, action, table, json.dumps(details or {}, ensure_ascii=False, default=str))


db = DatabaseManager(DATABASE_URL)


def rows(rs) -> list[dict]:
    return [dict(r) for r in rs]
