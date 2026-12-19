import json
import math
from datetime import datetime, timezone

from database import db
from fastapi import HTTPException
from simulation import sample

from services.diagnostics import CLASSES, predictor

latest = {}
telemetry_locks = {}
equipment_types = {}


async def refresh_equipment_cache():
    data = await db.pool.fetch("SELECT id,machine_type FROM equipment")
    equipment_types.clear()
    equipment_types.update({r["id"]: r["machine_type"] for r in data})


async def restore_monitoring():
    for eid in equipment_types:
        row = await db.pool.fetchrow(
            "SELECT * FROM telemetry WHERE equipment_id=$1 ORDER BY time DESC LIMIT 1", eid
        )
        if row:
            latest[eid] = display(dict(row))


def display(row):
    running = row["operating_state"] == "running"
    row.update(
        time=row["time"].isoformat(),
        risk=row["failure_prob"],
        level=row["diagnostic_level"],
        engineering=dict(running=running, power_kw=row["rpm"] * row["torque"] * math.pi / 30000),
    )
    return row


async def process(c, eid, config, packet=None):
    eq = await c.fetchrow("SELECT * FROM equipment WHERE id=$1 FOR UPDATE", eid)
    if not eq:
        raise HTTPException(404)
    state = await c.fetchrow(
        """INSERT INTO simulator_controls(equipment_id,heartbeat_at) VALUES($1,now())
        ON CONFLICT(equipment_id) DO UPDATE SET heartbeat_at=now() RETURNING *""",
        eid,
    )
    run = await c.fetchrow(
        "SELECT * FROM simulation_runs WHERE equipment_id=$1 AND finished_at IS NULL", eid
    )
    rid = run["id"] if run else None
    step = run["step"] + 1 if run else None
    model, target = (run or config)["model"], (run or config)["target"]
    cutoff = predictor.cutoff(model, target)
    now = datetime.now(timezone.utc)
    operating = "running"
    fields = ["air_temp", "process_temp", "rpm", "torque", "tool_wear"]
    if packet:
        now = packet.time or now
        if not now.tzinfo:
            now = now.replace(tzinfo=timezone.utc)
        now = now.astimezone(timezone.utc)
        if (now - datetime.now(timezone.utc)).total_seconds() > 5:
            raise HTTPException(422, "Время в будущем")
        if eid in latest and now <= datetime.fromisoformat(latest[eid]["time"]):
            raise HTTPException(409, "Повторный или устаревший замер")
        product = eq["machine_type"]
        values = [getattr(packet, k) for k in fields]
        operating = packet.operating_state
        if operating != "running" and any(values[2:4]):
            raise HTTPException(422, "При остановке обороты и момент должны быть нулевыми")
    else:
        product, values = sample(
            eid, eq["machine_type"], run, step if run else int(now.timestamp())
        )
    if eq["status"] == "maintenance" or eq["protection_latched"]:
        operating = "maintenance" if eq["status"] == "maintenance" else "stopped"
        previous = latest.get(eid)
        if previous:
            product = previous["product_type"]
            values = [previous[k] for k in fields]
        values[2:4] = [0.0, 0.0]
    running = operating == "running"
    probabilities, prediction, risk = None, None, None
    if running:
        probs = predictor.predict(model, product, values)
        probabilities = probs.tolist()
        prediction = CLASSES[probs.argmax()]
        risk = float(1 - probs[0])
    hit = running and risk >= cutoff
    hits = state["hits"] + 1 if hit else 0
    clear = state["clear_ticks"] + 1 if running and risk < cutoff * 0.9 else 0
    critical = bool(run and step == 120 and run["scenario"] == "failure")
    inc = await c.fetchrow(
        """SELECT * FROM incidents WHERE equipment_id=$1
        AND status IN ('new','confirmed') ORDER BY id DESC LIMIT 1 FOR UPDATE""",
        eid,
    )
    warning = bool(inc and inc["status"] == "new" and inc["severity"] == "warning")
    if warning and clear >= 10 and not critical:
        await c.execute("UPDATE incidents SET status='normalized' WHERE id=$1", inc["id"])
        warning = False
        inc = None
    created = False
    if running and (critical or (hits >= 3 and (not run or run["warning_step"] is None))):
        severity = "critical" if critical else "warning"
        if not inc:
            detail = dict(
                model=model,
                threshold=cutoff,
                probabilities=probabilities,
                prediction=prediction,
                missed=critical and run["warning_step"] is None,
            )
            inc = await c.fetchrow(
                """INSERT INTO incidents(equipment_id,failure_type,risk,detected_at,
                diagnostic_source,diagnostic_details,severity,critical_at,run_id)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) RETURNING *""",
                eid,
                prediction if prediction != "OK" else "UNKNOWN",
                risk,
                now,
                model,
                json.dumps(detail),
                severity,
                now if critical else None,
                rid,
            )
            created = True
            if run and not critical:
                await c.execute(
                    "UPDATE simulation_runs SET warning_step=$2,predicted=$3 WHERE id=$1",
                    rid,
                    step,
                    prediction,
                )
        warning = not critical
        if critical:
            await c.execute(
                "UPDATE incidents SET severity='critical',critical_at=$2 WHERE id=$1",
                inc["id"],
                now,
            )
    if inc and running:
        await c.execute("UPDATE incidents SET risk=greatest(risk,$2) WHERE id=$1", inc["id"], risk)
    locked = critical or eq["protection_latched"]
    status = (
        "maintenance"
        if operating == "maintenance"
        else "alarm"
        if locked
        else "warning"
        if warning
        else "ok"
    )
    level = "critical" if locked else "warning" if warning else "normal"
    await c.execute(
        "UPDATE equipment SET status=$2,protection_latched=$3 WHERE id=$1", eid, status, locked
    )
    await c.execute(
        "UPDATE simulator_controls SET hits=$2,clear_ticks=$3 WHERE equipment_id=$1",
        eid,
        hits,
        clear,
    )
    if run:
        outcome = ("stopped" if critical else "recovered") if step == 120 else None
        await c.execute(
            """UPDATE simulation_runs SET step=$2,outcome=$3,
            finished_at=CASE WHEN $3::text IS NULL THEN NULL ELSE now() END WHERE id=$1""",
            rid,
            step,
            outcome,
        )
    row = await c.fetchrow(
        """INSERT INTO telemetry(time,equipment_id,air_temp,process_temp,rpm,torque,
        tool_wear,failure_prob,operating_state,production_model,diagnostic_level,run_id,step,product_type,
        prediction,risk_threshold,probabilities,rule_alarm)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18) RETURNING *""",
        now,
        eid,
        *values,
        risk,
        operating,
        model,
        level,
        rid,
        step,
        product,
        prediction,
        cutoff,
        probabilities,
        hit,
    )
    return display(dict(row)), created


async def advance(eid, packet=None):
    async with db.pool.acquire() as c, c.transaction():
        cfg = await c.fetchrow("SELECT * FROM ml_config FOR SHARE")
        row, created = await process(c, eid, cfg, packet)
    latest[eid] = row
    return dict(status=row["level"], risk=row["risk"], prediction=row["prediction"], new=created)


async def ingest_locked(t):
    return await advance(t.equipment_id, t)
