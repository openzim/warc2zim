import json
import tempfile
import time

import pytest
from warcio.statusandheaders import StatusAndHeaders
from zimscraperlib.rewriting.url_rewriting import ZimPath

from warc2zim.converter import Converter
from warc2zim.main import _create_arguments_parser


@pytest.mark.parametrize(
    "inputs, warc_files",
    [
        pytest.param([], [], id="empty_array"),
        pytest.param(["foo.warc.gz"], ["foo.warc.gz"], id="one_file"),
        pytest.param(
            [
                "rec-f9c30d949953-20240724035746176-0.warc.gz",
                "rec-f9c30d949953-20240724045846176-0.warc.gz",
            ],
            None,  # no change
            id="two_already_sorted",
        ),
        pytest.param(
            [
                "rec-f9c30d949953-20240724045846176-0.warc.gz",
                "rec-f9c30d949953-20240724035746176-0.warc.gz",
            ],
            [
                "rec-f9c30d949953-20240724035746176-0.warc.gz",
                "rec-f9c30d949953-20240724045846176-0.warc.gz",
            ],
            id="two_not_sorted",
        ),
        pytest.param(
            [
                "aaaa/rec-f9c30d949953-20240724045846176-0.warc.gz",
                "bbb/rec-f9c30d949953-20240724035746176-0.warc.gz",
            ],
            [
                "bbb/rec-f9c30d949953-20240724035746176-0.warc.gz",
                "aaaa/rec-f9c30d949953-20240724045846176-0.warc.gz",
            ],
            id="two_not_sorted_in_random_unsorted_dirs",
        ),
    ],
)
def test_sort_warc_files(inputs, warc_files):
    parser = _create_arguments_parser()
    tmpdir = tempfile.mkdtemp()
    args = parser.parse_args(["--name", "foo", "--output", tmpdir])
    args.inputs = inputs
    conv = Converter(args)
    assert conv.warc_files == (warc_files if warc_files else inputs)


class _FakeRecord:
    def __init__(self, headers: list[tuple[str, str]] | None):
        self.http_headers = (
            StatusAndHeaders("200 OK", headers) if headers is not None else None
        )


@pytest.mark.parametrize(
    "path, mimetype, headers, expected",
    [
        pytest.param(
            "example.com/download?id=123",
            "application/pdf",
            [("Content-Disposition", 'attachment; filename="book.pdf"')],
            "example.com/download?id=123/book.pdf",
            id="appends_filename",
        ),
        pytest.param(
            "example.com/download/book.pdf",
            "application/pdf",
            [("Content-Disposition", 'attachment; filename="book.pdf"')],
            None,
            id="already_ends_with_filename",
        ),
        pytest.param(
            "example.com/index.html",
            "text/html",
            [("Content-Disposition", 'attachment; filename="index.html"')],
            None,
            id="ignores_text",
        ),
        pytest.param(
            "example.com/script.js",
            "application/javascript",
            [("Content-Disposition", 'attachment; filename="script.js"')],
            None,
            id="ignores_javascript",
        ),
        pytest.param(
            "example.com/data.json",
            "application/json",
            [("Content-Disposition", 'attachment; filename="data.json"')],
            None,
            id="ignores_json",
        ),
        pytest.param(
            "example.com/download?id=123",
            "application/pdf",
            None,
            None,
            id="no_headers",
        ),
    ],
)
def test_get_download_zim_path(path, mimetype, headers, expected):
    record = _FakeRecord(headers)
    result = Converter.get_download_zim_path(record, ZimPath(path), mimetype)  # pyright: ignore[reportArgumentType]
    assert result == (ZimPath(expected) if expected else None)


def test_update_stats_throttling(tmp_path, monkeypatch):
    stats_file = tmp_path / "progress.json"
    args = _create_arguments_parser().parse_args(
        [
            "--name",
            "test",
            "--output",
            str(tmp_path),
            "--progress-file",
            str(stats_file),
        ]
    )
    conv = Converter(args)
    conv.total_records = 100

    now = 1.0
    monkeypatch.setattr(time, "monotonic", lambda: now)

    conv.processed_records = 10
    conv.update_stats()
    assert json.loads(stats_file.read_text()) == {"processed": 10, "total": 100}

    now = 3.0
    conv.processed_records = 20
    conv.update_stats()
    assert json.loads(stats_file.read_text()) == {"processed": 10, "total": 100}

    conv.update_stats(force=True)
    assert json.loads(stats_file.read_text()) == {"processed": 20, "total": 100}

    now = 8.0
    conv.processed_records = 30
    conv.update_stats()
    assert json.loads(stats_file.read_text()) == {"processed": 30, "total": 100}


def _parse_args(tmp_path, *extra_args):
    return _create_arguments_parser().parse_args(
        ["--name", "test", "--output", str(tmp_path), *extra_args]
    )


def test_zim_exclude_regex_defaults(tmp_path):
    args = _parse_args(tmp_path)
    assert args.zim_exclude_regex == []
    assert args.ignore_default_zim_exclude_regex is False


def test_zim_exclude_regex_is_repeatable_and_compiled(tmp_path):
    args = _parse_args(
        tmp_path,
        "--zim-exclude-regex",
        r"^-/example\.com/ads/",
        "--zim-exclude-regex",
        r"/tracking$",
    )
    assert [regex.pattern for regex in args.zim_exclude_regex] == [
        r"^-/example\.com/ads/",
        r"/tracking$",
    ]


def test_zim_exclude_regex_rejects_invalid_regex(tmp_path):
    with pytest.raises(SystemExit):
        _parse_args(tmp_path, "--zim-exclude-regex", "[")


def test_default_zim_exclude_regex(tmp_path):
    conv = Converter(_parse_args(tmp_path))
    assert conv.is_zim_path_excluded(
        ZimPath("-/challenges.cloudflare.com/cdn-cgi/challenge-platform")
    )
    assert not conv.is_zim_path_excluded(ZimPath("-/example.com/"))
    assert not conv.is_zim_path_excluded(
        ZimPath("-/example.com/challenges.cloudflare.com")
    )


def test_ignore_default_zim_exclude_regex(tmp_path):
    conv = Converter(_parse_args(tmp_path, "--ignore-default-zim-exclude-regex"))
    assert not conv.is_zim_path_excluded(
        ZimPath("-/challenges.cloudflare.com/cdn-cgi/challenge-platform")
    )


def test_custom_zim_exclude_regex(tmp_path):
    conv = Converter(
        _parse_args(
            tmp_path,
            "--zim-exclude-regex",
            r"^-/example\.com/private/",
        )
    )
    assert conv.is_zim_path_excluded(ZimPath("-/example.com/private/page"))
    assert not conv.is_zim_path_excluded(ZimPath("-/example.com/public/page"))


def test_custom_zim_exclude_regex_with_ignored_defaults(tmp_path):
    conv = Converter(
        _parse_args(
            tmp_path,
            "--ignore-default-zim-exclude-regex",
            "--zim-exclude-regex",
            r"^-/example\.com/private/",
        )
    )
    assert not conv.is_zim_path_excluded(
        ZimPath("-/challenges.cloudflare.com/cdn-cgi/challenge-platform")
    )
    assert conv.is_zim_path_excluded(ZimPath("-/example.com/private/page"))


def test_main_page_is_never_excluded(tmp_path):
    conv = Converter(
        _parse_args(
            tmp_path,
            "--url",
            "https://example.com/",
            "--zim-exclude-regex",
            r"^-/example\.com/",
        )
    )
    assert conv.main_path is not None
    assert not conv.is_zim_path_excluded(conv.main_path)
    assert conv.is_zim_path_excluded(ZimPath("-/example.com/other"))
