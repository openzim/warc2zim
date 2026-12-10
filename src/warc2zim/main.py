#!/usr/bin/env python
# vim: ai ts=4 sts=4 et sw=4 nu

import re
import sys
from argparse import ArgumentParser, ArgumentTypeError

from warc2zim.converter import Converter
from warc2zim.directory_forms import parse_forms
from warc2zim.utils import get_version


def _parse_directory_redirect_forms(value: str) -> list[str]:
    """parse_forms(), reporting a bad value as a usage error"""
    try:
        return parse_forms(value)
    except ValueError as exc:
        raise ArgumentTypeError(str(exc)) from exc


def _compile_regex(value: str) -> re.Pattern[str]:
    """Compile a regex CLI argument, reporting invalid patterns to argparse."""
    try:
        return re.compile(value)
    except re.error as exc:
        raise ArgumentTypeError(f"invalid regex {value!r}: {exc}") from exc


def _create_arguments_parser() -> ArgumentParser:
    parser = ArgumentParser(description="Create ZIM files from WARC files")

    parser.add_argument("-V", "--version", action="version", version=get_version())
    parser.add_argument("-v", "--verbose", action="store_true")

    parser.add_argument(
        "inputs",
        nargs="*",
        help="""Paths of directories and/or files to be included in
                                the WARC file.""",
    )

    parser.add_argument(
        "-u",
        "--url",
        help="""The main url that should be loaded in the viewer on init""",
    )

    parser.add_argument(
        "-i",
        "--include-domains",
        action="append",
        help="Limit ZIM file to URLs from only certain domains. "
        "If not set, all URLs in the input WARCs are included.",
    )

    parser.add_argument(
        "--zim-exclude-regex",
        action="append",
        type=_compile_regex,
        default=[],
        help="Regex of ZIM paths to not include in the ZIM. Can be repeated. "
        "It is matched against the full normalized ZIM path, including the "
        "internal `-/` replay prefix.",
    )

    parser.add_argument(
        "--ignore-default-zim-exclude-regex",
        action="store_true",
        default=False,
        help="Do not apply the default ZIM path exclusion regexes. "
        "Regexes passed with --zim-exclude-regex are still applied.",
    )

    parser.add_argument(
        "-f",
        "--favicon",
        help="URL for Favicon for Main Page. "
        "If unspecified, will attempt to use from main page. "
        "If not found in the ZIM, will attempt to load directly",
    )

    parser.add_argument(
        "--pages-metadata",
        help="Path to crawler pages.jsonl metadata file. "
        "Its favicon is used if --favicon is not set. "
        "If unspecified, will attempt to auto-discover it",
        default="",
    )

    parser.add_argument(
        "--custom-css",
        help="URL or path to a CSS file to be added to ZIM "
        "and injected on every HTML page",
    )

    # output
    parser.add_argument("--name", help="ZIM Name metadata", default="", required=True)
    parser.add_argument("--output", help="Output directory", default="/output")
    parser.add_argument("--zim-file", help="ZIM Filename", default="")

    # optional metadata
    parser.add_argument("--title", help="ZIM Title", default="")
    parser.add_argument(
        "--description", help="ZIM Description (<=30 chars)", default="-"
    )
    parser.add_argument("--long-description", help="Longer description (<=4K chars)")
    parser.add_argument(
        "--tags",
        help="List of ZIM Tags, single string with individual tags separated by a "
        "semicolon.",
        default="",
    )
    parser.add_argument(
        "--lang",
        help="ZIM Language (should be a ISO-639-3 language code). "
        "If unspecified, will attempt to detect from main page, or use 'eng'",
        default="",
    )
    parser.add_argument("--publisher", help="ZIM publisher", default="openZIM")
    parser.add_argument("--creator", help="ZIM creator", default="-")
    parser.add_argument("--source", help="ZIM source", default="")

    parser.add_argument(
        "--progress-file",
        help="Output path to write progress to. Relative to output if not absolute",
        default="",
    )

    parser.add_argument(
        "--scraper-suffix",
        help="Additional string to append as a suffix to ZIM Scraper metadata, in "
        "addition to regular warc2zim value",
    )

    parser.add_argument(
        "--continue-on-error",
        help="Dev feature: do not stop on WARC record processing issue, continue with "
        "next record",
        action="store_true",
    )

    parser.add_argument(
        "--failed-items",
        help="Directory where failed item(s) will be stored. Either absolute path or "
        "relative to output directory",
        default="fails",
    )

    parser.add_argument(
        "--disable-metadata-checks",
        help="Disable validity checks of metadata according to openZIM conventions",
        action="store_true",
        default=False,
        dest="disable_metadata_checks",
    )

    parser.add_argument(
        "--charsets-to-try",
        help="List of charsets to try decode content when charset is not defined at "
        "document or HTTP level. Single string, values separated by a comma. Default: "
        "UTF-8,ISO-8859-1",
        default="UTF-8,ISO-8859-1",
    )

    parser.add_argument(
        "--ignore-content-header-charsets",
        help="Ignore the charsets specified in content headers - first bytes - "
        "typically because they are wrong",
        action="store_true",
        default=False,
    )

    parser.add_argument(
        "--content-header-bytes-length",
        help="How many bytes to consider when searching for content charsets in header",
        type=int,
        default=1024,
    )

    parser.add_argument(
        "--ignore-http-header-charsets",
        help="Ignore the charsets specified in HTTP `Content-Type` headers, typically "
        "because they are wrong",
        action="store_true",
        default=False,
    )

    parser.add_argument(
        "--ignore-unknown-charsets",
        help="When encountering an unknown charsets content or HTTP header, do not fail"
        " but try --charsets-to-try for potential match",
        action="store_true",
        default=False,
    )

    parser.add_argument(
        "--encoding-aliases",
        help="List of encoding/charset aliases to decode WARC content. Aliases are used"
        " when the encoding specified in upstream server exists in Python under a"
        " different name. This parameter has the format alias_encoding=python_encoding."
        " This parameter is single string, multiple values are separated by a comma, "
        " like in alias1=encoding1,alias2=encoding2.",
        type=lambda argument_value: {
            alias_encoding.lower().strip(): python_encoding.lower().strip()
            for alias_encoding, python_encoding in (
                encoding.split("=") for encoding in argument_value.split(",")
            )
        },
        default={},
    )

    parser.add_argument(
        "--directory-redirect-forms",
        help="Forms a directory URL may take on the website, most canonical first,"
        " e.g. `/,index.html`: every form missing from the ZIM gets a redirect to the"
        " first one which is present. See README for details. Disabled by default.",
        type=_parse_directory_redirect_forms,
        default=[],
    )

    parser.add_argument(
        "--overwrite",
        help="Overwrite existing ZIM file if it exists",
        action="store_true",
        default=False,
    )

    return parser


def main(raw_args=None):
    parser = _create_arguments_parser()

    args = parser.parse_args(args=raw_args)
    converter = Converter(args)
    return converter.run()


if __name__ == "__main__":
    sys.exit(main())
