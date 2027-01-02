import io
from uuid import uuid4

import pytest
from reportlab.pdfgen import canvas

from backend.app.models.stock_issue import NpBooking, StockIssue
from backend.app.services import nova_poshta as np, np_markings as labels

WAYBILL = "20450000000001"


def batch(numbers, *, width=286.3, total=None, waybill=WAYBILL, cells=True):
    """Synthetic 100 mm form with the two stacked place cells and repeated Code 128."""
    from reportlab.graphics.barcode.code128 import Code128

    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=(width, 287.7))
    for n in numbers:
        if n:
            code = waybill if n == 1 else f"{waybill}{n - 1:04d}"
            for y in (25, 235):
                Code128(code, barHeight=24, barWidth=1.2).drawOn(pdf, 15, y)
            if cells:
                pdf.drawCentredString(166, 125, str(n))
                pdf.drawCentredString(166, 108, str(total or len(numbers)))
            pdf.drawString(45, 10, " ".join(code[i : i + 4] for i in range(0, len(code), 4)))
        pdf.showPage()
    pdf.save()
    return buf.getvalue()


@pytest.mark.parametrize(
    "pdf",
    [
        batch([1]),
        batch([1, 1]),
        batch([2, 1]),
        batch([1, None]),
        batch([1, 2], width=600),
        batch([1, 2], total=3),
        batch([1, 2], waybill="20450000000002"),
        batch([1, 2], cells=False),
    ],
)
def test_refuse_the_entire_set(pdf):
    with pytest.raises(labels.InvalidMarkings):
        labels.split(pdf, 2, WAYBILL)


@pytest.mark.parametrize("cells", [True, False])
def test_a_single_place_has_no_order_to_prove(cells):
    """Its page is known by the number under the code, whatever the two place cells hold."""
    assert len(labels.split(batch([1], cells=cells), 1, WAYBILL)) == 1
    with pytest.raises(labels.InvalidMarkings):
        labels.split(batch([1], cells=cells, waybill="20450000000002"), 1, WAYBILL)


def test_the_largest_set_fits_the_limits_of_its_child():
    assert len(labels.split(batch(range(1, 51)), 50, WAYBILL)) == 50


def test_job_is_attached_before_pdf_is_read(monkeypatch):
    def unavailable(pid, *, job_memory_limit):
        assert pid > 0 and job_memory_limit == 768 << 20
        raise labels.WorkerContainmentError

    monkeypatch.setattr(labels.WorkerContainment, "attach", unavailable)
    with pytest.raises(labels.InvalidMarkings):
        labels.split(batch([1]), 1, WAYBILL)


@pytest.mark.parametrize(("status", "error"), [(429, np.Unavailable), (200, labels.InvalidMarkings)])
def test_carrier_failure_and_bad_pdf_are_different(monkeypatch, status, error):
    from unittest.mock import Mock

    connection = Mock()
    response = connection.getresponse.return_value
    response.status = status
    response.getheader.return_value = "application/pdf"
    response.read.return_value = b"not a PDF"
    monkeypatch.setattr(np, "_key", lambda _: "a" * 32)
    monkeypatch.setattr(labels.http.client, "HTTPSConnection", lambda *args, **kwargs: connection)
    with pytest.raises(error):
        labels.fetch(None, str(uuid4()))
    connection.request.assert_called_once()
    connection.close.assert_called_once()


@pytest.fixture
async def booking(db_session):
    from sqlalchemy import select

    from backend.app.models.user import User

    actor = await db_session.scalar(select(User).where(User.username == "test_admin"))
    issue = StockIssue(units=10, waybill="2045 0000 0000 01")
    db_session.add(issue)
    await db_session.flush()
    row = NpBooking(
        issue_id=issue.id,
        operation=str(uuid4()),
        owner=actor.account_identity,
        places=3,
        waybill=WAYBILL,
        carrier_ref=str(uuid4()),
        request_data={},
    )
    db_session.add(row)
    await db_session.commit()
    return row, f"/api/v1/nova-poshta/issues/{issue.id}/markings"


@pytest.mark.asyncio
async def test_private_offline_per_place(committing_client, db_session, monkeypatch, booking):
    row, url = booking
    calls = []
    original = batch([1, 2, 3])

    def fake(key, ref):
        calls.append(ref)
        return original

    monkeypatch.setattr(labels, "fetch", fake)
    assert (await committing_client.post(url + "?operation=" + str(uuid4()))).status_code == 409
    for _ in range(2):
        result = await committing_client.post(url + "?operation=" + row.operation)
        assert result.status_code == 200, result.text
        assert [p["place"] for p in result.json()] == list(range(4))
    assert calls == [row.carrier_ref]
    assert (await committing_client.get(url + "/0.pdf")).content == original
    assert (await committing_client.get(url + "/6.pdf")).status_code == 404
    pages = [(await committing_client.get(url + f"/{i}.pdf")).content for i in range(1, 4)]
    assert len(set(pages)) == 3 and all(b.startswith(b"%PDF") for b in pages)

    issue = await db_session.get(StockIssue, row.issue_id)
    issue.waybill = "20450000000002"
    await db_session.commit()
    assert (await committing_client.get(url)).status_code == 404
    assert (await committing_client.get(url + "/1.pdf")).status_code == 404
    assert (await committing_client.post(url + "?operation=" + row.operation)).status_code == 404
    assert calls == [row.carrier_ref]


@pytest.mark.asyncio
async def test_another_shipper_cannot_obtain_or_read_markings(committing_client, db_session, booking):
    row, url = booking
    row.owner = str(uuid4())
    await db_session.commit()
    assert (await committing_client.get(url)).status_code == 404
    assert (await committing_client.get(url + "/0.pdf")).status_code == 404
    assert (await committing_client.post(url + "?operation=" + row.operation)).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [502, 503])
async def test_refusals_leave_no_pages(committing_client, monkeypatch, booking, status):
    row, url = booking

    def fetch(secret, ref):
        if status == 503:
            raise np.Unavailable("private carrier response")
        return batch([1, 3, 2])

    monkeypatch.setattr(labels, "fetch", fetch)
    response = await committing_client.post(url + "?operation=" + row.operation, headers={"Accept-Language": "en"})
    assert response.status_code == status
    assert "private carrier response" not in response.text
    assert ("Try again in a minute" in response.text) == (status == 503)
    assert (await committing_client.get(url)).json() == []


@pytest.mark.asyncio
async def test_recheck_after_rendering(committing_client, db_session, monkeypatch, booking):
    from sqlalchemy import select

    from backend.app.models.stock_issue import ParcelDocument

    row, url = booking
    monkeypatch.setattr(labels, "fetch", lambda *_: b"%PDF-")

    async def change_number(*args):
        issue = await db_session.get(StockIssue, row.issue_id)
        issue.waybill = "20450000000002"
        await db_session.commit()
        return [b"%PDF-1", b"%PDF-2", b"%PDF-3"]

    monkeypatch.setattr(labels.label_gate, "draw", change_number)
    assert (await committing_client.post(url + "?operation=" + row.operation)).status_code == 404
    assert not await db_session.scalar(select(ParcelDocument.id).where(ParcelDocument.issue_id == row.issue_id))


@pytest.mark.asyncio
async def test_personal_print_profiles(committing_client):
    path = "/api/v1/nova-poshta/profiles"
    assert (await committing_client.get(path)).json() == {"profiles": [], "configured": False}
    profile = {"name": "desk", "rules": [{"kind": "drukarmy", "copies": 2}]}
    result = await committing_client.put(path, json={"profiles": [profile, {"name": "off", "rules": []}]})
    assert result.status_code == 200
    assert result.json() == (await committing_client.get(path)).json()
    assert result.json()["profiles"][1]["rules"] == []
    assert (await committing_client.put(path, json={"profiles": [profile, profile]})).status_code == 422


@pytest.mark.asyncio
async def test_select_place_from_original(committing_client, booking, monkeypatch):
    import pypdfium2 as pdfium

    row, path = booking
    sheet = path.removesuffix("/markings") + "/sheet.pdf"
    request = {"rule": {"kind": "nova_poshta", "sheet": "A4", "copies": 2}, "waybill": WAYBILL, "place": 2}
    assert (await committing_client.post(sheet, json=request)).status_code == 409
    monkeypatch.setattr(labels, "fetch", lambda *_: batch([1, 2, 3]))
    assert (await committing_client.post(path + "?operation=" + row.operation)).status_code == 200
    assert (await committing_client.post(sheet, json={**request, "waybill": "20450000000002"})).status_code == 409
    assert (await committing_client.post(sheet, json={**request, "place": 4})).status_code == 422
    response = await committing_client.post(sheet, json=request)
    assert response.status_code == 200, response.text[:120] if response.status_code != 200 else ""
    assert "no-store" in response.headers["cache-control"]
    with pdfium.PdfDocument(response.content) as doc:
        assert len(doc) == 1
        page = doc[0]
        # A flattened page has no text. Only the second page of the original may occur here.
        digits = "".join(page.get_textpage().get_text_bounded().split())
        assert digits.count(WAYBILL + "0001") == 2
        assert digits.count(WAYBILL) == 2
    request["rule"]["sheet"] = "101"
    response = await committing_client.post(sheet, json=request)
    assert response.status_code == 200, response.text[:120] if response.status_code != 200 else ""
    with pdfium.PdfDocument(response.content) as doc:
        assert len(doc) == 2


@pytest.mark.parametrize(("page_mm", "fits"), [((101, 101.5), True), ((102, 102), True), ((101, 102.1), False)])
def test_the_label_roll_takes_the_carriers_page_with_its_margin(page_mm, fits):
    """The form is 100 mm on a page of 101 x 101.5: its margin may go over the edge, and nothing is ever scaled."""
    import pypdfium2 as pdfium
    from fastapi import HTTPException
    from reportlab.lib.units import mm

    from backend.app.services.parcel_profiles import Rule, sheet

    w, h = (v * mm for v in page_mm)
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=(w, h))
    pdf.rect((w - 100 * mm) / 2, (h - 100 * mm) / 2, 100 * mm, 100 * mm)
    pdf.save()
    rule = Rule(kind="nova_poshta", sheet="101")
    if not fits:
        with pytest.raises(HTTPException) as refused:
            sheet(rule, buf.getvalue(), [0], 1)
        assert refused.value.status_code == 422 and "larger sheet" in refused.value.detail
        return
    with pdfium.PdfDocument(sheet(rule, buf.getvalue(), [0], 1)) as document:
        page = document[0]
        assert page.get_size() == pytest.approx((101 * mm, 101 * mm), abs=0.01)
        (form,) = page.get_objects(max_depth=1)
        matrix = form.get_matrix()
        assert (matrix.a, matrix.b, matrix.c, matrix.d) == (1, 0, 0, 1)
        # The whole 100 mm form stays on the paper, half a millimetre from each edge.
        assert (matrix.e, matrix.f) == pytest.approx(((101 * mm - w) / 2, (101 * mm - h) / 2), abs=0.001)


@pytest.mark.parametrize("paper", ["101", "A4", "A3"])
def test_original_barcode_survives_at_printer_resolution(paper):
    import pypdfium2 as pdfium
    import zxingcpp
    from reportlab.graphics.barcode.code128 import Code128
    from reportlab.lib.units import mm

    from backend.app.services.parcel_profiles import Rule, sheet

    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=(100 * mm, 100 * mm))
    Code128(WAYBILL, barWidth=0.40 * mm, barHeight=20 * mm).drawOn(pdf, 10 * mm, 40 * mm)
    pdf.save()
    rule = Rule(kind="nova_poshta", sheet=paper, grid=False)
    rendered = sheet(rule, buf.getvalue(), [0], 1)
    with pdfium.PdfDocument(rendered) as document:
        page = document[0]
        width, height = page.get_size()
        (form,) = page.get_objects(max_depth=1)
        matrix = form.get_matrix()
        assert (matrix.a, matrix.b, matrix.c, matrix.d) == (1, 0, 0, 1)
        assert (matrix.e, matrix.f) == pytest.approx(((width - 100 * mm) / 2, (height - 100 * mm) / 2), abs=0.001)
        for dpi in (203, 300):
            bitmap = page.render(scale=dpi / 72, grayscale=True)
            try:
                assert [code.text for code in zxingcpp.read_barcodes(bitmap.to_pil())] == [WAYBILL]
            finally:
                bitmap.close()
