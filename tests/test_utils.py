import io
import json
from collections.abc import Generator
from dataclasses import dataclass
from datetime import date
from email.message import Message
from http import HTTPStatus
from pathlib import Path

import brotlicffi
import pytest
from warcio.archiveiterator import ArchiveIterator
from warcio.recordloader import ArcWarcRecord
from warcio.statusandheaders import StatusAndHeaders
from zimscraperlib.rewriting.url_rewriting import ZimPath

import warc2zim.utils as warc2zim_utils
from warc2zim.utils import (
    MAX_ZIM_DIRENT_BYTES,
    MAX_ZIM_PATH_BYTES,
    get_encoding_by_alias,
    get_record_content,
    get_record_encoding,
    get_record_mime_type,
    is_inline_data_url,
    is_zim_path_too_long,
    parse_warc_date,
    remove_unicode_surrogates,
    set_encoding_aliases,
    to_string,
    truncate_dirent_title,
    truncate_url_for_log,
)


@pytest.fixture
def ignore_unknown_encoding():
    warc2zim_utils.IGNORE_UNKNOWN_CHARSETS = True
    yield
    warc2zim_utils.IGNORE_UNKNOWN_CHARSETS = False


@dataclass
class EncodedForTest:
    content: str
    encoding: str
    encoded: bytes
    valid: bool

    def __init__(self, content: str, encoding: str):
        self.content = content
        self.encoding = encoding
        try:
            self.encoded = content.encode(encoding)
            self.valid = True
        except ValueError:
            self.valid = False


@pytest.fixture(
    params=[
        "Simple ascii content",
        "A content with non ascii chars éœo€ð",
        "Latin1 contént",
        "Latin2 conteňt",
        "这是中文文本",  # "This is a chinese text" (in chinese)
    ]
)
def content(request):
    yield request.param


@pytest.fixture(
    params=[
        "ascii",
        "utf-8",
        "utf-16",
        "utf-32",
        "latin1",
        "latin2",
        "gb2312",
        "gbk",
    ]
)
def encoding(request):
    yield request.param


@pytest.fixture
def simple_encoded_content(content, encoding):
    return EncodedForTest(content, encoding)


def test_decode_http_header(simple_encoded_content):
    if not simple_encoded_content.valid:
        # Nothing to test
        return
    assert (
        to_string(
            simple_encoded_content.encoded,
            simple_encoded_content.encoding,
            [],
            1024,
            ignore_http_header_charsets=False,
            ignore_content_header_charsets=False,
        )
        == simple_encoded_content.content
    )


def test_decode_bad_http_header(simple_encoded_content):
    if not simple_encoded_content.valid:
        # Nothing to test
        return
    assert (
        to_string(
            simple_encoded_content.encoded,
            # HTTP header always pretend it has been encoded with latin1
            "latin1",
            # but we luckily have the proper "try-charset"
            [simple_encoded_content.encoding],
            1024,
            # and we've disabled the use of HTTP header
            ignore_http_header_charsets=True,
            ignore_content_header_charsets=False,
        )
        == simple_encoded_content.content
    )


@dataclass
class DeclaredHtmlEncodedForTest(EncodedForTest):
    def __init__(self, content: str, encoding: str):
        html_content = f'<html><meta charset="{encoding}"><body>{content}</body></html>'
        super().__init__(html_content, encoding)


@pytest.fixture
def declared_html_encoded_content(content, encoding):
    return DeclaredHtmlEncodedForTest(content, encoding)


def test_decode_html_header(declared_html_encoded_content):
    test_case = declared_html_encoded_content
    if not test_case.valid:
        return
    assert (
        to_string(
            test_case.encoded,
            None,
            [],
            1024,
            ignore_http_header_charsets=False,
            ignore_content_header_charsets=False,
        )
        == test_case.content
    )


@dataclass
class BadlyDeclaredHtmlEncodedForTest(EncodedForTest):
    def __init__(self, content: str, encoding: str):
        # pretend to be encoded with `encoding`
        html_content = f"<html><meta charset={encoding}><body>{content}</body></html>"
        # but in fact you are encoded with ISO-8859-1
        super().__init__(html_content, "ISO-8859-1")


@pytest.fixture
def badly_declared_html_encoded_content(content, encoding):
    return BadlyDeclaredHtmlEncodedForTest(content, encoding)


def test_decode_bad_html_header(badly_declared_html_encoded_content):
    test_case = badly_declared_html_encoded_content
    if not test_case.valid:
        return
    assert (
        to_string(
            test_case.encoded,
            None,
            # Indicate proper charset to use in try-charsets
            ["ISO-8859-1"],
            1024,
            ignore_http_header_charsets=False,
            # Disable charset defined in content first bytes
            ignore_content_header_charsets=True,
        )
        == test_case.content
    )


def test_decode_str(content, encoding):
    result = to_string(
        content,
        encoding,
        [],
        1024,
        ignore_http_header_charsets=False,
        ignore_content_header_charsets=False,
    )
    assert result == content


def test_binary_content():
    content = "Hello, 你好".encode("utf-32")
    content = bytes([0xEF, 0xBB, 0xBF]) + content
    # [0xEF, 0xBB, 0xBF] is a BOM marker for utf-8
    # It will trick chardet to be really confident it is utf-8.
    # However, this cannot be properly decoded using utf-8 ; but a value is still
    # returned, since upstream server promised this is utf-8
    assert to_string(
        content,
        "UTF-8",
        [],
        1024,
        ignore_http_header_charsets=False,
        ignore_content_header_charsets=False,
    )


def test_single_bad_character():
    content = bytes([0xEF, 0xBB, 0xBF]) + b"prem" + bytes([0xC3]) + "ière".encode()
    # [0xEF, 0xBB, 0xBF] is a BOM marker for utf-8-sig
    # 0xC3 is a bad character (nothing in utf-8-sig at this position)
    result = to_string(
        content,
        "utf-8-sig",
        [],
        1024,
        ignore_http_header_charsets=False,
        ignore_content_header_charsets=False,
    )
    assert result == "prem�ière"


def test_decode_charset_to_try(simple_encoded_content):
    if not simple_encoded_content.valid:
        # Nothing to test
        return
    assert (
        to_string(
            simple_encoded_content.encoded,
            None,
            [simple_encoded_content.encoding],
            1024,
            ignore_http_header_charsets=False,
            ignore_content_header_charsets=False,
        )
        == simple_encoded_content.content
    )


def test_decode_weird_encoding_not_declared_not_in_try_list():
    with pytest.raises(ValueError):
        to_string(
            "Latin1 contént".encode("latin1"),
            None,
            ["UTF-8"],
            1024,
            ignore_http_header_charsets=False,
            ignore_content_header_charsets=False,
        )


def test_decode_weird_encoding_not_declared_in_try_list():
    content = "Latin1 contént"
    assert (
        to_string(
            content.encode("latin1"),
            None,
            ["UTF-8", "latin1"],
            1024,
            ignore_http_header_charsets=False,
            ignore_content_header_charsets=False,
        )
        == content
    )


@dataclass
class CharsetsTestData:
    filename: str
    probable_charset: str | None  # probable charset to use
    known_charset: str | None  # charset we know is being used (fake file typically)
    http_charset: (
        str | None
    )  # encoding to pass as http header because file is missing details and encoding is
    # not standard
    expected_strings: list[str]


def get_testdata() -> Generator[CharsetsTestData]:
    data = json.loads(
        (Path(__file__).parent / "encodings" / "definition.json").read_bytes()
    )
    for file in data["files"]:
        yield CharsetsTestData(
            filename=file["filename"],
            probable_charset=file.get("probable_charset", None),
            known_charset=file.get("known_charset", None),
            http_charset=file.get("http_charset", None),
            expected_strings=file.get("expected_strings", []),
        )


def get_testdata_id(test_data: CharsetsTestData) -> str:
    return test_data.filename


@pytest.mark.parametrize("testdata", list(get_testdata()), ids=get_testdata_id)
def test_decode_files(testdata: CharsetsTestData):
    result = to_string(
        (Path(__file__).parent / "encodings" / testdata.filename).read_bytes(),
        testdata.http_charset,
        ["UTF-8", "latin1"],
        1024,
        ignore_http_header_charsets=False,
        ignore_content_header_charsets=False,
    )
    for expected_string in testdata.expected_strings:
        assert expected_string in result


def test_decode_charset_too_far_away_without_fallback():
    content = '<html><meta charset="latin1"><body>content</body></html>'
    with pytest.raises(ValueError, match="No suitable charset"):
        to_string(
            content.encode("latin1"),
            None,
            [],
            24,
            ignore_http_header_charsets=False,
            ignore_content_header_charsets=False,
        )


def test_decode_charset_too_far_away_with_fallback():
    content = '<html><meta charset="latin1"><body>content</body></html>'
    assert (
        to_string(
            content.encode("latin1"),
            None,
            ["latin1"],
            24,
            ignore_http_header_charsets=False,
            ignore_content_header_charsets=False,
        )
        == content
    )


def test_decode_charset_far_away():
    content = (
        f'<html>{"".join("-" for i in range(1024))}<meta charset="latin1">'
        "<body>content</body></html>"
    )
    assert (
        to_string(
            content.encode("latin1"),
            None,
            [],
            1200,
            ignore_http_header_charsets=False,
            ignore_content_header_charsets=False,
        )
        == content
    )


def test_decode_charset_too_far_away_with_alias():
    content = '<html><meta charset="foo"><body>content</body></html>'
    set_encoding_aliases({"foo": "latin1"})
    to_string(
        content.encode("latin1"),
        None,
        [],
        1024,
        ignore_http_header_charsets=False,
        ignore_content_header_charsets=False,
    )


def test_decode_charset_too_far_away_without_proper_alias():
    content = '<html><meta charset="foo"><body>content</body></html>'
    set_encoding_aliases({"bar": "latin1"})
    with pytest.raises(LookupError, match="unknown encoding: foo"):
        to_string(
            content.encode("latin1"),
            None,
            [],
            1024,
            ignore_http_header_charsets=False,
            ignore_content_header_charsets=False,
        )


def test_decode_charset_with_ignore_unknown_encodings(
    ignore_unknown_encoding,  # noqa: ARG001
):
    content = '<html><meta charset="foo"><body>content</body></html>'
    set_encoding_aliases({"bar": "latin1"})
    with pytest.raises(ValueError, match="No suitable charset found"):
        to_string(
            content.encode("latin1"),
            None,
            [],
            1024,
            ignore_http_header_charsets=False,
            ignore_content_header_charsets=False,
        )


def test_decode_charset_with_ignore_unknown_encodings_charsets_to_try(
    ignore_unknown_encoding,  # noqa: ARG001
):
    content = '<html><meta charset="foo"><body>content</body></html>'
    set_encoding_aliases({"bar": "latin1"})
    assert (
        to_string(
            content.encode("latin1"),
            None,
            ["utf-8"],
            1024,
            ignore_http_header_charsets=False,
            ignore_content_header_charsets=False,
        )
        == content
    )


@pytest.mark.parametrize(
    "alias, expected",
    [
        ("ansi", "windows-1252"),
        ("65001", "utf-8"),
        ("iso-utf-8", "utf-8"),
        ("u", "utf-8"),
        ("unicode", "utf-8"),
        ("utf-8", "utf-8"),
        ("utf-08", "utf-8"),
        ("utf-f", "utf-8"),
        ("utp-8", "utf-8"),
        ("windows-8859-1", "iso-8859-1"),
        ("iso88591", "iso-8859-1"),
        ("   uNiCoDe    ", "utf-8"),
        ("   U    ", "utf-8"),
        ("UNICODE", "utf-8"),
    ],
)
def test_default_encoding_aliases(alias, expected):
    assert get_encoding_by_alias(alias) == expected


def test_get_unknown_encoding():
    assert get_encoding_by_alias("unKnown") == "unknown"


@pytest.mark.parametrize(
    "alias",
    [
        "iso-8859&#8211;1",
        "iso-8859&#x2013;1",
        "iso-8859&#X2013;1",
        "iso-8859&ndash;1",
        "iso-8859&mdash;1",
        "iso-8859&minus;1",
        "iso-8859&#8722;1",
        "iso-8859&#00173;1",
        "iso-8859\u20131",
        "iso-8859\u20141",
        "iso-8859\u22121",
        "ISO\u20138859\u20131",
        "iso&#8211;8859&mdash;1",
        "iso&#8211;8859&#x2013;1",
        "ISO\u20138859&#8211;1",
    ],
)
def test_encoding_alias_with_strange_dashes(alias):
    assert get_encoding_by_alias(alias) == "iso-8859-1"


@pytest.mark.parametrize(
    "alias",
    ["iso-8859-1", "utf-8", "windows-1252", "shift_jis", "euc-kr", "gb2312", "ascii"],
)
def test_encoding_alias_without_strange_dashes_unchanged(alias):
    assert get_encoding_by_alias(alias) == alias


@pytest.mark.parametrize(
    "text, expected",
    [
        ('<meta charset="iso-8859&#8211;1" />', "iso-8859&#8211;1"),
        (
            (
                '<meta http-equiv="content-type" '
                'content="text/html; charset=iso-8859&#8211;1" />'
            ),
            "iso-8859&#8211;1",
        ),
        ("charset=iso-8859&#x2013;1", "iso-8859&#x2013;1"),
        ("charset=iso-8859&ndash;1", "iso-8859&ndash;1"),
        ("charset=iso&#8211;8859&#8211;1", "iso&#8211;8859&#8211;1"),
        ("charset=iso-8859\u20131", "iso-8859\u20131"),
        ("charset='iso-8859\u20141'", "iso-8859\u20141"),
        ("text/html; charset=utf-8", "utf-8"),
        ("charset=utf-8&amp;foo=bar", "utf-8"),
        ("charset=utf-8&#38;foo=bar", "utf-8"),
    ],
)
def test_encoding_regex_with_strange_dashes(text, expected):
    match = warc2zim_utils.ENCODING_RE.search(text)
    assert match
    assert match.group("encoding") == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("text/html; charset=hz-gb-2312", "hz-gb-2312"),
        ("text/html; charset=mac-cyrillic", "mac-cyrillic"),
        ('<meta charset="mac-cyrillic" />', "mac-cyrillic"),
        ("charset='x-sjis'", "x-sjis"),
        ("charset=X-SJIS", "X-SJIS"),
    ],
)
def test_encoding_regex_with_lowercase_x_y_z(text, expected):
    match = warc2zim_utils.ENCODING_RE.search(text)
    assert match
    assert match.group("encoding") == expected


@pytest.mark.parametrize(
    "charset_decl",
    [
        '<meta charset="mac-cyrillic" />',
        "<meta http-equiv='content-type' content='text/html; charset=mac-cyrillic'>",
    ],
)
def test_decode_html_header_with_lowercase_x_y_z(charset_decl):
    content = "Привет"
    encoded = (
        f"<html><head>{charset_decl}</head><body>{content}</body></html>"
    ).encode("mac-cyrillic")
    result = to_string(
        encoded,
        None,
        [],
        1024,
        ignore_http_header_charsets=False,
        ignore_content_header_charsets=False,
    )
    assert content in result


def test_decode_http_header_with_lowercase_x_y_z():
    content = "Привет"
    record = ArcWarcRecord(
        "warc",
        "response",
        StatusAndHeaders("WARC/1.1", headers=[]),
        io.BytesIO(b""),
        StatusAndHeaders(
            "HTTP/1.1 200 OK",
            headers=[("Content-Type", "text/html; charset=mac-cyrillic")],
        ),
        "application/http; msgtype=response",
        0,
    )
    http_encoding = get_record_encoding(record)
    assert http_encoding == "mac-cyrillic"
    result = to_string(
        content.encode("mac-cyrillic"),
        http_encoding,
        [],
        1024,
        ignore_http_header_charsets=False,
        ignore_content_header_charsets=True,
    )
    assert result == content


@pytest.mark.parametrize(
    "dash",
    ["&#8211;", "&#x2013;", "&ndash;", "&#8212;", "&minus;"],
)
def test_decode_html_header_with_strange_dash(dash):
    content = "Latin1 contént"
    encoded = (
        "<html><head>"
        '<meta http-equiv="content-type" '
        f'content="text/html; charset=iso-8859{dash}1" />'
        f"</head><body>{content}</body></html>"
    ).encode("latin1")
    result = to_string(
        encoded,
        None,
        [],
        1024,
        ignore_http_header_charsets=False,
        ignore_content_header_charsets=False,
    )
    assert content in result


@pytest.mark.parametrize(
    "alias, expected",
    [
        ("Unicode", "latin1"),
        ("unicode", "latin1"),
    ],
)
def test_override_default_encoding_alias(alias, expected):
    set_encoding_aliases({"unicode": "latin1"})
    assert get_encoding_by_alias(alias) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Simple ascii content", "Simple ascii content"),
        (
            "A content with non ascii chars éœo€ð",
            "A content with non ascii chars éœo€ð",
        ),
        ("lone high surrogate \udbff end", "lone high surrogate � end"),
        ("lone low surrogate \udc00 end", "lone low surrogate � end"),
        ("several \ud800 lone \udfff surrogates", "several � lone � surrogates"),
        ("a valid astral char 𐀀 is kept", "a valid astral char 𐀀 is kept"),
        ("", ""),
    ],
)
def test_remove_unicode_surrogates(text, expected):
    result = remove_unicode_surrogates(text)
    assert result == expected
    # the result must always be encodable as valid UTF-8
    result.encode("UTF-8")


class _FakeRecord:
    def __init__(self, headers: list[tuple[str, str]]):
        self.http_headers = StatusAndHeaders("200 OK", headers)


@pytest.mark.parametrize(
    "disposition, expected",
    [
        pytest.param('attachment; filename="Milne.pdf"', "Milne.pdf", id="quoted"),
        pytest.param("attachment; filename=Milne.pdf", "Milne.pdf", id="unquoted"),
        pytest.param(
            "attachment; filename*=UTF-8''Mi%C3%A9.pdf", "Mié.pdf", id="rfc5987"
        ),
        pytest.param(
            'attachment; filename="../../etc/passwd.pdf"', "passwd.pdf", id="path"
        ),
        pytest.param('attachment; filename=""', None, id="empty"),
        pytest.param('attachment; filename="."', None, id="dot"),
        pytest.param('attachment; filename=".."', None, id="dotdot"),
        pytest.param('attachment; filename="   "', None, id="whitespace"),
        pytest.param("attachment", None, id="no_filename"),
        pytest.param(None, None, id="no_header"),
    ],
)
def test_get_record_download_filename(disposition, expected):
    headers = [("Content-Disposition", disposition)] if disposition is not None else []
    assert (
        warc2zim_utils.get_record_download_filename(
            _FakeRecord(headers)  # pyright: ignore[reportArgumentType]
        )
        == expected
    )


def test_get_record_download_filename_no_http_headers():
    class _FakeRecordNoHeaders:
        http_headers = None

    assert (
        warc2zim_utils.get_record_download_filename(
            _FakeRecordNoHeaders()  # pyright: ignore[reportArgumentType]
        )
        is None
    )


def test_get_record_download_filename_exception(monkeypatch):
    def mock_get_filename(_self: object):
        raise ValueError("corrupt")

    monkeypatch.setattr(Message, "get_filename", mock_get_filename)
    headers = [("Content-Disposition", 'attachment; filename="test.pdf"')]
    assert (
        warc2zim_utils.get_record_download_filename(
            _FakeRecord(headers)  # pyright: ignore[reportArgumentType]
        )
        is None
    )


@pytest.mark.parametrize(
    "content_type, expected",
    [
        pytest.param("text/html", "text/html", id="plain"),
        pytest.param("text/html; charset=UTF-8", "text/html", id="with_charset"),
        pytest.param(
            "application/xhtml+xml;charset=utf-8",
            "application/xhtml+xml",
            id="no_space_before_params",
        ),
        pytest.param("Text/HTML", "text/html", id="mixed_case"),
        pytest.param("  text/html  ; charset=UTF-8", "text/html", id="whitespaces"),
        pytest.param("", "", id="empty"),
    ],
)
def test_get_record_mime_type(content_type, expected):
    record = ArcWarcRecord(
        "warc",
        "response",
        StatusAndHeaders("WARC/1.1", headers=[]),
        io.BytesIO(b""),
        StatusAndHeaders("HTTP/1.1 200 OK", headers=[("Content-Type", content_type)]),
        "application/http; msgtype=response",
        0,
    )
    assert get_record_mime_type(record) == expected


@pytest.mark.parametrize(
    "url, expected",
    [
        pytest.param("data:image/jpeg;base64,/9j/4AAQ", True, id="valid_data_uri"),
        pytest.param("image/jpeg;base64,/9j/4AAQ", True, id="missing_scheme_rel"),
        pytest.param("/image/png;base64,iVBORw0KGgo=", True, id="missing_scheme_abs"),
        pytest.param(
            "https://istmat.org/node/image/jpeg;base64,/9j/4AAQSkZJRg==",
            True,
            id="resolved_http_url",
        ),
        pytest.param(
            "https://example.com/a/image/svg+xml;charset=utf-8;base64,PHN2Zz4=",
            True,
            id="mediatype_with_charset_param",
        ),
        pytest.param(
            "https://example.com/image/png;charset=a,b;base64,AAA",
            True,
            id="mediatype_with_comma_in_param",
        ),
        pytest.param(
            "https://example.com/a/image/png;base64,AAAA?w=10",
            True,
            id="resolved_http_url_with_query",
        ),
        pytest.param(
            "https://example.com/viewer?src=https://cdn.x.com/image/png;base64,AAAA",
            False,
            id="inline_data_in_query_src",
        ),
        pytest.param(
            "https://example.com/p?next=/image/png;base64,AAAA",
            False,
            id="inline_data_in_query_next",
        ),
        pytest.param("https://example.com/images/pic.jpg", False, id="normal_image"),
        pytest.param(
            "https://example.com/not-a-mime;base64,YWJj",
            False,
            id="non_mediatype_prefix",
        ),
        pytest.param("https://example.com/image/jpeg;base64,", False, id="empty_data"),
        pytest.param("", False, id="empty_string"),
    ],
)
def test_is_inline_data_url(url, expected):
    assert is_inline_data_url(url) is expected


def test_is_zim_path_too_long():
    assert not is_zim_path_too_long(ZimPath("a" * MAX_ZIM_PATH_BYTES))
    assert is_zim_path_too_long(ZimPath("a" * (MAX_ZIM_PATH_BYTES + 1)))
    assert is_zim_path_too_long(ZimPath("é" * (MAX_ZIM_PATH_BYTES // 2 + 1)))


def test_truncate_dirent_title():
    path = "example.com/page"
    assert truncate_dirent_title(path, "Short") == "Short"
    assert truncate_dirent_title(path, path) == path

    long_path = "a" * MAX_ZIM_PATH_BYTES
    assert truncate_dirent_title(long_path, "Title") == ""

    near_limit_path = "a" * (MAX_ZIM_DIRENT_BYTES - 4)
    truncated = truncate_dirent_title(near_limit_path, "ééé")
    assert (
        len(near_limit_path.encode("utf-8")) + 1 + len(truncated.encode("utf-8"))
        <= MAX_ZIM_DIRENT_BYTES
    )
    assert truncated == "é"


def test_truncate_url_for_log():
    assert truncate_url_for_log("https://example.com", max_len=30) == (
        "https://example.com"
    )
    assert truncate_url_for_log("https://example.com/abcdef", max_len=10) == (
        "https://ex..."
    )


class _FakeRecordWithType:
    def __init__(
        self,
        rec_type: str,
        http_headers: StatusAndHeaders | None,
        rec_headers: StatusAndHeaders | None = None,
    ):
        self.rec_type = rec_type
        self.http_headers = http_headers
        self.rec_headers = rec_headers


def test_get_status_code_response():
    record = _FakeRecordWithType("response", StatusAndHeaders("200 OK", []))
    assert (
        warc2zim_utils.get_status_code(record)  # pyright: ignore[reportArgumentType]
        == HTTPStatus.OK
    )


def test_get_status_code_revisit_reads_embedded_http_headers():
    # a revisit record never has an HTTP status line on its WARC-level
    # rec_headers ; the status must be read from the embedded original
    # response headers instead
    record = _FakeRecordWithType(
        "revisit",
        http_headers=StatusAndHeaders("200 OK", []),
        rec_headers=StatusAndHeaders("WARC/1.0", []),
    )
    assert (
        warc2zim_utils.get_status_code(record)  # pyright: ignore[reportArgumentType]
        == HTTPStatus.OK
    )


def test_get_status_code_revisit_without_http_headers():
    record = _FakeRecordWithType("revisit", http_headers=None)
    assert (
        warc2zim_utils.get_status_code(record)  # pyright: ignore[reportArgumentType]
        is None
    )


@pytest.mark.parametrize(
    "status_code,expected",
    [
        # 4xx/5xx are processable now: browsers render such a body exactly like a
        # 200 when one is present, there is no status-level reason to exclude it
        (HTTPStatus.BAD_REQUEST, True),
        (HTTPStatus.NOT_FOUND, True),
        (HTTPStatus.INTERNAL_SERVER_ERROR, True),
        (HTTPStatus.SERVICE_UNAVAILABLE, True),
        # still excluded: no final status / no meaningful body by spec
        (HTTPStatus.CONTINUE, False),
        (HTTPStatus.NO_CONTENT, False),
        (HTTPStatus.NOT_MODIFIED, False),
        # still fine: standard success / processable redirect statuses
        (HTTPStatus.OK, True),
        (HTTPStatus.FOUND, True),
        (None, False),
    ],
)
def test_can_process_status_code(status_code, expected):
    assert warc2zim_utils.can_process_status_code(status_code) == expected


@pytest.mark.parametrize(
    "declared_mime,content,expected_mime",
    [
        ("text/html", b"%PDF-1.4 binary data", "application/pdf"),
        ("text/html", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", "image/png"),
        ("text/html", b"\xff\xd8\xff\xe0\x00\x10JFIF", "image/jpeg"),
        ("text/html", b"GIF89a\x01\x00\x01\x00", "image/gif"),
        (
            "text/html",
            b"RIFF\x14\x00\x00\x00WEBPVP8 \n\x00\x00\x00",
            "image/webp",
        ),
        (
            "text/html",
            (
                b'<?xml version="1.0" encoding="UTF-8"?>\n'
                b"<!DOCTYPE html><html><body>ok</body></html>"
            ),
            "text/html",
        ),
        ("", b"%PDF-1.4 binary data", "application/pdf"),
        ("text/plain", b"%PDF-1.4 binary data", "application/pdf"),
        ("application/octet-stream", b"%PDF-1.4 binary data", "application/pdf"),
        ("application/pdf", b"%PDF-1.4 binary data", "application/pdf"),
        (
            "text/html",
            b"<!DOCTYPE html><html><body>regular page</body></html>",
            "text/html",
        ),
    ],
)
def test_resolve_record_mime_type(declared_mime, content, expected_mime):
    record = _FakeRecordWithType(
        "response",
        http_headers=StatusAndHeaders("200 OK", [("Content-Type", declared_mime)]),
        rec_headers=StatusAndHeaders(
            "WARC/1.0", [("WARC-Target-URI", "https://example.com/test")]
        ),
    )
    assert (
        warc2zim_utils.resolve_record_mime_type(record, content)  # pyright: ignore[reportArgumentType]
        == expected_mime
    )


def test_resolve_record_mime_type_exception(monkeypatch):
    def mock_get_content_mimetype(_content):
        raise RuntimeError("magic failure")

    monkeypatch.setattr(
        warc2zim_utils, "get_content_mimetype", mock_get_content_mimetype
    )
    record = _FakeRecordWithType(
        "response",
        http_headers=StatusAndHeaders("200 OK", [("Content-Type", "text/html")]),
        rec_headers=StatusAndHeaders(
            "WARC/1.0", [("WARC-Target-URI", "https://example.com/test")]
        ),
    )
    assert (
        warc2zim_utils.resolve_record_mime_type(record, b"some content")  # pyright: ignore[reportArgumentType]
        == "text/html"
    )


@pytest.mark.parametrize(
    "encoding",
    [
        pytest.param("br", id="lowercase_br"),
        pytest.param("BR", id="uppercase_br"),
    ],
)
def test_get_record_content_brotli_decompression(encoding: str):
    """Verify that a WARC record with Content-Encoding: br is properly decompressed."""
    raw_content = (
        b"<!DOCTYPE html><html><body><h1>Brotli compressed text</h1></body></html>"
    )
    compressed_content = brotlicffi.compress(raw_content)

    record = ArcWarcRecord(
        "warc",
        "response",
        StatusAndHeaders(
            "WARC/1.1",
            headers=[("WARC-Target-URI", "https://example.com/brotli-test")],
        ),
        io.BytesIO(compressed_content),
        StatusAndHeaders(
            "HTTP/1.1 200 OK",
            headers=[
                ("Content-Type", "text/html; charset=utf-8"),
                ("Content-Encoding", encoding),
            ],
        ),
        "application/http; msgtype=response",
        len(compressed_content),
    )

    assert get_record_content(record) == raw_content


def test_get_record_content_brotli_from_warc():
    """Verify decompressing a real Brotli-encoded record from a WARC file."""
    warc_path = Path(__file__).parent / "data" / "single-page-test.warc"
    found = False
    with open(warc_path, "rb") as f:
        for record in ArchiveIterator(f):
            if record.rec_type == "response":
                enc = record.http_headers.get_header("content-encoding")
                if enc and enc.lower() == "br":
                    content = get_record_content(record)
                    assert len(content) > 0
                    assert content.startswith(b"<!DOCTYPE html>") or content.startswith(
                        b"{\n"
                    )
                    found = True
                    break
    assert found


@pytest.mark.parametrize(
    "value,expected",
    [
        # WARC 1.0: the only form the spec requires
        ("2026-12-04T13:41:16Z", date(2026, 12, 4)),
        # WARC 1.1 also allows fractional seconds, of any precision
        ("2026-12-04T13:41:16.4Z", date(2026, 12, 4)),
        ("2026-12-04T13:41:16.433Z", date(2026, 12, 4)),
        ("2026-12-04T13:41:16.123456Z", date(2026, 12, 4)),
        ("2026-12-04T13:41:16.123456789Z", date(2026, 12, 4)),
        # forms seen from various writers
        ("2026-12-04T13:41:16+00:00", date(2026, 12, 4)),
        ("2026-12-04T13:41:16.433+00:00", date(2026, 12, 4)),
        ("2026-12-04T13:41:16", date(2026, 12, 4)),
        ("2026-12-04", date(2026, 12, 4)),
        # a lowercase z is not allowed by either WARC spec, but is accepted since
        # python-dateutil used to accept it and it costs nothing
        ("2026-12-04T13:41:16z", date(2026, 12, 4)),
    ],
)
def test_parse_warc_date(value, expected):
    assert parse_warc_date(value) == expected


def test_parse_warc_date_keeps_the_local_day_of_an_offset():
    """The date is taken as written, not shifted to UTC

    This matches what python-dateutil's isoparse did, so WARC start/end metadata
    is unchanged by dropping that dependency.
    """
    assert parse_warc_date("2026-12-04T01:30:00+05:00") == date(2026, 12, 4)
    assert parse_warc_date("2026-12-04T23:30:00-05:00") == date(2026, 12, 4)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "not a date",
        "20261204134116",  # ISO 8601 basic format, which isoparse rejected too
    ],
)
def test_parse_warc_date_rejects_what_it_cannot_parse(value):
    with pytest.raises(ValueError):
        parse_warc_date(value)
