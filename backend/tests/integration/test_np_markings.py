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
