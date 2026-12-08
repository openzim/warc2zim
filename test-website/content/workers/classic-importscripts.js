// 01c - classic dedicated worker loading a second stored script with
// importScripts(), then fetching through a helper that script defines.
//
// importScripts() is one of the APIs wombatWorkers.js overrides, so its
// argument has to be rewritten to a ZIM path as well.

self.importScripts("./imported.js");

self
  .fetchPayload("./payload.txt")
  .then((text) => self.postMessage({ ok: true, text: text.trim() }))
  .catch((error) => self.postMessage({ ok: false, text: String(error) }));
