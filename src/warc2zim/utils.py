#!/usr/bin/env python
# vim: ai ts=4 sts=4 et sw=4 nu

from __future__ import annotations

import html
import re
from datetime import date, datetime
from email.message import Message
from http import HTTPStatus
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from warcio.recordloader import ArcWarcRecord
from zimscraperlib.filesystem import get_content_mimetype
from zimscraperlib.rewriting.url_rewriting import ZimPath

from warc2zim.__about__ import __version__
from warc2zim.constants import ALLOWED_OVERRIDE_MIMES, HTML_TYPES, logger

DASH_CHARS = "\u00ad\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
DASH_RE = re.compile(f"[{DASH_CHARS}]")

DASH_ENTITY_PATTERN = (
    r"&(?:"
    r"#(?:0*(?:173|8208|8209|8210|8211|8212|8213|8722)"
    r"|[xX]0*(?:[aA][dD]|2010|2011|2012|2013|2014|2015|2212))"
    r"|ndash|mdash|minus|hyphen|dash|horbar"
    r");"
)

ENCODING_RE = re.compile(
    r"(charset|encoding)=(?P<quote>['\"]?)"
    rf"(?P<encoding>(?:[a-zA-Z0-9_\-{DASH_CHARS}]|{DASH_ENTITY_PATTERN})+)"
    r"(?P=quote)",
    re.ASCII,
)

SURROGATE_RE = re.compile(r"[\ud800-\udfff]")

MAX_ZIM_DIRENT_BYTES = 65534
MAX_ZIM_PATH_BYTES = MAX_ZIM_DIRENT_BYTES - 1
LOG_URL_PREVIEW_LEN = 120

INLINE_DATA_SEP_RE = re.compile(r";base64,", re.IGNORECASE)
INLINE_DATA_PREFIX_RE = re.compile(
    r"(?:^|/)"
    r"(?:application|audio|font|image|message|model|multipart|text|video)"
    r"/[a-z0-9!#$&^_.+-]+"
    r"(?:;[^;/]+)*$",
    re.IGNORECASE,
)
INLINE_DATA_PAYLOAD_RE = re.compile(r"^(?:[A-Za-z0-9+/=_-]|%[0-9A-Fa-f]{2}|\s)+$")

DEFAULT_ENCODING_ALIASES = {
    "ansi": "windows-1252",
    "65001": "utf-8",
    "iso-utf-8": "utf-8",
    "u": "utf-8",
    "unicode": "utf-8",
    "utf-8": "utf-8",
    "utf-08": "utf-8",
    "utf-f": "utf-8",
    "utp-8": "utf-8",
    "windows-8859-1": "iso-8859-1",
    "iso88591": "iso-8859-1",
}

ENCODING_ALIASES = {}
UNKNOWN_ENCODINGS: set[str] = set()
IGNORE_UNKNOWN_CHARSETS = False


def set_encoding_aliases(aliases: dict[str, str]):
    """Set the encoding aliases to use to decode"""
    ENCODING_ALIASES.clear()
    ENCODING_ALIASES.update({**DEFAULT_ENCODING_ALIASES, **aliases})


def normalize_encoding_name(name: str) -> str:
    """Make an encoding name found in the wild more resilient to typos

    Some websites use HTML entities (e.g. `&#8211;`) or unusual unicode dashes (e.g.
    en dash) instead of a plain hyphen in their encoding declaration. This decodes
    HTML entities and replaces all these dashes by an ASCII hyphen.
    """
    return DASH_RE.sub("-", html.unescape(name))


def get_encoding_by_alias(alias: str) -> str:
    """Get the encoding method for alias."""
    key = normalize_encoding_name(alias).lower().strip()
    return ENCODING_ALIASES.get(key, key)


def parse_warc_date(value: str) -> date:
    """The date part of a WARC-Date header

    WARC 1.0 specifies `YYYY-MM-DDThh:mm:ssZ` and WARC 1.1 also allows fractional
    seconds ; `datetime.fromisoformat` has handled both, including the `Z` suffix,
    since Python 3.11.

    It differs from python-dateutil's `isoparse` on one form: a lowercase `z`,
    which neither WARC spec allows but which costs nothing to accept.
    """
    if value.endswith("z"):
        value = f"{value[:-1]}Z"
    return datetime.fromisoformat(value).date()


def get_version():
    return __version__


def get_record_url(record) -> str:
    """Check if record has url converted from POST/PUT, and if so, use that
    otherwise return the target url"""
    if hasattr(record, "urlkey"):
        return record.urlkey
    return str(record.rec_headers["WARC-Target-URI"])


def get_status_code(record: ArcWarcRecord) -> HTTPStatus | int | None:
    """Get the HTTP status of a given ArcWarcRecord

    Returns HTTPStatus value or None if status code is not found / supported
    """
    if record.rec_type in ("response", "revisit"):
        status_code = (
            record.http_headers.get_statuscode() if record.http_headers else None
        )
    else:
        status_code = record.rec_headers.get_statuscode()

    if status_code is None or status_code.strip() == "":
        # null / missing http status found, ignore it
        return None

    status_code = int(status_code)

    try:
        status_code = HTTPStatus(status_code)
    except ValueError:
        # invalid http status found, ignore it (happens when bad http status is
        # returned, e.g 0, 306)
        return status_code

    return status_code


def can_process_status_code(status_code: HTTPStatus | int | None) -> bool:
    """Return a boolean indicating if this status code is processable

    Client and server error statuses (4xx/5xx) are NOT excluded here, including
    for the main/seed URL: browsers render a 4xx/5xx body exactly like a 200 when
    one is present (no special "friendly error page" substitution in modern
    browsers), so a response with real content is just as processable regardless
    of its error status, whatever role that URL plays. A page returning a 4xx/5xx
    status for its own, otherwise perfectly valid content is unusual, but that's
    the page's own business, not something warc2zim should second-guess. Actual
    bodiless error responses are naturally excluded downstream by the existing
    empty-content check, same as any other status code.
    """
    if not isinstance(status_code, HTTPStatus):
        return False

    return not (
        status_code.is_informational  # not supposed to exist in WARC files
        or (
            status_code.is_success
            and status_code
            not in [
                HTTPStatus.OK,
                HTTPStatus.CREATED,
                HTTPStatus.ACCEPTED,
                HTTPStatus.NON_AUTHORITATIVE_INFORMATION,
                HTTPStatus.PARTIAL_CONTENT,
            ]
        )
        or (
            status_code.is_redirection
            and status_code
            not in [
                HTTPStatus.MOVED_PERMANENTLY,
                HTTPStatus.FOUND,
                HTTPStatus.TEMPORARY_REDIRECT,
                HTTPStatus.PERMANENT_REDIRECT,
            ]
        )
    )


def status_code_is_processable_redirect(status_code: HTTPStatus | int | None) -> bool:
    """Return a boolean indicating if this status code is processable redirect"""
    return isinstance(status_code, HTTPStatus) and status_code in [
        HTTPStatus.MOVED_PERMANENTLY,
        HTTPStatus.FOUND,
        HTTPStatus.TEMPORARY_REDIRECT,
        HTTPStatus.PERMANENT_REDIRECT,
    ]


def get_record_content_type(record: ArcWarcRecord) -> str:
    if record.http_headers:
        # if the record has HTTP headers, use the Content-Type from those
        # (eg. 'response' record)
        content_type = record.http_headers["Content-Type"]
    else:
        # otherwise, use the Content-Type from WARC headers
        content_type = record.rec_headers["Content-Type"]
    return content_type or ""


def get_record_mime_type(record: ArcWarcRecord) -> str:
    content_type = get_record_content_type(record)
    return content_type.split(";")[0].strip().lower()


def resolve_record_mime_type(record: ArcWarcRecord, content: bytes) -> str:
    """Resolve true MIME type using scraperlib when declared type is often wrong."""
    declared = get_record_mime_type(record)
    if declared in (*HTML_TYPES, "text/plain", "", "application/octet-stream"):
        try:
            detected = get_content_mimetype(content[:2048])
            if detected in ALLOWED_OVERRIDE_MIMES and detected != declared:
                logger.warning(
                    f"{get_record_url(record)}: declared '{declared}' but content "
                    f"looks like '{detected}', using '{detected}'"
                )
                return detected
        except Exception as e:
            logger.debug(
                f"Failed to detect mime type for {get_record_url(record)}: {e}"
            )
    return declared


def get_record_download_filename(record: ArcWarcRecord) -> str | None:
    """Bare filename advertised in Content-Disposition, if any."""
    if not record.http_headers:
        return None
    header = record.http_headers.get_header("Content-Disposition")
    if not header:
        return None
    message = Message()
    message["Content-Disposition"] = header
    try:
        filename = message.get_filename()
    except Exception:
        return None
    if not filename:
        return None
    filename = re.split(r"[\\/]", filename)[-1].strip()
    filename = remove_unicode_surrogates(filename)
    if filename in ("", ".", ".."):
        return None
    return filename


def parse_title(content):
    try:
        soup = BeautifulSoup(content, "html.parser")
        return soup.title.text or ""  # pyright: ignore[reportOptionalMemberAccess]
    except Exception:
        return ""


def get_record_encoding(record: ArcWarcRecord) -> str | None:
    content_type = get_record_content_type(record)
    if m := ENCODING_RE.search(content_type):
        return m.group("encoding")


def to_string(
    input_: str | bytes,
    http_encoding: str | None,
    charsets_to_try: list[str],
    content_header_bytes_length: int,
    *,
    ignore_content_header_charsets: bool,
    ignore_http_header_charsets: bool,
) -> str:
    """
    Decode content to string based on charset declared in content or fallback.

    This method tries to not be smarter than necessary.

    First, it tries to find an charset declaration inside the first bytes of the content
    (hopping that content first bytes can be losely decoded using few known encoding to
    something usable). If found, it is used to decode and any bad character is
    automatically replaced, assuming document editor is right.

    Second, if no charset declaration has been found in content, it uses the charset
    declared in HTTP `Content-Type` header. This is passed to this method as
    `http_encoding` argument. If present, it is used to decode and any bad character is
    automatically replaced, assuming web server is right.

    Finally, we fallback to use `charsets_to_try` argument, which is a list of charsets
    to try. Each charset is tried in order, but any bad character found is raising an
    error. If none of these charsets achieves to decode the content, an exception is
    raised.

    Returns the decoded content.

    """

    if isinstance(input_, str):
        return input_

    if not input_:
        # Empty bytes are easy to decode
        return ""

    # Search for encoding from content first bytes based on regexp
    if not ignore_content_header_charsets:
        for encoding in ["ascii", "utf-16", "utf-32"]:
            content_start = input_[:content_header_bytes_length].decode(
                encoding, errors="replace"
            )
            if m := ENCODING_RE.search(content_start):
                head_encoding = m.group("encoding")
                head_encoding_aliased = get_encoding_by_alias(head_encoding)
                try:
                    return input_.decode(head_encoding_aliased, errors="replace")
                except ValueError, LookupError:
                    if IGNORE_UNKNOWN_CHARSETS:
                        UNKNOWN_ENCODINGS.add(head_encoding_aliased)
                        pass
                    else:
                        raise

    # Search for encoding in HTTP `Content-Type` header
    if not ignore_http_header_charsets and http_encoding:
        http_encoding_aliased = get_encoding_by_alias(http_encoding)
        try:
            return input_.decode(http_encoding_aliased, errors="replace")
        except ValueError, LookupError:
            if IGNORE_UNKNOWN_CHARSETS:
                UNKNOWN_ENCODINGS.add(http_encoding_aliased)
                pass
            else:
                raise

    # Try all charsets_to_try passed
    for charset_to_try in charsets_to_try:
        try:
            return input_.decode(get_encoding_by_alias(charset_to_try))
        except ValueError, LookupError:
            pass

    raise ValueError(f"No suitable charset found to decode content {input_[:200]}")


def remove_unicode_surrogates(text: str) -> str:
    """Replace lone UTF-16 surrogate code points with the replacement character

    A ZIM must contain only valid UTF-8 content, but some upstream content (e.g.
    malformed numeric character references, or non-standard JS/JSON holding
    unpaired surrogate code units) can end up as a Python string holding surrogate
    code points. These have no valid UTF-8 representation and crash libzim when
    encoding the content, so we replace them before handing content over.
    """
    return SURROGATE_RE.sub("�", text)


def get_record_content(record: ArcWarcRecord) -> bytes:
    if hasattr(record, "buffered_stream"):
        stream = (
            record.buffered_stream  # pyright: ignore [reportGeneralTypeIssues, reportAttributeAccessIssue]
        )
        stream.seek(0)
        return stream.read()
    else:
        return record.content_stream().read()


def truncate_url_for_log(url: str, max_len: int = LOG_URL_PREVIEW_LEN) -> str:
    """Return a short preview of a URL for log messages."""
    if len(url) <= max_len:
        return url
    return f"{url[:max_len]}..."


def is_inline_data_url(url: str) -> bool:
    """Return True if url appears to be inline base64 data masquerading as a link.

    Covers both bare unprefixed data URIs (e.g. 'image/jpeg;base64,/9j/...')
    and values resolved onto an HTTP(S) URL by a browser/crawler
    (e.g. 'https://example.com/node/image/jpeg;base64,/9j/...').
    """
    stripped = url.strip()
    if not stripped:
        return False
    if stripped.lower().startswith("data:"):
        return True
    path = urlsplit(stripped).path
    parts = INLINE_DATA_SEP_RE.split(path, maxsplit=1)
    if len(parts) != 2:  # noqa: PLR2004
        return False
    prefix, payload = parts
    if not INLINE_DATA_PREFIX_RE.search(prefix):
        return False
    return bool(payload.strip()) and bool(INLINE_DATA_PAYLOAD_RE.match(payload))


def is_zim_path_too_long(zim_path: ZimPath) -> bool:
    """Return True if zim_path exceeds libzim's PathTitleTinyString path limit."""
    return len(zim_path.value.encode("utf-8")) > MAX_ZIM_PATH_BYTES


def truncate_dirent_title(path: str, title: str) -> str:
    """Ensure `path + '\\0' + title` fits within libzim's TinyString limit."""
    if not title or title == path:
        return title
    path_bytes = len(path.encode("utf-8"))
    max_title_bytes = MAX_ZIM_DIRENT_BYTES - path_bytes - 1
    if max_title_bytes <= 0:
        return ""
    title_bytes = title.encode("utf-8")
    if len(title_bytes) <= max_title_bytes:
        return title
    return title_bytes[:max_title_bytes].decode("utf-8", errors="ignore")
