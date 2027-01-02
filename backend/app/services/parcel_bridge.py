"""Use only adopted, opt-in desktop queues. Never retry a label on an uncertain driver result."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.core.database import take_write_lock
from backend.app.models.label_device import LabelDevice, LabelJob
from backend.app.models.stock_issue import StockIssue
from backend.app.services import label_dispatch, label_gate, np_booking, parcel_profiles


class Submit(parcel_profiles.PrintRequest):
    operation: UUID


async def status(db, user, operation):
    rows = (
        await db.execute(
            select(LabelJob.id, LabelJob.status, LabelJob.error)
            .where(LabelJob.parcel_token.startswith(str(operation) + ":"), LabelJob.created_by == user.id)
            .order_by(LabelJob.id)
        )
    ).all()
    return [
        {"id": i, "state": "submitted" if state == "printed" else state, "error": error} for i, state, error in rows
    ]


def check(device, rule):
    if (
        not device
        or not device.enabled
        or device.driver != "windows-queue"
        or device.protocol_version != 2
        or device.transport != "windows"
        or device.cassette_barcode != rule.sheet
        or round(label_dispatch.device_dots_per_mm(device) * 25.4) not in (203, 300)
        or not device.installation_id.startswith("win:")
    ):
        raise HTTPException(409, "Select an adopted Windows queue with matching paper.")
    if not device.printer_reachable or device.paper_state == 0:
        raise HTTPException(409, "The desktop printer is unavailable.")


async def submit(db, user, issue_id, body):
    from backend.app.api.routes.settings import get_setting

    if (await get_setting(db, "device_labels_enabled") or "").lower() != "true":
        raise HTTPException(409, "Device labels are disabled.")
    existing = await status(db, user, body.operation)
    if existing:
        return existing
    device = await db.scalar(select(LabelDevice).where(LabelDevice.installation_id == body.rule.destination))
    check(device, body.rule)
    device_id = device.id
    owner = user.id
    batch = await parcel_profiles.batch(db, user, issue_id, body)
    original, indices, source_pages = batch
    if len(indices) > 50:
        raise HTTPException(422, "Send up to 50 labels at once.")
    dpi = round(label_dispatch.device_dots_per_mm(device) * 25.4)
    rule = body.rule
    # A roll or a single-label sheet uses driver copies. A grid has copies
    # already laid out by the PDF composer. Never multiply them twice.
    copies = rule.copies if rule.sheet == "101" or not rule.grid else 1
    width, height = parcel_profiles.SIZES[rule.sheet]
    await db.commit()
    images = await label_gate.draw(parcel_profiles.sheet, rule, original, indices[::copies], source_pages, dpi=dpi)
    await take_write_lock(db, StockIssue.__table__, issue_id)
    await np_booking.locked(db, issue_id)
    if (await get_setting(db, "device_labels_enabled") or "").lower() != "true":
        raise HTTPException(409, "Device labels are disabled.")
    if await parcel_profiles.batch(db, user, issue_id, body) != batch:
        raise HTTPException(409, "Refresh the dispatch note.")
    device = await db.get(LabelDevice, device_id, with_for_update=True, populate_existing=True)
    check(device, rule)
    if device.installation_id != rule.destination or round(label_dispatch.device_dots_per_mm(device) * 25.4) != dpi:
        raise HTTPException(409, "Select an adopted Windows queue with matching paper.")
    for index, png in enumerate(images):
        db.add(
            LabelJob(
                device_id=device.id,
                created_by=owner,
                parcel_issue_id=issue_id,
                parcel_token=f"{body.operation}:{index}",
                width_mm=width,
                height_mm=height,
                copies=copies,
                image_png=png,
                status="queued",
            )
        )
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Check the previous print operation.") from None
    return await status(db, user, body.operation)
