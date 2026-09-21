"""monarch.config — runtime settings, read from the environment.

No pydantic-settings and no .env parsing in code: the container is handed its
environment by `env_file` in Compose, and reading a .env from the working
directory as well is how a value that looks set turns out not to be.
"""

import os

APP_NAME = "Kaiso Monarch"
APP_SHORT = "Monarch"

ENVIRONMENT = os.environ.get("ENVIRONMENT", "development")
IS_PRODUCTION = ENVIRONMENT.lower() in ("production", "prod")

# Where the Metrics dashboard lives, for the cross-link in the sidebar. Empty
# hides the link rather than rendering a dead one.
METRICS_URL = os.environ.get("KAISO_METRICS_URL", "").rstrip("/")

# Nexus, the applications hub. Same treatment.
NEXUS_URL = os.environ.get("KAISO_NEXUS_URL", "").rstrip("/")

PORT = int(os.environ.get("PORT", "8509"))

# ── Fiscal calendar ───────────────────────────────────────────────────────────
# The month the fiscal year starts in. October = 10, for the Trinidad and Tobago
# public-sector year running 1 October to 30 September.
#
# A CONSTANT RATHER THAN A SETTING, deliberately. Nothing varies it today, and a
# per-deployment fiscal start would have to be read before any grid could be
# drawn — which means a database round trip inside monarch.fiscal, a module that
# is otherwise pure arithmetic and testable without one. Make it configurable when
# something actually needs it to vary.
FISCAL_YEAR_START_MONTH = 10


def public_config() -> dict:
    """The subset safe to hand to a template. Never the database URLs."""
    return {
        "app_name": APP_NAME,
        "app_short": APP_SHORT,
        "environment": ENVIRONMENT,
        "metrics_url": METRICS_URL,
        "nexus_url": NEXUS_URL,
    }
