# MeTube: video downloads

`kubernetes/clusters/homelab/metube/` serves MeTube at `metube.${DOMAIN}`: a
web front end for yt-dlp. A URL pasted into it is downloaded onto Voyager.

## Source

`ghcr.io/alexta69/metube` (AGPL-3.0), multi-arch, pinned by tag and digest.
The image bundles yt-dlp, a static ffmpeg and the bgutil PO token provider,
which YouTube requires for most formats.

## Storage

**One dataset on Voyager.** `Voyager/metube`, exported at
`/mnt/Voyager/metube` with Mapall user and group `metube` and a 500 GiB
quota, following Paperless's dataset (`docs/design/paperless.md`,
"Storage"). Its own dataset, not a folder of the media export, so the quota
bounds it and the media share's write problem cannot reach it. Jellyfin does
not index it.

**State on the same volume.** The queue and the history are two JSON files in
`/downloads/.metube`, rewritten whole on each change, not SQLite, so NFS is
safe for them and no Longhorn claim is needed. Each download's temp files are
in `/downloads` too, so ffmpeg's merge and the final rename stay on one
filesystem.

### Creating the dataset (TrueNAS CORE)

Done once, before the first deploy:

1. Accounts > Users > Add: username `metube`, a new primary group `metube`,
   no password, login disabled.
2. Storage > Pools > Voyager > Add Dataset: name `metube`, quota 500 GiB.
   Edit Permissions: user and group `metube`.
3. Sharing > Unix (NFS) Shares > Add: path `/mnt/Voyager/metube`; Advanced:
   Mapall User and Mapall Group `metube`; the same authorized networks as the
   Paperless share.

## The container

**Non-root from the start.** The pod runs as uid 1000 on a read-only root
with every capability dropped, which meets `restricted`. The entrypoint sees
a non-root user and skips its `chown` and `gosu` steps. It needs two
`emptyDir`s: `/tmp` for the PO token provider's log and `/.cache` for
yt-dlp's cache under `$HOME`. Boot-tested with Docker under the same
constraints, including one real download, before the first deploy.

**yt-dlp updates come with the image.** The image can upgrade yt-dlp
nightly (`YTDL_NIGHTLY_UPDATE_TIME`), but only as root, so that stays off.
MeTube releases often, and Renovate opens the bump. When downloads from one
site start failing, the dashboard's "Downloads by result" panel shows it,
and the fix is the next image.

## Access

**Behind Authelia forward-auth.** MeTube has no login, and anyone who
reaches it can make the cluster download anything onto Voyager. The route
carries the shared `forward-auth` Middleware, so Authelia on skylab decides
every request (`docs/design/authelia.md`); its `*.${DOMAIN}` rule requires
two factors. There is no basic-auth Middleware and no Secret for MeTube.

**Egress to the internet only.** yt-dlp fetches whatever URL is pasted in,
so `metube-egress` allows DNS and the `world` entity, and denies
`${LAN_PREFIX}` and the Kubernetes and Talos API ports everywhere, as
changedetection's `fetchers-egress` does (`docs/design/changedetection.md`,
"Egress"). Downloads leave from the home IP, not through `media-egress`:
YouTube often demands a sign-in from VPN exit addresses.

## Observability

MeTube exports no metrics. `Services/metube.json` reads Traefik for requests,
cAdvisor for resources, and counts MeTube's own `Finished download for` and
`Download error for` log lines in Loki.
