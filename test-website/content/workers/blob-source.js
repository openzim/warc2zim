// 03c - this file is never loaded as a worker script directly: the page fetches
// its text and builds a blob worker out of it, the way a bundler that inlines
// its worker chunk does.
//
// The stored (rewritten) copy therefore carries the worker bootstrap, whose
// importScripts() arguments are relative to this file's own ZIM path -- which
// cannot be resolved against the `blob:` base URL the worker ends up running
// from.

fetch("https://standard_netloc/workers/payload.txt")
  .then((response) => {
    if (!response.ok) {
      throw new Error("HTTP " + response.status);
    }
    return response.text();
  })
  .then((text) => self.postMessage({ ok: true, text: text.trim() }))
  .catch((error) => self.postMessage({ ok: false, text: String(error) }));
