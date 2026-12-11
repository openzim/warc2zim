#!/usr/bin/env python
# vim: ai ts=4 sts=4 et sw=4 nu

"""warc2zim conversion utility

This utility provides a conversion from WARC records to ZIM files.
WARC record are directly stored in a zim file as:
- Response WARC record as item "normalized" <url>
- Revisit record as an independent item too, at its own "normalized" <url>,
  with its payload resolved from the record it refers to

If the WARC contains multiple entries for the same URL, only the first entry is added,
and later entries are ignored. A warning is printed as well.
"""

import datetime as dt
import importlib.resources
import io
import json
import logging
import mimetypes
import pathlib
import re
import sys
import tempfile
import time
from collections.abc import Generator
from http import HTTPStatus
from pathlib import Path
from typing import NamedTuple, cast
from urllib.parse import urljoin, urlsplit, urlunsplit
from uuid import uuid4

import PIL.Image
import requests

# from zimscraperlib import getLogger
from bs4 import BeautifulSoup
from jinja2 import Environment, PackageLoader
from warcio import ArchiveIterator
from warcio.recordloader import ArcWarcRecord
from zimscraperlib.constants import (
    RECOMMENDED_MAX_TITLE_LENGTH,
)
from zimscraperlib.download import stream_file
from zimscraperlib.image.conversion import convert_image, convert_svg2png
from zimscraperlib.image.optimization import optimize_png
from zimscraperlib.image.probing import format_for
from zimscraperlib.image.transformation import resize_image
from zimscraperlib.rewriting.url_rewriting import ArticleUrlRewriter, HttpUrl, ZimPath
from zimscraperlib.types import FALLBACK_MIME
from zimscraperlib.zim import metadata
from zimscraperlib.zim.creator import Creator

import warc2zim.utils as warc2zim_utils
from warc2zim.cdxj_indexer import buffering_record_iter, iter_file_or_dir
from warc2zim.constants import (
    DEFAULT_ZIM_EXCLUDE_REGEXES,
    HTML_TYPES,
    logger,
)
from warc2zim.directory_forms import synthesise_redirects
from warc2zim.icon_finder import (
    Icon,
    favicon_from_pages_jsonl,
    get_sorted_icons,
    icons_in_html,
)
from warc2zim.items import StaticArticle, StaticFile, WARCPayloadItem
from warc2zim.language import parse_language
from warc2zim.utils import (
    MAX_ZIM_PATH_BYTES,
    UNKNOWN_ENCODINGS,
    can_process_status_code,
    get_record_content,
    get_record_download_filename,
    get_record_mime_type,
    get_record_url,
    get_status_code,
    get_version,
    is_inline_data_url,
    is_zim_path_too_long,
    parse_title,
    parse_warc_date,
    set_encoding_aliases,
    status_code_is_processable_redirect,
    truncate_dirent_title,
    truncate_url_for_log,
)

# head insert template
HEAD_INSERT_FILE = "head_insert.html"

# Default ZIM metadata tags
DEFAULT_TAGS = ["_ftindex:yes", "_category:other"]

DUPLICATE_EXC_STR = re.compile(
    r"^Impossible to add(.+)"
    r"dirent\'s title to add is(.+)"
    r"existing dirent's title is(.+)",
    re.MULTILINE | re.DOTALL,
)

PY2JS_RULE_RX = re.compile(r"\\(\d)", re.ASCII)

ZIM_ILLUSTRATION_SIZE = 48

PROGRESS_UPDATE_INTERVAL = 5


class AugmentedArcWarcRecord(ArcWarcRecord):
    """An ArcWarcRecord as yielded by iter_warc_records: carries file location
    fields set by buffering_record_iter and iter_warc_records themselves."""

    file_name: str
    file_offset: int
    file_length: int


class ResponseLocation(NamedTuple):
    file_name: str
    offset: int
    length: int


class UnprocessableWarcError(Exception):
    """Exception raised when it is not possible to process WARC file(s) received"""

    ...


class Converter:
    def __init__(self, args):
        if args.verbose:
            # set log level in all configured handlers
            for handler in logger.handlers:
                handler.setLevel(logging.DEBUG)

        main_url: str | None = str(args.url) if args.url else None
        # ensure trailing slash is added if missing
        if main_url:
            parts = urlsplit(main_url)
            if parts.path == "":
                parts = list(parts)
                # set path
                parts[2] = "/"
                main_url = urlunsplit(parts)

        self.name = args.name
        self.title = args.title
        self.favicon_urls: list[HttpUrl] = (
            [HttpUrl(args.favicon)] if args.favicon else []
        )
        self.favicon_paths: dict[ZimPath, HttpUrl] = {}
        self.favicon_contents: dict[HttpUrl, bytes | None] = {}
        self.language = args.lang
        self.description = args.description
        self.long_description = args.long_description
        self.creator_metadata = args.creator
        self.publisher = args.publisher
        self.tags = {
            tag
            for tag in DEFAULT_TAGS + [tag.strip() for tag in args.tags.split(";")]
            if tag  # ignore empty tag
        }
        self.source: str | None = str(args.source) if args.source else main_url
        self.scraper = "warc2zim " + get_version()
        self.main_path = (
            ArticleUrlRewriter.normalize(HttpUrl(main_url)) if main_url else None
        )

        self.output = Path(args.output)
        self.zim_file = args.zim_file
        set_encoding_aliases(args.encoding_aliases)

        if not self.zim_file:
            self.zim_file = "{name}_{period}.zim".format(
                name=self.name, period="{period}"
            )
        self.zim_file = self.zim_file.format(period=time.strftime("%Y-%m"))
        self.full_filename = self.output / self.zim_file

        if self.full_filename.exists():
            if not args.overwrite:
                logger.error(
                    f"ZIM file already exists: {self.full_filename}. "
                    "Use --overwrite to replace it."
                )
                sys.exit(2)

            logger.warning(
                f"Overwrite enabled: existing file will be replaced: "
                f"{self.full_filename}"
            )

        # ensure output file exists
        if not self.output.is_dir():
            logger.error(
                f"Output directory {self.output} does not exist. Exiting with error "
                "code 1"
            )
            sys.exit(1)

        logger.debug(
            f"Attempting to confirm output is writable in directory {self.output}"
        )

        try:
            # ensure output file is writable
            with tempfile.NamedTemporaryFile(dir=self.output, delete=True) as fh:
                logger.debug(
                    f"Output is writable. Temporary file used for test: {fh.name}"
                )
        except Exception:
            logger.error(
                f"Failed to write to output directory {self.output}. Make sure output "
                "directory is writable. Exiting with error code 1"
            )
            sys.exit(1)

        # ensure ZIM file is creatable with the given name
        try:
            file_path = pathlib.Path(self.full_filename)
            file_path.touch()
            file_path.unlink()
            logger.debug(
                f"Confirming ZIM file can be created using name: {self.zim_file}"
            )
        except Exception:
            logger.error(
                f"Failed to create ZIM file with name: {self.zim_file}. Make sure the "
                "file name is valid."
            )
            raise SystemExit(3)  # noqa: B904

        self.failed_content_path = self.output / args.failed_items
        self.failed_content_path.mkdir(parents=True, exist_ok=True)

        self.inputs = args.inputs

        # sort by filename (not full path) alphabetically to process WARC by crawl time
        # in general (at least when browsertrix crawler is used with zimit, not sure for
        # **pure** warc2zim scenarii)
        self.warc_files = sorted(
            iter_file_or_dir(self.inputs), key=lambda filename: Path(filename).name
        )
        logger.debug(f"{len(self.warc_files)} WARC files found")

        self.main_url = main_url

        self.pages_metadata: Path | None = (
            Path(args.pages_metadata)
            if args.pages_metadata
            else self._find_pages_metadata()
        )
        if self.pages_metadata and not self.pages_metadata.is_file():
            logger.warning(f"Pages metadata {self.pages_metadata} is not a file")
            self.pages_metadata = None
        if self.pages_metadata:
            logger.debug(f"Using pages metadata present at {self.pages_metadata}")

        self.crawler_favicon_url: HttpUrl | None = None

        self.include_domains = args.include_domains
        default_zim_exclude_regexes = (
            []
            if args.ignore_default_zim_exclude_regex
            else [re.compile(regex) for regex in DEFAULT_ZIM_EXCLUDE_REGEXES]
        )
        self.zim_exclude_regexes: list[re.Pattern[str]] = [
            *default_zim_exclude_regexes,
            *(args.zim_exclude_regex or []),
        ]

        self.custom_css = args.custom_css

        self.added_zim_items: set[ZimPath] = set()
        # ZIM paths ever referred to by a revisit, pre-computed in
        # gather_information_from_warc() so the two maps below only grow for
        # paths actually worth resolving later, not for every page
        self.revisit_target_paths: set[ZimPath] = set()
        # location of a response's raw bytes, to re-read and resolve a later
        # revisit's payload on demand, without keeping payloads in memory
        self.response_locations: dict[ZimPath, ResponseLocation] = {}
        # target ZIM path of a revisit, to resolve a revisit-of-revisit chain
        self.revisit_targets: dict[ZimPath, ZimPath] = {}
        # Revisits whose target's response had not been read yet when the revisit
        # itself was processed. Resolved once the record loop is over, when
        # response_locations and revisit_targets are both complete. Bounded by the
        # number of out-of-order revisits, not by the number of responses.
        self.deferred_revisits: list[tuple[ZimPath, ZimPath]] = []
        self.expected_zim_items: set[ZimPath] = set()
        # of those, the ones served as HTML, which is the evidence that lets a
        # slash-less path be recognised as a directory (see directory_forms)
        self.html_zim_items: set[ZimPath] = set()
        self.redirections: dict[ZimPath, ZimPath] = {}
        self.directory_redirect_forms: list[str] = args.directory_redirect_forms
        self.missing_zim_paths: set[ZimPath] | None = set() if args.verbose else None
        self.js_modules: set[ZimPath] = set()
        self.charsets_to_try: list[str] = [
            charset_to_try.strip() for charset_to_try in args.charsets_to_try.split(",")
        ]
        self.content_header_bytes_length: int = int(args.content_header_bytes_length)

        # progress file handling
        self.stats_filename = (
            pathlib.Path(args.progress_file) if args.progress_file else None
        )
        if self.stats_filename and not self.stats_filename.is_absolute():
            self.stats_filename = self.output / self.stats_filename

        self.processed_records = self.total_records = 0
        self.next_stats_update: float = 0.0

        self.scraper_suffix = args.scraper_suffix

        # metadata about WARC files
        self.warc_software = ""
        self.warc_start = None
        self.warc_end = None

        self.continue_on_error = bool(args.continue_on_error)
        self.disable_metadata_checks = bool(args.disable_metadata_checks)
        self.ignore_content_header_charsets = bool(args.ignore_content_header_charsets)
        self.ignore_http_header_charsets = bool(args.ignore_http_header_charsets)
        warc2zim_utils.IGNORE_UNKNOWN_CHARSETS = bool(args.ignore_unknown_charsets)

    def _find_pages_metadata(self) -> Path | None:
        """Find pages.jsonl in supported Browsertrix input layouts."""
        candidates: list[Path] = []
        for input_item in self.inputs:
            input_path = Path(input_item)
            if input_path.is_dir():
                candidates.append(input_path / "pages" / "pages.jsonl")
                candidates.append(input_path / "pages.jsonl")
        for warc_file in self.warc_files:
            warc_dir = Path(warc_file).parent
            if warc_dir.name == "archive":
                candidates.append(warc_dir.parent / "pages" / "pages.jsonl")
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return None

    def update_stats(self, *, force: bool = False):
        """write progress as JSON to self.stats_filename if requested"""
        if not self.stats_filename:
            return
        now = time.monotonic()
        if not force and now < self.next_stats_update:
            return
        self.next_stats_update = now + PROGRESS_UPDATE_INTERVAL
        with open(self.stats_filename, "w") as fh:
            json.dump(
                {"processed": self.processed_records, "total": self.total_records}, fh
            )

    def is_zim_path_excluded(self, zim_path: ZimPath) -> bool:
        """Whether this ZIM path matches one of the configured exclusion regexes.

        The main page is always kept, so a broad custom regex cannot remove it.
        """
        if self.main_path is not None and zim_path == self.main_path:
            return False
        return any(regex.search(zim_path.value) for regex in self.zim_exclude_regexes)

    def drop_excluded_zim_paths(self):
        """Drop excluded payloads and redirect sources once main_path is final.

        Runs after the record loop, so that a main page reached through a
        redirect is known before its path can be matched.
        """
        self.expected_zim_items = {
            path
            for path in self.expected_zim_items
            if not self.is_zim_path_excluded(path)
        }
        self.html_zim_items = {
            path for path in self.html_zim_items if not self.is_zim_path_excluded(path)
        }
        self.redirections = {
            source: target
            for source, target in self.redirections.items()
            if not self.is_zim_path_excluded(source)
        }

    def extract_main_page_information(self, record):
        """Set title, language and favicons from the main page's record."""
        mime = get_record_mime_type(record)
        if mime not in HTML_TYPES:
            logger.warning(
                f"Main page is not an HTML Page, mime type is: {mime} "
                "- Skipping Favicon and Language detection"
            )
            return
        content = get_record_content(record)
        if not self.title:
            self.title = parse_title(content)
        self.find_icon_and_language(record, content)
        logger.debug(f"Title: {self.title}")
        logger.debug(f"Language: {self.language}")
        logger.debug(
            f"Favicons to consider: "
            f"{' or '.join(url.value for url in self.favicon_urls)}"
        )

    def find_main_page_record(self) -> AugmentedArcWarcRecord | None:
        """Read the WARC(s) again to find the record of the main page.

        The record loop can pass the main page before it is known, when the main
        page is a redirect whose target record comes before the redirect itself.
        All redirections are known by now, so the chain can be followed to its end.
        """
        main_path = self.main_path
        seen: set[ZimPath] = set()
        while main_path is not None and main_path in self.redirections:
            if main_path in seen:
                return None
            seen.add(main_path)
            main_path = self.redirections[main_path]
        if main_path != self.main_path:
            logger.warning(
                f"HTTP redirect occurred on main page; replacing "
                f"{self.main_path} with {main_path}"
            )
            self.main_path = main_path

        for record in iter_warc_records(self.warc_files):
            if record.rec_type != "response":
                continue
            url = get_record_url(record)
            if not url or not (url.startswith("http://") or url.startswith("https://")):
                continue
            if ArticleUrlRewriter.normalize(HttpUrl(url)) != self.main_path:
                continue
            status_code = get_status_code(record)
            if not can_process_status_code(
                status_code
            ) or status_code_is_processable_redirect(status_code):
                continue
            return record
        return None

    def add_custom_css_item(self):
        if re.match(r"^https?\://", self.custom_css):
            resp = requests.get(self.custom_css, timeout=10)
            resp.raise_for_status()
            payload = resp.content
        else:
            css_path = pathlib.Path(self.custom_css).expanduser().resolve()
            with open(css_path, "rb") as fh:
                payload = fh.read()

        self.creator.add_item(
            StaticFile(content=payload, filename="custom.css", mimetype="text/css")
        )

    def run(self):
        if not self.disable_metadata_checks:
            # Validate ZIM metadata early so that we do not waste time doing operations
            # for a scraper which will fail anyway in the end
            metadata.TagsMetadata(self.tags)
            if self.title:
                metadata.TitleMetadata(self.title)
            if self.description:
                metadata.DescriptionMetadata(self.description)
            if self.long_description:
                metadata.LongDescriptionMetadata(self.long_description)
            if self.language:
                self.language = parse_language(self.language, allow_fallback=False)
                metadata.LanguageMetadata(self.language.split(","))
            # Nota: we do not validate illustration since logic in the scraper is made
            # to always provide a valid image, at least a fallback transparent PNG and
            # final illustration is most probably not yet known at this stage

        if not self.inputs:
            logger.info(
                "Arguments valid, no inputs to process. Exiting with return code 100"
            )
            return 100

        try:
            self.gather_information_from_warc()
        except UnprocessableWarcError as exc:
            logger.error(exc)
            return 4

        # Fallback language
        if not self.language:
            logger.warning("No valid ZIM language, fallbacking to `eng`.")

            self.language = "eng"
        # validate language definitely, could have been retrieved from WARC or fallback
        metadata.LanguageMetadata(self.language.split(","))
        if not self.main_path:
            raise ValueError("Unable to find main path, aborting")
        self.title = self.title or "Untitled"
        if len(self.title) > RECOMMENDED_MAX_TITLE_LENGTH:
            self.title = f"{self.title[0:29]}…"
        self.retrieve_illustration()

        # autoescape=False to allow injecting html entities from translated text
        self.env = Environment(
            # head_insert.html lives in zimscraperlib (not warc2zim's own
            # templates/), so a fix only needs to happen in one place
            loader=PackageLoader("zimscraperlib.rewriting", "templates"),
            autoescape=False,  # noqa: S701
        )

        self.env.filters["urlsplit"] = urlsplit
        self.env.filters["tobool"] = lambda val: "true" if val else "false"

        # init head inserts
        self.pre_head_template = self.env.get_template(HEAD_INSERT_FILE)
        self.post_head_template = self.env.from_string(
            '\n<link type="text/css" href="{{ static_prefix }}custom.css"'
            ' rel="stylesheet" />\n'
            if self.custom_css
            else ""
        )

        self.creator = Creator(
            self.full_filename,
            main_path=self.main_path.value,
        )

        self.creator.config_metadata(
            metadata.StandardMetadataList(
                Name=metadata.NameMetadata(self.name),
                Language=metadata.LanguageMetadata(self.language.split(",")),
                Title=metadata.TitleMetadata(self.title),
                Description=metadata.DescriptionMetadata(self.description),
                LongDescription=(
                    metadata.LongDescriptionMetadata(self.long_description)
                    if self.long_description
                    else None
                ),
                Creator=metadata.CreatorMetadata(self.creator_metadata),
                Publisher=metadata.PublisherMetadata(self.publisher),
                Date=metadata.DateMetadata(dt.datetime.now(tz=dt.UTC).date()),
                Illustration_48x48_at_1=metadata.DefaultIllustrationMetadata(
                    self.illustration
                ),
                Tags=(metadata.TagsMetadata(self.tags) if self.tags else None),
                Source=(metadata.SourceMetadata(self.source) if self.source else None),
                Scraper=metadata.ScraperMetadata(
                    ",".join(
                        filter(
                            lambda x: x,  # remove None values
                            [
                                f"warc2zim {get_version()}",
                                self.warc_software,
                                self.scraper_suffix,
                            ],
                        )
                    )
                ),
            ),
        ).start()

        if self.warc_start and self.warc_end:
            if self.warc_start == self.warc_end:
                self.creator.add_metadata(
                    metadata.XCustomTextMetadata(
                        "X-ContentDate", self.warc_start.strftime("%Y-%m-%d")
                    )
                )
            else:
                self.creator.add_metadata(
                    metadata.XCustomTextMetadata(
                        "X-ContentDate",
                        f"{self.warc_start.strftime('%Y-%m-%d')},"
                        f"{self.warc_end.strftime('%Y-%m-%d')}",
                    )
                )

        for filename in importlib.resources.files(
            "zimscraperlib.rewriting.statics"
        ).iterdir():
            if not filename.is_file():
                continue
            with importlib.resources.as_file(filename) as file:
                if file.suffix != ".js":
                    continue
                self.creator.add_item(
                    StaticArticle(filename=file, main_path=self.main_path.value)
                )

        if self.custom_css:
            self.add_custom_css_item()

        self.update_stats(force=True)

        for record in iter_warc_records(self.warc_files):
            try:
                self.add_items_for_warc_record(record)
            except Exception as exc:
                logger.error(
                    f"Problem encountered while processing {get_record_url(record)}.",
                    exc_info=exc,
                )
                if logger.isEnabledFor(logging.DEBUG):
                    content_extension = mimetypes.guess_extension(
                        get_record_mime_type(record), strict=False
                    ) or mimetypes.guess_extension(FALLBACK_MIME)
                    content_path = (
                        self.failed_content_path / f"{uuid4()}{content_extension}"
                    )
                    content_path.write_bytes(get_record_content(record))
                    logger.debug(
                        f"### REC Headers ###\n{record.rec_headers}\n"
                        f"### HTTP Headers ###\n{record.http_headers}\n"
                        "### Content ###\n"
                        f"Content has been stored b64-encoded at {content_path}"
                    )
                if not self.continue_on_error:
                    logger.error(
                        "Scraper will stop. Pass --verbose flag for more details."
                    )
                    raise
            finally:
                self.processed_records += 1
                self.update_stats()

        self.update_stats(force=True)

        self.process_deferred_revisits()

        # process redirects
        for redirect_source, redirect_target in self.redirections.items():
            self.creator.add_redirect(
                redirect_source.value, redirect_target.value, is_front=False
            )
            self.added_zim_items.add(redirect_source)

        logger.debug(f"Found {self.total_records} records in WARCs")

        if UNKNOWN_ENCODINGS:
            logger.warning(
                f"Unknown encodings have been encoutered:\n- "
                f"{'\n- '.join(UNKNOWN_ENCODINGS)}"
            )

        self.creator.finish()

    def extract_warcinfo(self, record):
        """Extract the software value from a warcinfo record"""
        if self.warc_software:
            logger.debug("warc_software already set, ignoring warcinfo record")
            return
        if get_record_mime_type(record) != "application/warc-fields":
            logger.warning(
                f"Unsupported warcinfo record found: {get_record_mime_type(record)}"
            )
            return
        for warcfield in get_record_content(record).decode("UTF-8").splitlines():
            name, value = warcfield.split(":", 1)
            if name.strip().lower() != "software":
                continue
            self.warc_software = str(value).strip()
            return

    @staticmethod
    def _normalize_supported_url(
        url: str, *, log_warnings: bool = True
    ) -> ZimPath | None:
        """Normalize an HTTP(S) URL to a ZimPath, skipping inline data and
        paths that exceed libzim's TinyString length limit.
        """
        log_fn = logger.warning if log_warnings else logger.debug

        if not (url.startswith("http://") or url.startswith("https://")):
            logger.debug(f"Skipping non HTTP(S) URL: {truncate_url_for_log(url)}")
            return None

        if is_inline_data_url(url):
            log_fn(f"Skipping URL formed of inline data: {truncate_url_for_log(url)}")
            return None

        zim_path = ArticleUrlRewriter.normalize(HttpUrl(url))
        if is_zim_path_too_long(zim_path):
            log_fn(
                "Skipping URL whose ZIM path exceeds "
                f"{MAX_ZIM_PATH_BYTES} bytes: "
                f"{truncate_url_for_log(zim_path.value)}"
            )
            return None

        return zim_path

    def gather_information_from_warc(self):
        main_page_found = False
        for record in iter_warc_records(self.warc_files):
            self.total_records += 1
            if record.rec_type == "warcinfo":
                self.extract_warcinfo(record)

            # only response records can be considered as main_path and as existing ZIM
            # path
            if record.rec_type not in ("response", "revisit"):
                continue

            # update warc_start/warc_end based on WARC-Date header
            if record.rec_headers["WARC-Date"]:
                record_date = parse_warc_date(record.rec_headers["WARC-Date"])
                if self.warc_start is None or self.warc_start > record_date:
                    self.warc_start = record_date
                if self.warc_end is None or self.warc_end < record_date:
                    self.warc_end = record_date

            url = get_record_url(record)

            zim_path = self._normalize_supported_url(url, log_warnings=True)
            if zim_path is None:
                continue

            if record.rec_type == "revisit":
                refers_to_uri = record.rec_headers["WARC-Refers-To-Target-URI"]
                if refers_to_uri and refers_to_uri != url:
                    target_zim_path = self._normalize_supported_url(
                        str(refers_to_uri), log_warnings=True
                    )
                    if target_zim_path is not None:
                        self.revisit_target_paths.add(target_zim_path)
            status_code = get_status_code(record)
            if not can_process_status_code(status_code):
                if (
                    not main_page_found
                    and record.rec_type == "response"
                    and self.main_path == zim_path
                ):
                    raise UnprocessableWarcError(
                        f"Main URL returned an unprocessable HTTP code: {status_code}"
                    )
                continue

            if status_code_is_processable_redirect(status_code):
                # check for duplicates, might happen due to fuzzy rules
                if zim_path not in self.redirections:
                    if redirect_location := record.http_headers.get("Location"):
                        try:
                            redirection_zim_path = self._normalize_supported_url(
                                urljoin(url, redirect_location), log_warnings=True
                            )
                            # Redirection to same ZIM path have to be ignored (occurs
                            # for instance when redirecting from http to https)
                            if (
                                redirection_zim_path is not None
                                and zim_path != redirection_zim_path
                            ):
                                self.redirections[zim_path] = redirection_zim_path
                        except Exception as exc:
                            # Ignore exceptions in redirection handling, this is too
                            # common to have bad redirections target just like we have
                            # many bad URLs in HTML code
                            logger.debug(
                                f"Failed to process redirection of "
                                f"{zim_path.value} to {redirect_location} : {exc} ; "
                                "no ZIM item will be created"
                            )
                    else:
                        logger.warning(
                            f"Redirection target is empty for {zim_path.value}"
                        )
            else:
                self.expected_zim_items.add(zim_path)
                if warc2zim_utils.get_record_mime_type(record) in HTML_TYPES:
                    self.html_zim_items.add(zim_path)

            if (
                hasattr(self, "favicon_paths")
                and zim_path in self.favicon_paths.keys()
                and record.rec_type == "response"
                and record.http_headers
                and record.http_headers.get_statuscode() == "200"
            ):
                # store records corresponding to favicons we are looking for
                self.favicon_contents[self.favicon_paths[zim_path]] = (
                    get_record_content(record)
                )

            if main_page_found:
                continue

            if record.rec_type == "revisit":
                continue

            # if no main_path, use first HTML record as the main page by default
            # not guaranteed to always work
            mime = get_record_mime_type(record)

            if (
                not self.main_path
                and mime in HTML_TYPES
                and record.payload_length != 0
                and (
                    not record.http_headers
                    or record.http_headers.get_statuscode() == "200"
                )
            ):
                self.main_path = zim_path

            if self.main_path != zim_path:
                continue

            # if we get here, found record for the main page

            # if main page is a redirect, update the main url accordingly
            if record.http_headers:
                status_code = int(record.http_headers.get_statuscode())
                if status_code in [
                    HTTPStatus.MOVED_PERMANENTLY,
                    HTTPStatus.TEMPORARY_REDIRECT,
                    HTTPStatus.FOUND,
                ]:
                    original_path = self.main_path
                    self.main_path = ArticleUrlRewriter.normalize(
                        HttpUrl(
                            urljoin(
                                get_record_url(record),
                                record.http_headers.get_header("Location").strip(),
                            )
                        )
                    )
                    logger.warning(
                        f"HTTP {status_code} occurred on main page; "
                        f"replacing {original_path} with {self.main_path}"
                    )
                    continue

            self.extract_main_page_information(record)
            main_page_found = True

        if not main_page_found and self.main_path is not None:
            main_page_record = self.find_main_page_record()
            if main_page_record is not None:
                logger.debug(
                    f"Main page record for {self.main_path.value} was read before "
                    "the redirect leading to it; using it now"
                )
                self.extract_main_page_information(main_page_record)
                main_page_found = True

        self.drop_excluded_zim_paths()

        if len(self.expected_zim_items) == 0:
            raise UnprocessableWarcError(
                "No entry found to push to the ZIM, WARC file(s) is unprocessable "
                "and looks probably mostly empty"
            )

        logger.info(f"Expecting {len(self.expected_zim_items)} ZIM entries to files")

        if not main_page_found:
            raise UnprocessableWarcError(
                f"Unable to find WARC record for main page: {self.main_path}, aborting"
            )

        redirections_to_ignore = set()

        logger.debug(f"Preparing {len(self.redirections)} redirections")
        for redirect_source, redirect_target in self.redirections.items():
            # if the redirect source has already been detected as a thing to ignore,
            # simply continue
            if redirect_source in redirections_to_ignore:
                continue

            # if the URL is already expected, then just ignore the redirection
            if redirect_source in self.expected_zim_items:
                redirections_to_ignore.add(redirect_source)
                continue

            final_redirect_target = redirect_target
            # accumulator to detect nested redirection loops
            redirection_items = [redirect_source]
            # process redirection iteratively since the target of the redirection
            # might be a redirection itself
            while (
                final_redirect_target in self.redirections
                and final_redirect_target not in redirection_items
                and final_redirect_target not in self.expected_zim_items
            ):
                # If redirection target is identical, we have finished looping
                # This should not happen here / be handled upper-level, but it is better
                # to check than finishing in a dead loop
                if final_redirect_target == self.redirections[final_redirect_target]:
                    logger.warning(
                        f"Redirection to self found for {final_redirect_target.value}"
                    )
                    break
                redirection_items.append(final_redirect_target)
                final_redirect_target = self.redirections[final_redirect_target]

            if final_redirect_target in redirection_items:
                # If the redirect target is the source ... we obviously have an issue
                logger.warning(
                    f"Redirection loop found for {redirect_source.value}, corresponding"
                    " ZIMPaths will be ignored."
                )
                for item in redirection_items:
                    logger.warning(
                        f"  - {item.value} redirects to {self.redirections[item].value}"
                    )
                    redirections_to_ignore.add(item)
            elif final_redirect_target in self.expected_zim_items:
                # if final redirection target is including inside the ZIM, simply add
                # the redirection source to the list of expected ZIM items so that URLs
                # are properly rewritten
                self.expected_zim_items.add(redirect_source)
            else:
                # otherwise add it to a temporary list of items that will have to be
                # dropped from the list of redirections to create
                logger.warning(
                    f"Redirection target of {redirect_source.value} is missing "
                    f"({final_redirect_target.value} is not expected in the ZIM)"
                )
                redirections_to_ignore.add(redirect_source)

        logger.debug(f"{len(redirections_to_ignore)} redirections will be ignored")

        # update the list of redirections to create
        for redirect_source in redirections_to_ignore:
            self.redirections.pop(redirect_source)

        self.synthesise_directory_redirections()

        logger.info(
            f"Expecting {len(self.expected_zim_items)} ZIM entries including redirects"
        )

    def synthesise_directory_redirections(self):
        """Add redirects for the forms of a directory URL the WARC(s) do not hold

        Runs once the record loop is over and dangling/looping redirections have
        been dropped, since the whole point is to decide with the complete list
        of paths the ZIM will hold -- which is also what a reader, deciding per
        request, could never do.
        """
        if not self.directory_redirect_forms:
            return

        synthesised = synthesise_redirects(
            # a redirection source is in expected_zim_items too (see above), so
            # subtracting them leaves the paths held as items, the only ones a
            # synthesised redirection may point at
            content_paths=self.expected_zim_items - set(self.redirections.keys()),
            html_paths=self.html_zim_items,
            occupied_paths=self.expected_zim_items,
            forms=self.directory_redirect_forms,
        )
        synthesised = {
            source: target
            for source, target in synthesised.items()
            if not self.is_zim_path_excluded(source)
        }

        logger.info(
            f"Synthesising {len(synthesised)} redirections for the "
            f"{', '.join(self.directory_redirect_forms)} form(s) of a directory URL"
        )
        for redirect_source, redirect_target in synthesised.items():
            logger.debug(
                f"  - {redirect_source.value} redirects to {redirect_target.value}"
            )

        self.redirections.update(synthesised)
        # just like a captured redirection, so that a URL pointing at a
        # synthesised form is rewritten as present rather than missing
        self.expected_zim_items.update(synthesised.keys())

    def find_icon_and_language(self, record, content):
        if len(self.favicon_urls) == 0:
            # search for favicons in HTML only if user did provided one to use

            record_url = get_record_url(record)
            icons_urls: list[str] = []

            if self.pages_metadata:
                page_url = HttpUrl(self.main_url or record_url)
                crawler_favicon = favicon_from_pages_jsonl(
                    self.pages_metadata, page_url=page_url
                )
                if crawler_favicon:
                    logger.info(
                        f"Using crawler favicon from {self.pages_metadata}: "
                        f"{crawler_favicon.value}"
                    )
                    self.crawler_favicon_url = crawler_favicon
                    icons_urls.append(crawler_favicon.value)

            # add icons found in document head, sorted by fit for warc2zim usage
            html_icons = icons_in_html(content)
            if len(html_icons) == 0:
                html_icons = {"/favicon.ico"}
            # transform into absolute URL, ignoring inline data URLs
            icons_urls.extend(
                urljoin(record_url, icon_url)
                for icon_url in html_icons
                if not is_inline_data_url(icon_url)
            )

            # add HttpUrl to favicon_urls if absolute URL is indeed HTTP(S)
            self.favicon_urls.extend(
                HttpUrl(icon_url)
                for icon_url in dict.fromkeys(icons_urls)
                if re.match(r"^https?\://", icon_url)
            )

        # compute paths of favicons so that we can process them on-the-fly while
        # iterating the records
        self.favicon_paths = {
            ArticleUrlRewriter.normalize(icon_url): icon_url
            for icon_url in self.favicon_urls
        }
        self.favicon_contents: dict[HttpUrl, bytes | None] = dict.fromkeys(
            self.favicon_urls
        )  # None for now since we've not yet found the records

        # Find most probable language if not passed via CLI
        soup = BeautifulSoup(content, "html.parser")

        if not self.language:
            # HTML5 Standard
            lang_elem = soup.find("html", attrs={"lang": True})
            if lang_elem:
                self.language = parse_language(
                    lang_elem.attrs[  # pyright: ignore[reportArgumentType, reportAttributeAccessIssue]
                        "lang"
                    ]
                )
                return

            # W3C recommendation
            lang_elem = soup.find(
                "meta", {"http-equiv": "content-language", "content": True}
            )
            if lang_elem:
                self.language = parse_language(
                    lang_elem.attrs[  # pyright: ignore[reportArgumentType ,reportAttributeAccessIssue]
                        "content"
                    ]
                )
                return

            # SEO Recommendations
            lang_elem = soup.find("meta", {"name": "language", "content": True})
            if lang_elem:
                self.language = parse_language(
                    lang_elem.attrs[  # pyright: ignore[reportArgumentType ,reportAttributeAccessIssue]
                        "content"
                    ]
                )
                return

    def retrieve_illustration(self):
        """sets self.illustration either from WARC or download

        Uses fallback in case of errors/missing"""

        def _get_icon_from_content(favicon_url: str, content: bytes) -> Icon:
            """Returns Icon object from url + content bytes"""
            if format_for(io.BytesIO(content), from_suffix=False) == "SVG":
                return Icon(
                    url=favicon_url,
                    width=ZIM_ILLUSTRATION_SIZE,
                    height=ZIM_ILLUSTRATION_SIZE,
                    icon=content,
                    format="SVG",
                )
            with PIL.Image.open(io.BytesIO(content)) as img:
                return Icon(
                    url=favicon_url,
                    width=img.width,
                    height=img.height,
                    icon=content,
                    format=img.format,
                )

        def _retrieve_icon_from_existing_content(
            favicon_url: str, content: bytes | None
        ) -> Icon | None:
            """Retrieve icon from an existing content (from WARC record)

            Fallbacks nicely to return None if retrieval fails
            """
            if content is None:
                return None
            try:
                return _get_icon_from_content(favicon_url, content)
            except Exception as exc:  # pragma: no cover
                logger.warning(
                    f"Unable to get favicon size from record {favicon_url}",
                    exc_info=exc,
                )
                return None

        def _download_icon_for_url(favicon_url: str) -> Icon | None:
            """Download icon from an URL

            Fallbacks nicely to return None if retrieval fails
            """
            try:
                logger.debug(f"Downloading favicon at {favicon_url}")
                dst = io.BytesIO()
                if not stream_file(favicon_url, byte_stream=dst)[0]:
                    raise OSError(
                        "No bytes received downloading favicon"
                    )  # pragma: no cover
                logger.info(f"Downloaded favicon at {favicon_url}")
                return _get_icon_from_content(favicon_url, dst.getvalue())
            except Exception as exc:
                logger.warning(
                    f"Unable to download/use favicon at {favicon_url}",
                    exc_info=exc,
                )
                return None

        # Build list of working favicons
        favicons: list[Icon] = []
        for favicon_url in self.favicon_urls:
            if (
                icon := _retrieve_icon_from_existing_content(
                    favicon_url.value, self.favicon_contents.get(favicon_url)
                )
            ) is not None:
                # Favicon found in WARC
                logger.debug(
                    f"Found favicon in WARC at {icon.url} which is "
                    f"{icon.width}x{icon.height}"
                )
                favicons.append(icon)
            elif (icon := _download_icon_for_url(favicon_url.value)) is not None:
                # Favicon downloaded
                logger.debug(
                    f"Found favicon online at {icon.url} which is "
                    f"{icon.width}x{icon.height}"
                )
                favicons.append(icon)

        # delete temp objects not needed anymore
        if hasattr(self, "favicon_paths"):
            del self.favicon_paths
        if hasattr(self, "favicon_contents"):
            del self.favicon_contents
        del self.favicon_urls

        sorted_favicons = get_sorted_icons(favicons)
        if self.crawler_favicon_url is not None:
            crawler_favicon_url = self.crawler_favicon_url.value
            sorted_favicons.sort(key=lambda favicon: favicon.url != crawler_favicon_url)

        # Try to find best working favicon
        for favicon in sorted_favicons:
            try:
                illustration = io.BytesIO()
                if favicon.format == "SVG":
                    convert_svg2png(
                        io.BytesIO(favicon.icon),
                        illustration,
                        ZIM_ILLUSTRATION_SIZE,
                        ZIM_ILLUSTRATION_SIZE,
                    )
                elif favicon.format != "PNG":
                    convert_image(io.BytesIO(favicon.icon), illustration, fmt="PNG")
                else:
                    illustration = io.BytesIO(favicon.icon)  # pragma: no cover
                if {favicon.width, favicon.height} != {
                    ZIM_ILLUSTRATION_SIZE,
                    ZIM_ILLUSTRATION_SIZE,
                }:
                    resize_image(
                        illustration,
                        width=ZIM_ILLUSTRATION_SIZE,
                        height=ZIM_ILLUSTRATION_SIZE,
                        method="cover",
                    )
                already_png = favicon.format == "PNG"
                already_exact_size = (
                    favicon.width == ZIM_ILLUSTRATION_SIZE
                    and favicon.height == ZIM_ILLUSTRATION_SIZE
                )

                if not (already_png and already_exact_size):
                    illustration.seek(0)
                    size_before = illustration.getbuffer().nbytes
                    optimized_buffer = io.BytesIO()
                    optimize_png(illustration, optimized_buffer)
                    size_after = optimized_buffer.getbuffer().nbytes
                    logger.debug(
                        f"Favicon optimized: {size_before} bytes -> {size_after} bytes "
                    )
                    self.illustration = optimized_buffer.getvalue()
                else:
                    self.illustration = illustration.getvalue()  # pragma: no cover
                return
            except Exception as exc:  # pragma: no cover
                logger.warning(f"Failed to convert/resize image at {favicon.url}")
                logger.debug("Error:", exc_info=exc)

        # Or fallback to default ZIM illustration
        logger.warning("No suitable illustration found, using default")
        self.illustration = (
            metadata.DEFAULT_DEV_ZIM_METADATA.Illustration_48x48_at_1.value
        )

    def is_self_redirect(self, record, url):
        if record.rec_type != "response":
            return False

        if (
            not record.http_headers.get_statuscode().startswith("3")
            or record.http_headers.get_statuscode() == "300"
        ):
            return False

        location = record.http_headers.get("Location", "")
        location = urljoin(url, location)
        return ArticleUrlRewriter.normalize(
            HttpUrl(url)
        ) == ArticleUrlRewriter.normalize(HttpUrl(location))

    @staticmethod
    def get_download_zim_path(
        record, item_zim_path: ZimPath, mimetype: str
    ) -> ZimPath | None:
        """ZIM path ending with Content-Disposition filename, or None."""
        if (
            mimetype.startswith("text/")
            or "javascript" in mimetype
            or "json" in mimetype
        ):
            return None
        filename = get_record_download_filename(record)
        if not filename:
            return None
        last_segment = item_zim_path.value.rsplit("/", 1)[-1]
        if last_segment == filename:
            return None
        return ZimPath(f"{item_zim_path.value}/{filename}")

    def add_items_for_warc_record(self, record: AugmentedArcWarcRecord):
        if record.rec_type not in ("response", "revisit"):
            return

        url = get_record_url(record)
        if not url:
            logger.debug(f"Skipping record with empty WARC-Target-URI {record}")
            return

        url = str(url)

        item_zim_path = self._normalize_supported_url(url, log_warnings=False)
        if item_zim_path is None:
            return

        # if include_domains is set, only include urls from those domains
        if self.include_domains:
            parts = urlsplit(url)
            if not any(
                parts.netloc.endswith(domain) for domain in self.include_domains
            ):
                logger.debug(f"Skipping url {url}, outside included domains")
                return

        if item_zim_path in self.added_zim_items:
            logger.debug(f"Skipping duplicate {url}, already added to ZIM")
            return

        if record.rec_type == "response":
            if (
                item_zim_path in self.revisit_target_paths
                and item_zim_path not in self.response_locations
            ):
                self.response_locations[item_zim_path] = ResponseLocation(
                    record.file_name, record.file_offset, record.file_length
                )
            self.add_payload_item(item_zim_path, record, url)
            return

        # a response above has recorded its location already, so a revisit of an
        # excluded response still resolves; an excluded revisit stops in the helper
        self.add_revisit_item(item_zim_path, record)

    def add_revisit_item(self, item_zim_path: ZimPath, record: ArcWarcRecord):
        """Resolve a revisit's actual payload and add it at the revisit's own path.

        Neither the two URLs' content nor their relative-link depth are
        guaranteed to be interchangeable.
        """
        if self.is_zim_path_excluded(item_zim_path):
            logger.debug(f"Skipping excluded ZIM path {item_zim_path.value}")
            return

        if item_zim_path in self.redirections:
            # The 3xx records for this path already made it a redirect. A revisit
            # of a redirect has no payload worth storing, and adding an item here
            # would both lose the redirect and make add_redirect() fail on a path
            # which is already taken.
            logger.debug(
                f"Skipping revisit {item_zim_path.value}, path is a known redirect"
            )
            return

        refers_to_uri = record.rec_headers["WARC-Refers-To-Target-URI"]
        if not refers_to_uri:
            return
        target_zim_path = self._normalize_supported_url(
            str(refers_to_uri), log_warnings=True
        )
        if target_zim_path is None:
            return
        # Compare normalized paths rather than raw URLs: a fuzzy rule that redacts
        # part of the URL can make a revisit and its target collapse onto a single
        # ZIM path, and recording a path as its own revisit target makes
        # resolve_revisit_payload loop.
        if target_zim_path == item_zim_path:
            return
        if (
            item_zim_path in self.revisit_target_paths
            and item_zim_path not in self.revisit_targets
        ):
            self.revisit_targets[item_zim_path] = target_zim_path
        resolved_record = self.resolve_revisit_payload(target_zim_path)
        if resolved_record is None:
            # The target's response may simply not have been read yet: with more
            # than one worker each writes its own WARC file, so a revisit can
            # precede the response it refers to. Retry after the record loop.
            self.deferred_revisits.append((item_zim_path, target_zim_path))
            return
        self.add_payload_item(
            item_zim_path, resolved_record, get_record_url(resolved_record)
        )

    def process_deferred_revisits(self):
        """Resolve the revisits whose target's response was read after them.

        response_locations and revisit_targets are only complete once every record
        has been read, so a revisit preceding its target's response cannot be
        resolved in place. Retrying here costs two ZIM paths per such revisit,
        instead of buffering a location for every response in the WARCs.
        """
        if not self.deferred_revisits:
            return
        logger.debug(f"Resolving {len(self.deferred_revisits)} deferred revisit(s)")
        for item_zim_path, target_zim_path in self.deferred_revisits:
            if item_zim_path in self.added_zim_items:
                continue
            if item_zim_path in self.redirections:
                logger.debug(
                    f"Skipping revisit {item_zim_path.value}, path is a known redirect"
                )
                continue
            resolved_record = self.resolve_revisit_payload(target_zim_path)
            if resolved_record is None:
                logger.warning(
                    f"Unable to resolve payload for revisit {item_zim_path.value} "
                    f"(refers to {target_zim_path.value}) ; skipping"
                )
                continue
            self.add_payload_item(
                item_zim_path, resolved_record, get_record_url(resolved_record)
            )

    def resolve_revisit_payload(self, target_zim_path: ZimPath) -> ArcWarcRecord | None:
        """Resolve a revisit's payload by re-reading the record it refers to.

        Follows a chain of revisits-of-revisits if needed.
        """
        current = target_zim_path
        # Guard against a cycle. A fuzzy rule that redacts part of the URL can make
        # several distinct resources share one ZIM path, so a revisit chain is not
        # guaranteed to be acyclic even with the self-reference check above.
        seen: set[ZimPath] = set()
        while current not in self.response_locations:
            if current in seen:
                logger.warning(
                    f"Cyclic revisit chain reached at {current.value} ; skipping"
                )
                return None
            seen.add(current)
            next_target = self.revisit_targets.get(current)
            if next_target is None:
                return None
            current = next_target

        location = self.response_locations[current]
        try:
            with open(location.file_name, "rb") as fh:
                fh.seek(location.offset)
                raw = fh.read(location.length)
            return next(iter(ArchiveIterator(io.BytesIO(raw))))
        except Exception as exc:
            logger.warning(f"Failed to re-read revisit payload from {location}: {exc}")
            return None

    def add_payload_item(self, item_zim_path: ZimPath, record: ArcWarcRecord, url: str):
        """Build and add a ZIM item from a response-like record's payload.

        Used both for a genuine `response` record and for a `revisit` record whose
        actual payload has been resolved from elsewhere in the WARC(s).
        """
        if self.is_zim_path_excluded(item_zim_path):
            logger.debug(f"Skipping excluded ZIM path {item_zim_path.value}")
            return

        status_code = get_status_code(record)
        if not isinstance(status_code, HTTPStatus):
            logger.warning(
                f"Skipping record with unexpected HTTP return code {status_code} "
                f"{item_zim_path}"
            )
            return

        if not can_process_status_code(status_code):
            logger.debug(
                f"Skipping record with unprocessable HTTP return code {status_code}"
                f" {item_zim_path}"
            )
            return

        if status_code_is_processable_redirect(status_code):
            # no log, we will process it afterwards
            return

        if self.is_self_redirect(record, url):
            logger.debug("Skipping self-redirect: " + url)
            return

        payload_item = WARCPayloadItem(
            item_zim_path,
            record,
            pre_head_template=self.pre_head_template,
            post_head_template=self.post_head_template,
            existing_zim_paths=self.expected_zim_items,
            missing_zim_paths=self.missing_zim_paths,
            js_modules=self.js_modules,
            charsets_to_try=self.charsets_to_try,
            content_header_bytes_length=self.content_header_bytes_length,
            ignore_content_header_charsets=self.ignore_content_header_charsets,
            ignore_http_header_charsets=self.ignore_http_header_charsets,
        )

        download_path = self.get_download_zim_path(
            record, item_zim_path, payload_item.mimetype
        )
        if download_path and self.is_zim_path_excluded(download_path):
            logger.debug(f"Skipping excluded download path {download_path.value}")
            download_path = None
        if download_path and is_zim_path_too_long(download_path):
            logger.warning(
                f"Download path exceeds {MAX_ZIM_PATH_BYTES} bytes: "
                f"{truncate_url_for_log(download_path.value)}. Using original path."
            )
            download_path = None
        if download_path:
            payload_item.path = download_path.value

        payload_item.title = truncate_dirent_title(
            payload_item.path, payload_item.title
        )

        if len(payload_item.content) != 0:
            try:
                self.creator.add_item(payload_item)
                if download_path:
                    self.redirections[item_zim_path] = download_path
                    self.added_zim_items.add(download_path)
            except RuntimeError as exc:
                if not DUPLICATE_EXC_STR.match(str(exc)):
                    raise exc
        else:
            logger.debug(
                f"Skipping item at {payload_item.path} whose content length is 0"
            )  # skipping emtpy items is mandatory according to spec / zimcheck

        self.added_zim_items.add(item_zim_path)


def iter_warc_records(warc_files) -> Generator[AugmentedArcWarcRecord]:
    """iter warc records, including appending request data to matching response"""
    for filename in warc_files:
        with open(filename, "rb") as fh:
            for record in buffering_record_iter(ArchiveIterator(fh), post_append=True):
                if record:
                    augmented = cast(AugmentedArcWarcRecord, record)
                    augmented.file_name = filename
                    yield augmented
