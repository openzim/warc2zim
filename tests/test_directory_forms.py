import pytest
from zimscraperlib.rewriting.url_rewriting import REPLAY_MARKER, ZimPath

from warc2zim.directory_forms import (
    get_directory_of,
    get_members_of,
    parse_forms,
    synthesise_redirects,
)
from warc2zim.utils import MAX_ZIM_PATH_BYTES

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
            f"{M}example.com/a/b",
            ["/"],
            None,
            id="bare_is_not_a_directory_without_evidence",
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
    "path, expected",
    [
        pytest.param(f"{M}example.com/2025/cs", f"{M}example.com/2025/cs", id="page"),
        pytest.param(f"{M}example.com/about.html", None, id="named_document"),
        pytest.param(f"{M}example.com/a?q=1", None, id="query_string"),
        pytest.param(
            f"{M}example.com/a/b.c/d",
            f"{M}example.com/a/b.c/d",
            id="dot_in_a_parent_segment",
        ),
    ],
)
def test_get_directory_of_an_html_path(path, expected):
    """A slash-less path is a directory when the capture says it is a document
    the website did not name itself -- a crawl of a website linking to its
    directories without a trailing slash holds nothing else."""
    assert get_directory_of(path, ["/", "index.html"], is_html=True) == expected
    # without that evidence the same path is indistinguishable from a file
    assert get_directory_of(path, ["/", "index.html"], is_html=False) is None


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
            html_paths=set(),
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
                html_paths=set(),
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
            html_paths=set(),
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
            html_paths=set(),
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
            html_paths=set(),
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
        html_paths=set(),
        occupied_paths=content_paths,
        forms=["/", "index.html"],
    )

    assert all(source != target for source, target in result.items())
    assert not set(result.keys()) & content_paths
    assert set(result.values()) <= content_paths


def test_synthesise_redirects_when_the_crawl_only_fetched_slash_less_urls():
    """Which form a crawl captured is accidental: a website linking to its
    directories without a trailing slash yields a ZIM holding only bare paths,
    and the redirects the server would have answered for the other forms are
    nowhere in the capture."""
    page = f"{M}example.com/2025/cs"
    content_paths = paths(page, f"{M}example.com/assets/style.css")

    assert as_strings(
        synthesise_redirects(
            content_paths=content_paths,
            html_paths=paths(page),
            occupied_paths=content_paths,
            forms=["/", "index.html"],
        )
    ) == {
        f"{M}example.com/2025/cs/": page,
        f"{M}example.com/2025/cs/index.html": page,
    }


def test_synthesise_redirects_gives_a_plain_file_no_twin():
    """Even one served as HTML: a document the website named itself is a file,
    and `about.html/` is not a URL it would ever have answered."""
    content_paths = paths(
        f"{M}example.com/about.html",
        f"{M}example.com/assets/style.css",
        f"{M}example.com/api?q=1",
    )

    assert (
        synthesise_redirects(
            content_paths=content_paths,
            html_paths=content_paths,
            occupied_paths=content_paths,
            forms=["/", "index.html"],
        )
        == {}
    )


def test_synthesise_redirects_prefers_a_listed_form_over_the_bare_one():
    """A directory reachable both ways takes its target from the order given,
    where the bare form comes last."""
    content_paths = paths(f"{M}example.com/a/", f"{M}example.com/b")

    assert as_strings(
        synthesise_redirects(
            content_paths=content_paths,
            html_paths=content_paths,
            occupied_paths=content_paths,
            forms=["/"],
        )
    ) == {
        # a/ is present, so the bare form redirects to it
        f"{M}example.com/a": f"{M}example.com/a/",
        # b is only there in its bare form, which is then the only target
        f"{M}example.com/b/": f"{M}example.com/b",
    }


def test_synthesise_redirects_skips_oversized_members():
    prefix = f"{M}example.com/"
    at_limit = prefix + "a" * (MAX_ZIM_PATH_BYTES - len(prefix))
    one_under = prefix + "b" * (MAX_ZIM_PATH_BYTES - len(prefix) - 1)
    content_paths = paths(at_limit, one_under)

    assert as_strings(
        synthesise_redirects(
            content_paths=content_paths,
            html_paths=content_paths,
            occupied_paths=content_paths,
            forms=["/", "index.html"],
        )
    ) == {
        f"{one_under}/": one_under,
    }
