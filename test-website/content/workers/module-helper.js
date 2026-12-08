// Imported by module-worker.js, to check that a module worker can resolve a
// static import of a sibling module.

export function fetchPayload(url) {
  return fetch(url).then((response) => {
    if (!response.ok) {
      throw new Error("HTTP " + response.status);
    }
    return response.text();
  });
}
