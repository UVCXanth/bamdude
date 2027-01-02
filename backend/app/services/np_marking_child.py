"""Single-use PDFium child for a bounded batch fetched from the carrier. No credentials or forms."""

import io
import os
import sys
from pathlib import Path


def check_place(page, number: int, places: int, waybill: str) -> None:
    """The 100×100 form prints the place over the total, with the Code 128 digits below."""
    text = page.get_textpage()
    try:
        # PDF points from the bottom left. Restrict the read to the two cells, not digits in the address.
        place = text.get_text_bounded(151, 122, 183, 140).strip()
        total = text.get_text_bounded(151, 104, 183, 121).strip()
        if (place, total) != (str(number), str(places)):
            raise ValueError
        # The first label carries the waybill. Subsequent labels append 0001, 0002, ...
        expected = waybill if number == 1 else f"{waybill}{number - 1:04d}"
        if not any("".join(line.split()) == expected for line in text.get_text_bounded().splitlines()):
            raise ValueError
    finally:
        text.close()


def split(places: int, waybill: str) -> None:
    if sys.platform == "linux":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))
        resource.setrlimit(resource.RLIMIT_CPU, (12, 12))
        resource.setrlimit(resource.RLIMIT_FSIZE, (4 << 20, 4 << 20))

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
                bitmap = page.render(scale=300 / 72, draw_annots=False)
                try:
                    picture = bitmap.to_pil().convert("RGB")
                    if picture.convert("L").getextrema()[0] > 150:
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


if __name__ == "__main__":
    number = sys.stdin.buffer.read(15)
    if len(number) != 14 or not number.isdigit():
        raise ValueError
    split(int(sys.argv[1]), number.decode("ascii"))
