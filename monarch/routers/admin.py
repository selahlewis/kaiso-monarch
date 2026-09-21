"""
monarch.routers.admin — the write path behind Admin Settings.

THE TEAM-CONFIG ROUTE decides whether Monarch shows anything at all.
A team's queue reads proposals carrying that team's configured service flag; with
no row in monarch_team_config, `views._viewable_teams` filters every team out and
the queue is empty for everyone regardless of what the CRM holds. That is a row
of configuration, and until this route existed there was no way to write it
except by hand against the database.

GUARDED ON can_admin, NOT on reaching the Admin section. The two happen to agree
today — `admin` is only in the system_admin strip — but the section registry
guards GET routes derived from nav, and this is a POST that no strip names. It
states its own guard rather than inheriting one by coincidence.
"""

from fastapi import APIRouter, Form, Request, status
from fastapi.responses import RedirectResponse

from monarch import auth, csrf, kpis as palette, session
from monarch.queries import audit, identity, kpis, team_config

router = APIRouter()


def _back(note=None):
    url = "/admin"
    if note:
        url = f"{url}?note={note}"
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)


@router.post("/admin/team-config", include_in_schema=False)
async def set_team_config(
    request: Request,
    team_id: int = Form(0),
    service_flag: str = Form(""),
    enabled: str = Form(""),
):
    user = session.current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    if not auth.can_admin(user):
        return _back(note="denied")
    if not await csrf.validate_request(request):
        return _back(note="invalid")

    # The team must exist in Metrics. team_id is a soft reference with no foreign
    # key — nothing in the database would reject a typo, and the result would be
    # a configuration row that no team ever reads.
    try:
        team = identity.get_team(team_id)
    except Exception:
        return _back(note="failed")
    if not team:
        return _back(note="invalid")

    try:
        # upsert() checks the flag against proposals.SERVICE_FLAGS. That check is
        # not cosmetic: the flag becomes a COLUMN NAME in the queue query, which
        # cannot be parameterised, so an unvalidated value here is an injection
        # point there.
        team_config.upsert(team_id, service_flag,
                           enabled=enabled.strip().lower() in ("1", "true", "yes", "on"))
    except ValueError:
        return _back(note="invalid")
    except Exception:
        return _back(note="failed")

    audit.log(user, entity="team_config", action="upsert", record_id=team_id,
              record_label=f"{team.get('name')} ({team.get('abbreviation')})",
              detail=service_flag)
    return _back(note="saved")


# ── The KPI vocabulary ────────────────────────────────────────────────────────
# EDITABLE AT RUNTIME, which is why these routes exist at all. The set used to be
# a module constant; a Team Lead now adds one without a deploy.
#
# TWO GATES, NOT ONE. can_edit_kpi_vocabulary covers adding and retiring — both
# reversible, neither touching an existing work item. can_delete_kpi covers
# permanent removal, which is neither, and is administrators only.


async def _vocab_actor(request, need_admin=False):
    """(user, None) when the request may proceed, or (None, response) when not."""
    user = session.current_user(request)
    if not user:
        return None, RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    if not await csrf.validate_request(request):
        return None, _back(note="invalid")
    allowed = auth.can_delete_kpi(user) if need_admin else auth.can_edit_kpi_vocabulary(user)
    if not allowed:
        return None, _back(note="denied")
    return user, None


@router.post("/admin/kpis", include_in_schema=False)
async def create_kpi(request: Request, label: str = Form(""), tone: int = Form(0)):
    """Add a KPI. The slug is derived from the label, never typed."""
    user, refusal = await _vocab_actor(request)
    if refusal:
        return refusal
    try:
        slug = kpis.create(label, tone, created_by=user["id"])
    except ValueError:
        # Covers a blank label, a tone the palette has no slot for, and a slug
        # that already exists — including one that exists RETIRED, where the
        # answer is to restore it rather than create a second row the old
        # attachments do not point at.
        return _back(note="invalid")
    except Exception:
        return _back(note="failed")

    audit.log(user, entity="kpi", action="create", record_label=palette.check_label(label),
              detail=f"{slug} · tone {tone}")
    return _back(note="saved")


@router.post("/admin/kpis/{slug}/retire", include_in_schema=False)
async def retire_kpi(request: Request, slug: str):
    """Soft delete. Attachments are untouched and keep rendering, greyed."""
    user, refusal = await _vocab_actor(request)
    if refusal:
        return refusal
    row = kpis.get(slug)
    if not row:
        return _back(note="notfound")
    try:
        if not kpis.retire(slug, retired_by=user["id"]):
            return _back(note="invalid")     # already retired
    except Exception:
        return _back(note="failed")

    stats = kpis.usage(slug)
    audit.log(user, entity="kpi", action="retire", record_label=row["label"],
              detail=f"{stats['items']} work item(s) keep the tag, greyed")
    return _back(note="saved")


@router.post("/admin/kpis/{slug}/restore", include_in_schema=False)
async def restore_kpi(request: Request, slug: str):
    user, refusal = await _vocab_actor(request)
    if refusal:
        return refusal
    row = kpis.get(slug)
    if not row:
        return _back(note="notfound")
    try:
        if not kpis.restore(slug):
            return _back(note="invalid")     # not retired
    except Exception:
        return _back(note="failed")
    audit.log(user, entity="kpi", action="restore", record_label=row["label"])
    return _back(note="saved")


@router.post("/admin/kpis/{slug}/delete", include_in_schema=False)
async def delete_kpi(request: Request, slug: str, confirm: str = Form("")):
    """Permanently remove a KPI, and every attachment with it by cascade.

    THREE THINGS HAVE TO BE TRUE, and each refuses differently so the operator
    can tell which one stopped them:

      1. They are an administrator. Retiring is for leads; this is not.
      2. Nothing blocks it — see kpis.deletion_blockers. The rule that matters:
         a KPI carried by work with hours in the CURRENT fiscal year cannot go,
         because this year's attribution must not change underneath whoever is
         reporting on it. A closed year may go, deliberately.
      3. They confirmed. The page names the affected items and years first, and
         the audit row records that they were shown it — so "warned" is evidence
         rather than an assumption.
    """
    user, refusal = await _vocab_actor(request, need_admin=True)
    if refusal:
        return refusal
    row = kpis.get(slug)
    if not row:
        return _back(note="notfound")

    blockers = kpis.deletion_blockers(slug)
    if blockers:
        return _back(note="kpiblocked")
    if confirm != "1":
        return _back(note="kpiconfirm")

    stats = kpis.usage(slug)
    try:
        if not kpis.delete(slug):
            return _back(note="failed")
    except Exception:
        return _back(note="failed")

    years = ", ".join(stats["fiscal_years"]) or "no logged hours"
    audit.log(user, entity="kpi", action="delete", record_label=row["label"],
              detail=(f"permanent; confirmed after warning; "
                      f"{stats['items']} work item(s) untagged ({years})"))
    return _back(note="kpideleted")


@router.post("/team-kpis", include_in_schema=False)
async def set_team_kpis(request: Request, team_id: int = Form(0), kpi: list = Form(default=[])):
    """Set which KPIs one team works to. The whole selection, so absence is off.

    NOT GUARDED BY can_edit_kpi_vocabulary. That one is org-wide and belongs to
    people accountable for what the numbers mean; this is team-scoped and belongs
    to the lead of that team. An administrator may do it for any team.

    Lands back on /team-kpis rather than /admin, because a Team Lead cannot reach
    Admin Settings at all.
    """
    user = session.current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    def back(note=None):
        url = f"/team-kpis?team={team_id}"
        return RedirectResponse(url=(f"{url}&note={note}" if note else url),
                                status_code=status.HTTP_303_SEE_OTHER)

    if not await csrf.validate_request(request):
        return back("invalid")
    if not auth.can_edit_team_kpis(user, team_id):
        return back("denied")

    try:
        turned_on, turned_off = kpis.set_team_selection(team_id, kpi, actor_id=user["id"])
    except ValueError:
        return back("invalid")
    except Exception:
        return back("failed")

    if not turned_on and not turned_off:
        return back("saved")

    team = identity.get_team(team_id) or {}
    lookup = kpis.by_slug()

    def names(slugs):
        return ", ".join(lookup.get(s, {}).get("label", s) for s in slugs)

    detail = []
    if turned_on:
        detail.append(f"on: {names(turned_on)}")
    if turned_off:
        detail.append(f"off: {names(turned_off)}")
    audit.log(user, entity="team_kpis", action="configure", record_id=team_id,
              record_label=f"{team.get('name')} ({team.get('abbreviation')})",
              detail="; ".join(detail))
    return back("saved")
