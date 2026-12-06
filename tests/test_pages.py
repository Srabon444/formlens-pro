import io

import pytest
from PIL import Image

from formlens import pages

from .conftest import png_bytes


def pdf_bytes(count: int, size=(300, 400)) -> bytes:
    out = io.BytesIO()
    images = [Image.new("RGB", size, "white") for _ in range(count)]
    images[0].save(out, "PDF", save_all=True, append_images=images[1:])
    return out.getvalue()


def test_sniff():
    assert pages.sniff(b"%PDF-1.7") == "application/pdf"
    assert pages.sniff(png_bytes()[:8]) == "image/png"
    assert pages.sniff(b"\xff\xd8\xff\xe0abcd") == "image/jpeg"
    assert pages.sniff(b"<html>..") is None
    assert pages.sniff(b"GIF89a..") is None


def test_png_and_pdf_render():
    assert len(pages.render(png_bytes(), 2)) == 1
    rendered = pages.render(pdf_bytes(2), 2)
    assert len(rendered) == 2
    assert all(p.startswith(b"\x89PNG") for p in rendered)


def test_pdf_page_cap():
    with pytest.raises(pages.Unreadable, match="at most 2"):
        pages.render(pdf_bytes(3), 2)


def test_pixel_bomb_refused():
    with pytest.raises(pages.Unreadable):
        pages.render(png_bytes(size=(6000, 5000)), 2)


def test_garbage_refused():
    with pytest.raises(pages.Unreadable):
        pages.render(b"%PDF-1.7 not really a pdf", 2)
    with pytest.raises(pages.Unreadable):
        pages.render(b"\x89PNG\r\n\x1a\n" + b"junk", 2)


def test_exif_rotation_applied_and_alpha_flattened():
    image = Image.new("RGB", (40, 20), "white")
    exif = image.getexif()
    exif[0x0112] = 6
    out = io.BytesIO()
    image.save(out, "JPEG", exif=exif)
    rotated = Image.open(io.BytesIO(pages.render(out.getvalue(), 1)[0]))
    assert rotated.size == (20, 40)
    rgba = io.BytesIO()
    Image.new("RGBA", (10, 10), (0, 0, 0, 0)).save(rgba, "PNG")
    flat = Image.open(io.BytesIO(pages.render(rgba.getvalue(), 1)[0]))
    assert flat.mode == "RGB" and flat.getpixel((5, 5)) == (255, 255, 255)


def test_phone_camera_mpo_uses_the_first_frame():
    out = io.BytesIO()
    left, right = Image.new("RGB", (300, 200), "white"), Image.new("RGB", (300, 200), "black")
    left.save(out, "MPO", save_all=True, append_images=[right])
    assert Image.open(io.BytesIO(out.getvalue())).format == "MPO"
    [png] = pages.render(out.getvalue(), 4)
    assert Image.open(io.BytesIO(png)).getpixel((5, 5)) == (255, 255, 255)
