# Atlas web app

Plain HTML, CSS and JavaScript over the `/v1` API: no build step, no dependencies.

- `public/`: the app. `index.html` holds every screen; `js/main.js` routes between them.
  - `js/core.js`: DOM helpers, the API client and the in-memory session (refresh cookie, one refresh at a time)
  - `js/auth.js`: getting in: accounts (sign in, sign up, email links) or desktop (launch token, app lock)
  - `js/folders.js`: the folder browser and estimates shared by the Library screen and setup
  - `js/views/*.js`: one module per screen (chat, runs, tools, library, vault, models, account, setup)
  - `config.js`: the API address (`apiBase: ""` means same origin); `fonts/`: IBM Plex, served locally (OFL)
- `nginx/`: the server config. It serves `public/` and forwards `/v1`, `/healthz` and `/readyz` to the API, so the
  browser sees one origin and the sign-in cookie stays first-party.
- `Dockerfile`: nginx (non-root) on port 8080.

| Env var | Meaning |
|---|---|
| `ATLAS_API_UPSTREAM` | the API's internal address, e.g. `http://api:8000` |
| `ATLAS_API_URL` | empty (use the proxy), or an API origin to call directly. It must be the same site (e.g. `app.example.com` and `api.example.com`), and the API needs `ATLAS_CORS_ORIGINS` set to this site |

```
docker build -t atlas-web . && docker run -p 3000:8080 -e ATLAS_API_UPSTREAM=http://host.docker.internal:8080 atlas-web
```

For development without Docker, `atlas serve` with `ATLAS_WEB_DIR=../frontend/public` serves these files at `/app/`.
