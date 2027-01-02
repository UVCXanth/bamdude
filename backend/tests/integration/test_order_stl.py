"""One model, two independently printable parts, one customer's kit."""

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.schemas.assembly import OrderSplit
from backend.app.services.order_print_groups import Reader, print_groups
from backend.app.services.order_stl import split_line
from backend.tests.integration.order_shop import Shop, shop, storage  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
ALL = Reader(user_id=None, sees=lambda _: True, sees_all=True)


async def example(shop: Shop):  # noqa: F811
    file = await shop.model("body.stl")
    file.file_hash = "a" * 64
    shop.body.print_params = {"wall_loops": 3, "weight_g": 30}
    person = await shop.person("maker")
    source = await shop.theirs("body.stl", shop.body, shop.body.print_params)
    await shop.copy(source, person, file)
    await shop.taken(person, [(source, 1)])
    return file, OrderSplit(
        sha256=file.file_hash,
        project_id=shop.order.id,
        product_id=shop.product.id,
        line_id=shop.line.id,
        part_id=shop.body.id,
        names=["Case", "Cap"],
    )


async def test_split_is_local_to_a_line_and_components_have_their_own_yield(shop: Shop):  # noqa: F811
    file, body = await example(shop)
    other, other_line = await shop.order_of(shop.product, 5)
    await shop.db.commit()
    async with AsyncSession(shop.db.bind) as db:
        ids = [part.id for part in await split_line(db, body, file.id, ALL, None)]
        await db.commit()
    async with AsyncSession(shop.db.bind) as db:
        lines = (await print_groups(db, shop.order.id, ALL)).lines
        by_name = {p.name: p for g in lines[0].groups for p in g.parts}
        assert set(by_name) == {"Case", "Cap"}
        for i, name in enumerate(body.names):
            row = by_name[name]
            assert row.part_id == ids[i] and row.per == 1 and row.left == 10
            assert row.files[0].component.index == i and row.files[0].library_file_id == file.id
        untouched = (await print_groups(db, other.id, ALL)).lines
        assert [p.name for g in untouched[0].groups for p in g.parts] == ["body"]
        assert untouched[0].groups[0].parts[0].files[0].split_names == {0: "Case", 1: "Cap"}
        with pytest.raises(HTTPException):
            await split_line(db, body, file.id, ALL, None)
    async with AsyncSession(shop.db.bind) as db, db.begin():
        follow = body.model_copy(update={"project_id": other.id, "line_id": other_line.id, "names": [None, None]})
        assert [part.id for part in await split_line(db, follow, file.id, ALL, None)] == ids
    await shop.sliced({"Case": 4, "Cap": 3})
    assert any(recipe.yield_by_part == dict(zip(ids, [4, 3], strict=True)) for _, _, recipe in await shop.recipes())


@pytest.mark.parametrize("change", ["hidden", "hash", "name", "duplicate", "order", "line", "source"])
async def test_refused_splits_leave_the_kit_alone(shop: Shop, change):  # noqa: F811
    file, body = await example(shop)
    reader = ALL
    if change == "hidden":
        reader = Reader(user_id=None, sees=lambda _: False, sees_all=False)
    elif change == "hash":
        body.sha256 = "b" * 64
    elif change == "name":
        body.names[0] = "lid.stl"
    elif change == "duplicate":
        body.names[0] = "cap"
    elif change == "order":
        shop.order.status = "completed"
    elif change == "line":
        body.line_id += 1
    else:
        body.part_id = shop.lid.id
    await shop.db.commit()
    async with AsyncSession(shop.db.bind) as db, db.begin():
        with pytest.raises(HTTPException):
            await split_line(db, body, file.id, reader, None)
        await db.rollback()
    assert await shop.parts() == ["body", "lid"]
