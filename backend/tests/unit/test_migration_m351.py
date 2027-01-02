"""New accounts start without profiles. Replaying the upgrade preserves the operator's choice."""

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m351_parcel_profiles as profiles


@pytest.mark.asyncio
async def test_replay_profiles():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("CREATE TABLE users (id INTEGER PRIMARY KEY)")
            await conn.exec_driver_sql("INSERT INTO users VALUES (1)")
            await profiles.upgrade(conn)
            assert (await conn.exec_driver_sql("SELECT parcel_profiles FROM users")).scalar_one() is None
            await conn.exec_driver_sql("UPDATE users SET parcel_profiles = '[]'")
            await profiles.replay(conn)
            assert (await conn.exec_driver_sql("SELECT parcel_profiles FROM users")).scalar_one() == "[]"
    finally:
        await engine.dispose()
