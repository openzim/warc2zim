// 01a - classic dedicated worker, stored as its own JS resource, fetching an
// absolute URL.
//
// Mentions `self`, which is one of the identifiers the JS rewriter looks for
// before emitting its globals prelude -- and the worker bootstrap which sets
// wombat up in worker scope rides along with that prelude.

fetch("https://standard_netloc/workers/payload.txt")
  .then((response) => {
    if (!response.ok) {
      throw new Error("HTTP " + response.status);
    }
    return response.text();
  })
  .then((text) => self.postMessage({ ok: true, text: text.trim() }))
  .catch((error) => self.postMessage({ ok: false, text: String(error) }));
