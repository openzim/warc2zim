// Loaded through importScripts() by classic-importscripts.js.
//
// Exposing the helper on `self` rather than declaring it at the top level keeps
// it reachable from the importing worker, whose rewritten body is wrapped in a
// block scope of its own.

self.fetchPayload = function (url) {
  return fetch(url).then((response) => {
    if (!response.ok) {
      throw new Error("HTTP " + response.status);
    }
    return response.text();
  });
};
