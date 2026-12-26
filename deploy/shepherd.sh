#!/usr/bin/env bash
# Run from the manager under dhmovies-shepherd.service.
set -euo pipefail
umask 077
site=${SITE:-/srv/dhmovies/site}
service=dhmovies_movies
tag=ghcr.io/drew-harris/dhmovies:main
filter=label=net.drewh.shepherd=movies
shepherd=containrrr/shepherd:v1.8.1@sha256:b117c2394832e088932d5e1eebb8df6c1924f47d0fef31788cb310c0fe3bf7db

fail() { echo "$*" >&2; exit 1; }
image() { docker service inspect "$service" -f '{{.Spec.TaskTemplate.ContainerSpec.Image}}'; }
ready() {
    [[ $(docker service inspect "$service" -f '{{if .UpdateStatus}}{{.UpdateStatus.State}}{{else}}completed{{end}}') == completed ]] &&
    [[ $(docker service ls --filter "$filter" --format '{{.Replicas}}') == 1/1 ]] &&
    [[ -n $(docker ps -q --filter "label=com.docker.swarm.service.name=$service" --filter health=healthy) ]]
}

# Shepherd processes every matching service. Refuse ambiguous or unpinned deployments.
[[ ! -e pending ]] || fail 'Previous rollout needs review. See pending and the service journal.'
[[ $(docker service ls --filter "$filter" --format '{{.Name}}') == "$service" ]] || fail 'Unexpected Shepherd targets'
ready || fail 'Movies is not ready for an update'
current=$(image)
[[ $current == "$tag"@sha256:* ]] || fail 'Unexpected Movies image'
[[ $(cat "$site/data/state/listen.port") == 11692 ]] || fail 'Check the saved peer port'

# Only snapshot on change. The publish workflow produces a single amd64 manifest.
digest=$(docker manifest inspect --verbose "$tag" | python3 -c 'import json,sys; print(json.load(sys.stdin)["Descriptor"]["digest"])')
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || fail 'Invalid image digest'
if [[ $current == "$tag@$digest" ]]; then
    echo "Movies is current: $digest"
    exit 0
fi
docker pull -q "${tag%:main}@$digest"
docker image inspect "$shepherd" >/dev/null
snapshot=$(mktemp -d "$site/backups/shepherd-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXXXX")
echo "$current" > "$snapshot/image"
cp "$site/data/state/listen.port" "$snapshot/"
python3 - "$site/data/state/state.db" "$snapshot/state.db" <<'PY'
import sqlite3, sys
from pathlib import Path

with sqlite3.connect(Path(sys.argv[1]).as_uri() + "?mode=ro", uri=True) as db, sqlite3.connect(sys.argv[2]) as backup:
    db.backup(backup)
    if backup.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise SystemExit("Movies snapshot failed integrity check")
PY

# The marker survives crashes, rollbacks and reboots. Shepherd itself may exit 0 on failure.
echo "$snapshot" > pending
echo "Updating Movies from $current to $digest. Backup: $snapshot"
docker run --rm --pull=never --read-only --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs /tmp -v /var/run/docker.sock:/var/run/docker.sock:ro \
    -e DOCKER_CONFIG=/tmp/docker -e TZ=UTC -e RUN_ONCE_AND_EXIT=true \
    -e FILTER_SERVICES="$filter" "$shepherd"
# The CLI can return before the manager finishes the 90-second monitor.
for _ in {1..60}; do
    [[ $(docker service inspect "$service" -f '{{.UpdateStatus.State}}') == updating ]] || break
    sleep 2
done
ready && [[ $(image) == "$tag@$digest" ]] || fail 'Check the Swarm rollout before resuming updates'
movies=$(docker ps -q --filter "label=com.docker.swarm.service.name=$service")
docker exec "$movies" curl -fsS --max-time 10 http://127.0.0.1:47919/healthz
docker exec "$movies" torrential jellyfin status >/dev/null
docker exec "$movies" curl -fsS --max-time 10 http://127.0.0.1:47919/healthz/imports |
    python3 -c 'import json,sys; sys.exit(0 if json.load(sys.stdin)["failed"] == 0 else 1)'
echo "Movies healthy on $digest"
rm pending
