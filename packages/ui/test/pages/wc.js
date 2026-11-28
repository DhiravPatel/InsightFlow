// Applies page query parameters to the element (kept out of inline script for the CSP test).
const q = new URLSearchParams(location.search);
const el = document.getElementById("ask");
for (const a of ["locale", "dir", "initial-question"]) if (q.get(a)) el.setAttribute(a, q.get(a));
if (q.has("stream")) el.setAttribute("stream", "");
if (q.has("theme")) document.body.classList.add("branded");
window.__events = [];
for (const name of ["insightflow:answer", "insightflow:error"]) {
  document.addEventListener(name, (e) => window.__events.push({ name, detail: e.detail }));
}
