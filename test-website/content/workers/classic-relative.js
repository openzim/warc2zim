// 01b - classic dedicated worker fetching a URL relative to its own script.
//
// In a ZIM the worker is served from a ZIM path, so a relative URL must be
// resolved against the worker's *original* URL, not against the path it is
// replayed from.

fetch("./payload.txt")
  .then((response) => {
    if (!response.ok) {
      throw new Error("HTTP " + response.status);
    }
    return response.text();
  })
  .then((text) => self.postMessage({ ok: true, text: text.trim() }))
  .catch((error) => self.postMessage({ ok: false, text: String(error) }));
