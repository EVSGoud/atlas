"""What a request writes is saved before its reply is sent. FastAPI's default runs a dependency's cleanup (here the
commit) after the reply, so a client that acts on the reply at once (the app right after the desktop sign-in) could
find nothing yet: "session ended"."""
from fastapi.routing import APIRoute

from atlas.api.app import create_app
from atlas.api.deps import db


def _uses_of_db(dep):  # type: ignore[no-untyped-def]
    for d in dep.dependencies:
        if d.call is db:
            yield d
        yield from _uses_of_db(d)


def _routes():  # type: ignore[no-untyped-def]
    """Every API route, from each module's own router (the app wraps included routers its own way)."""
    import importlib
    import pkgutil

    import atlas.api.v1 as v1
    for info in pkgutil.iter_modules(v1.__path__):
        router = getattr(importlib.import_module(f"atlas.api.v1.{info.name}"), "router", None)
        yield from (r for r in getattr(router, "routes", []) if isinstance(r, APIRoute))


async def test_every_route_saves_before_it_answers(container):
    create_app(container, run_startup=False)
    uses = [(r.path, d.scope) for r in _routes() for d in _uses_of_db(r.dependant)]
    assert len(uses) > 50
    assert [path for path, scope in uses if scope != "function"] == []


async def test_a_session_works_the_moment_it_is_made(client):
    """Sign in and ask straight away, many times over: never "session ended"."""
    from tests.conftest import PASSWORD
    await client.post("/v1/auth/register", json={"email": "now@x.io", "password": PASSWORD})
    for _ in range(20):
        tok = (await client.post("/v1/auth/login", json={"email": "now@x.io", "password": PASSWORD})).json()
        r = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {tok['access_token']}"})
        assert r.status_code == 200, r.text
