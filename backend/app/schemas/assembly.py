"""Request and response models of "Assemble project" (File Library → dense layout → project 3MF)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from backend.app.schemas.assembly_process import AssemblyProcessOverrides
from backend.app.schemas.slicer import BedType, PresetRef

MAX_PARTS = 100
MAX_COPIES = 2000
MAX_PRINTERS = 8
MAX_SOURCE_BYTES = 200 * 1024 * 1024

Orientation = Literal["as_is", "x+90", "x-90", "y+90", "y-90", "x180"]


ComponentName = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f/\\]+$")]
Digest = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]


class AssemblyComponent(BaseModel):
    sha256: Digest
    index: int = Field(ge=0, lt=32)
    # A bound component displays the product part's current name, including catalog edits.
    name: str = Field(min_length=1, max_length=512)


class StlShell(BaseModel):
    index: int = Field(ge=0, lt=32)
    faces: int = Field(gt=0)
    closed: bool
    size: tuple[float, float, float]
    preview: str = Field(max_length=6500, pattern="^[a-zA-Z0-9+/]+=*$")


class StlInspection(BaseModel):
    sha256: Digest
    components: list[StlShell] = Field(min_length=1, max_length=32)
    separate: bool = False  # only non-overlapping bounding boxes merit a counted invitation


class OrderSplit(BaseModel):
    sha256: Digest
    project_id: int
    line_id: int
    product_id: int
    part_id: int
    # None asks to use the product's already named part for this solid.
    names: list[Annotated[str, Field(max_length=512)] | None] = Field(max_length=32)
    previous_sha256: Digest | None = None
    restore_whole: bool = False

    @model_validator(mode="after")
    def check_action(self):
        if self.restore_whole:
            if not self.previous_sha256 or self.names:
                raise ValueError("Restoring a model requires its previous version and no names")
        elif len(self.names) < 2:
            raise ValueError("A split requires at least two names")
        return self


class OrderSplitResult(BaseModel):
    part_ids: list[int]
    components: list[AssemblyComponent]


class AssemblyPart(BaseModel):
    component: AssemblyComponent | None = None
    file_id: int | None = None  # required for a new assembly; ignored on a re-layout (the record's order is used)
    quantity: int = Field(1, ge=1, le=MAX_COPIES)
    fill: bool = False  # as many copies as one plate takes, on a plate of its own
    orientation: Orientation = "as_is"
    # the part of the request's product this file is: its object is called as the product knows it
    part_id: int | None = None


class AssemblyPrinter(BaseModel):
    printer_preset: PresetRef
    process_preset: PresetRef
    filament_preset: PresetRef
    process_overrides: AssemblyProcessOverrides = Field(default_factory=AssemblyProcessOverrides)
    nozzle: int = Field(1, ge=1, le=4)  # 1-based extruder the parts are printed with
    bed_type: BedType | None = None


class AssemblyLayout(BaseModel):
    spacing: float = Field(2.0, ge=0, le=50)
    rotation_step: Literal[-1, 0, 5, 15, 45, 90, 180] = 90
    centre: bool = True
    split_plates: bool = False  # a file per plate instead of one multi-plate file
    long_search: bool = False
    straighten: bool = True  # also try every part turned to lie straight; not with the steps 0 and 180


class AssemblyRequest(BaseModel):
    parts: list[AssemblyPart] = Field(min_length=1, max_length=MAX_PARTS)
    # one entry per printer model the project is assembled for: its three presets and the nozzle. Named
    # ``targets`` because ``printers`` in a request body means farm printers to the API-key scope gate.
    targets: list[AssemblyPrinter] = Field(min_length=1, max_length=MAX_PRINTERS)
    layout: AssemblyLayout = AssemblyLayout()
    name: str = Field(min_length=1, max_length=120)
    slicer: Literal["orcaslicer", "bambu_studio"] | None = None  # checks plate support; packing uses no slicer
    # assembled for an order: the product of its line, which the project joins; a re-layout joins what the
    # previous files are in, and does not read it
    product_id: int | None = None


class RelayoutRequest(AssemblyRequest):
    trash_previous: bool = True


class NozzleReach(BaseModel):
    index: int
    area: tuple[float, float, float, float]  # x0, y0, x1, y1
    max_height: float
    diameter: float | None = None
    # The layers it takes, by the printer preset; None – the preset does not say, and the start would refuse.
    min_layer: float | None = None
    max_layer: float | None = None


class PrinterInfo(BaseModel):
    model: str | None
    bed_size: tuple[float, float]
    nozzles: list[NozzleReach]


class AssemblySetFile(BaseModel):
    id: int
    filename: str


class AssemblyRecordResponse(BaseModel):
    """The input record stored in an assembled file, as the re-layout dialog reads it."""

    set_id: str
    base_name: str
    parts: list[dict]
    printer: dict
    layout: dict
    plates: list[dict]
    set_files: list[AssemblySetFile]
