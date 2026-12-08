import hashlib
import io

import PIL.Image
from warcio.statusandheaders import StatusAndHeaders
from warcio.warcwriter import WARCWriter
from zimscraperlib.rewriting.url_rewriting import REPLAY_MARKER
from zimscraperlib.zim import Archive

from warc2zim import images, items
from warc2zim.images import webp_for
from warc2zim.main import main

PAGE_URL = "https://example.com/"
PICTURE_URL = "https://example.com/picture.png"


def picture(fmt: str) -> bytes:
    image = PIL.Image.new("RGB", (128, 128))
    image.putdata(
        [
            tuple(hashlib.sha256(str(index).encode()).digest()[:3])
            for index in range(128 * 128)
        ]
    )
    buffer = io.BytesIO()
    image.save(buffer, format=fmt)
    return buffer.getvalue()


def animated_picture() -> bytes:
    first = PIL.Image.new("RGB", (8, 8), "red")
    second = PIL.Image.new("RGB", (8, 8), "blue")
    buffer = io.BytesIO()
    first.save(buffer, format="PNG", save_all=True, append_images=[second])
    return buffer.getvalue()


def write_warc(path, records):
    with path.open("wb") as output:
        writer = WARCWriter(output, gzip=True)
        for url, content, mimetype in records:
            writer.write_record(
                writer.create_warc_record(
                    url,
                    "response",
                    http_headers=StatusAndHeaders(
                        "HTTP/1.1 200 OK",
                        [
                            ("Content-Type", mimetype),
                            ("Content-Length", str(len(content))),
                        ],
                    ),
                    payload=io.BytesIO(content),
                )
            )


def convert(tmp_path, *args):
    warc_path = tmp_path / "picture.warc"
    write_warc(
        warc_path,
        [
            (
                PAGE_URL,
                b"<html><head><title>Pictures</title></head></html>",
                "text/html",
            ),
            (PICTURE_URL, picture("PNG"), "image/png"),
        ],
    )
    zim_file = "picture.zim"
    exit_code = main(
        [
            str(warc_path),
            "-u",
            PAGE_URL,
            "--name",
            "picture",
            "--output",
            str(tmp_path),
            "--zim-file",
            zim_file,
            *args,
        ]
    )
    assert exit_code in (None, 0)
    return Archive(tmp_path / zim_file).get_entry_by_path(
        REPLAY_MARKER + "example.com/picture.png"
    )


def test_picture_is_kept_by_default(tmp_path):
    item = convert(tmp_path).get_item()
    assert item.mimetype == "image/png"
    assert bytes(item.content) == picture("PNG")


def test_picture_is_converted_to_webp(tmp_path):
    item = convert(tmp_path, "--optimize-images").get_item()
    assert item.mimetype == "image/webp"
    assert bytes(item.content)[:4] == b"RIFF"


def test_picture_is_kept_when_its_webp_is_not_smaller(tmp_path, monkeypatch):
    monkeypatch.setattr(items, "webp_for", lambda *_args: None)
    item = convert(tmp_path, "--optimize-images").get_item()
    assert item.mimetype == "image/png"


def test_text_content_is_not_converted():
    assert webp_for("<html></html>", 60) is None


def test_empty_content_is_not_converted():
    assert webp_for(b"", 60) is None


def test_unreadable_picture_is_not_converted():
    assert webp_for(b"not a picture", 60) is None


def test_animated_picture_is_not_converted():
    assert webp_for(animated_picture(), 60) is None


def test_unconvertible_picture_is_not_converted(monkeypatch):
    def broken(*_args):
        raise ValueError("boom")

    monkeypatch.setattr(images, "optimize_webp", broken)
    assert webp_for(picture("PNG"), 60) is None


def test_empty_webp_is_not_kept(monkeypatch):
    def empty(*_args):
        return None

    monkeypatch.setattr(images, "optimize_webp", empty)
    assert webp_for(picture("PNG"), 60) is None


def test_bigger_webp_is_not_kept(monkeypatch):
    def bigger(*args):
        args[1].write(b"x" * 100_000)

    monkeypatch.setattr(images, "optimize_webp", bigger)
    assert webp_for(picture("PNG"), 60) is None
