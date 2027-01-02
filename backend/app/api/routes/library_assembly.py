""" "Assemble project": lay selected library models out densely and write project 3MFs into the library.

The routes validate, capture the caller's authority and the sources' proofs, and enqueue a slice-dispatch job
(kind ``assembly``); the packing itself runs in the assembly microservice (``services/assembly/job.py``). No
slicer sidecar takes part. A source the caller cannot see and a missing one are the same 404.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes.cloud import resolve_api_key_cloud_owner
from backend.app.api.routes.library import file_name_visible, to_absolute_path
from backend.app.api.routes.library_thumbnail_jobs import request_authority
from backend.app.core.auth import (
    RequestCredentials,
    acting_user,
    library_name_scope,
    request_credentials,
    require_any_permission,
    require_ownership_permission,
    require_permission,
)
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.library import LibraryFile
from backend.app.models.product import ProductPart
from backend.app.models.user import User
from backend.app.schemas.assembly import (
    MAX_COPIES,
    MAX_SOURCE_BYTES,
    AssemblyComponent,
    AssemblyRecordResponse,
    AssemblyRequest,
    ComponentName,
    NozzleReach,
    OrderSplit,
    OrderSplitResult,
    PrinterInfo,
    RelayoutRequest,
    StlInspection,
)
from backend.app.schemas.slicer import PresetRef
from backend.app.services.assembly import job as assembly_job
from backend.app.services.assembly.components import component_for
from backend.app.services.assembly.presets import PresetUnresolved, flatten
from backend.app.services.assembly.settings import LayerHeightLimitsUnknown, layer_limits, nozzle_diameter
from backend.app.services.assembly.zone import GeometryUnknown, OriginUnsupported, printer_geometry
from backend.app.services.drukarmy_files import source_names
from backend.app.services.model_age import models_since
from backend.app.services.preview_artifacts import disk as preview_disk
from backend.app.services.preview_protocol import STEP_PRINT_INPUT_BYTES
from backend.app.services.print_groups import object_name
from backend.app.services.slicer_routing import refuse_bed_type_for_slicer
from backend.app.utils.printer_models import canonical_printer_model

router = APIRouter(prefix="/library", tags=["library"])

_MESH_TYPES = assembly_job.MESH_FORMATS
_CAD_TYPES = assembly_job.CAD_FORMATS
_DELETE_GATE = require_ownership_permission(Permission.LIBRARY_DELETE_ALL, Permission.LIBRARY_DELETE_OWN)
#: Assembling for an order names its product: a caller who could read it there.
_PRODUCT_GATE = require_any_permission(Permission.ORDERS_READ, Permission.PRODUCTS_READ)
_COMPONENT_NAME = TypeAdapter(ComponentName)
_ORDER_SPLIT_GATE = require_permission(
    Permission.LIBRARY_UPLOAD, Permission.ORDERS_READ, Permission.ORDERS_UPDATE, Permission.PRODUCTS_UPDATE
)


def _proof(file: LibraryFile):
    """The proof that a source is still the row the caller chose (A32): ``LibraryIdentity``, never a tuple."""
    from backend.app.services.library_identity import LibraryIdentity

    return LibraryIdentity.capture(file)


async def _visible_files(db: AsyncSession, request: Request, user: User | None, ids: list[int]):
    """The caller's actor, and the files of ``ids`` — every one visible to it, or one 404 for the whole request."""
    actor = await acting_user(request, db, user)
    scope = await library_name_scope(request, db, actor)
    rows = (await db.scalars(LibraryFile.active().where(LibraryFile.id.in_(set(ids))))).all()
    files = {row.id: row for row in rows if file_name_visible(row, actor, scope)}
    if set(ids) - set(files):
        raise HTTPException(404, "File not found")
    return actor, scope, files


async def _object_names(db: AsyncSession, body: AssemblyRequest, files: list[LibraryFile]) -> list[str]:
    """What the object of each part is called: as the order's product knows it, else as the file is. A part that
    is gone, or is another product's, refuses nothing."""
    parts: list[ProductPart] = []
    if body.product_id is not None:
        parts = list(await db.scalars(select(ProductPart).where(ProductPart.product_id == body.product_id)))
    by_id = {part.id: part for part in parts}
    theirs = await source_names(db, [file.id for file in files]) if parts else {}
    names = []
    for asked, file in zip(body.parts, files, strict=True):
        part = by_id.get(asked.part_id)
        selected = asked.component
        bound = component_for(part, file.file_hash) if part else None
        if selected is not None:
            if assembly_job.suffix(file.filename) != "stl" or selected.sha256 != file.file_hash:
                raise HTTPException(409, {"code": "source_changed"})
            if body.product_id is None and asked.part_id is None:
                try:
                    names.append(_COMPONENT_NAME.validate_python(selected.name.strip()))
                except ValidationError:
                    raise HTTPException(422, "Cannot inspect this STL") from None
                continue
        if selected != bound or (selected and part is None):
            raise HTTPException(409, {"code": "source_changed"})
        names.append(
            file.filename
            if part is None
            else part.name
            if selected
            else object_name(part, parts, file.filename, theirs.get(file.id))
        )
    return names


async def _on_disk(file: LibraryFile) -> Path:
    path = to_absolute_path(file.file_path)
    if path is None or not await preview_disk(path.is_file):
        raise HTTPException(404, "Source file missing on disk")
    return path


async def _enqueue(plan: assembly_job.Plan, *, source: LibraryFile, actor: User | None, authority) -> dict:
    from backend.app.services.slice_dispatch import slice_dispatch

    async def run(job_id: int) -> dict:
        return await assembly_job.run(job_id, plan)

    job = await slice_dispatch.enqueue(
        kind="assembly",
        source_id=source.id,
        source_name=plan.name,
        owner_id=actor.id if actor else None,
        authority=authority.capture,
        run=run,
    )
    return {"job_id": job.id, "status": job.status, "status_url": f"/api/v1/slice-jobs/{job.id}"}


def _check_copies(parts) -> None:
    if sum(part.quantity for part in parts if not part.fill) > MAX_COPIES:
        raise HTTPException(400, "Too many copies: an assembly takes at most 2000 in total")


_AUTO_STL_BYTES = 2 * 1024 * 1024  # about 42,000 binary STL triangles; larger models need an explicit click


async def _inspect(file_id, request, db, user, *, automatic=False, verify_bytes=False):
    _, _, files = await _visible_files(db, request, user, [file_id])
    row = files[file_id]
    if assembly_job.suffix(row.filename) != "stl" or not row.file_hash or (row.file_size or 0) > MAX_SOURCE_BYTES:
        raise HTTPException(422, "Cannot inspect this STL")
    if automatic and (row.file_size or 0) > _AUTO_STL_BYTES:
        return None, None, None
    source = assembly_job.Source(_proof(row), await _on_disk(row), "stl", row.filename)
    verify_bytes = verify_bytes or row.is_external
    await db.commit()
    report = await assembly_job.inspect_stl(source, verify_bytes=verify_bytes)
    actor, scope, files = await _visible_files(db, request, user, [file_id])
    if not source.proof.matches(files[file_id]):
        raise HTTPException(409, {"code": "source_changed"})
    return report, actor, scope


@router.get("/files/{file_id}/stl-components", response_model=StlInspection | None)
async def inspect_components(
    file_id: int,
    request: Request,
    automatic: bool = False,
    db: AsyncSession = Depends(get_db),
    user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
):
    report, _, _ = await _inspect(file_id, request, db, user, automatic=automatic)
    return report


@router.post("/files/{file_id}/stl-components/order", response_model=OrderSplitResult | None)
async def split_order_part(
    file_id: int,
    body: OrderSplit,
    request: Request,
    check_only: bool = False,
    db: AsyncSession = Depends(get_db),
    user: User | None = Depends(_ORDER_SPLIT_GATE),
    creds: RequestCredentials = Depends(request_credentials),
):
    from backend.app.i18n.api_errors import json_error
    from backend.app.services import line_config, line_counts, order_stl, product_gate
    from backend.app.services.finished_stock import FinishedStockError
    from backend.app.services.order_print_groups import Reader
    from backend.app.services.part_stock import PartStockError

    try:
        if check_only:
            actor, scope, _ = await _visible_files(db, request, user, [file_id])
        else:
            try:
                report, actor, scope = await _inspect(file_id, request, db, user, verify_bytes=True)
            except HTTPException as error:
                if error.detail != {"code": "source_changed"}:
                    raise
                report = None
            if report is None or report.sha256 != body.sha256:
                raise order_stl.SplitRefused(
                    "source_changed", "The source STL has changed. Reopen the split to inspect it again"
                )
            if not body.restore_whole and (
                len(body.names) != len(report.components) or not all(shell.closed for shell in report.components)
            ):
                raise order_stl.SplitRefused("components_changed", "The new STL has a different number of solids")
        await creds.check(_ORDER_SPLIT_GATE)
        reader = Reader(
            user_id=actor.id if actor else None,
            sees=lambda row: file_name_visible(row, actor, scope),
            sees_all=scope == "all",
        )
        parts = await order_stl.split_line(db, body, file_id, reader, actor, check_only=check_only)
    except order_stl.SplitRefused as error:
        await db.rollback()
        return json_error(error.status_code, error.detail)
    except product_gate.ProductBusy:
        await db.rollback()
        return json_error(409, {"error": "product_busy", "message": "The product is being changed. Try again shortly"})
    except (line_counts.LineNotChangeable, FinishedStockError, PartStockError):
        await db.rollback()
        return json_error(
            409, {"error": "stock_moved", "message": "The order line already has reserved stock or stock movements"}
        )
    except line_config.LineConfigError:
        await db.rollback()
        return json_error(
            409, {"error": "line_changed", "message": "The order line has changed. Reopen the order and try again"}
        )
    if check_only:
        return None
    return OrderSplitResult(
        part_ids=[part.id for part in parts],
        components=[
            AssemblyComponent(sha256=body.sha256, index=index, name=part.name) for index, part in enumerate(parts)
        ],
    )


@router.post("/assemble", status_code=202)
async def assemble_project(
    body: AssemblyRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Enqueue an assembly of the chosen STL / OBJ / STEP files. Returns 202 + job id; poll ``GET /slice-jobs/{id}``."""
    if body.product_id is not None:
        await creds.check(_PRODUCT_GATE)
    for target in body.targets:
        refuse_bed_type_for_slicer(target.bed_type, body.slicer)
    if any(part.file_id is None for part in body.parts):
        raise HTTPException(422, "Every part of a new assembly names its file")
    actor, scope, files = await _visible_files(db, http_request, current_user, [part.file_id for part in body.parts])
    ordered = [files[part.file_id] for part in body.parts]
    for file in ordered:
        kind = assembly_job.suffix(file.filename)
        if kind not in _MESH_TYPES + _CAD_TYPES:
            raise HTTPException(400, f"Only STL, OBJ and STEP files can be assembled: {file.filename}")
        if kind in _CAD_TYPES and (file.file_size or 0) > STEP_PRINT_INPUT_BYTES:
            raise HTTPException(413, f"A STEP file larger than 64 MB cannot be assembled: {file.filename}")
    if sum(file.file_size or 0 for file in files.values()) > MAX_SOURCE_BYTES:
        raise HTTPException(413, "The selected files are larger than 200 MB in total")
    _check_copies(body.parts)
    if any(assembly_job.suffix(file.filename) in _CAD_TYPES for file in ordered) and not await preview_disk(
        assembly_job.cad_installed
    ):
        raise HTTPException(409, "STEP files cannot be assembled: STEP support is not installed on this server")
    authority = await request_authority(http_request, current_user)
    sources = [
        assembly_job.Source(_proof(file), await _on_disk(file), assembly_job.suffix(file.filename), file.filename)
        for file in ordered
    ]
    cloud_user = current_user or api_key_cloud_owner
    plan = assembly_job.Plan(
        mode="new",
        name=body.name.strip() or "assembly",
        parts=tuple(
            {
                "name": name,
                "quantity": part.quantity,
                "fill": part.fill,
                "orientation": part.orientation,
                **({"component_index": part.component.index} if part.component else {}),
            }
            for part, name in zip(body.parts, await _object_names(db, body, ordered), strict=True)
        ),
        sources=tuple(sources),
        printers=tuple(body.targets),
        layout=body.layout,
        slicer=body.slicer,
        folder_id=ordered[0].folder_id,
        authority=authority,
        owner_id=actor.id if actor else None,
        cloud_user_id=cloud_user.id if cloud_user else None,
        sees_all_folders=scope == "all",
        product_id=body.product_id,
    )
    await db.commit()
    return await _enqueue(plan, source=ordered[0], actor=actor, authority=authority)


@router.get("/assemble/printer-info", response_model=PrinterInfo)
async def assembly_printer_info(
    source: str = Query(...),
    id: str = Query(...),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """What a printer preset says about the machine: its model, bed and the reach of each nozzle."""
    try:
        ref = PresetRef(source=source, id=id)
    except ValidationError as error:
        raise HTTPException(422, "Unknown preset reference") from error
    try:
        printer = await flatten(db, current_user or api_key_cloud_owner, ref, "printer", credential_snapshots=[])
        geometry = printer_geometry(printer.flat)
    except PresetUnresolved as error:
        await db.rollback()
        raise HTTPException(
            422,
            {"error": "preset_unresolved", "message": f"The printer preset could not be resolved: {error.name}"},
        ) from None
    except OriginUnsupported:
        raise HTTPException(
            422,
            {
                "error": "origin_unsupported",
                "message": "The printer preset counts from inside its bed; projects cannot be assembled for it",
            },
        ) from None
    except GeometryUnknown:
        raise HTTPException(
            422,
            {"error": "geometry_unknown", "message": "The printer preset does not describe its print area"},
        ) from None
    return PrinterInfo(
        model=canonical_printer_model(printer.flat.get("printer_model") or printer.name),
        bed_size=geometry.bed_size,
        nozzles=[_nozzle_reach(printer.flat, n) for n in geometry.nozzles],
    )


def _nozzle_reach(flat: dict, nozzle) -> NozzleReach:
    try:
        layers = layer_limits(flat, nozzle.index)
    except LayerHeightLimitsUnknown:
        layers = None
    return NozzleReach(
        index=nozzle.index,
        area=nozzle.area,
        max_height=nozzle.max_height,
        diameter=nozzle_diameter(flat, nozzle.index),
        min_layer=layers and layers.minimum,
        max_layer=layers and layers.maximum,
    )


async def _assembled(db: AsyncSession, request: Request, user: User | None, file_id: int):
    """An assembled file the caller sees, its record and the visible files of its set."""
    actor, scope, files = await _visible_files(db, request, user, [file_id])
    file = files[file_id]
    refusal = HTTPException(
        409, {"error": "not_assembled", "message": "This file was not assembled here, or its record is damaged"}
    )
    if not (file.file_metadata or {}).get("assembled"):
        raise refusal
    try:
        record = await preview_disk(assembly_job.read_record, await _on_disk(file))
    except ValueError:
        raise refusal from None
    # the set id is 32 hex characters: a text match narrows the rows, the metadata itself decides
    candidates = await db.scalars(
        LibraryFile.active().where(cast(LibraryFile.file_metadata, String).contains(record.set_id, autoescape=True))
    )
    members = [
        row
        for row in candidates
        if (row.file_metadata or {}).get("assembly_set") == record.set_id and file_name_visible(row, actor, scope)
    ]
    members.sort(key=lambda row: row.id)
    return actor, file, record, members


@router.get("/files/{file_id}/assembly", response_model=AssemblyRecordResponse)
async def get_assembly_record(
    file_id: int,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
):
    """The values an assembled file was made with, for the re-layout dialog."""
    _actor, _file, record, members = await _assembled(db, http_request, current_user, file_id)
    data = asdict(record)
    return AssemblyRecordResponse(
        set_id=record.set_id,
        base_name=record.base_name,
        parts=data["parts"],
        printer=data["printer"],
        layout=data["layout"],
        plates=list(record.plates),
        set_files=[{"id": row.id, "filename": row.filename} for row in members],
    )


@router.post("/files/{file_id}/relayout", status_code=202)
async def relayout_file(
    file_id: int,
    body: RelayoutRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Lay an assembled project out again from the models stored in it. Returns 202 + job id."""
    for target in body.targets:
        refuse_bed_type_for_slicer(target.bed_type, body.slicer)
    actor, file, record, members = await _assembled(db, http_request, current_user, file_id)
    if any(part.component for part in body.parts) or len(body.parts) != len(record.parts):
        raise HTTPException(422, "The parts do not match the assembled project")
    _check_copies(body.parts)
    expected = len(record.plates) if record.layout.split_plates else 1
    # every file of a set is another plate, so other bytes: two copies of one plate are not two plates
    distinct = len({row.file_hash or f"row:{row.id}" for row in members})
    if distinct < expected:
        raise HTTPException(
            409,
            {
                "error": "assembly_set_incomplete",
                "message": f"This project was assembled as {expected} files and only {distinct} of them are in "
                "the library",
            },
        )
    trash_ids: tuple[int, ...] = ()
    if body.trash_previous:
        deleter, can_delete_all = await creds.check(_DELETE_GATE)
        if not can_delete_all and any(deleter is None or row.created_by_id != deleter.id for row in members):
            raise HTTPException(403, "You can only delete your own files")
        trash_ids = tuple(row.id for row in members)
    authority = await request_authority(http_request, current_user)
    scope = await library_name_scope(http_request, db, actor)
    sources = [assembly_job.Source(_proof(row), await _on_disk(row), "3mf", row.filename) for row in members]
    cloud_user = current_user or api_key_cloud_owner
    plan = assembly_job.Plan(
        mode="relayout",
        name=body.name.strip() or record.base_name or "assembly",
        parts=tuple(
            {
                "name": old.name,
                "quantity": part.quantity,
                "fill": part.fill,
                "orientation": part.orientation,
                "separate": old.separate,
            }
            for part, old in zip(body.parts, record.parts, strict=True)
        ),
        sources=tuple(sources),
        printers=tuple(body.targets),
        layout=body.layout,
        slicer=body.slicer,
        folder_id=file.folder_id,
        authority=authority,
        owner_id=actor.id if actor else None,
        cloud_user_id=cloud_user.id if cloud_user else None,
        trash_ids=trash_ids,
        sees_all_folders=scope == "all",
        models_at=min((await models_since(db, [row.id for row in members])).values()),
    )
    await db.commit()
    return await _enqueue(plan, source=file, actor=actor, authority=authority)
