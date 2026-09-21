"""
monarch.main — the application factory.

EVERY SECTION ROUTE IS REGISTERED FROM nav.STRIPS, with a guard derived from the
same entry. That is the point of the registry: a section a role cannot see is a
route that role cannot reach, by construction rather than by two lists that have
to be kept in step by hand.
"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from monarch import config, db, nav, session
from monarch.routers import views
from monarch.routers.admin import router as admin_router
from monarch.routers.auth import router as auth_router
from monarch.routers.projects import router as projects_router
from monarch.routers.vacation import router as vacation_router

# slug -> handler. Keyed off the same slugs nav.py names; registered_sections()
# reads from this table, so a handler left here for a section no strip names
# registers nothing, and a section with no handler fails at startup rather than
# 404ing later.
HANDLERS = {
    "workspace": views.workspace_page,
    "queue": views.queue_page,
    "projects": views.projects_page,
    "updates": views.updates_page,
    "vacation": views.vacation_page,
    "team-kpis": views.team_kpis_page,
    "admin": views.admin_page,
}


def _guarded(section):
    """Wrap a handler with the guard implied by which strips name this section."""

    async def endpoint(request: Request):
        user = session.current_user(request)
        if not user:
            return RedirectResponse(url="/login", status_code=303)
        if not nav.may_reach(user, section.slug):
            return RedirectResponse(url=f"/{nav.landing_slug(user)}", status_code=303)
        return await HANDLERS[section.slug](request, user, section)

    endpoint.__name__ = f"section_{section.slug}"
    return endpoint


def create_app() -> FastAPI:
    # No docs, no redoc, no openapi.json. Monarch serves HTML to signed-in staff
    # and has no public API; an unauthenticated schema endpoint would advertise
    # every route to anyone who can reach the host.
    app = FastAPI(title=config.APP_NAME, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory="static"), name="static")

    sections = nav.registered_sections()
    missing = sorted(set(sections) - set(HANDLERS))
    if missing:
        raise RuntimeError(
            f"nav names section(s) with no handler in HANDLERS: {missing}. "
            "Every registered section must be reachable or the rail links to a 404."
        )

    for slug, section in sections.items():
        app.add_api_route(f"/{slug}", _guarded(section), methods=["GET"], include_in_schema=False)

    @app.get("/", include_in_schema=False)
    async def root(request: Request):
        user = session.current_user(request)
        if not user:
            return RedirectResponse(url="/login", status_code=303)
        return RedirectResponse(url=f"/{nav.landing_slug(user)}", status_code=303)

    # Sign in and sign out. Monarch has its OWN login page - it authenticates
    # against the same users table and mints a row in the same sessions table, so
    # a user can start in either app. See monarch/routers/auth.py.
    app.include_router(auth_router)

    # The write paths, and the work-item detail view. NOT registered from
    # nav.STRIPS: none of these is a section, so there is no strip entry to
    # derive a guard from and each route states its own. See the module
    # docstrings for why that is the exception rather than a second convention.
    app.include_router(projects_router)
    app.include_router(vacation_router)
    app.include_router(admin_router)

    @app.get("/healthz", include_in_schema=False)
    async def healthz():
        """Touches BOTH databases on purpose.

        A web process that is up but cannot reach one of its two databases is not
        healthy, and reporting it healthy is how a broken deploy stays broken
        quietly. Each side is named so the failing one is obvious.
        """
        checks = db.health()
        ok = all(v == "ok" for v in checks.values())
        return JSONResponse({"status": "ok" if ok else "degraded", "databases": checks},
                            status_code=200 if ok else 503)

    return app


app = create_app()
