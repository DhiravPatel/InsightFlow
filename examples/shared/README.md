# Example host apps (XIII.2 step 8)

Three minimal host apps show the last adoption step: drop `<insight-ask>` into a page and give it
a route. They are **demos**:

- **Not real authentication.** `/login?as=<persona>` sets a cookie, and the server maps that
  cookie to a `UserContext` from `users.json`. A real host derives the user from its own
  authenticated session.
- **No CDN.** The page loads `insight-ask.js` from the app's own `/static/` route.

| App | Topology | Run |
|---|---|---|
| `python-fastapi/app.py` | T1 embedded (FastAPI adapter) | `IF_CONFIG=... IF_USERS=... uvicorn app:app --port 8000` |
| `node/server.mjs` | T2 sidecar + `@insightflow/sdk` | `insightflow sidecar ...` then `IF_SIDECAR_URL=... IF_SIDECAR_SECRET=... IF_USERS=... node server.mjs` |
| `php/router.php` | T2 sidecar + PHP client | `IF_SIDECAR_URL=... IF_SIDECAR_SECRET=... IF_USERS=... php -S 127.0.0.1:8002 router.php` |

`scripts/adoption_path.py` runs all three end to end against a fresh project and records the
timings in `docs/eval/adoption-path.md`.
