"""Offline checks for ordered page intake and real PDF extraction."""

from base64 import b64encode
from io import BytesIO
from pathlib import Path
import shutil
import tempfile
import unittest
from zipfile import ZipFile

from PIL import Image
from orchpact_picturebook_media.pages import extract_book


def payload(raw, media):
    return {"media_type": media, "data": b64encode(raw).decode("ascii")}


def picture(color):
    data = BytesIO()
    Image.new("RGB", (48, 32), color).save(data, format="PNG")
    return data.getvalue()


def pdf():
    # A real two-page PDF with embedded, selectable text; no fixture assets on disk.
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 2 >>"]
    for contents_id, label in ((4, "First page"), (6, "Second page")):
        page = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 140] "
                f"/Contents {contents_id} 0 R /Resources << /Font << /F1 7 0 R >> >> >>")
        stream = f"BT /F1 16 Tf 20 60 Td ({label}) Tj ET".encode()
        objects.extend((page.encode(), f"<< /Length {len(stream)} >>\nstream\n".encode()
                        + stream + b"\nendstream"))
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 8\n0000000000 65535 f \n".encode())
    for offset in offsets:
        data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size 8 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(data)


class BookPages(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def test_screenshot_order_and_zip_numeric_order(self):
        images = [picture("red"), picture("blue")]
        archive = BytesIO()
        with ZipFile(archive, "w") as out:
            out.writestr("10.png", images[1])
            out.writestr("2.png", images[0])
        for files in ([payload(image, "image/png") for image in images],
                      [payload(archive.getvalue(), "application/zip")]):
            pages = extract_book(files, self.directory, read_text=False)
            self.assertEqual(len(pages), 2)
            with Image.open(pages[0].image) as first, Image.open(pages[1].image) as second:
                self.assertGreater(first.getpixel((10, 10))[0], 250)
                self.assertGreater(second.getpixel((10, 10))[2], 250)

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("pdfinfo", "pdftoppm", "pdftotext")),
                         "Poppler utilities unavailable")
    def test_embedded_pdf_text_aligned_with_raster_pages(self):
        pages = extract_book([payload(pdf(), "application/pdf")], self.directory)
        self.assertEqual([page.text for page in pages], ["First page", "Second page"])
        self.assertNotEqual(pages[0].image.read_bytes(), pages[1].image.read_bytes())

    def test_reject_misdeclared_image_and_mixed_sources(self):
        fake = payload(picture("red"), "image/jpeg")
        with self.assertRaisesRegex(ValueError, "实际格式"):
            extract_book([fake], self.directory, read_text=False)
        with self.assertRaisesRegex(ValueError, "单独上传"):
            extract_book([payload(pdf(), "application/pdf"), fake], self.directory, read_text=False)

    def test_reject_excess_archive_pages_before_decoding(self):
        archive = BytesIO()
        with ZipFile(archive, "w") as out:
            for index in range(33):
                out.writestr(f"{index}.png", b"invalid")
        with self.assertRaisesRegex(ValueError, "32 页"):
            extract_book([payload(archive.getvalue(), "application/zip")], self.directory)
