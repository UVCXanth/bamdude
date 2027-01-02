"""Per-dispatch originals and printable copies. Never put the carrier URL in a browser or a log."""

import asyncio
import http.client
import os
import subprocess
import tempfile
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from backend.app.core.database import take_write_lock
from backend.app.models.stock_issue import NpBooking, ParcelDocument, StockIssue
from backend.app.services import label_gate, nova_poshta as np, np_booking
from backend.app.services.drukarmy_shipping import key
from backend.app.services.worker_containment import WorkerContainment, WorkerContainmentError, contained_interpreter

KIND = "nova_poshta"
LIMIT = 12 << 20


class InvalidMarkings(Exception):
    """A response arrived, but it must never become a printable set."""


def fetch(secret, ref):
    # This legacy endpoint authenticates in the URL. No redirects, ambient proxy, debug logging or retries.
    key = np._key(secret)
    if not key or not key.isascii() or not key.isalnum():
        raise np.Unavailable
    conn = http.client.HTTPSConnection("my.novaposhta.ua", timeout=12)
    try:
        conn.set_debuglevel(0)
        conn.request("GET", f"/orders/printMarking100x100/orders[]/{UUID(ref)}/type/pdf/apiKey/{key}")
        response = conn.getresponse()
        if response.status != 200:
            raise np.Unavailable
        if response.getheader("Content-Type", "").split(";")[0].strip().lower() != "application/pdf":
            raise InvalidMarkings
        data = response.read(LIMIT + 1)
        if len(data) > LIMIT or not data.startswith(b"%PDF-"):
            raise InvalidMarkings
        return data
    except (OSError, http.client.HTTPException, ValueError):
        raise np.Unavailable from None
    finally:
        conn.close()


def run_pdf_child(root: Path, mode: str, payload: bytes) -> None:
    """Apply the same process and memory limits when composing sheets from the carrier original."""
    interpreter, env = contained_interpreter(
        {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH", "LANG") if k in os.environ}
    )
    try:
        with subprocess.Popen(
            [interpreter, "-I", str(Path(__file__).resolve().with_name("np_marking_child.py")), mode],
            cwd=root,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as child:
            # The child waits on stdin before opening the PDF. Never parse outside the Windows Job.
            try:
                job = WorkerContainment.attach(child.pid, job_memory_limit=768 << 20)
                try:
                    child.communicate(payload, timeout=18)
                finally:
                    job.close()
            finally:
                if child.poll() is None:
                    child.kill()
            if mode == "sheet" and child.returncode == 2:
                raise HTTPException(
                    422, "The label does not fit on this paper at its original size. Choose a larger sheet."
                )
            if child.returncode:
                raise InvalidMarkings
    except (OSError, subprocess.SubprocessError, WorkerContainmentError):
        raise InvalidMarkings from None


def split(data: bytes, places: int, waybill: str) -> list[bytes]:
    if not 1 <= places <= 50 or len(data) > LIMIT:
        raise InvalidMarkings
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "original.pdf").write_bytes(data)
        try:
            run_pdf_child(root, str(places), waybill.encode("ascii"))
            files = [root / f"{i + 1}.pdf" for i in range(places)]
            if (
                any(p.is_symlink() or not p.is_file() or p.stat().st_size > 4 << 20 for p in files)
                or sum(p.stat().st_size for p in files) > 24 << 20
            ):
                raise InvalidMarkings
            pages = [p.read_bytes() for p in files]
            if len(set(pages)) == places and all(p.startswith(b"%PDF-") for p in pages):
                return pages
        except OSError:
            pass
    raise InvalidMarkings


async def confirmed(db, user, issue_id, lock=False):
    if lock:
        await take_write_lock(db, StockIssue.__table__, issue_id)
        note, row = await np_booking.locked(db, issue_id)
    else:
        note, row = await db.get(StockIssue, issue_id), await db.get(NpBooking, issue_id)
    if (
        not row
        or not note
        or row.owner != user.account_identity
        or not row.waybill
        or row.waybill != key(note.waybill, "np")
        or not row.carrier_ref
    ):
        raise HTTPException(404, "Confirmed booking required.")
    return row


def current(row):
    return select(ParcelDocument).where(
        ParcelDocument.issue_id == row.issue_id,
        ParcelDocument.kind == KIND,
        ParcelDocument.waybill == row.waybill,
        ParcelDocument.invalidated_at.is_(None),
    )


async def saved(db, row):
    items = (await db.scalars(current(row).order_by(ParcelDocument.place))).all()
    if items and [i.place for i in items] != list(range(row.places + 1)):
        raise np_booking.conflict()
    return [{"id": i.id, "place": i.place, "version": i.version} for i in items]


async def obtain(db, user, issue_id, operation):
    row = await confirmed(db, user, issue_id)
    if row.operation != str(operation):
        raise np_booking.conflict()
    docs = await saved(db, row)
    if docs:
        return docs
    if row.places > 50:
        raise HTTPException(422, "At most 50 marking pages at a time.")
    snapshot = (row.operation, row.carrier_ref, row.waybill, row.places)
    secret = await np_booking.key_for(db, row.owner)
    await db.commit()
    try:
        original = await asyncio.to_thread(fetch, secret, row.carrier_ref)
        pages = await label_gate.draw(split, original, row.places, row.waybill)
    except np.Unavailable:
        raise HTTPException(503, "Nova Poshta did not return the markings. Try again in a minute.") from None
    except InvalidMarkings:
        raise HTTPException(502, "The marking set could not be verified. No pages saved.") from None
    row = await confirmed(db, user, issue_id, True)
    if snapshot != (row.operation, row.carrier_ref, row.waybill, row.places):
        raise np_booking.conflict()
    docs = await saved(db, row)
    if docs:
        return docs
    last = await db.scalar(
        select(func.max(ParcelDocument.version)).where(ParcelDocument.issue_id == issue_id, ParcelDocument.kind == KIND)
    )
    for place, content in enumerate([original, *pages]):
        db.add(
            ParcelDocument(
                issue_id=issue_id, kind=KIND, place=place, version=(last or 0) + 1, waybill=row.waybill, content=content
            )
        )
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise np_booking.conflict() from None
    return await saved(db, row)
