# Appbox: single-node Docker Swarm

## Handoff · 2026-12-26

**[Movies](https://movies.drewh.net) and [Jellyfin](https://tv.drewh.net)
are live on Appbox.** Keep `CADDY_REPLICAS=1` for updates. The original
`drew` administrator is linked. Host Caddy is installed but disabled for
[rollback](#cut-over-from-host-caddy).

| Area | Verified | Still open |
| --- | --- | --- |
| Repository | [Revision `8ecdf9d`](https://github.com/drew-harris/dhmovies/commit/8ecdf9d4c4d43b6adc744d51ebd0620caf250e0f) includes the proxy trust fix. | Keep required checks on changes to the publish workflow. |
| Release | All three services have one healthy task. Shepherd tracks the published Movies image. | Preserve the proxy networks and peer port during updates. |
| VPS | Ubuntu 26.04 LTS, Docker 29.1.3, Compose 2.40.3. An offline snapshot of application state was taken before cutover. | Full off-host backups and a tested site restore are pending. |
| Public edge | Both names redirect to HTTPS. The real gateway reached Caddy and a forced certificate reload succeeded. | Verify actual renewal and reboot recovery before removing host Caddy. |
| [Peer port](#bittorrent-peer-port) | Movies accepts TCP and answers UDP DHT pings on 11692. DHT peers reported the same public port. | Measure incoming peers and throughput during an active download. |
| Testing | Live anonymous, member and administrator API checks passed. The temporary member was removed and the administrator password rotated. | Test two-user playback on a physical TV. |

### Decisions to preserve

- Two targets: [local Compose development](../README.md#local-development)
  and one Swarm manager on Appbox. Keep the [Compose release rehearsal](deployment.md)
  until Swarm covers its checks. Phase 10 checkmarks in [PLAN.md](../PLAN.md#phase-10--production-hardening-and-deployment)
  describe that rehearsal. Compose also handles the one-time Jellyfin wizard.
- The fork now builds the Blood app, embedded web UI and `vendor/btorrent`
  from [one Dockerfile](../docker/Dockerfile). The old Rust/React trees,
  installers, NAS templates and upstream release jobs were removed. The
  [fixtures](../pkg/README.md) moved to `tests/fixtures/`. Keep in-app
  upstream updates off.
- GitHub tests and publishes. [Shepherd](#automatic-updates-and-recovery)
  updates only the Movies image. Use the [stack command](#render-and-deploy)
  for initial setup and reviewed configuration changes. No SSH key in Actions.
- **Admin access uses the normal HTTPS sites.** Sign in to Movies and open
  **Account**, or sign in to Jellyfin and open **Dashboard**. Each application
  enforces its own administrator role. No SSH forwarding, separate listener
  or browser DNS overrides. This decision postdates `59efe00`; use the
  updated proxy configuration and tests when preparing the deployment.

### Published images

The [verified publish run](https://github.com/drew-harris/dhmovies/actions/runs/51985587009)
passed. [CI](../.github/workflows/ci.yml) runs on pull requests and is
called by [Publish Movies](../.github/workflows/publish.yml) on pushes to
`main`. CI exports the exact tested release image. Only the fork's publish
job has package write access. It pushes `sha-<full commit>` and promotes
that image to `main` if the commit is still the branch head.

On the manager, inspect the actual running release before a manual redeploy.
A previously saved render can point to an older release after a Shepherd update.

```bash
movies=$(docker ps -q --filter label=com.docker.swarm.service.name=dhmovies_movies)
export SHA="$(docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$movies")"
ref=$(docker service inspect dhmovies_movies -f '{{.Spec.TaskTemplate.ContainerSpec.Image}}')
export MOVIES_DIGEST="${ref##*@}"
printf '%s %s\n' "$SHA" "$MOVIES_DIGEST"
```

For a fresh installation, use the revision and digest from the same successful
[Publish Movies run](https://github.com/drew-harris/dhmovies/actions/workflows/publish.yml).

Before the admin routing change, local validation passed `make dev`,
`make smoke`, `make test` (1,517 passed,
46 skipped), `make auth-test`, `make isolation-test`, `make jellyfin-test`
and `make phase-test PHASE=10 VERSION=0.1.0-cleanup`. The last command
covered browser provisioning, shared media, playback, limits, HTTPS,
migration failure, backup and restore. CI passed the same stages on amd64.
Run the builds sequentially on memory-constrained machines.

### Local verification

The Swarm template and Compose rehearsal now use one HTTPS listener.
`make dev`, `make smoke`, `make auth-test`, `make jellyfin-test` and
`make release-test VERSION=0.1.0-admin` passed with this change. The
rehearsal checked [admin roles](#https-authorization-checks) against both
real applications and exercised backup and recovery. Jellyfin 10.11.8
logged a session token on logout at Information level. Keep the
`SessionManager` override at Warning; the test checks both container and
persistent Jellyfin logs for credentials.

The updated Swarm template rendered with Caddy at zero and one replica.
An isolated Caddy 2.11.9 test with a simulated PROXY header and mock
backends verified TLS, admin routing, replacement of client-supplied
forwarding headers and blocking of setup, engine and health routes.
A disposable single-node Swarm subsequently ran all three services with a
simulated PROXY sender, test certificates and no host ports. Movies saw the
same overlay load balancer address before and after Caddy changed task IPs.
Client limits stayed separate, spoofed headers failed to bypass them and
both applications enforced their HTTPS admin roles. Movies returned 503 for
login while Jellyfin was down and recovered when it started. The local
Docker VM required a named volume for SQLite because its bind mount was
FUSE. Appbox passed the local filesystem checks below.

## Target architecture

One [stack template](../deploy/stack.yml) runs Movies, Jellyfin and
[Caddy](../deploy/Caddyfile.swarm). Appbox forwards HTTPS to TCP 443 on
the node. Caddy handles the PROXY header and TLS, then routes by hostname:

```text
movies.drewh.net ─┐                  ┌─ movies:47919
                  ├─ Caddy :8443 ────┤
tv.drewh.net ─────┘                  └─ jellyfin:8096
```

Caddy publishes TCP 443 in host mode to preserve the gateway address.
Movies publishes only its BitTorrent listener, TCP and UDP 11692 in host
mode. Appbox forwards this assigned combined port directly to the VPS.
Peer traffic bypasses Caddy. The Movies HTTP API and Jellyfin stay on
the overlays. The default overlay carries the Movies to Jellyfin API calls.
The `web` overlay connects Caddy to Movies. Only Caddy and Jellyfin
join the internal `tv_proxy` overlay. All three services use one replica
each, with stop-first updates. Caddy blocks the Jellyfin setup wizard,
Movies engine RPC, internal health checks, casting, ffmpeg and pairing.
It passes admin requests to the applications for authorization.

Appbox manages the certificates. The existing host Caddy 2.11.9 uses
`/etc/caddy/Caddyfile` and a read-only bind for the Movies domain via
`/etc/systemd/system/caddy.service.d/appbox.conf`. The old host timer
`caddy-appbox-reload.timer` is disabled. The daily
`dhmovies-caddy-reload.timer` reloads the current healthy Swarm task
via `/usr/local/sbin/dhmovies-caddy-reload`. Swarm mounts each
domain directory directly, read-only. Keep the provider's renewal mechanism.
Only the Appbox gateway may supply PROXY headers on the public listener.

## Before the first deployment

### 1. Verify proxy trust

Caddy trusts the Appbox gateway to send PROXY headers. For Movies it replaces
`X-Forwarded-For` with that client address and `X-Movies-Proxy` with a
[Swarm secret](https://docs.docker.com/engine/swarm/secrets/) shared only
with Movies. Caddy strips the credential header on the Jellyfin route.
Keep this HTTP hop on the private single-node overlay and keep request
headers out of logs. Anyone with the secret can assert a client address.

[Movies](../pkg/daemon/http.blood) reads `DREWH_PROXY_SECRET_FILE` at startup
and requires 64 hex digits when configured. It checks each network request
for one matching credential and one valid IP. Otherwise the socket peer
provides the address for [throttling](../pkg/daemon/http_auth.blood).
Forwarding never grants local CLI access. Compose continues to use loopback
without a secret. Never allowlist the gateway, a task IP or the shared
overlay load balancer in Movies.

For Jellyfin, set **Known Proxies** to the dedicated `tv_proxy` subnet
(`10.242.0.0/28`), never the default overlay. Swarm can present its
load balancer as the peer, and task addresses can change. Keep this subnet
exclusive to the two services. On a new host check for conflicts before
deploying, and change the subnet and the Jellyfin setting together if needed.
After the wizard, enable remote access for the server and intended users,
set the public HTTPS port to 443, and leave automatic port mapping off.
Restart Jellyfin and verify a remote sign-in shows the client address
even with client-supplied forwarding headers.

Repeat these checks on a disposable stack when changing either side.

1. Use two source addresses via a simulated gateway. Within one clock minute,
   POST `{}` ten times to `/api/auth/login` with JSON and the correct Origin
   from one client. Expect 400 each time, then 429 on both login and
   `/api/auth/password`. Vary spoofed forwarding and proxy headers throughout.
   The other client should still be able to sign in.
2. Replace the Caddy task and repeat. From a separate overlay task, send
   requests directly to Movies with the public Host and Origin. Changing
   forwarding headers must never reset that task's attempt count.
3. Repeat the [HTTPS authorization checks](#https-authorization-checks).
   Verify Jellyfin's known proxies and remote access separately before
   cutover. The [wizard](../scripts/jellyfin.py) disables remote access and
   automatic port mapping. A simulated gateway does not verify remote TV access.

### 2. Prepare Appbox and verify the pull

**Already initialized on Appbox.** Skip installation and Swarm initialization
on this host. The site owner has Docker access. Docker uses separate bridge
and overlay pools. A Docker systemd drop-in loads `/etc/docker/dhmovies-swarm.nft`
before each daemon start to block non-loopback traffic to the single node's
Swarm ports. Check with `sudo nft list table inet dhmovies_swarm`.

SQLite WAL and integrity checks passed under `/srv`. Temporary Swarm tasks
using the pinned images as `1000:1000` verified hardlinks, writable state,
config and cache, read-only Jellyfin media, and access to both certificate
pairs. The checks published no ports and left no services or test data.

**Storage limit:** A write under `/srv` also consumed space on the smaller
Appbox quota reported by `df -B1 /APPBOX_DATA`. Check both filesystems when
setting download limits and leave room for other apps and backups.
[Appbox requires independent backups](https://www.appbox.co/policies/terms-of-service).
Confirm VPS disk retention before relying on it across a reinstall.

#### Fresh node checklist

Use the owner's Appbox SSH connection details over IPv4 for host maintenance.
Keep credentials, private keys, site files and backups out of this public
repository.

1. Confirm storage quota and retention with Appbox. `/srv` is local ext4;
   `/home/appbox` and `/APPBOX_DATA` are virtiofs. Keep SQLite and media
   under `/srv/dhmovies/site`. Check hardlinks and read-only media access.
2. Install `docker.io` and `docker-compose-v2`, enable Docker and arrange
   Docker access for the site owner (root-equivalent). Check Docker subnets
   for overlap with the Appbox network and keep Swarm management and overlay
   ports private. Run `docker swarm init --advertise-addr <VPS-private-IP>`
   once on the fresh node. Confirm `docker node ls` shows a ready manager.
3. Use a reviewed checkout. Export `SHA` and `MOVIES_DIGEST` from the same
   successful publish run (full commit and job summary). On Appbox:

   ```bash
   image="ghcr.io/drew-harris/dhmovies@${MOVIES_DIGEST:?}"
   docker pull "$image"
   test "$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")" = "${SHA:?}"
   ```

   The verified image defaulted to the CI runner's `1001:1001`. The stack
   overrides it to the Appbox owner's `1000:1000`. Check the running tasks
   can write their bind mounts and Caddy can read both certificate pairs.

### 3. Bootstrap once

**Complete on Appbox.** Skip this section on the existing site. The wizard
created the Jellyfin administrator `drew` and verified the integration key.
The temporary container and network were removed. Jellyfin remote access
was enabled after bootstrap on the dedicated proxy network.
The Swarm proxy secret exists, the gateway matches host Caddy's trusted
sender, and the pinned Caddy image validated the staged configuration
with both certificate pairs offline.

#### Fresh site only

Use [scripts/deploy.py](../scripts/deploy.py) **only for `init` and
`bootstrap`** on a fresh site as the non-root owner. `init` requires a
version tag. The stack itself uses the paired digest. Bootstrap runs a
temporary loopback Jellyfin with Compose, creates `drew` and the API key,
then removes the temporary container. Never use Compose `up`, `backup`
or `restore` on this Swarm site: Compose uses a different SQLite volume.

```bash
export SITE=/srv/dhmovies/site
export APPBOX_GATEWAY="$(ip -4 route show default | awk 'NR==1 {print $3}')"
export CADDY_REPLICAS=0
sudo install -d -m 0700 -o "$(id -u)" -g "$(id -g)" /srv/dhmovies
python3 -B scripts/deploy.py "$SITE" init \
  --image "ghcr.io/drew-harris/dhmovies:sha-${SHA:?}" \
  --movies movies.drewh.net --tv tv.drewh.net
python3 -B scripts/deploy.py "$SITE" bootstrap
install -d -m 0700 "$SITE/data/state"
printf '11692\n' > "$SITE/data/state/listen.port"
install -d -m 0700 "$SITE/caddy"
install -m 0600 deploy/Caddyfile.swarm "$SITE/caddy/Caddyfile"
# Once per site. Only the name goes into the deployment environment.
export MOVIES_PROXY_SECRET=dhmovies-proxy-v1
python3 -c 'import secrets, sys; sys.stdout.write(secrets.token_hex(32))' | docker secret create "$MOVIES_PROXY_SECRET" -
```

Verify the gateway matches the trusted sender in the live host Caddyfile.
Keep `data/state`, downloads and libraries under the single `/data` mount.
Jellyfin sees only `data/libraries` as read-only `/media`. Swarm ignores
`release.env` and `limits.env`. Add any extra
[resource limits](auth-testing.md#resource-limits) explicitly to the template.

## Render and deploy

Run from a reviewed checkout on the manager. Before a manual change, stop
`dhmovies-shepherd.timer` if installed and wait for any active run to finish.
Select the [image revision and digest](#published-images). The checkout for
the stack template may differ from the running application revision.

```bash
export SITE=/srv/dhmovies/site
export APPBOX_GATEWAY="$(ip -4 route show default | awk 'NR==1 {print $3}')"
export MOVIES_PROXY_SECRET=dhmovies-proxy-v1
export CADDY_REPLICAS=1
test "$(cat "$SITE/data/state/listen.port")" = 11692 || exit 1
docker stack config -c deploy/stack.yml
```

Run from the reviewed checkout on the Swarm manager. Supply the following
as exported environment variables; `docker stack config` does not load a
Compose `.env` automatically. Keep credentials out of the rendered YAML.

| Variable | Value |
| --- | --- |
| `SITE` | `/srv/dhmovies/site`, owned by UID:GID `1000:1000` |
| `APPBOX_GATEWAY` | IPv4 of the Appbox PROXY sender. Verify against the VPS default gateway before trusting it. |
| `MOVIES_PROXY_SECRET` | Name of the external Swarm secret, default `dhmovies-proxy-v1`. Keep the same name for updates. |
| `MOVIES_DIGEST` | `sha256:` plus the 64 hex digits published for the tested `ghcr.io/drew-harris/dhmovies` image |
| `CADDY_REPLICAS` | `0` for bootstrap, `1` at cutover and for every normal update |
| `DREWH_UPLOAD_BPS` | Leave at `0` to disable piece uploads. A positive value such as `1048576` allows up to four peers to receive pieces at a combined 1 MiB/s. This applies to all users and torrents. |

For slow transfers, compare the connected seeds and verified bytes over time
with `torrential --json status` inside the Movies container. Check `iostat
-dxmy 2` and `/proc/pressure/io` during the same interval. The torrent writer
normally queues up to 4 MiB. After a write stalls for 500 ms, it can queue up
to 128 MiB until the disk catches up. A slow flush by itself does not prove
that a torrent write reached that threshold.

Use the [Swarm deployment script](../scripts/deploy_swarm.sh) for the first install and manual updates. It shares a lock with Shepherd.

```bash
scripts/deploy_swarm.sh
docker stack services dhmovies
docker stack ps --no-trunc dhmovies
```

Use `docker stack config -c deploy/stack.yml` alone to preview. For a private
GHCR package, log in with a read-only token and add `--with-registry-auth`
to `scripts/deploy_swarm.sh`. The script waits for convergence, then
[configures Subtitle Extract](../scripts/subtitles.py) in the running Jellyfin
service. Check replicas, container health and HTTPS before restarting the timer.

### Embedded subtitles

On the first upgrade of an existing site, allow for one brief Jellyfin
restart that interrupts playback. The installer verifies the active task's
configuration mount, stages Subtitle Extract 7.0.0.0 under
`$SITE/jellyfin/plugins` and restarts just Jellyfin to load it. Fresh
bootstrap already stages the plugin. Keep this version paired with Jellyfin
10.11.8. The archive is checked against its pinned SHA-256 and plugin
auto-updates are disabled for this installation.

The script verifies the plugin, enables extraction during scans and starts
**Extract Subtitles** in the background for existing titles. Check progress
in Jellyfin under **Dashboard → Scheduled Tasks**. A large library can take
time and additional disk I/O. New imports can spend longer scanning.
The extracted tracks live in Jellyfin's persistent data under `/config`.
The library stays read-only. This does not search online for missing captions.

If setup fails after the stack converges, rerun `python3 -B scripts/subtitles.py`
with the same `SITE`. Running and completed tasks are left alone. A failed or
cancelled task is retried. A conflicting plugin version or changed binary
stops setup for inspection. To roll back the plugin, stop the Jellyfin
service, move the installed plugin directory outside `plugins`, then restore
one replica using the previous deployment procedure.

### BitTorrent peer port

Keep `$SITE/data/state/listen.port` in backups. Movies reads it at startup
and selects a random port if it is missing. If the Appbox assignment changes,
back up the old file and stack, then change the saved number and both
`target` and `published` values for TCP and UDP together. Restart Movies
with the new mapping and verify the actual listeners. Restore the old file
before rolling back the service. Changing `CADDY_REPLICAS` affects HTTPS
only. For a completely private rehearsal omit the Movies port mappings too.

```bash
movies=$(docker ps -q --filter label=com.docker.swarm.service.name=dhmovies_movies)
pid=$(docker inspect -f '{{.State.Pid}}' "$movies")
docker service inspect dhmovies_movies --format '{{json .Endpoint.Ports}}'
sudo nsenter -t "$pid" -n ss -lntu 'sport = :11692'
```

From outside Appbox, verify TCP with `nc -vz movies.drewh.net 11692`
and UDP with a BitTorrent DHT ping. A successful UDP send alone does not
confirm the return path.

The 2026-12-26 change restarted only Movies. The previous stack and
`listen.port` are in `$SITE/backups/pre-peer-port-11692-20261226`.
Both downloads had already finished when the port opened.

### Proxy credential rotation

To rotate the proxy credential, create a new versioned secret with the
bootstrap command above using a new name. Scale Caddy to zero, deploy both
services with the new `MOVIES_PROXY_SECRET` and `CADDY_REPLICAS=0`, then
restore Caddy once Movies is healthy. Record the new name for subsequent
deployments and keep the old secret until the rollback window closes.

### Private deployment verified on Appbox

The first Jellyfin status check failed just after both tasks became healthy.
It succeeded on retry without a restart. Confirm application connectivity
before linking an administrator. To check the current deployment over SSH
without redeploying, run

```bash
docker stack services dhmovies
docker stack ps dhmovies
movies=$(docker ps -q --filter label=com.docker.swarm.service.name=dhmovies_movies)
docker exec "$movies" torrential jellyfin status
docker exec "$movies" curl -fsS http://127.0.0.1:47919/healthz/imports
```

Private checks inside the Movies network namespace passed for sign-in,
administrator access, cookie flags, anonymous and cross-origin rejection,
logout and session invalidation. The embedded JavaScript, CSS, WebAssembly
and font matched their content hashes. Neither app published a host port.
The host Caddy placeholder was unchanged over HTTPS.

These private checks preceded the public gateway and role tests below.

## Cut over from host Caddy

**Complete on Appbox.** The gateway address matched the configured sender.
Jellyfin reported the simulated client in the private rehearsal and a public
client address through the live gateway. Both apps passed the public role
checks. Login with the rotated password succeeded in both apps. The initial
password file and temporary member were removed.

For emergency rollback on this host, run
`sudo /usr/local/sbin/dhmovies-edge-rollback`. This disables the Swarm
reload timer, scales Swarm Caddy to zero, and brings back the previous host
service and timer. The web apps become private, but the BitTorrent port
remains published. The old host service
only serves the Movies placeholder. The host configuration and offline
snapshot are in the site's `backups/pre-cutover-20261226` directory.
The snapshot predates password rotation and is not a full site backup.

### Fresh cutover checklist

1. **Already complete on Appbox.** For a fresh site, run the deployment script with
   `CADDY_REPLICAS=0`. When both apps are healthy and Jellyfin status
   succeeds, link the original `drew` account by Jellyfin ID:

   ```bash
   movies=$(docker ps -q --filter label=com.docker.swarm.service.name=dhmovies_movies)
   docker exec "$movies" torrential jellyfin status
   docker exec "$movies" torrential admin bootstrap drew
   ```

2. After owner approval, check the Appbox certificate mounts under `/etc/ssl/domains/`. Save the
   host Caddyfile and systemd drop-in. Stop and disable `caddy-appbox-reload.timer`
   and `caddy.service` to free 443. Set `export CADDY_REPLICAS=1` and run
   the same deployment script. On failure scale `dhmovies_caddy` to zero, wait for
   443 to be free and restart the host service and timer.
3. Test TLS and both hostnames externally. Confirm the gateway address reaches
   Caddy unchanged. Run the authorization checks below. Restore host Caddy
   immediately if an unauthorized request succeeds.
4. Rotate the generated administrator password, remove
   `$SITE/jellyfin-admin-password` and test [two-user TV playback](auth-testing.md#jellyfin-imports).
5. Replace the old renewal timer with a timer that runs `caddy reload --force
   --config /etc/caddy/Caddyfile` inside the current Caddy task after
   certificate changes. Test renewal and reboot before uninstalling host Caddy.

### HTTPS authorization checks

Run [the release rehearsal](../scripts/test_release.py) locally, then repeat
these checks through the real Swarm proxy with separate accounts. Check the
API responses directly; hiding a menu is insufficient.

| Request | Anonymous | Member | Administrator |
| --- | --- | --- | --- |
| Movies `GET /api/admin/users` | 401 | 403 | 200 |
| Movies `POST /api/admin/users` with correct Origin and valid action | 401 | 403 | 200 |
| Jellyfin `GET /Auth/Keys` | 401 | 403 | 200 |

- Movies `/login` loads, anonymous `/api/jobs` returns 401, and `/engine`
  and `/healthz` return 404. Jellyfin `/health` returns `Healthy` and
  `/Startup/Configuration` returns 404. Keep credentials and API responses
  containing keys out of logs.
- Verify secure, HttpOnly, SameSite=Strict Movies cookies, rejection of
  cross-origin admin writes (403), and immediate rejection of revoked
  sessions (401). Check that a member cannot preview another user's
  cleanup. Verify **Account** and **Dashboard** work for the administrator.

## Automatic updates and recovery

The Appbox manager checks GHCR five minutes after each check finishes.
The [timer](../deploy/dhmovies-shepherd.timer) starts a
[one-shot service](../deploy/dhmovies-shepherd.service) as the site owner.
The [guard script](../deploy/shepherd.sh) skips unchanged digests and
requires exactly one healthy, opted-in service, `dhmovies_movies`.
It pre-pulls the image and uses SQLite online backup to save and check
the Movies database, alongside the previous image reference and peer port.
Backups are local under `$SITE/backups/shepherd-*`. Monitor disk space
and retain independent backups of media, configuration, secrets and Jellyfin.

[Shepherd v1.8.1](https://github.com/containrrr/shepherd/tree/v1.8.1) runs
once per change with the service label filter. Keep `:main@sha256:…` in the
Movies service definition. The digest pins a manual deployment and Shepherd
uses the tag to resolve updates. Movies restarts briefly, even if in use.
The timer does not deploy repository files, plugins, Caddy or Jellyfin.
Review those separately. A tag change during the check can cause a digest
mismatch, which leaves the rollout pending for review.

### Install on the Appbox manager

After the production stack has converged, run as `appbox` from the reviewed
checkout. The timer is independent of the stack and should stay off during
bootstrap. The Docker socket grants manager access even with a read-only
mount. Review and pin the Shepherd image before changing versions.

```bash
ops=/srv/dhmovies/ops/shepherd
install -d -m 0700 "$ops"
install -m 0600 deploy/shepherd.sh "$ops/"
docker pull "$(sed -n 's/^shepherd=//p' deploy/shepherd.sh)"
sudo install -m 0644 deploy/dhmovies-shepherd.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now dhmovies-shepherd.timer
systemctl list-timers --all dhmovies-shepherd.timer
sudo journalctl -u dhmovies-shepherd.service -n 20
```

### Pause and recover

1. Run `sudo systemctl stop dhmovies-shepherd.timer`. Let an in-flight
   update finish. Inspect the journal and `docker service ps dhmovies_movies`.
2. Swarm attempts to roll back a failed Movies task during its 90-second
   update monitor. The guard also checks the resulting image, health,
   Jellyfin connectivity and failed imports. A failed post-check blocks
   subsequent updates without undoing a database migration. The file
   `/srv/dhmovies/ops/shepherd/pending` points to the pre-update snapshot.
3. If recovery requires an older schema, stop Movies, preserve the current
   state, restore the matching database with the old WAL and SHM files
   set aside, invalidate restored sessions, then deploy its matching image.
   Review writes and file changes since the snapshot before restoring.
4. Verify the service is healthy, the Swarm update is complete and the
   published tag is safe before removing `pending` and restarting the timer.
   A tag that still points to a bad build will otherwise be tried again.
