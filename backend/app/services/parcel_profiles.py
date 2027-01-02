"""Personal print plans using only the original PDF saved on a dispatch."""

import json
import tempfile
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from reportlab.lib.units import mm
from sqlalchemy import select

from backend.app.models.drukarmy import DrukArmyReport
from backend.app.models.stock_issue import NpBooking, ParcelDocument, StockIssue
from backend.app.services import label_gate, np_markings, parcel_documents
from backend.app.services.drukarmy_shipping import key

SIZES = {"101": (101, 101), "A4": (210, 297), "A3": (297, 420)}

#: The carrier's 100 x 100 mm form comes on a page of about 101 x 101.5 mm. Without this the label roll, the paper
#: it is made for, refused every real label. What the edge cuts off is the page's blank margin, half a millimetre a
#: side at most.
SLACK_MM = 1.0


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["drukarmy", "nova_poshta"]
    per_place: bool = True
    copies: int = Field(default=1, ge=1, le=10)
    sheet: Literal["101", "A4", "A3"] = "101"
    landscape: bool = False
    grid: bool = True
    destination: str = Field(default="PDF", min_length=1, max_length=64)

    @model_validator(mode="after")
    def every_marking(self):
        if self.kind == "nova_poshta" and not self.per_place:
            raise ValueError("Every box has a different carrier marking")
        return self

    def size(self):
        wh = SIZES[self.sheet]
        return wh[::-1] if self.landscape else wh


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=60)
    rules: list[Rule] = Field(max_length=10)


class Preferences(BaseModel):
    profiles: list[Profile] = Field(max_length=20)

    @model_validator(mode="after")
    def unique(self):
        if len({p.name.casefold() for p in self.profiles}) != len(self.profiles):
            raise ValueError("Choose distinct profile names")
        return self


class SavedProfiles(Preferences):
    configured: bool


class PrintRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule: Rule
    waybill: str = Field(pattern=r"^[0-9]{14}$")
    place: int | None = Field(None, ge=1, le=1000)


async def batch(db, user, issue_id, body: PrintRequest):
    note = await db.get(StockIssue, issue_id)
    if not note or key(note.waybill, "np") != body.waybill:
        raise HTTPException(409, "Refresh the dispatch note.")
    rule = body.rule
    booking = await db.get(NpBooking, issue_id)
    if booking and booking.waybill == body.waybill:
        places = booking.places
    else:
        places = sum(group["count"] for group in (note.packing or {}).get("groups", [])) or 1
    if body.place and body.place > places:
        raise HTTPException(422, "Unknown place.")
    count = places if rule.per_place and not body.place else 1
    if count * rule.copies > 100:
        raise HTTPException(422, "Select fewer copies or a single place.")

    if rule.kind == np_markings.KIND:
        row = await np_markings.confirmed(db, user, issue_id)
        stmt = np_markings.current(row)
        indices = [body.place - 1] if body.place else range(places)
        source_pages = places
    else:
        report = await db.scalar(
            select(DrukArmyReport).where(
                DrukArmyReport.issue_id == issue_id, DrukArmyReport.state == "there", DrukArmyReport.method == "np"
            )
        )
        if not report or key(report.da_waybill, "np") != body.waybill:
            raise HTTPException(409, "A confirmed PrintArmy sticker is required.")
        stmt = select(ParcelDocument).where(
            ParcelDocument.issue_id == issue_id,
            ParcelDocument.kind == parcel_documents.STICKER,
            ParcelDocument.waybill == body.waybill,
            ParcelDocument.invalidated_at.is_(None),
        )
        indices = [0] * count
        source_pages = 1

    # Place zero is the original. Numbered carrier documents are already rasterised.
    original = await db.scalar(stmt.where(ParcelDocument.place == 0).with_only_columns(ParcelDocument.content))
    if not original:
        raise HTTPException(409, "Save all required documents first.")
    return original, [i for i in indices for _ in range(rule.copies)], source_pages


def sheet(
    rule: Rule, original: bytes, indices: list[int], source_pages: int, *, dpi: int | None = None
) -> bytes | list[bytes]:
    width, height = rule.size()
    payload = json.dumps(
        {
            "width": width * mm,
            "height": height * mm,
            "slack": SLACK_MM * mm,
            "grid": rule.grid,
            "dpi": dpi,
            "indices": indices,
            "source_pages": source_pages,
        }
    ).encode("ascii")
    try:
        if len(original) > np_markings.LIMIT:
            raise np_markings.InvalidMarkings
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "original.pdf").write_bytes(original)
            np_markings.run_pdf_child(root, "sheet", payload)
            if dpi is not None:
                files = list(root.glob("*.png"))
                if not 1 <= len(files) <= len(indices):
                    raise np_markings.InvalidMarkings
                images = []
                total = 0
                for i in range(len(files)):
                    path = root / f"{i}.png"
                    if path.is_symlink() or not path.is_file():
                        raise np_markings.InvalidMarkings
                    size = path.stat().st_size
                    total += size
                    if size > 8 << 20 or total > 24 << 20:
                        raise np_markings.InvalidMarkings
                    data = path.read_bytes()
                    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                        raise np_markings.InvalidMarkings
                    images.append(data)
                return images
            path = root / "sheet.pdf"
            if not path.is_symlink() and path.is_file() and path.stat().st_size <= 24 << 20:
                data = path.read_bytes()
                if data.startswith(b"%PDF-"):
                    return data
    except (OSError, np_markings.InvalidMarkings):
        pass
    raise HTTPException(422, "Unable to prepare the sheet. Check the saved document and number of copies.")


async def export(db, user, issue_id, body):
    original, indices, source_pages = await batch(db, user, issue_id, body)
    await db.commit()
    return await label_gate.draw(sheet, body.rule, original, indices, source_pages)
