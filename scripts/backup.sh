#!/usr/bin/env bash
#
# Nightly dumps of both Kaiso databases.
#
# WHY THIS EXISTS. Kaiso Metrics is a reporting mirror of SuiteCRM — losing it
# means a resync. Monarch is the opposite: hours and update notes are original
# records that exist nowhere else, nobody can reconstruct how many hours they
# worked three months ago, and there is no upstream system to re-import from.
# Until this script ran, `docker compose down -v` on the Metrics stack would have
# taken both databases with it.
#
# WHAT IT DOES NOT PROTECT AGAINST. /opt and /var/lib/docker are the SAME
# filesystem on this host, so these dumps survive a dropped volume, a dropped
# table and a bad migration — but NOT the loss of the disk or the VM. Getting a
# copy off this box is a separate, still-open piece of work.
#
# EVERY DUMP IS VERIFIED BEFORE IT IS KEPT. pg_dump exiting 0 means it wrote a
# file, not that the file can be read back; `pg_restore --list` is the cheap
# check that it is a well-formed archive. A backup nobody has ever read is a
# hypothesis.
#
# TO RESTORE one database into a scratch copy and check it before going near the
# real one:
#
#   docker cp <dir>/monarch.dump kaiso-metrics-postgres-1:/tmp/r.dump
#   docker exec kaiso-metrics-postgres-1 psql -U kaiso -d postgres \
#       -c 'CREATE DATABASE monarch_restore_check OWNER monarch'
#   docker exec kaiso-metrics-postgres-1 \
#       pg_restore -U kaiso -d monarch_restore_check --no-owner /tmp/r.dump
#
# Restoring OVER a live database additionally needs --clean --if-exists, and
# should be done with the app stopped.

set -euo pipefail

CONTAINER="${MONARCH_PG_CONTAINER:-kaiso-metrics-postgres-1}"
SUPERUSER="${MONARCH_PG_SUPERUSER:-kaiso}"
ROOT="${MONARCH_BACKUP_ROOT:-/opt/monarch-backups/backups}"
KEEP_DAYS="${MONARCH_BACKUP_KEEP_DAYS:-14}"
DATABASES="${MONARCH_BACKUP_DATABASES:-monarch kaiso}"

# Dumps contain every row in both databases, including the bcrypt hashes in
# `users`. They are never group- or world-readable, whatever the parent
# directory allows.
umask 077

log() { printf '%s  %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }
die() { log "FAILED: $*"; exit 1; }

command -v docker >/dev/null || die "docker not on PATH"
docker inspect "$CONTAINER" >/dev/null 2>&1 || die "no container named $CONTAINER"
[ -d "$ROOT" ] || die "backup root $ROOT does not exist"
[ -w "$ROOT" ] || die "backup root $ROOT is not writable by $(id -un)"

stamp="$(date +%Y-%m-%d_%H%M%S)"
dest="$ROOT/$stamp"
mkdir -p "$dest"

# A run that dies half way must not leave a partial directory looking like a
# good backup. Removed on any non-zero exit; cleared on success.
partial="$dest"
cleanup() { [ -n "${partial:-}" ] && rm -rf "$partial"; }
trap cleanup EXIT

log "backing up to $dest"

# ── Roles and their passwords ────────────────────────────────────────────────
# WITHOUT THIS A RESTORE IS NOT A RESTORE. The dumps below carry no role
# definitions, so restoring them onto a fresh server would leave `monarch` and
# `monarch_reader` nonexistent and the app unable to connect as either.
log "dumping globals (roles, passwords)"
docker exec "$CONTAINER" pg_dumpall -U "$SUPERUSER" --globals-only > "$dest/globals.sql" \
  || die "pg_dumpall --globals-only"
[ -s "$dest/globals.sql" ] || die "globals.sql is empty"

# ── Per-database dumps ───────────────────────────────────────────────────────
# Written INSIDE the container first, so pg_restore --list has a real seekable
# file to verify against, then copied out. Streaming straight to the host would
# leave nothing to check until it was too late to notice.
for db in $DATABASES; do
  log "dumping $db"
  docker exec "$CONTAINER" sh -c \
    "pg_dump -U '$SUPERUSER' -d '$db' -Fc -f '/tmp/backup-$db.dump'" \
    || die "pg_dump $db"

  docker exec "$CONTAINER" pg_restore --list "/tmp/backup-$db.dump" >/dev/null \
    || die "$db dump is not a readable archive"

  docker cp "$CONTAINER:/tmp/backup-$db.dump" "$dest/$db.dump" || die "docker cp $db"
  # `docker cp` PRESERVES THE MODE THE FILE HAD INSIDE THE CONTAINER and ignores
  # the host umask, so these arrive 0644 however this script was invoked. The
  # dump holds every row in the database, `users.password_hash` included, so the
  # mode is set explicitly rather than assumed from the umask above.
  chmod 600 "$dest/$db.dump" || die "chmod $db.dump"
  docker exec "$CONTAINER" rm -f "/tmp/backup-$db.dump" || true

  [ -s "$dest/$db.dump" ] || die "$db.dump is empty"
  log "  $db -> $(du -h "$dest/$db.dump" | cut -f1)"
done

# ── Manifest ─────────────────────────────────────────────────────────────────
# Checksums so a silently corrupted file can be told from a good one later.
( cd "$dest" && sha256sum ./* > MANIFEST.sha256 )
log "manifest written"

trap - EXIT
partial=""

# ── Retention ────────────────────────────────────────────────────────────────
# Only ever removes directories that look like our own timestamps, so a
# misconfigured ROOT cannot turn this into a delete of somebody else's folder.
removed=0
while IFS= read -r old; do
  rm -rf "$old"
  removed=$((removed + 1))
done < <(find "$ROOT" -mindepth 1 -maxdepth 1 -type d \
              -name '20[0-9][0-9]-[0-1][0-9]-[0-3][0-9]_[0-9]*' \
              -mtime "+$KEEP_DAYS" -print)

log "done. kept $(find "$ROOT" -mindepth 1 -maxdepth 1 -type d | wc -l) backup(s), removed $removed older than ${KEEP_DAYS}d"
