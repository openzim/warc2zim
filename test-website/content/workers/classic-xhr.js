// 01d - classic dedicated worker using XMLHttpRequest instead of fetch().
//
// XMLHttpRequest is available in worker scope and is overridden by
// wombatWorkers.js separately from fetch(), hence its own test case.

const request = new XMLHttpRequest();
request.open("GET", "https://standard_netloc/workers/payload.txt");
request.onload = () => {
  if (request.status === 200) {
    self.postMessage({ ok: true, text: request.responseText.trim() });
  } else {
    self.postMessage({ ok: false, text: "HTTP " + request.status });
  }
};
request.onerror = () => self.postMessage({ ok: false, text: "network error" });
request.send();
