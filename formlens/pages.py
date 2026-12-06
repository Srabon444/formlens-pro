import io

import pypdfium2 as pdfium
from PIL import Image, ImageOps

MAX_PIXELS = 25_000_000
MAX_SIDE = 2000
MAX_PDF_POINTS = 2000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS

SIGNATURES = {
    b"%PDF-": "application/pdf",
    b"\x89PNG\r\n\x1a\n": "image/png",
    b"\xff\xd8\xff": "image/jpeg",
}


class Unreadable(ValueError):
    pass


def sniff(head: bytes) -> str | None:
    return next((mime for sig, mime in SIGNATURES.items() if head.startswith(sig)), None)


def to_png(image: Image.Image) -> bytes:
    image = ImageOps.exif_transpose(image)
    if image.mode != "RGB":
        rgba = image.convert("RGBA")
        image = Image.new("RGB", rgba.size, "white")
        image.paste(rgba, mask=rgba.getchannel("A"))
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return out.getvalue()


def image_pages(data: bytes) -> list[bytes]:
    try:
        image = Image.open(io.BytesIO(data))
        width, height = image.size
        if width * height > MAX_PIXELS:
            raise Unreadable("Image is too large")
        if getattr(image, "n_frames", 1) > 1 and image.format != "MPO":
            raise Unreadable("Animated or multi-frame images are not accepted")
        image.load()
    except (OSError, Image.DecompressionBombError) as exc:
        raise Unreadable(f"Image could not be read: {type(exc).__name__}") from exc
    return [to_png(image)]


def pdf_pages(data: bytes, max_pages: int) -> list[bytes]:
    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise Unreadable("PDF could not be read") from exc
    try:
        if len(pdf) == 0:
            raise Unreadable("PDF has no pages")
        if len(pdf) > max_pages:
            raise Unreadable(f"PDF has {len(pdf)} pages; at most {max_pages} are accepted")
        pngs = []
        for page in pdf:
            width, height = page.get_size()
            if max(width, height) > MAX_PDF_POINTS:
                raise Unreadable("PDF page is too large")
            scale = min(150 / 72, MAX_SIDE / max(width, height))
            pngs.append(to_png(page.render(scale=scale).to_pil()))
        return pngs
    finally:
        pdf.close()


def render(data: bytes, max_pages: int) -> list[bytes]:
    mime = sniff(data[:8])
    if mime == "application/pdf":
        return pdf_pages(data, max_pages)
    if mime:
        return image_pages(data)
    raise Unreadable("Only PDF, PNG and JPEG files are accepted")
