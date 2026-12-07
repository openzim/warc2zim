#!/usr/bin/env python
# vim: ai ts=4 sts=4 et sw=4 nu

"""warc2zim's item classes

This module contains the differents Item we may want to add to a Zim archive.
"""

from pathlib import Path

from jinja2.environment import Template
from libzim.writer import Hint  # pyright: ignore[reportMissingModuleSource]
from warcio.recordloader import ArcWarcRecord
from zimscraperlib.rewriting.url_rewriting import ZimPath
from zimscraperlib.types import get_mime_for_name
from zimscraperlib.zim.indexing import get_pdf_title
from zimscraperlib.zim.items import StaticItem

from warc2zim.constants import logger
from warc2zim.images import CONVERTIBLE_IMAGE_MIMETYPES, WEBP_MIMETYPE, webp_for
from warc2zim.rewriting import Rewriter
from warc2zim.utils import remove_unicode_surrogates


class WARCPayloadItem(StaticItem):
    """WARCPayloadItem used to store the WARC payload
    Usually stored under A namespace
    """

    def __init__(
        self,
        path: ZimPath,
        record: ArcWarcRecord,
        *,
        pre_head_template: Template,
        post_head_template: Template,
        existing_zim_paths: set[ZimPath],
        missing_zim_paths: set[ZimPath] | None,
        js_modules: set[ZimPath],
        charsets_to_try: list[str],
        content_header_bytes_length: int,
        ignore_content_header_charsets: bool,
        ignore_http_header_charsets: bool,
    ):
        super().__init__()

        self.path = path.value
        rewriter = Rewriter(
            path,
            record,
            existing_zim_paths=existing_zim_paths,
            missing_zim_paths=missing_zim_paths,
            js_modules=js_modules,
            charsets_to_try=charsets_to_try,
            content_header_bytes_length=content_header_bytes_length,
            ignore_content_header_charsets=ignore_content_header_charsets,
            ignore_http_header_charsets=ignore_http_header_charsets,
        )
        self.mimetype = rewriter.mimetype
        self.title, self.content = rewriter.rewrite(
            pre_head_template, post_head_template
        )

        if rewriter.rewrite_mode == "html":
            # XHTML is serialized as HTML, so serve it as text/html
            self.mimetype = "text/html"

        if not self.title and self.mimetype.startswith("application/pdf"):
            self.title = self._get_pdf_title()

        # ZIM content must be valid UTF-8 ; some upstream content might hold
        # surrogate code points which libzim refuses to encode
        if isinstance(self.title, str):
            self.title = remove_unicode_surrogates(self.title)
        if isinstance(self.content, str):
            self.content = remove_unicode_surrogates(self.content)

    def convert_to_webp(self, quality: int) -> None:
        """Replace the picture by its WebP encoding when it is smaller"""
        if self.mimetype not in CONVERTIBLE_IMAGE_MIMETYPES:
            return
        converted = webp_for(self.content, quality)
        if converted is None:
            return
        self.content = converted
        self.mimetype = WEBP_MIMETYPE

    def _get_pdf_title(self) -> str:
        """Extract a title from the PDF own metadata (title/author/subject)"""
        try:
            return get_pdf_title(content=self.content)
        except Exception as exc:
            logger.warning(
                f"Failed to extract PDF metadata title for {self.path}: {exc}"
            )
            return ""

    def get_hints(self):
        # Only mark items with an actual title as FRONT_ARTICLE. libzim indexes
        # FRONT_ARTICLE entries by title, and falls back to the entry's path when
        # its title is empty ; since a path can be arbitrarily long/unstructured
        # (e.g. third-party tracker or widget URLs with huge query strings), this
        # can make libzim's title indexing fail and abort the whole ZIM creation.
        is_front = bool(self.get_title()) and (
            self.mimetype.startswith("text/html")
            or self.mimetype.startswith("application/pdf")
        )
        return {Hint.FRONT_ARTICLE: is_front}


class StaticArticle(StaticItem):
    """A file to store in _zim_static folder, based on exisiting file.

    Meant to be used for unknown mimetype which will be guessed
    """

    def __init__(self, filename: Path, main_path: str, **kwargs):
        super().__init__(auto_index=False, **kwargs)
        self.filename = filename
        self.main_path = main_path

        self.mime = get_mime_for_name(filename)
        self.mime = self.mime or "application/octet-stream"

        self.content = filename.read_text("utf-8")

    def get_path(self):
        return "_zim_static/" + self.filename.name

    def get_mimetype(self):
        return self.mime

    def get_hints(self):
        return {Hint.FRONT_ARTICLE: False}


class StaticFile(StaticItem):
    """A file to store in _zim_static folder, based on known content and mimetype"""

    def __init__(self, content: str | bytes, filename: str, mimetype: str):
        super().__init__(auto_index=False)
        self.filename = filename
        self.mime = mimetype
        self.content = content

    def get_path(self):
        return "_zim_static/" + self.filename

    def get_mimetype(self):
        return self.mime

    def get_hints(self):
        return {Hint.FRONT_ARTICLE: False}
