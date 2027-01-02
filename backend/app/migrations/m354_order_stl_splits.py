"""Remember the source STL version accepted in each order line."""

from backend.app.migrations.helpers import add_column, json_column_type

version = 354
name = "order_stl_splits"


async def upgrade(conn):
    await add_column(conn, "project_lines", f"stl_splits {json_column_type()}")
    await add_column(conn, "project_lines", f"stl_split_hints {json_column_type()}")


async def replay(conn):
    await upgrade(conn)
