#!/bin/sh
# Adjusts the runtime user to PUID/PGID (NAS-friendly), fixes ownership of Sonara's own writable
# directories, then drops privileges. Music directories are never chowned: Sonara must not change
# ownership of a user's library.
set -eu

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"

if [ "$(id -u)" = "0" ]; then
    case "$PUID$PGID" in
        *[!0-9]*) echo "PUID and PGID must be numeric" >&2; exit 64 ;;
    esac
    if [ "$PUID" = "0" ] || [ "$PGID" = "0" ]; then
        echo "Refusing to run Sonara as root (PUID/PGID 0). Choose an unprivileged user." >&2
        exit 64
    fi
    if [ "$(id -g sonara)" != "$PGID" ]; then
        groupmod --non-unique --gid "$PGID" sonara
    fi
    if [ "$(id -u sonara)" != "$PUID" ]; then
        usermod --non-unique --uid "$PUID" sonara
    fi
    for dir in "${SONARA_DATA_DIR:-/data}" "${SONARA_DOWNLOADS_DIR:-/downloads}"; do
        mkdir -p "$dir"
        # Only fix ownership when it differs, to avoid slow recursive chowns on every start.
        if [ "$(stat -c %u:%g "$dir")" != "$PUID:$PGID" ]; then
            chown -R "$PUID:$PGID" "$dir"
        fi
    done
    exec setpriv --reuid="$PUID" --regid="$PGID" --init-groups --inh-caps=-all sonara "$@"
fi

exec sonara "$@"
