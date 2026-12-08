// 01e - classic dedicated worker which never mentions any of the identifiers
// the JS rewriter watches for, so its rewritten body gets neither the globals
// prelude nor the worker bootstrap that rides along with it. Same code as 01a
// otherwise, except that it answers with a bare postMessage().
//
// Plenty of real-world worker code looks exactly like this.

fetch("https://standard_netloc/workers/payload.txt")
  .then((response) => {
    if (!response.ok) {
      throw new Error("HTTP " + response.status);
    }
    return response.text();
  })
  .then((text) => postMessage({ ok: true, text: text.trim() }))
  .catch((error) => postMessage({ ok: false, text: String(error) }));
