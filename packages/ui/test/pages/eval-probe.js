// Negative control for the page CSP: page scripts must not be able to eval.
try {
  new Function("return 1")();
  window.__evalAllowed = true;
} catch {
  window.__evalAllowed = false;
}
