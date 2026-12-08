"""Synthesise redirects between the several URL forms of a directory resource.

A ZIM stores a directory URL exactly as the crawler requested it, so nothing
answers the other forms of the same resource: a reference to the slash-less
path, or to the directory's default document, 404s in the ZIM although the live
site answered it. See https://github.com/openzim/warc2zim/issues/525.

Only warc2zim can fill those in: it holds the complete path list at creation
time, so it can tell a form the site would have served from one it would
legitimately have 404'd, which a reader deciding per request cannot.
"""

from __future__ import annotations

from zimscraperlib.rewriting.url_rewriting import REPLAY_MARKER, ZimPath

# Stands for the trailing-slash form of a directory, as opposed to the name of
# its default document.
SLASH_FORM = "/"


def parse_forms(value: str) -> list[str]:
    """Parse a --directory-redirect-forms value into an ordered list of forms.

    A form is either `SLASH_FORM`, standing for the trailing-slash form of the
    directory, or the name of its default document (e.g. `index.html`). The
    order states which form is canonical for the site being converted, so it is
    preserved; duplicates are dropped, keeping the first occurrence.

    The list has to be site-specific rather than a built-in constant: a server
    serving `index.html` may well 404 `index.htm`, and `index.php` is
    meaningless for a statically generated site, so a hardcoded list would mint
    entries for URLs that never existed on that host.
    """
    forms: list[str] = []
    for raw_form in value.split(","):
        form = raw_form.strip()
        if not form:
            continue
        if form != SLASH_FORM and "/" in form:
            raise ValueError(
                f"Invalid directory redirect form '{form}': a form is either "
                f"'{SLASH_FORM}', for the trailing-slash form, or the name of a "
                "default document, e.g. index.html"
            )
        if form not in forms:
            forms.append(form)
    return forms


def get_directory_of(path: str, forms: list[str]) -> str | None:
    """The directory a ZIM path is a member of, or None when it is not one.

    Only a directory-shaped path identifies a directory: the trailing-slash
    form, or one of the named default documents. The bare form is a member of a
    directory's group too, but it never establishes one on its own evidence —
    otherwise every entry in the ZIM would be taken for a directory and
    `style.css` would get a `style.css/` twin.
    """
    if path.endswith(SLASH_FORM):
        return path[: -len(SLASH_FORM)]
    for form in forms:
        if form != SLASH_FORM and path.endswith(f"/{form}"):
            return path[: -len(form) - 1]
    return None


def get_members_of(directory: str, forms: list[str]) -> list[str]:
    """The URL forms of a directory, most canonical first.

    The bare form is an implicit member, and comes last: a listed form is always
    the better target, since listing it is what states the site serves it. It is
    left out for a host root, where the bare form would be the host alone, which
    no URL normalises to (`http://example.com` and `http://example.com/` both
    normalise to the latter).
    """
    members = [
        f"{directory}{SLASH_FORM}" if form == SLASH_FORM else f"{directory}/{form}"
        for form in forms
    ]
    if "/" in directory.removeprefix(REPLAY_MARKER):
        members.append(directory)
    return members


def synthesise_redirects(
    *,
    content_paths: set[ZimPath],
    occupied_paths: set[ZimPath],
    forms: list[str],
) -> dict[ZimPath, ZimPath]:
    """Redirects filling in the forms of a directory URL the ZIM does not hold.

    Every missing member of a directory gets a redirect to the first member that
    exists, in the order given. This is gap-filling only: a site genuinely
    serving different content at `/a/b` and `/a/b/` is unaffected, since the
    crawl captured both and neither is missing. The flag declares an
    equivalence, and defers to the capture wherever the capture has an answer.

    Args:
      content_paths: the paths the ZIM holds as items. The only acceptable
        targets, so that a synthesised redirect never points at another
        redirect, and so that it can never be its own target — a source is by
        definition a path that does not exist.
      occupied_paths: every path the ZIM already resolves, items and redirects
        alike. Never a source.
      forms: the ordered forms, from `parse_forms()`.
    """
    if not forms:
        return {}

    content = {path.value for path in content_paths}
    occupied = {path.value for path in occupied_paths}

    directories = {
        directory
        for directory in (get_directory_of(path, forms) for path in content)
        if directory is not None
    }

    redirects: dict[ZimPath, ZimPath] = {}
    # sorted() so that the rare path belonging to two directories (only
    # reachable through a directory named like a default document) resolves the
    # same way on every run
    for directory in sorted(directories):
        members = get_members_of(directory, forms)
        target = next((member for member in members if member in content), None)
        if target is None:
            # every form of this directory is a redirect; the capture already
            # says where each of them goes
            continue
        for member in members:
            if member not in occupied:
                redirects[ZimPath(member)] = ZimPath(target)

    return redirects
