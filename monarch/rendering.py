"""monarch.rendering — the Jinja environment and the context every page gets."""

import os

from fastapi.templating import Jinja2Templates

from monarch import auth, config, csrf, kpis as palette, nav
from monarch.queries import kpis as kpi_queries

templates = Jinja2Templates(directory="templates")

# ── Static asset version ──────────────────────────────────────────────────────
# APPENDED TO THE STYLESHEET URL SO A CSS CHANGE CANNOT BE MASKED BY A STALE
# CACHE. Starlette's StaticFiles sends `etag` and `last-modified` but NO
# `Cache-Control` and no `Expires`, so browsers fall back to heuristic caching —
# commonly a tenth of the file's age — and may serve the old stylesheet without
# revalidating at all.
#
# That is not theoretical. The teal rebrand shipped and browsers carried on
# rendering the previous blue palette; worse, the same stale sheet had no
# .signin-logo rule, so the sign-in logo fell back to its HTML width attribute
# and rendered at full source size. One stale file, two bugs that looked
# unrelated.
#
# Read once at import, which is process start, which is deploy. The value only
# has to change when the file does.
def _asset_version() -> str:
    try:
        return str(int(os.path.getmtime("static/css/monarch.css")))
    except OSError:
        # A missing stylesheet is a broken deploy, not something to guess about;
        # the page should still render so the failure is visible on screen.
        return "0"


ASSET_VERSION = _asset_version()


# ── Write feedback ────────────────────────────────────────────────────────────
# Every write path redirects back with ?note=<code> rather than rendering its own
# response, so a refresh cannot re-submit the form. The codes live here, in one
# table, because the route that SETS one and the page that RENDERS it are
# different modules — and a route inventing a code no template knows produces a
# silent no-op, which is the failure this table exists to prevent.

NOTES = {
    "saved": ("ok", "Saved."),
    "nochange": ("ok", "Nothing to save — no fields were changed."),
    "sameperson": ("error",
                   "One person cannot hold both seats. Put them in one and leave "
                   "the other vacant, or pick someone else."),
    "deleted": ("ok", "Deleted. The hours are retained and audited."),
    "pickedup": ("ok", "Project created from the proposal. "
                       "Assign a primary resource to start logging against it."),
    "projectdeleted": ("ok", "Project deleted. Its hours are retained and audited."),
    "kpideleted": ("ok",
                   "KPI permanently deleted. Every work item that carried it has "
                   "lost that tag, and the change log records what went."),
    "kpiblocked": ("error",
                   "That KPI cannot be deleted yet. Retire it first, and check "
                   "nothing carrying it has hours in the current fiscal year — "
                   "this year's attribution must not change underneath whoever "
                   "is reporting on it."),
    "kpiconfirm": ("error",
                   "Permanent deletion needs the confirmation ticked. Nothing "
                   "was changed."),
    "invalid": ("error", "That could not be saved — check the values and try again."),
    "failed": ("error", "That could not be saved. The database refused the write."),
    "notfound": ("error",
                 "That work item does not exist, or it is not yours to change."),
    "denied": ("error",
               "That is not yours to change — the KPI vocabulary is set "
               "organisation-wide, and a team's selection by that team's lead."),
    "norole": ("error", "This role does not create work items."),
    "notconfigured": ("error",
                      "Monarch is not switched on for that team, so it has no queue "
                      "to pick up from. An administrator sets the service flag under "
                      "Admin Settings."),
    "notmember": ("error",
                  "That person is not on this project's team, so they cannot be "
                  "assigned to it."),
    "noteam": ("error",
               "This account has no team set, so it cannot own work items. "
               "An administrator sets one in Kaiso Metrics."),
}


def note_for(request):
    """The (kind, message) pair for this request's ?note=, or None."""
    return NOTES.get(request.query_params.get("note", ""))



def _kpi_map(user):
    """{slug: row} for chips, or {} with no session or no database.

    A failure here greys every chip rather than failing the page: on most screens
    the vocabulary is decoration, and losing it should not take the work item
    with it.
    """
    if not user:
        return {}
    try:
        return kpi_queries.by_slug()
    except Exception:
        return {}


def _kpi_active(user):
    """The KPIs a picker may offer: everything not retired."""
    if not user:
        return []
    try:
        return kpi_queries.active()
    except Exception:
        return []


def page_context(request, user: dict, section=None, **extra) -> dict:
    """Everything base.html needs, assembled in one place.

    The rail is built from nav.groups_for rather than from the template, so the
    navigation a user sees and the guards their routes carry come from the same
    table — see monarch.nav.
    """
    context = {
        "request": request,
        "user": user,
        "role_label": auth.role_label(user) if user else "",
        "nav_groups": nav.groups_for(user) if user else [],
        "active_slug": section.slug if section else "",
        "page_title": section.label if section else config.APP_NAME,
        "page_subtitle": section.subtitle if section else "",
        "csrf_token": csrf.token_for(request),
        "has_team": auth.has_team(user) if user else False,
        "asset_version": ASSET_VERSION,
        "is_team_lead": auth.is_team_lead(user) if user else False,
        # ── KPI rendering, for every signed-in page ───────────────────────────
        # Chips appear on My Work, Projects, a work item and Admin Settings, so
        # the lookup lives here rather than in four handlers that would each have
        # to remember it. One small query.
        #
        # kpi_map INCLUDES RETIRED KPIs, deliberately: an item tagged with one
        # must still render it, greyed, or the page would misreport what the item
        # was tagged as. kpi_active is what a PICKER offers, and excludes them.
        "kpi_map": _kpi_map(user),
        "kpi_active": _kpi_active(user),
        "kpi_classes": palette.chip_classes,
        "may_edit_kpi_vocabulary": auth.can_edit_kpi_vocabulary(user) if user else False,
    }
    context.update(config.public_config())
    context.update(extra)
    return context


def render(request, template: str, user: dict, section=None, **extra):
    # Starlette's request-first signature. The older TemplateResponse(name, context)
    # form is deprecated and, on current Starlette, fails outright.
    return templates.TemplateResponse(request, template, page_context(request, user, section, **extra))
