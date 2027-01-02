"""Single-use PDFium child for a bounded batch fetched from the carrier. No credentials or forms."""

import io
import json
import os
import sys
from pathlib import Path


def check_place(page, number: int, places: int, waybill: str) -> None:
    """The 100×100 form prints the place over the total, with the Code 128 digits below.

    The two cells prove the order of the pages. One place has no order, so its page is not refused over them: only
    a form of three places has been seen, and nobody knows yet what the cells of a single one hold."""
    text = page.get_textpage()
    try:
        # PDF points from the bottom left. Restrict the read to the two cells, not digits in the address.
        place = text.get_text_bounded(151, 122, 183, 140).strip()
        total = text.get_text_bounded(151, 104, 183, 121).strip()
        if places > 1 and (place, total) != (str(number), str(places)):
            raise ValueError
        # The first label carries the waybill. Subsequent labels append 0001, 0002, ...
        expected = waybill if number == 1 else f"{waybill}{number - 1:04d}"
        if not any("".join(line.split()) == expected for line in text.get_text_bounded().splitlines()):
            raise ValueError
    finally:
        text.close()


def limits(*, sheet: bool) -> None:
    if sys.platform == "linux":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))
        resource.setrlimit(resource.RLIMIT_CPU, (12, 12))
        maximum = (24 if sheet else 4) << 20
        resource.setrlimit(resource.RLIMIT_FSIZE, (maximum, maximum))


def split(places: int, waybill: str) -> None:

    import pypdfium2 as pdfium
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    if not 1 <= places <= 50 or os.stat("original.pdf").st_size > 12 << 20:
        raise ValueError
    document = pdfium.PdfDocument("original.pdf")
    try:
        if len(document) != places:
            raise ValueError
        total = 0
        for i in range(places):
            page = document[i]
            try:
                size = page.get_size()
                if not all(95 <= v * 25.4 / 72 <= 105 for v in size):
                    raise ValueError
                check_place(page, i + 1, places, waybill)
                # Gray, as the label is: in colour a page took three times the processor time, and fifty of them
                # ran into the limit above.
                bitmap = page.render(scale=300 / 72, draw_annots=False, grayscale=True)
                try:
                    picture = bitmap.to_pil().convert("L")
                    if picture.getextrema()[0] > 150:
                        raise ValueError
                    buf = io.BytesIO()
                    pdf = canvas.Canvas(buf, pagesize=size, invariant=1)
                    pdf.drawImage(ImageReader(picture), 0, 0, *size)
                    pdf.save()
                    total += buf.tell()
                    if total > 24 << 20:
                        raise ValueError
                    Path(f"{i + 1}.pdf").write_bytes(buf.getvalue())
                finally:
                    bitmap.close()
            finally:
                page.close()
    finally:
        document.close()


def compose(width, height, slack, grid, indices, source_pages, dpi=None):
    """Place PDF pages as form XObjects. All coordinates are PDF points, with translation only.

    ``slack``: how much larger than the paper a label may be. It stays centred, so the paper's edge cuts half of it
    off each side."""
    import pypdfium2 as pdfium

    if not 1 <= len(indices) <= 100 or not 1 <= source_pages <= 50:
        raise ValueError
    with pdfium.PdfDocument("original.pdf") as source, pdfium.PdfDocument.new() as output:
        if len(source) != source_pages or any(i < 0 or i >= len(source) for i in indices):
            raise ValueError
        sizes = {i: source.get_page_size(i) for i in set(indices)}
        cell_w = max(w for w, _ in sizes.values())
        cell_h = max(h for _, h in sizes.values())
        # Plus PDF decimal roundoff (0.001 pt is less than 0.0004 mm).
        if cell_w > width + slack + 0.001 or cell_h > height + slack + 0.001:
            sys.exit(2)
        if min(min(size) for size in sizes.values()) < 1:
            raise ValueError
        # Side by side nothing may overlap, so no slack here.
        cols = max(1, int((width + 0.001) / cell_w)) if grid else 1
        rows = max(1, int((height + 0.001) / cell_h)) if grid else 1
        forms = {i: source.page_as_xobject(i, output) for i in sizes}
        try:
            for start in range(0, len(indices), rows * cols):
                page = output.new_page(width, height)
                try:
                    for slot, i in enumerate(indices[start : start + rows * cols]):
                        w, h = sizes[i]
                        x = (slot % cols + 0.5) * width / cols - w / 2
                        y = height - (slot // cols + 0.5) * height / rows - h / 2
                        obj = forms[i].as_pageobject()
                        obj.set_matrix(pdfium.PdfMatrix().translate(x, y))
                        page.insert_obj(obj)
                    page.gen_content()
                finally:
                    page.close()
            if dpi is None:
                output.save("sheet.pdf")
            else:
                # The Windows driver takes portrait PNGs. Rotate landscape sheets by
                # a quarter turn at render time, without a second sampling pass.
                if dpi not in (203, 300):
                    raise ValueError
                total = 0
                for i in range(len(output)):
                    page = output[i]
                    try:
                        bitmap = page.render(
                            scale=dpi / 72, rotation=90 if width > height else 0, grayscale=True, draw_annots=False
                        )
                        try:
                            path = Path(f"{i}.png")
                            bitmap.to_pil().save(path, format="PNG")
                            size = path.stat().st_size
                            total += size
                            if size > 8 << 20 or total > 24 << 20:
                                raise ValueError
                        finally:
                            bitmap.close()
                    finally:
                        page.close()
        finally:
            for form in forms.values():
                form.close()


if __name__ == "__main__":
    sheet = sys.argv[1] == "sheet"
    limits(sheet=sheet)
    if sheet:
        compose(**json.loads(sys.stdin.buffer.read(2048)))
    else:
        number = sys.stdin.buffer.read(15)
        if len(number) != 14 or not number.isdigit():
            raise ValueError
        split(int(sys.argv[1]), number.decode("ascii"))
