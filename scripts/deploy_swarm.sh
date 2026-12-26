#!/usr/bin/env bash
# Run as the site owner from the reviewed checkout on the single Appbox manager.
set -euo pipefail
if [[ $EUID == 0 || ! -r "${SITE:?}/secrets/jellyfin-key" ]]; then
    echo "Run as the non-root owner of an initialized site." >&2
    exit 1
fi
docker stack config -c deploy/stack.yml | docker stack deploy --detach=false "$@" -c - dhmovies
python3 -B scripts/subtitles.py
