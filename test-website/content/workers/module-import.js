// 02b - module worker which statically imports a sibling module, the usual
// shape of a bundled worker entry point.
//
// On top of 02a, this needs the import specifier to resolve: a script rewritten
// as a classic one is also wrapped in a block scope, where an `import`
// statement is a syntax error.

import { fetchPayload } from "./module-helper.js";

fetchPayload("./payload.txt")
  .then((text) => self.postMessage({ ok: true, text: text.trim() }))
  .catch((error) => self.postMessage({ ok: false, text: String(error) }));
