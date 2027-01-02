"""A queue remembers which in-memory repair paused it (#195).

The Info page used to say «paused by a repair» for every pause of a printer that ever had one: nothing tied the
pause to the repair. ``printer_queues.paused_by_repair`` is that tie -- the repair's own number, written with its
pause and taken off by a resume.

The seed keeps the explanation of a queue a repair holds right now, and only on proof. A resume has always stamped
``last_activity_at``, so a paused queue with no activity since its printer's latest repair was never resumed after
it. Any later activity leaves the queue unmarked: who paused it is not known, and the page then says nothing.
"""

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, column, select, table, update

from backend.app.migrations.helpers import add_column

version = 350
name = "queue_paused_by_repair"

_queues = table(
    "printer_queues",
    column("id", Integer),
    column("printer_id", Integer),
    column("is_paused", Boolean),
    column("last_activity_at", DateTime),
    column("paused_by_repair", String),
)
_actions = table(
    "print_state_recovery_actions",
    column("id", String),
    column("printer_id", Integer),
    column("created_at", DateTime),
    column("action", String),
    column("result", JSON),
)


async def upgrade(conn):
    await add_column(conn, "printer_queues", "paused_by_repair VARCHAR(36)")


async def seed(session_factory):
    async with session_factory() as db:
        paused = (
            await db.execute(
                select(_queues.c.id, _queues.c.printer_id, _queues.c.last_activity_at).where(
                    _queues.c.is_paused.is_(True), _queues.c.paused_by_repair.is_(None)
                )
            )
        ).all()
        for queue in paused:
            rows = (
                await db.execute(
                    select(_actions.c.id, _actions.c.created_at, _actions.c.result)
                    .where(
                        _actions.c.printer_id == queue.printer_id,
                        _actions.c.action == "clear_terminal_runtime_context",
                    )
                    .order_by(_actions.c.created_at.desc(), _actions.c.id.desc())
                )
            ).all()
            latest = next((r for r in rows if isinstance(r.result, dict) and r.result.get("phase") == "intent"), None)
            if latest is None or (queue.last_activity_at and queue.last_activity_at > latest.created_at):
                continue
            await db.execute(update(_queues).where(_queues.c.id == queue.id).values(paused_by_repair=latest.id))
        await db.commit()
