import pytest
from zimscraperlib.rewriting.url_rewriting import REPLAY_MARKER, ZimPath

from warc2zim.directory_forms import (
    get_directory_of,
    get_members_of,
    parse_forms,
    synthesise_redirects,
)

M = REPLAY_MARKER


def paths(*values: str) -> set[ZimPath]:
    return {ZimPath(value) for value in values}


def as_strings(result: dict[ZimPath, ZimPath]) -> dict[str, str]:
    return {source.value: target.value for source, target in result.items()}


@pytest.mark.parametrize(
    "value, expected",
    [
        pytest.param("", [], id="empty"),
        pytest.param("   ", [], id="blank"),
        pytest.param(",,", [], id="only_separators"),
        pytest.param("/", ["/"], id="slash_only"),
        pytest.param("index.html", ["index.html"], id="document_only"),
        pytest.param("/,index.html", ["/", "index.html"], id="slash_first"),
        pytest.param("index.html,/", ["index.html", "/"], id="document_first"),
        pytest.param(" / , index.html ", ["/", "index.html"], id="whitespace"),
        pytest.param("/,index.html,/", ["/", "index.html"], id="duplicate_dropped"),
        pytest.param(
            "index.html,index.htm,index.php",
            ["index.html", "index.htm", "index.php"],
            id="several_documents",
        ),
    ],
)
def test_parse_forms(value, expected):
    assert parse_forms(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("a/b", id="path_segment"),
        pytest.param("/index.html", id="leading_slash"),
        pytest.param("index.html/", id="trailing_slash"),
    ],
)
def test_parse_forms_rejects_a_form_which_is_not_a_name(value):
    with pytest.raises(ValueError, match="Invalid directory redirect form"):
        parse_forms(value)


@pytest.mark.parametrize(
    "path, forms, expected",
    [
        pytest.param(f"{M}example.com/a/b/", ["/"], f"{M}example.com/a/b", id="slash"),
        pytest.param(f"{M}example.com/", ["/"], f"{M}example.com", id="host_root"),
        pytest.param(
            f"{M}example.com/a/b/index.html",
            ["/", "index.html"],
            f"{M}example.com/a/b",
            id="named_document",
        ),
        pytest.param(
            f"{M}example.com/a/b/index.html",
            ["/"],
            None,
            id="named_document_not_listed",
        ),
        pytest.param(
            f"{M}example.com/a/b", ["/"], None, id="bare_is_never_a_directory"
        ),
        pytest.param(
            f"{M}example.com/a/style.css",
            ["/", "index.html"],
            None,
            id="plain_file_is_never_a_directory",
        ),
        pytest.param(
            f"{M}example.com/a/b/?q=1",
            ["/"],
            None,
            id="query_string_is_not_a_directory",
        ),
    ],
)
def test_get_directory_of(path, forms, expected):
    assert get_directory_of(path, forms) == expected


@pytest.mark.parametrize(
    "directory, forms, expected",
    [
        pytest.param(
            f"{M}example.com/a/b",
            ["/", "index.html"],
            [
                f"{M}example.com/a/b/",
                f"{M}example.com/a/b/index.html",
                f"{M}example.com/a/b",
            ],
            id="bare_form_comes_last",
        ),
        pytest.param(
            f"{M}example.com/a/b",
            ["index.html", "/"],
            [
                f"{M}example.com/a/b/index.html",
                f"{M}example.com/a/b/",
                f"{M}example.com/a/b",
            ],
            id="order_is_preserved",
        ),
        pytest.param(
            f"{M}example.com",
            ["/", "index.html"],
            [f"{M}example.com/", f"{M}example.com/index.html"],
            # no URL normalises to the host alone, so it is not a member
            id="host_root_has_no_bare_form",
        ),
    ],
)
def test_get_members_of(directory, forms, expected):
    assert get_members_of(directory, forms) == expected


def test_synthesise_redirects_without_forms_does_nothing():
    assert (
        synthesise_redirects(
            content_paths=paths(f"{M}example.com/a/b/"),
            occupied_paths=paths(f"{M}example.com/a/b/"),
            forms=[],
        )
        == {}
    )


@pytest.mark.parametrize(
    "content, forms, expected",
    [
        pytest.param(
            [f"{M}example.com/a/b/"],
            ["/", "index.html"],
            {
                f"{M}example.com/a/b": f"{M}example.com/a/b/",
                f"{M}example.com/a/b/index.html": f"{M}example.com/a/b/",
            },
            id="slash_canonical_fills_bare_and_document",
        ),
        pytest.param(
            [f"{M}example.com/a/b/index.html"],
            ["index.html", "/"],
            {
                f"{M}example.com/a/b": f"{M}example.com/a/b/index.html",
                f"{M}example.com/a/b/": f"{M}example.com/a/b/index.html",
            },
            id="document_canonical_fills_bare_and_slash",
        ),
        pytest.param(
            [f"{M}example.com/a/b/"],
            ["/"],
            {f"{M}example.com/a/b": f"{M}example.com/a/b/"},
            id="slash_only_fills_bare_alone",
        ),
        pytest.param(
            [f"{M}example.com/"],
            ["/", "index.html"],
            # the host's bare form is not a member: nothing normalises to it
            {f"{M}example.com/index.html": f"{M}example.com/"},
            id="host_root",
        ),
        pytest.param(
            [f"{M}example.com/a/b/", f"{M}example.com/a/style.css"],
            ["/", "index.html"],
            {
                f"{M}example.com/a/b": f"{M}example.com/a/b/",
                f"{M}example.com/a/b/index.html": f"{M}example.com/a/b/",
            },
            id="a_plain_file_gets_no_twin",
        ),
        pytest.param(
            [f"{M}example.com/a/b/index.html"],
            ["/"],
            # index.html is not listed, so it does not identify a directory and
            # the ZIM holds no member of example.com/a/b at all
            {},
            id="unlisted_document_identifies_nothing",
        ),
        pytest.param(
            [f"{M}example.com/a/b/", f"{M}example.com/a/b/index.html"],
            ["/", "index.html"],
            {f"{M}example.com/a/b": f"{M}example.com/a/b/"},
            id="only_the_missing_form_is_filled",
        ),
        pytest.param(
            [f"{M}example.com/a/b/", f"{M}example.com/a/b"],
            ["/"],
            # both captured, so the website serves both: nothing to declare
            {},
            id="nothing_when_the_capture_has_every_form",
        ),
        pytest.param(
            [f"{M}example.com/a/", f"{M}example.com/b/"],
            ["/"],
            {
                f"{M}example.com/a": f"{M}example.com/a/",
                f"{M}example.com/b": f"{M}example.com/b/",
            },
            id="each_directory_independently",
        ),
    ],
)
def test_synthesise_redirects(content, forms, expected):
    content_paths = paths(*content)
    assert (
        as_strings(
            synthesise_redirects(
                content_paths=content_paths,
                occupied_paths=content_paths,
                forms=forms,
            )
        )
        == expected
    )


def test_synthesise_redirects_never_overwrites_a_captured_redirect():
    """A form held as a redirect is not missing: the capture says where it goes."""
    content_paths = paths(f"{M}example.com/a/b/")
    occupied_paths = content_paths | paths(f"{M}example.com/a/b")

    assert as_strings(
        synthesise_redirects(
            content_paths=content_paths,
            occupied_paths=occupied_paths,
            forms=["/", "index.html"],
        )
    ) == {f"{M}example.com/a/b/index.html": f"{M}example.com/a/b/"}


def test_synthesise_redirects_never_targets_a_redirect():
    """The first *item* is the target, not the first form that merely resolves."""
    content_paths = paths(f"{M}example.com/a/b/index.html")
    occupied_paths = content_paths | paths(f"{M}example.com/a/b/")

    assert as_strings(
        synthesise_redirects(
            content_paths=content_paths,
            occupied_paths=occupied_paths,
            forms=["/", "index.html"],
        )
    ) == {f"{M}example.com/a/b": f"{M}example.com/a/b/index.html"}


def test_synthesise_redirects_skips_a_directory_held_only_as_redirects():
    content_paths = paths(f"{M}example.com/other.html")
    occupied_paths = content_paths | paths(f"{M}example.com/a/b/")

    assert (
        synthesise_redirects(
            content_paths=content_paths,
            occupied_paths=occupied_paths,
            forms=["/", "index.html"],
        )
        == {}
    )


def test_synthesise_redirects_never_points_a_path_at_itself():
    """A source is a path that does not exist and a target is one that does, so
    the two can never be the same path -- no synthesised redirect can loop."""
    content_paths = paths(
        f"{M}example.com/",
        f"{M}example.com/a/",
        f"{M}example.com/a/b/index.html",
    )

    result = synthesise_redirects(
        content_paths=content_paths,
        occupied_paths=content_paths,
        forms=["/", "index.html"],
    )

    assert all(source != target for source, target in result.items())
    assert not set(result.keys()) & content_paths
    assert set(result.values()) <= content_paths
