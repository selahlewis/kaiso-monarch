"""
monarch.kpis — the KPI chip palette, and the rules a KPI's identity must satisfy.

THE SET ITSELF LIVES IN THE DATABASE NOW, in monarch_kpis, because a Team Lead
can add one without a deploy. See monarch.queries.kpis for reading and writing
it. What stays here is everything that is NOT data: the colour palette, the slug
rules, and the greying of a retired tag.

WHY A PALETTE OF SLOTS RATHER THAN A COLOUR PER KPI. A KPI created at runtime
cannot have a stylesheet class of its own — this app has no build step — and
storing hex on the row would mean rendering `style="background:..."` on every
chip. Markup that carries its own colour cannot answer to theme or state, which
is the same reason monarch.nav stores SVG path data rather than coloured SVG. So
each KPI stores a TONE, the stylesheet holds one class per tone, and the cost is
that colour is chosen from twelve rather than from sixteen million.

TONES 1-9 ARE THE ORIGINAL NINE, in their original colours, so nothing on screen
changed when the set became editable. 10-12 are spare, and deliberately unlike
the first nine rather than near-misses of them.
"""

# The number of slots the stylesheet defines. The CHECK constraint on
# monarch_kpis.tone says the same thing; a test asserts they agree, because a
# tone with no class renders an unstyled chip that looks like every other
# unstyled chip.
TONE_COUNT = 12

# Kept for the stylesheet generator and for the contrast test. The authoritative
# copy of each pair is the :root block in static/css/monarch.css; these are here
# so a test can check the two have not drifted.
TONE_COLOURS = {
    1: ("#DBEAFE", "#1D4ED8"),    # blue
    2: ("#E0E7FF", "#4338CA"),    # indigo
    3: ("#EDE9FE", "#6D28D9"),    # violet
    4: ("#FCE7F3", "#BE185D"),    # pink
    5: ("#CCFBF1", "#0F766E"),    # teal
    6: ("#FEF3C7", "#B45309"),    # amber
    7: ("#CFFAFE", "#0E7490"),    # cyan
    8: ("#DCFCE7", "#15803D"),    # green
    9: ("#E2E8F0", "#475569"),    # slate
    10: ("#FFE4E6", "#BE123C"),   # rose
    11: ("#ECFCCB", "#4D7C0F"),   # lime
    12: ("#FFEDD5", "#C2410C"),   # orange
}

TONES = tuple(range(1, TONE_COUNT + 1))

# Slugs are generated from the label, never typed. They are the primary key and
# the foreign key monarch_work_item_kpis carries, so a slug is permanent in a way
# a label is not — a KPI can be renamed; it cannot be re-slugged.
_MAX_SLUG = 60
_MAX_LABEL = 60


def tone_class(tone) -> str:
    """The chip's colour class. Falls back to the neutral slot rather than to no
    class at all: an unstyled chip is indistinguishable from a broken one."""
    try:
        tone = int(tone)
    except (TypeError, ValueError):
        return "kpi-tone-9"
    return f"kpi-tone-{tone}" if tone in TONE_COLOURS else "kpi-tone-9"


def check_tone(tone) -> int:
    """Reject a tone the stylesheet has no class for, before it reaches SQL."""
    try:
        tone = int(tone)
    except (TypeError, ValueError):
        raise ValueError(f"Tone must be a number between 1 and {TONE_COUNT}")
    if tone not in TONE_COLOURS:
        raise ValueError(f"Unknown tone {tone} — the palette has {TONE_COUNT} slots")
    return tone


def slugify(label: str) -> str:
    """"Procurement Support" -> "procurement_support".

    Lowercase, underscores, alphanumerics only. Generated rather than typed so a
    label and its slug cannot disagree, and so nothing surprising ends up in a
    primary key that a foreign key and a CSS-adjacent lookup both depend on.
    """
    out, last_us = [], True          # leading underscores suppressed
    for ch in (label or "").strip().lower():
        if ch.isalnum() and ch.isascii():
            out.append(ch)
            last_us = False
        elif not last_us:
            out.append("_")
            last_us = True
    slug = "".join(out).strip("_")[:_MAX_SLUG].strip("_")
    if not slug:
        raise ValueError("A KPI needs a label with at least one letter or digit.")
    return slug


def check_label(label: str) -> str:
    label = " ".join((label or "").split())
    if not label:
        raise ValueError("A KPI needs a label.")
    if len(label) > _MAX_LABEL:
        raise ValueError(f"A KPI label is at most {_MAX_LABEL} characters.")
    return label


def is_retired(kpi) -> bool:
    return bool((kpi or {}).get("retired_at"))


def chip_classes(kpi) -> str:
    """The full class list for one chip, including the retired modifier.

    A RETIRED KPI STILL RENDERS. Its attachments are historical fact — work that
    counted toward it last year still counted toward it — so the chip is greyed
    rather than hidden. Hiding it would silently rewrite what a work item was
    tagged as.
    """
    kpi = kpi or {}
    classes = ["kpi-chip", tone_class(kpi.get("tone"))]
    if is_retired(kpi):
        classes.append("is-retired")
    return " ".join(classes)
