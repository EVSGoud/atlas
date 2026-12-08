# Atlas web app

Plain HTML, CSS and JavaScript over the `/v1` API: no build step, no dependencies.

- `public/`: the app. `index.html` holds every screen; `js/main.js` routes between them.
  - `js/core.js`: DOM helpers, the API client and the in-memory session (refresh cookie, one refresh at a time)
  - `js/auth.js`: getting in: accounts (sign in, sign up, email links) or desktop (launch token, app lock)
  - `js/folders.js`: the folder browser and estimates shared by the Library screen and setup
  - `js/views/*.js`: one module per screen (chat, runs, tools, library, vault, models, account, setup)
  - `config.js`: the API address (`apiBase: ""` means same origin); `fonts/`: IBM Plex, served locally (OFL)

`atlas serve` serves these files at `/app/` (it finds `frontend/public` by itself; `make dist` copies them into the package).
