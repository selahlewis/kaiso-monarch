FROM python:3.12-slim

# uv - the package manager this project is built around (pyproject.toml / uv.lock)
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1     UV_LINK_MODE=copy     PYTHONUNBUFFERED=1     PYTHONDONTWRITEBYTECODE=1

# Dependencies in their own layer so code-only changes do not bust this cache.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .
RUN uv sync --frozen --no-dev

# Not root. The app writes nothing of its own to disk - it has two databases for
# that - so there is no reason for it to run with rights it never uses.
#
# --create-home IS REQUIRED. Without a home directory uv cannot create its cache,
# and the container crash-loops at startup. `useradd --system` does NOT create
# one by default, which is the trap: the image builds and the process dies.
RUN useradd --system --uid 10001 --create-home monarch \
    && chown -R monarch:monarch /app
USER monarch

EXPOSE 8509

# --chmod=0755 is LOAD-BEARING, not tidiness. Git records this script as mode
# 100644 (a Windows checkout does not track the execute bit unless core.fileMode
# is set), so a plain COPY lands it non-executable and the container cannot
# start. runc reports that as "executable file not found in $PATH", which points
# at a missing file rather than a missing permission bit and is a genuinely slow
# thing to diagnose.
#
# Setting it here rather than with a following `RUN chmod +x` keeps it correct
# whatever mode the file has in git, and costs no extra layer.
COPY --chmod=0755 docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
ENTRYPOINT ["docker-entrypoint.sh"]

# --no-dev on `uv run` for the same reason as in docker-entrypoint.sh: a bare
# `uv run` re-resolves the default dependency groups and would fetch the dev
# group from PyPI on every start, failing outright on a host with no outbound
# network. Both call sites need it.
#
# --proxy-headers and --forwarded-allow-ips are NOT cosmetic either: without them
# the request scheme always reads http behind Nginx Proxy Manager, the session
# cookie is never marked Secure on the public site, and sign-in appears to do
# nothing with no error anywhere.
CMD ["uv", "run", "--no-dev", "uvicorn", "monarch.main:app", \
     "--host", "0.0.0.0", "--port", "8509", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
