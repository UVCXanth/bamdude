import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m353_parcel_costs as migration


@pytest.mark.asyncio
async def test_m353_preserves_existing_bookings_and_label_jobs():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("CREATE TABLE label_jobs (id INTEGER PRIMARY KEY, parcel_token TEXT)")
            await conn.exec_driver_sql("CREATE TABLE np_bookings (issue_id INTEGER PRIMARY KEY)")
            await conn.exec_driver_sql("INSERT INTO label_jobs VALUES (1,NULL)")
            await conn.exec_driver_sql("INSERT INTO np_bookings VALUES (2)")
            await migration.upgrade(conn)
            await migration.replay(conn)
            assert (await conn.exec_driver_sql("SELECT parcel_issue_id FROM label_jobs")).one() == (None,)
            assert (await conn.exec_driver_sql("SELECT tracking, sender_kopecks FROM np_bookings")).one() == (
                None,
                None,
            )
    finally:
        await engine.dispose()
