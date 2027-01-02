"""One confirmed sender expense per dispatch. Null is unknown."""

from backend.app.migrations.helpers import add_column, json_column_type

version = 353
name = "parcel_costs"


async def upgrade(conn):
    await add_column(conn, "np_bookings", f"tracking {json_column_type()}")
    await add_column(conn, "np_bookings", "sender_kopecks INTEGER")
    await add_column(conn, "label_jobs", "parcel_issue_id INTEGER")
    await conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_label_jobs_parcel_issue_id ON label_jobs (parcel_issue_id)"
    )


async def replay(conn):
    await upgrade(conn)
