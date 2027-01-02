"""m350 (#195): a queue a repair holds now keeps its explanation; any other paused queue is blamed on none."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.config import settings
from backend.app.migrations import m350_queue_paused_by_repair as m350
from backend.app.models.print_state_recovery_action import PrintStateRecoveryAction
from backend.app.models.printer_queue import PrinterQueue

pytestmark = pytest.mark.asyncio

REPAIRED = datetime(2026, 11, 10, 12, 0, 0, 500)


def _action(ident, printer_id, at, *, phase="intent", action="clear_terminal_runtime_context"):
    return PrintStateRecoveryAction(
        id=ident,
        created_at=at,
        actor="user:1",
        actor_label="Operator",
        printer_id=printer_id,
        queue_id=printer_id,
        action=action,
        input_hash="h",
        result={"phase": phase} if phase else {},
    )


async def test_only_a_pause_nobody_has_lifted_since_the_repair_is_the_repairs(
    db_session, test_engine, printer_factory, monkeypatch
):
    monkeypatch.setattr(settings, "database_url", test_engine.url.render_as_string(hide_password=False))

    async def queue(name, *, paused=True, activity=None, repairs=()):
        printer = await printer_factory()
        row = PrinterQueue(printer_id=printer.id, is_paused=paused, last_activity_at=activity)
        db_session.add(row)
        for number, at in enumerate(repairs):
            db_session.add(_action(f"{name}-{number}", printer.id, at))
            db_session.add(_action(f"{name}-{number}-end", printer.id, at + timedelta(seconds=1), phase="outcome"))
        await db_session.flush()
        ids[name] = row.id
        return printer

    ids = {}
    day = timedelta(days=1)
    await queue("held", activity=REPAIRED - day, repairs=(REPAIRED - 2 * day, REPAIRED))
    await queue("never_active", repairs=(REPAIRED,))
    await queue("resumed_then_paused", activity=REPAIRED + day, repairs=(REPAIRED,))
    await queue("running", paused=False, activity=REPAIRED - day, repairs=(REPAIRED,))
    await queue("no_repair", activity=REPAIRED)
    other = await queue("another_action")
    db_session.add(_action("close", other.id, REPAIRED, phase=None, action="close_interrupted_attempt"))
    await db_session.commit()
    async with test_engine.begin() as conn:
        await conn.exec_driver_sql("ALTER TABLE printer_queues DROP COLUMN paused_by_repair")

    for _ in range(2):  # a second run changes nothing
        async with test_engine.begin() as conn:
            await m350.upgrade(conn)
        await m350.seed(async_sessionmaker(test_engine, class_=AsyncSession))

    async with AsyncSession(test_engine) as db:
        marked = dict((await db.execute(select(PrinterQueue.id, PrinterQueue.paused_by_repair))).all())
    assert {name: marked[ident] for name, ident in ids.items()} == {
        "held": "held-1",
        "never_active": "never_active-0",
        "resumed_then_paused": None,
        "running": None,
        "no_repair": None,
        "another_action": None,
    }
