import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m352_parcel_jobs as migration


@pytest.mark.asyncio
async def test_replay_preserves_unique_tokens_and_ordinary_jobs():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("CREATE TABLE label_jobs (id INTEGER PRIMARY KEY)")
            await conn.exec_driver_sql("INSERT INTO label_jobs VALUES (1),(2)")
            await migration.upgrade(conn)
            await conn.exec_driver_sql("INSERT INTO label_jobs VALUES (3,'test:0')")
            await migration.replay(conn)
            assert (
                await conn.exec_driver_sql("SELECT count(*) FROM label_jobs WHERE parcel_token IS NULL")
            ).scalar_one() == 2
            with pytest.raises(IntegrityError):
                await conn.exec_driver_sql("INSERT INTO label_jobs VALUES (4,'test:0')")
    finally:
        await engine.dispose()
