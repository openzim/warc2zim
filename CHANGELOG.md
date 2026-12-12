## Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html) (as of version 1.4.0).

## [Unreleased]

### Fixed

- A revisit record referring to a redirect is no longer turned into an item, which
  silently replaced the redirect and aborted the conversion with
  `Impossible to add C/-/...` when the redirect was added afterwards (#529)

### Added

- `--directory-redirect-forms` to redirect the forms of a directory URL the crawler did not request (the slash-less path, `index.html`, ...) to the one it did, instead of them 404'ing although the website answered them (#525)
- Exclude ZIM entries whose path matches a configurable regex with `--zim-exclude-regex`; `challenges.cloudflare.com` interstitials are excluded by default and can be kept with `--ignore-default-zim-exclude-regex` (#513)

### Changed

- Stop ignoring `response` records with a `4xx`/`5xx` HTTP status when they carry real content ; browsers render such bodies exactly like a `200`, so there is no reason to drop them (#506)
- Resolve a WARC revisit's actual payload and rewrite it fresh for its own ZIM path, instead of representing it as a ZIM alias or redirect ; neither is safe in general, since a revisit only asserts byte-identical payloads, not that the two URLs are interchangeable for a reader (#507)
- Replace unmaintained `brotlipy` with `brotlicffi` for Brotli decompression (#501)
- Drop the `python-dateutil` dependency, parsing `WARC-Date` with `datetime.fromisoformat` instead ; it has handled the forms WARC 1.0 and 1.1 allow since Python 3.11, and the pin to `python-dateutil==4.0.0` made warc2zim impossible to install alongside anything in the `boto3` ecosystem, since every `botocore` requires `python-dateutil<3.0.0` (#518)

### Fixed

- Require `charset=` and `encoding=` in `ENCODING_RE` not to be preceded by identifier characters (`[a-zA-Z0-9_-]`), so attributes or comments like `original_encoding=None` or `accept-charset=utf-8` are not misread as document charsets (#420)
- Skip empty lines when parsing newline-delimited JSON POST bodies in `cdxj_indexer.postquery.json_parse`, so a trailing newline no longer drops all extracted query parameters
- Write the ZIM `Source` metadata ; `--source` was parsed and then never used, and the metadata list omitted the field, so no released version has ever written it — a recipe could pass the flag, see it in warc2zim's own log, and get a ZIM with no `Source` key (#521)
- Fix `AttributeError` when the seed URL is not HTML and `--favicon` is passed (#442)
- Resolve a WARC revisit whose target's `response` record is only read later, instead of dropping it with a warning ; this happens routinely with several crawler workers, since each writes its own WARC file while the dedup index is shared, and the page was silently missing from the ZIM while the conversion still exited 0 (#516)
- Stop `resolve_revisit_payload` from looping forever when a revisit chain is cyclic, which a fuzzy rule redacting part of a URL can cause by making several resources share a single ZIM path (#516)
- Fix progress computation when using `--progress-file`: rename `written` to `processed`, compute `total` records during the initial metadata collection pass, and throttle progress file writes to at most once every 5 seconds (#440)
- Detect charset names containing a lowercase `x`, `y` or `z` (e.g. `mac-cyrillic`, `hz-gb-2312`, `x-sjis`) in HTTP `Content-Type` headers and HTML documents ; they were truncated or ignored, which crashed with `LookupError` or silently fell back to another charset

## [2.4.0] - 2026-11-23

### Added

- Use favicon from crawler metadata (`pages.jsonl`) when available, with automatic discovery in crawler output folders and a `--pages-metadata` option (#120)

### Changed

- Make `WARCPayloadItem` and `Rewriter` constructors accept their settings as keyword arguments (only `path` and `record` remain positional), removing the need for `noqa: PLR0917` pragmas (#467)
- Upgrade dependencies especially zimscraperlib 5.6.0, now pinned to a released version instead of tracking python-scraperlib's `main` branch (#502)

### Fixed

- Point `head_insert.html`'s Jinja loader at zimscraperlib's own copy instead of a stale, out-of-sync fork, and quote the `path` template variable with the same safe-charset as `ArticleUrlRewriter.get_document_uri()` (`/=,`), so a `=`/`,` in a query string stays unescaped on both sides of `head_insert.html`'s length-based replay-prefix computation (#497, openzim/python-scraperlib#408, openzim/zimit#589)
- Use the detected MIME type when a server labels a PDF or image as HTML, text or binary, so it is no longer corrupted by HTML rewriting (#346)
- Raise a `ValueError` on invalid explicit `--lang` arguments instead of silently falling back to English (#494)
- Be more resilient to strange codepoints in encoding names: HTML entities (e.g. `iso-8859&#8211;1`) and unusual dashes (en dash, em dash, minus sign, ...) used in place of a hyphen are now normalized to `-` (#417)
- Rewrite XHTML (`application/xhtml+xml` and `application/xhtml`) like HTML, and store it in the ZIM as `text/html` since rewritten content is not well-formed XML anymore (#419)
- Fix `ValueError` when passing multiple ZIM languages as a comma-separated list via `--lang` (#449)
- Sanitize lone Unicode surrogate code points out of item title/content before handing them to libzim, which refuses to encode them as UTF-8 (#382)
- Do not mark a `text/html` or `application/pdf` item as a front article when it has no title, so libzim does not fall back to indexing its (potentially huge/unstructured) path, which could abort ZIM finalization entirely (#483, part of the #462 investigation)
- Store downloadable (non-text) files under a path ending with the filename advertised in `Content-Disposition`, redirecting the original path to it, so readers save them with their proper name and extension (#426)
- Extract a title from the PDF's own metadata (title/author/subject) when available, instead of always leaving PDF items untitled (#483, part of the #462 investigation)
- Fix JSONP rewriting: the callback was never detected in URLs, and the rewriting would have replaced the whole payload by the callback name concatenated with the recorded one. Scripts loaded with a callback parameter but which are not JSONP are now rewritten as regular Javascript. Add JSONP automated tests and a JSONP page in the test website (#307)
- Store WARC revisit records as ZIM redirects instead of ZIM aliases, since an alias serves the target's content under the revisit's own path, breaking relative links rewritten for the target's path depth (#471)
- Read the HTTP status of a WARC revisit record from its embedded original response headers instead of from the (never present) WARC-level headers, so links pointing to a revisit's own URL are resolved to an internal ZIM path instead of leaking the original crawl URL verbatim (#471)
- Stop double-rewriting `src`/`href`/`xlink:href` attributes both statically (at ZIM creation) and again dynamically (at replay time), which could corrupt an already-correct URL (#413, openzim/python-scraperlib#338, webrecorder/wombat#238)
- Fix Next.js (and other bundler-based, e.g. Vite) sites failing to hydrate in replay, by keeping a rewritten `<script>`'s original `src` available to the bundler's chunk-identification logic (#473, openzim/python-scraperlib#337)
- Fix MDN (developer.mozilla.org) "Results" sections not showing up, caused by the JS URL rewriter confusing a percent-encoded `%2B` with a raw `+` in query strings (#327, openzim/python-scraperlib#389)
- Fix non-GET (POST, PUT, ...) requests rewriting for cases like YouTube's embedded player, which performs a mandatory POST request: wombat's `fetch()` now converts it to GET like `XMLHttpRequest` already did (#308, openzim/python-scraperlib#379, webrecorder/wombat#242)

## [2.3.1] - 2026-07-31

### Added

- New `--ignore-unknown-charsets` flag to try known charsets when bad encoding is specified in HTTP or HTML (#459)

### Changed

- Add WARC items with HTTP response code `206 Partial Content` to the ZIM (#463)
- Upgrade dependencies especially python-scraperlib 5.4.1 (#468)

## [2.3.0] - 2026-01-21

### Added

- Provide `--overwrite` flag to overwrite existing zimfiles (#454)
- Provide default encoding aliases (#416)
- Always optimize favicon when possible (#448)

### Changed

- Convert aliases given in `--encoding-aliases` to lower case (#412)
- Upgrade dependencies especially zimscraperlib 5.3.0, Python 3.14, Debian Trixie (#456)

## [2.2.2] - 2024-02-17

### Changed

- Upgrade dependencies especially zimscraperlib 5.1.1 (#439)

## [2.2.1] - 2024-02-07

### Changed

- Upgrade dependencies: Python 3.13, zimscraperlib 5.1.0 and others (#434)
- Fork cdxj_indexer codebase (#428)

## [2.2.0] - 2024-01-10

### Changed

- Upgrade dependencies: zimscraperlib 5.0.0, warcio 1.7.5, cdxj_index 1.4.6 and others
- Use all rewriting stuff from zimscraperlib
- Remove most HTML / CSS / JS rewriting logic which is now part of zimscraperlib 5
- Fix wombat setup settings (especially `isSW`) (#293)

### Fixed

- Stop checking main entry processability when it is already found (#424)

## [2.1.3] - 2024-11-01

### Changed

- Upgrade to wombat 3.8.3 (#414)

## [2.1.2] - 2024-10-08

### Added

- Enrich test website with img srcset situations (in preparation for #403)

### Changed

- Upgrade dependencies, including wombat 3.8.2 (#407)

### Fixed

- HTML document can be retrieved as `fetch` resource type (#405)

## [2.1.1] - 2024-09-05

### Changed

- Upgrade dependencies, including wombat 3.8.0 (#386)

## [2.1.0] - 2024-08-09

### Added

- New fuzzy-rule for cheatography.com (#342), der-postillon.com (#330), iranwire.com (#363)
- Properly rewrite redirect target url when present in <meta> HTML tag (#237)
- New `--encoding-aliases` argument to pass encoding/charset aliases (#331)
- Add support for SVG favicon (#148)
- Automatically index PDF content and use PDF title (#289 and #290)

### Changed

- Upgrade to python-scraperlib 4.0.0
- Generate fuzzy rules tests in Python and Javascript (#284)
- Refactor HTML rewriter class to make it more open to change and expressive (#305)
- Detect charset in document header only for HTML documents (#331)
- Use `software` property from `warcinfo` record to set ZIM `Scraper` metadata (#357)
- Store `ContentDate` as metadata, based on `WARC-Date` (#358)
- Remove domain specific rules (#328)
- Revisit retrieve_illustration logic to prefer best favicons (#352 and #369)
- Upgrade dependencies (zimscraperlib 4.0.0, wombat.js 3.7.12 and others) (#376)

### Fixed

- Handle case where the redirect target is bad / unsupported (#332 and #356)
- Fixed WARC files handling order to follow creation order (#366)
- Remove subsequent slashes in URLs, both in Python and JS (#365)
- Ignore non HTTP(S) WARC records (#351)
- Fix `vimeo_cdn_fix` fuzzy rule for proper operation in Javascript (#348)
- Performance issue linked to new "extensible" HTML rewriting rules (#370)

## [2.0.3] - 2024-07-24

### Changed

- Moved rules definition from JSON to YAML and documented update process (#216)
- Upgrade to wombat.js 3.7.11

### Added

- Exit with cleaner message when no entries are expected in the ZIM (#336) and when main entry is not processable (#337)
- Add debug log for items whose content is empty (#344)

### Fixed

- Some resources rewrite mode are still not correctly identified (#326)

## [2.0.2] - 2024-06-18

### Added

- Add `--ignore-content-header-charsets` option to disable automatic retrieval of content charsets from content first bytes (#318)
- Add `--content-header-bytes-length` option to specify how many first bytes to consider when searching for content charsets in header (#320)
- Add `--ignore-http-header-charsets` option to disable automatic retrieval of content charsets from content HTTP `Content-Type` headers (#318)

### Changed

- Simplify logic deciding content charset, stop guessing with chardet (#312)

### Fixed

- Rewrite only content with mimetype `text-html` when `WARC-Resource-Type` is `html` (#313)

## [2.0.1] - 2024-06-13

### Added

- Add support for multiple languages in `--lang` CLI argument (#300)

### Changed

- Use the new `WARC-Resource-Type` header to decide rewrite mode (when present in WARC) (#296)
- Upgrade Python dependencies + wombat.js 3.7.5

### Fixed

- Drop `integrity` attribute in HTML `<script>` and `<link>` tags (#298)
- Use automatic detection of content encoding also for JS, JSON and CSS files (#301)
- Set correct charset in HTML documents (#253)

## [2.0.0] - 2024-06-04

### Added

- Allow to specify a scraper suffix for the ZIM scraper metadata at the CLI (#168)
- New test website to test many known situations supposed to be handled (#166)

### Changed

- Replace **Service Worker** approach by **scraper-side rewriting** of static content (<https://github.com/kiwix/overview/issues/95>)
- Adopted Python bootstrap conventions (#152)
- Upgrade dependencies, especially move to **Python 3.12** (only) and zimscraperlib 3.3.2
- Change wording in logs about the return code 100 (which is not an error code)
- Added checks in `converter.py` to verify output directory existence, logging appropriate error messages and cleanly exit if checks fail. (#106)
- Added check for invalid zim file names (#232)
- Changed default publisher metadata from 'Kiwix' to 'openZIM' (#150)

## [1.5.5] - 2024-01-18

### Changed

- Code restructuration in preparation for 2.x

## [1.5.4] - 2023-09-18

### Changed

- Using wabac.js 2.16.11
- Using `cover` resize method for favicon to prevent issues with too-small ones
- Fixed direct link hack when inside an outer frame (kiwix-serve 3.5+) #119

## [1.5.3] - 2023-08-23

### Changed

- Using wabac.js 2.16.9

## [1.5.2] - 2023-08-02

### Changed

- Using scraperlib 3.1.1, openZIM metatadata now always set, using default if missing
- Using wabac.js 2.16.6

## [1.5.1] - 2023-02-06

### Changed

- Using wabac.js 2.15.2

## [1.5.0] - 2023-02-02

### Added

- Don't crash on failure to convert illustration (skip illus instead)

### Changed

- Fixed 404 page (#96)
- Dont't crash on missing Location headers on potential redirect
- Fixed incorrect ISO-639-3 --lang not replaced with `eng`
- Don't fallback to `eng` if the host doesnt have the matching locale
- Using wabac.js 2.15.0 with fix for scope conflict in SW/DB
- Payload entries now uses original ~`text/html` mimetype instead of `text/html;raw=true`
- dont't crash on icon link with no href

## [1.4.3] - 2022-06-21

### Changed

- Using wabac.js 2.12.0
- Prevent duplicate entries from failing (including illustrations)
- Fixed crash on HTTP 300 records (#94)

## [1.4.0] – 2022-06-14

### Added

- Additional fuzzy matching rules for youtube and vimeo, and additional test cases
- Support for youtube videos, which require POST request handling to work.
- Support for canonicalizing POST request data into URL for fuzzy matching (using cdxj-indexer)
- Support loading custom sw.js from a local file path

### Changed

- Updated zimscraperlib to 1.6 using libzim7.2
- Updated warcio to 1.7.4
- Added support for {period} replacement in --zim-file
- Using fixed MarkupSafe version (Jinja2 dependency)

# [1.3.6]

- updated zimscraperlib (for libzim fix)

# [1.3.5]

- don't crash on records without WARC-Target-URI
- fixed failure if url contains a fragment
- updated wabac.js to 2.7.3

# [1.3.4]

- Added `--custom-css` option

# [1.3.3]

- Added `--progress-file` option

# [1.3.2]

- Update to wabac.js 2.1.6

# [1.3.1]

- Favicon loading fixes: In topFrame.html, load favicon URL directly from ZIM A/ record, bypassing service worker H/ lookup.

# [1.3.0]

- Supports 'fuzzy matching' with additional redirects add from normalized URL to exact URL
- Add fuzzy matching rules for youtube and '?timestamp' URLs
- Fix canonicaliziation where URLs that contain http/https were being incorrectly stripped (<https://github.com/openzim/zimit/issues/37>)

# [1.2.0]

- Accepts directory inputs as well as individual files. If directory given, which will process all .warc and .warc.gz files recursively in the directory.
- If trailing slash is missing on main URL, `--url https://example.com?test=value`, slash added and URL treated as `--url https://example.com/?test=value`

# [1.1.0]

- Now defaults to including all URLs unless --include-domains is specifief (removed `-a`)
- Arguments are now checked before starting. Also returns `100` on valid arguments but no WARC provided.

# [1.0.1]

- Now skipping WARC records that redirect to self (http -> https mostly)

# [1.0.0]

- Initial release
