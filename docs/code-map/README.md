# Code map

A clickable map of Atlas's code: the layers and who imports whom, every folder and file with its classes and
methods, journeys through the code (a chat message, an approval, signing in to a server…), and the rules the code
keeps. The same content, as plain pages you can read here on GitHub, is in [`docs/reference`](../reference/README.md).

## Opening it

- **On your computer:** open `docs/code-map/index.html` in a browser (double-click it). Nothing to install.
- **On the web:** turn on GitHub Pages for the repository (Settings → Pages → Deploy from a branch → `main`, folder
  `/docs`). The map is then at `https://evsgoud.github.io/atlas/code-map/`.

GitHub shows `.html` files as code, not as pages, so the link above (or opening it locally) is how to see it.

## What's in this folder

| File | What it is | Edit it? |
|---|---|---|
| `guide.json` | The hand-written part: what each layer and folder is for, the journeys, the rules | Yes |
| `data.js` | Every module, class and method with its description, read from the code | No: generated |
| `index.html`, `map.css`, `map.js` | The page itself; it only lays out what the two files above hold | When the page changes |
| `build.py` | Reads the code and writes `data.js` and `docs/reference/*.md` | When the docs' shape changes |

## Keeping it current

The descriptions come from the code's own docstrings, so the way to improve a description is to improve the
docstring. After changing code:

```bash
python docs/code-map/build.py            # rewrite data.js and docs/reference/
python docs/code-map/build.py --check    # only check: fails if they're out of date
```

`build.py` also checks `guide.json` against the code: a journey step naming a function that was renamed or
removed stops the build with the name to fix.
