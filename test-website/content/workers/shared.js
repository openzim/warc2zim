// 04 - shared worker. wombat overrides the SharedWorker constructor just like
// the Worker one, and a shared worker runs classic scripts, so it goes through
// the same bootstrap as 01a.

self.addEventListener("connect", (event) => {
  const port = event.ports[0];
  port.start();
  fetch("https://standard_netloc/workers/payload.txt")
    .then((response) => {
      if (!response.ok) {
        throw new Error("HTTP " + response.status);
      }
      return response.text();
    })
    .then((text) => port.postMessage({ ok: true, text: text.trim() }))
    .catch((error) => port.postMessage({ ok: false, text: String(error) }));
});
