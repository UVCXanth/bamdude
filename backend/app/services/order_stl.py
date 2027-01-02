"""Explicitly choose the solids of a source STL for one untouched order line."""

from datetime import UTC, datetime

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
from backend.app.services.assembly.components import component_key, valid_component_name
from backend.app.services.order_metrics import load_order_context
from backend.app.services.order_print_groups import Reader, print_groups
from backend.app.services.part_names import canonicalize, name_key
from backend.app.services.part_print_params import typed, without_estimate
from backend.app.services.product_composition import part_index


class SplitRefused(HTTPException):
    def __init__(self, code: str, message: str, *, index: int | None = None):
        detail = {"error": code, "message": message}
        if index is not None:
            detail["component"] = index
        super().__init__(409, detail)


async def split_line(
    db: AsyncSession, body: OrderSplit, file_id: int, reader: Reader, actor, *, check_only: bool = False
) -> list[ProductPart]:
    if not check_only:
        await product_gate.product_gate(db, [body.product_id])
        await order_fulfilment.lock_orders(db, [body.project_id])
    ctx = await load_order_context(db, body.project_id)
    if ctx is None or ctx.project.status != "active":
        raise SplitRefused("order_closed", "The order is no longer open for a split")
    line = next((line for line in ctx.lines if line.id == body.line_id), None)
    if line is None or line.product_id != body.product_id or line.mode != "product":
        raise SplitRefused("line_changed", "The order line has changed. Reopen the order and try again")
    if not body.previous_sha256 or body.restore_whole:
        if ctx.archives:
            raise SplitRefused("order_printed", "The order already has prints")
        if await line_counts.hold_stock(db, [line]) or (
            check_only and await order_fulfilment.moved_line_ids(db, [line])
        ):
            raise SplitRefused("stock_moved", "The order line already has reserved stock or stock movements")
        for queue in (AutoQueueItem, PrintQueueItem):
            if await db.scalar(select(queue.id).where(queue.project_id == body.project_id).limit(1)) is not None:
                raise SplitRefused("order_queued", "The order already has print queue entries")
    current = await db.scalar(
        LibraryFile.active().where(LibraryFile.id == file_id).execution_options(populate_existing=True)
    )
    if current is None or current.file_hash != body.sha256 or not reader.sees(current):
        raise SplitRefused("source_changed", "The source STL has changed. Reopen the split to inspect it again")

    groups = await print_groups(db, body.project_id, reader)
    line_parts = {
        part.part_id: part
        for entry in groups.lines
        if entry.line_id == line.id
        for group in entry.groups
        for part in group.parts
    }
    matched = line_parts.get(body.part_id)
    if matched is None or len(matched.files) != 1 or matched.others:
        raise SplitRefused("line_changed", "The order line has changed. Reopen the order and try again")
    source = matched.files[0]
    if source.library_file_id != file_id or source.newer:
        raise SplitRefused("source_changed", "The source STL has changed. Reopen the split to inspect it again")
    if source.component or source.problem not in (None, "split_outdated") or source.count != matched.per:
        raise SplitRefused("line_changed", "The order line has changed. Reopen the order and try again")
    if source.previous_split_sha256 != body.previous_sha256:
        raise SplitRefused("line_changed", "The order line has changed. Reopen the order and try again")
    if not body.previous_sha256 and matched.state != "no_plate":
        raise SplitRefused("order_has_plates", "This part already has prepared plates")
    if source.drukarmy_file is None and body.product_id not in await product_sync.linked_product_ids(db, file_id):
        raise SplitRefused("source_changed", "The source STL has changed. Reopen the split to inspect it again")

    saved = (line.stl_splits or {}).get(str(file_id), {}) if body.previous_sha256 else {}
    old_ids = saved.get("parts", [])
    if body.previous_sha256 and (
        not old_ids
        or any(
            pid not in line_parts
            or not any(
                f.library_file_id == file_id and f.previous_split_sha256 == body.previous_sha256
                for f in line_parts[pid].files
            )
            for pid in old_ids
        )
    ):
        raise SplitRefused("line_changed", "The order line has changed. Reopen the order and try again")
    parts = ctx.parts_by_product[body.product_id]
    original_id = saved.get("original", body.part_id)
    original = next((p for p in parts if p.id == original_id), None)
    if body.restore_whole:
        if not old_ids or not saved.get("count") or original is None or original_id in line_parts:
            raise SplitRefused("line_changed", "The order line has changed. Reopen the order and try again")
        if check_only:
            return []
        edits = {line: {**dict.fromkeys(old_ids, 0), original_id: saved["count"]}}
        await line_counts.lock(db, edits)
        if not await line_counts.write(db, edits, actor=actor):
            raise SplitRefused("line_changed", "The order line has changed. Reopen the order and try again")
        line.stl_split_hints = {
            **(line.stl_split_hints or {}),
            str(file_id): {key: saved.get(key) for key in ("file", "drukarmy_file", "sha256", "at")},
        }
        line.stl_splits = {k: v for k, v in line.stl_splits.items() if k != str(file_id)} or None
        return []
    if old_ids and len(old_ids) != len(body.names):
        raise SplitRefused("components_changed", "The new STL has a different number of solids")
    params = original.print_params if original is not None else None
    if source.drukarmy_file is not None and not typed(params):
        params = (
            await db.scalar(select(DrukArmyProductFile.params).where(DrukArmyProductFile.id == source.drukarmy_file))
        ) or params
    defaults = without_estimate(params)
    if defaults is not None and typed(defaults):
        defaults = {**defaults, "source": {"from": "split"}}

    known = part_index(parts)
    by_name = {name_key(" ".join(part.name.split())): part for part in parts}
    reusable = set(old_ids)
    if source.suggested_split_names and source.split_names:
        reusable.update(p.id for p in parts if p.name in source.split_names.values())
    last = max(p.sort_order for p in parts)
    chosen = []
    names = [" ".join(name.split()) if name is not None else None for name in body.names]
    seen_names: set[str] = set()
    seen_parts: set[int] = set()
    for i, name in enumerate(names):
        alias = component_key(body.sha256, i)
        bound = known.get(alias)
        part = bound
        if name is not None:
            key = name_key(name)
            if not valid_component_name(body.names[i]):
                raise SplitRefused("name_invalid", "Use a part name without slashes or reserved characters", index=i)
            if key != name_key(canonicalize(name, [n for n in names if n is not None])):
                raise SplitRefused("name_folds", "The slicer treats this name as a copy of another part", index=i)
            if key in seen_names:
                raise SplitRefused("name_taken", "That name already belongs to a part", index=i)
            seen_names.add(key)
            if bound is not None and name != bound.name:
                raise SplitRefused("name_taken", "That solid already has a saved part name", index=i)
            if bound is None:
                part = by_name.get(key) or known.get(key)
                if part is not None and part.id not in reusable:
                    raise SplitRefused("name_taken", "That name already belongs to a part", index=i)
        elif part is None:
            raise SplitRefused("name_invalid", "Enter a name for this solid", index=i)
        if old_ids and (part is None or part.id not in old_ids):
            raise SplitRefused("name_taken", "Choose one of the parts already in this split", index=i)
        if part is None:
            part = ProductPart(
                product_id=body.product_id,
                kind="printed",
                name=name,
                name_key=name_key(name),
                qty_per_unit=0,
                aliases=[name_key(name), alias],
                auto=False,
                sort_order=last + i + 1,
                option_links=[],
                print_params=defaults,
            )
        elif (
            part.kind != "printed"
            or part.ignored
            or (part.qty_per_unit and part.id not in old_ids)
            or part.id == original_id
            or part.id in seen_parts
            or (part.id in line_parts and part.id not in old_ids)
        ):
            raise SplitRefused("name_taken", "That name already belongs to a part", index=i)
        if part.id is not None:
            seen_parts.add(part.id)
        chosen.append(part)

    if check_only:
        return []
    for i, part in enumerate(chosen):
        if part.id is None:
            db.add(part)
        else:
            alias = component_key(body.sha256, i)
            if alias not in (part.aliases or ()):
                part.aliases = [*(part.aliases or ()), alias]
            if not typed(part.print_params):
                part.print_params = defaults
    await db.flush()
    if not old_ids:
        edits = {line: {original_id: 0, **{p.id: source.count for p in chosen}}}
        await line_counts.lock(db, edits)
        if not await line_counts.write(db, edits, actor=actor):
            raise SplitRefused("line_changed", "The order line has changed. Reopen the order and try again")
    if line.stl_split_hints:
        line.stl_split_hints = {k: v for k, v in line.stl_split_hints.items() if k != str(file_id)} or None
    now = datetime.now(UTC).replace(tzinfo=None).isoformat()
    line.stl_splits = {
        **(line.stl_splits or {}),
        str(file_id): {
            "file": current.recovery_identity,
            "sha256": body.sha256,
            "parts": [p.id for p in chosen],
            "original": original_id,
            "count": saved.get("count") if old_ids else source.count,
            "at": now,
            "rebound": now if old_ids or source.suggested_split_names else None,
            "drukarmy_file": source.drukarmy_file,
        },
    }
    part_images.mark_changed(db, [body.product_id])
    return chosen
