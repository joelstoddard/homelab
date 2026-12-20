# Immich: the photo library

`kubernetes/clusters/homelab/immich/` serves Immich at `immich.${DOMAIN}`: the
central store for photos and videos, which the phones back up to. Machine
learning (smart search, faces, duplicates, OCR) is off.

## Source

`ghcr.io/immich-app/immich-server` (AGPL-3.0), multi-arch, pinned by tag and
digest. The database is `ghcr.io/immich-app/postgres`, PostgreSQL 19 with the
VectorChord extension, also pinned. There is no `immich-machine-learning`
Deployment.

## Storage

**The library on one dataset on Voyager.** `Voyager/immich`, exported at
`/mnt/Voyager/immich` with Mapall user and group `immich`, following
MeTube's dataset (`docs/design/metube.md`, "Storage"). The server mounts it
at `/data`, the path it detects as its media location: originals, thumbnails,
encoded video, profile pictures and the backup state all live under it. The
PersistentVolume's 1 TiB is nominal; the dataset quota is the real bound.

**The database on Longhorn.** A 5 GiB claim, never NFS: PostgreSQL corrupts
on a network share, and the image's entrypoint refuses one. The claim mounts
at the image's `VOLUME`, `/var/lib/postgresql`, and `PGDATA` is
`/var/lib/postgresql/19/docker` inside it. Immich's compose file mounts
`/var/lib/postgresql/data`, which with this image leaves the cluster on an
anonymous volume: the trap `docs/design/dawarich.md` describes.

**Valkey for the job queue.** Sure's Deployment: `noeviction`, no
persistence, so a restart drops only queued jobs.

Nothing leaves Voyager (#228). Immich's own nightly database dump (on by
default, 14 kept) writes to `/data/backups`, on the same dataset as the
library, so it covers a lost Longhorn volume but not a lost Voyager.

### Creating the dataset (TrueNAS CORE)

Done once, before the first deploy:

1. Accounts > Users > Add: username `immich`, a new primary group `immich`,
   no password, login disabled.
2. Storage > Pools > Voyager > Add Dataset: name `immich`, with a quota.
   Edit Permissions: user and group `immich`.
3. Sharing > Unix (NFS) Shares > Add: path `/mnt/Voyager/immich`; Advanced:
   Mapall User and Mapall Group `immich`; the same authorized networks as the
   Paperless share.

## The containers

**Non-root on a read-only root.** The server runs as uid 1000 with every
capability dropped and one `/tmp` `emptyDir`; PostgreSQL runs as the image's
uid 999 with `emptyDir`s for its socket, `/tmp`, `/dev/shm` (128 MiB, as the
compose file's `shm_size`) and `/etc/postgresql`, where the entrypoint writes
`postgresql.conf` on every start. Every workload meets `restricted`.
Boot-tested in a scratch namespace under the same constraints, including one
upload and its thumbnails, before the first deploy.

**Service links off.** The Service named `immich` would put
`IMMICH_PORT=tcp://...` in the pod's environment, which the server reads as
its listen port and refuses at start. `enableServiceLinks: false` keeps it
out.

**Settings from the environment.** `IMMICH_CONFIG_<KEY>` sets any admin
setting by its snake-cased path, and a setting set this way is locked in the
UI. Only machine learning and OAuth are set; everything else is the UI's.

**Placement by requests alone.** No affinity: the server requests 640 MiB and
PostgreSQL 512 MiB, near what the boot test measured once the first geodata
import finished, and the scheduler places them.

**The first start is slow.** Migrations run on every start, and the first
imports the reverse-geocoding data into PostgreSQL, during which the metadata
queue is paused. The liveness probe waits five minutes.

## Access

**Its own login, plus Authelia.** Immich keeps its local login as break
glass and also signs in through Authelia (OIDC, `docs/design/authelia.md`).
Auto-registration is off, so an OIDC login links to the Immich user with the
same email and never creates one: create the admin first, with the
Authelia user's email. No forward-auth: the mobile app could not pass it.

**Two entry points.** The route is on `websecure` and on `uploads`, Traefik's
port 8443 with a one-hour read timeout (`docs/design/ingress-tls.md`).
`websecure` cuts a request body still arriving at 60 s, which a long video
from a phone on a slow link reaches. The mobile app's server URL is
`https://immich.${DOMAIN}:8443`; the browser uses the default port.

## Observability

Immich exports its own metrics. `alloy-cluster`'s explicit `immich` job
scrapes the API worker on 8081 and the job worker on 8082 (a pod annotation
names one port only), and the PostgreSQL pod's exporter sidecar is scraped
through its annotation. `Services/immich.json` reads Traefik for requests:
Immich's HTTP instrumentation exports nothing in v4. Job metrics carry the
queue in the metric name (`immich_queues_<queue>_active`,
`immich_jobs_<job>_failed_total`), so the dashboard lifts it out with
`label_replace`.

## Known limitations

1. No backups (#228). Voyager holds the only copy of anything a phone
   uploads and then deletes.
2. No machine learning: no smart search, faces or duplicate detection.
   Turning it on is a Deployment and one environment variable.
