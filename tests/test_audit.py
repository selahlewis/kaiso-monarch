"""The change log's vocabulary, and that it stays in step with its writers.

No database needed. These read the routers' SOURCE and check that every entity
and action actually logged has a human label — the drift that otherwise shows up
as a row reading `project_assignment / unassign` on the admin screen, months
after whoever added the route stopped thinking about it.
"""

import ast
import pathlib

from monarch.queries import audit

ROUTERS = sorted((pathlib.Path(__file__).parent.parent / "monarch" / "routers").glob("*.py"))


def _logged_kwargs():
    """Every (entity, action) literal passed to audit.log anywhere in routers/.

    Parsed rather than imported: importing a router pulls in the database layer,
    and this is a unit test. Only literal strings are collected — a computed
    value could not be checked against a table at rest anyway.
    """
    found = set()
    for path in ROUTERS:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name != "log":
                continue
            kw = {k.arg: k.value for k in node.keywords}
            entity = kw.get("entity")
            action = kw.get("action")
            if isinstance(entity, ast.Constant) and isinstance(action, ast.Constant):
                found.add((entity.value, action.value))
    return found


def test_the_routers_actually_log_something():
    """Guards the guard: a parser that silently found nothing would pass every
    assertion below while checking not one thing."""
    assert len(_logged_kwargs()) >= 8


def test_every_logged_entity_has_a_label():
    missing = sorted({e for e, _ in _logged_kwargs() if e not in audit.ENTITY_LABELS})
    assert not missing, f"entities logged with no label: {missing}"


def test_every_logged_action_has_a_label():
    missing = sorted({a for _, a in _logged_kwargs() if a not in audit.ACTION_LABELS})
    assert not missing, f"actions logged with no label: {missing}"


def test_unknown_keys_fall_back_to_themselves_rather_than_blank():
    """An unlabelled row is still evidence. Rendering it empty would be the one
    failure an audit log must not have."""
    assert audit.entity_label("something_new") == "something_new"
    assert audit.action_label("frobnicated") == "frobnicated"


def test_entity_paths_point_at_routes_that_exist():
    """Every prefix here is a real detail route. A link to /teams/4 would 404 on
    a page whose whole job is to be trustworthy."""
    # /records is retired but its label and path stay: the audit table may still
    # hold rows from before migration 0005, and an old entry must keep reading
    # correctly rather than rendering as a raw slug.
    assert set(audit.ENTITY_PATHS.values()) <= {"/projects", "/records"}


def test_team_config_has_no_link_because_it_has_no_page():
    """Its record_id is a team id, and there is no team detail route — the row
    renders unlinked rather than pointing somewhere that does not exist."""
    assert audit.path_for("team_config", 4) is None
    assert audit.path_for("project", 12) == "/projects/12"
    assert audit.path_for("record", 12) == "/records/12"


def test_an_entity_with_no_id_is_not_linked():
    assert audit.path_for("project", None) is None
