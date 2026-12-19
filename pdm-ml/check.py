"""Run in the backend container against an empty, disposable ml_checks DB."""

import asyncio

from database import db
from routes.cart import add_to_cart
from routes.incidents import ack_incident
from routes.reports import report_incident
from routes.simulator import Config, Start, configure, start
from schemas import AckIn, CartIn, OrderIn
from services.diagnostics import predictor
from services.maintenance import WorkOrderManager
from services.monitoring import advance, refresh_equipment_cache


async def test():
    assert db.dsn.endswith("/ml_checks")
    await db.connect()
    user = {"id": 1}
    await refresh_equipment_cache()
    predictor.load()

    async def launch(mode):
        await advance(1)
        return (await start(1, Start(scenario=mode), user))["id"]

    async def play(mode):
        rid = await launch(mode)
        for _ in range(121):
            await advance(1)
        print(dict(await db.pool.fetchrow("select * from simulation_runs where id=$1", rid)))
        return rid

    async def samples(rid):
        return await db.pool.fetch(
            "select air_temp,process_temp,rpm,torque,tool_wear,product_type from telemetry where run_id=$1 order by step",
            rid,
        )

    async def event(rid):
        return await db.pool.fetchrow(
            "select * from incidents where run_id=$1 order by id desc", rid
        )

    async def repair(inc):
        await ack_incident(inc["id"], AckIn(decision="confirm"), user)
        await advance(1)
        assert await db.pool.fetchval("select status from equipment where id=1") == "maintenance"
        await add_to_cart(CartIn(part_id=1, qty=1), user)
        order = await WorkOrderManager.checkout(user, OrderIn(incident_id=inc["id"]))
        for state in ["in_progress", "done"]:
            await WorkOrderManager.set_status(user, order["id"], state)
        await advance(1)
        assert await db.pool.fetchval("select status from equipment where id=1") == "ok"

    a = await play("temporary")
    assert (await event(a))["status"] == "normalized"
    await configure(Config(model="RF", target=80), user)
    b = await play("repeat")
    assert len(await samples(a)) == 121 and await samples(a) == await samples(b)
    rid = await play("failure")
    inc = await event(rid)
    assert inc["severity"] == "critical"
    assert (await report_incident(inc["id"], user)).body.startswith(b"%PDF")
    await repair(inc)
    rid = await launch("temporary")
    for _ in range(80):
        await advance(1)
        inc = await event(rid)
        if inc:
            await repair(inc)
            break
    assert (
        await db.pool.fetchval("select outcome from simulation_runs where id=$1", rid) == "service"
    )
    rid = await launch("temporary")
    for _ in range(121):
        result = await advance(1)
        if result["new"]:
            await ack_incident((await event(rid))["id"], AckIn(decision="reject"), user)
    assert await db.pool.fetchval("select count(*) from incidents where run_id=$1", rid) == 1
    print("PASS: normalization, replay, stop, PDF, repair, prevention, rejection")
    await db.close()


asyncio.run(test())
