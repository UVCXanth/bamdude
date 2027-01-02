"""Opt an untouched order line into a kit of the distinct solids of one model.

The product's standard kit and every other line stay as they were. No new stock,
no reclassification of earlier prints, and no changes to the remote take.
"""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.drukarmy import DrukArmyProductFile
from backend.app.models.library import LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.product import ProductPart
from backend.app.schemas.assembly import OrderSplit
from backend.app.services import line_counts, order_fulfilment, part_images, product_gate, product_sync
from backend.app.services.assembly.components import component_key
from backend.app.services.order_metrics import load_order_context
from backend.app.services.order_print_groups import Reader, print_groups
from backend.app.services.part_names import canonicalize, name_key
from backend.app.services.part_print_params import without_estimate
from backend.app.services.product_composition import part_index


def conflict() -> HTTPException:
    return HTTPException(409, "The source, part names or order no longer allow this split")


async def split_line(db: AsyncSession, body: OrderSplit, file_id: int, reader: Reader, actor) -> list[ProductPart]:
    await product_gate.product_gate(db, [body.product_id])
    await order_fulfilment.lock_orders(db, [body.project_id])
    ctx = await load_order_context(db, body.project_id)
    if ctx is None or ctx.project.status != "active":
        raise conflict()
    line = next((line for line in ctx.lines if line.id == body.line_id), None)
    if line is None or line.product_id != body.product_id or line.mode != "product":
        raise conflict()
    if ctx.archives or await line_counts.hold_stock(db, [line]):
        raise conflict()
    for queue in (AutoQueueItem, PrintQueueItem):
        if await db.scalar(select(queue.id).where(queue.project_id == body.project_id).limit(1)) is not None:
            raise conflict()
    groups = await print_groups(db, body.project_id, reader)
    matches = [
        p
        for entry in groups.lines
        if entry.line_id == line.id
        for g in entry.groups
        for p in g.parts
        if p.part_id == body.part_id
    ]
    if len(matches) != 1 or len(matches[0].files) != 1 or matches[0].others:
        raise conflict()
    source = matches[0].files[0]
    if (
        source.library_file_id != file_id
        or source.component
        or source.problem
        or source.newer
        or source.count != matches[0].per
        or matches[0].state != "no_plate"
    ):
        raise conflict()
    current = await db.scalar(
        LibraryFile.active().where(LibraryFile.id == file_id).execution_options(populate_existing=True)
    )
    if current is None or current.file_hash != body.sha256 or not reader.sees(current):
        raise conflict()
    if source.drukarmy_file is None and body.product_id not in await product_sync.linked_product_ids(db, file_id):
        raise conflict()

    parts = ctx.parts_by_product[body.product_id]
    original = next(p for p in parts if p.id == body.part_id)
    params = original.print_params
    if params is None and source.drukarmy_file is not None:
        params = await db.scalar(
            select(DrukArmyProductFile.params).where(DrukArmyProductFile.id == source.drukarmy_file)
        )
    known = part_index(parts)
    last = max(p.sort_order for p in parts)
    chosen = []
    names = [" ".join(name.split()) if name is not None else None for name in body.names]
    for i, name in enumerate(names):
        alias = component_key(body.sha256, i)
        part = known.get(alias)
        if part is None:
            if not name:
                raise conflict()
            key = name_key(canonicalize(name, [n for n in names if n is not None]))
            if not key or key.startswith("bd-shell-") or key != name_key(name) or key in known:
                raise conflict()
            part = ProductPart(
                product_id=body.product_id,
                kind="printed",
                name=name,
                name_key=key,
                qty_per_unit=0,
                aliases=[key, alias],
                auto=False,
                sort_order=last + i + 1,
                option_links=[],
                print_params=without_estimate(params),
            )
            db.add(part)
            known[key] = part
        elif (
            part.kind != "printed"
            or part.ignored
            or part.qty_per_unit
            or (name is not None and name != part.name)
            or without_estimate(part.print_params) != without_estimate(params)
        ):
            raise conflict()
        chosen.append(part)
    await db.flush()
    chosen_ids = {part.id for part in chosen}
    if len(chosen_ids) != len(chosen) or original.id in chosen_ids:
        raise conflict()
    if any(
        p.part_id in chosen_ids
        for entry in groups.lines
        if entry.line_id == line.id
        for group in entry.groups
        for p in group.parts
    ):
        raise conflict()
    edits = {line: {original.id: 0, **{p.id: source.count for p in chosen}}}
    await line_counts.lock(db, edits)
    if not await line_counts.write(db, edits, actor=actor):
        raise conflict()
    part_images.mark_changed(db, [body.product_id])
    return chosen
