// 02a - module worker (`new Worker(url, { type: "module" })`) with no import of
// its own, so it differs from 01a by nothing but its type.
//
// A module worker has no importScripts(), so the bootstrap prepended to a
// rewritten classic worker cannot set wombat up here: the shim has to come in
// through the module declaration path instead. Nothing marks a worker script as
// a module either -- a module is otherwise discovered from the `import` that
// pulls it in, and no `import` ever pulls in a worker entry point.

fetch("https://standard_netloc/workers/payload.txt")
  .then((response) => {
    if (!response.ok) {
      throw new Error("HTTP " + response.status);
    }
    return response.text();
  })
  .then((text) => self.postMessage({ ok: true, text: text.trim() }))
  .catch((error) => self.postMessage({ ok: false, text: String(error) }));
