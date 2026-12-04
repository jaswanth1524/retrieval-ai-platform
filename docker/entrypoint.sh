#!/bin/sh
# The API image's entrypoint: prepares the scratch directory, then runs the command.
#
# docker-compose.yml points TMPDIR at /app/data/tmp, on the docrag_data volume: uploads
# are received there before any route runs, so a memory-backed /tmp capped what could be
# imported (a migration bundle up to MAX_MIGRATE_BYTES needed room for two copies). Unlike
# a tmpfs, a directory on a volume survives a restart, so what a killed upload or pack left
# there is removed here — only in that compose-managed directory, never a TMPDIR set by
# hand. A volume created before this directory existed in the image doesn't have it, and
# Python silently falls back to /tmp when TMPDIR is missing: it is created here too.
set -eu

COMPOSE_SCRATCH=/app/data/tmp

if [ -n "${TMPDIR:-}" ]; then
    mkdir -p "$TMPDIR"
    if [ "$TMPDIR" = "$COMPOSE_SCRATCH" ]; then
        find "$COMPOSE_SCRATCH" -mindepth 1 -delete 2>/dev/null || true
    fi
fi

exec "$@"
