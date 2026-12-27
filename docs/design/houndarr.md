# Houndarr

Houndarr asks Sonarr, Radarr and Lidarr to search for missing media, a few
items at a time. The \*arr applications only watch their indexers' feeds for new
releases, so an item missed there stays missing until someone searches for it.
Their own "Search All" sends every search in one burst, which can pass an
indexer's API limit. Houndarr downloads nothing: it sends search commands, and
each application picks the release.

It is one pod in `media` on `houndarr.${DOMAIN}`, with no `/media` mount. See
`docs/design/media-foundation.md` for the shared namespace.

## Plain manifests, not the chart

Upstream publishes a Helm chart. It sets no read-only root, has no field for
`enableServiceLinks`, and would be the only Helm release in the namespace. The
manifests run the image as uid 1000, which the entrypoint supports by skipping
its user remapping, and on a read-only root, which needs only `/data` and
`/tmp` writable.

## Login

Authelia is the only login. The route carries the shared `forward-auth`
Middleware and Houndarr runs in proxy mode, taking the user name from
`Remote-User`. Its own login and its first-come-first-served setup page are
off.

Houndarr accepts that header from any address in `HOUNDARR_TRUSTED_PROXIES`.
Traefik's pod address changes, so the value is the whole pod range, and
`cnp-houndarr.yaml` narrows who can connect: Traefik, Glance for its tile, and
the pod's own node for the kubelet's probes. Glance and the node are trusted
not to send the header, because the policy admits a port and not a path. Never
remove the policy while proxy mode is on.

The same policy limits egress to DNS, Sonarr, Radarr and Lidarr. Houndarr's
optional update check, off by default, calls GitHub and fails here; Renovate
does that job.

## State

`/data` is the `houndarr-data` claim (1Gi, Longhorn). It holds `houndarr.db`,
with the instances, their settings, their encrypted API keys and the search
log, and `houndarr.masterkey`, which decrypts those keys. The nightly Longhorn
backup copies both together (`docs/design/backups.md`).

**Losing only the master key loses only the API keys.** Houndarr writes a new
one and stops searching until each key is entered again. A damaged file stops
it from starting: restore it, or delete it and enter the keys again.

## Search settings

Upstream's defaults, per instance: 2 items every 30 minutes, at most 4 an
hour, and 14 days before the same item is searched again. Cutoff and upgrade
searches stay off; they re-search items that already have a file.

## Resources

| Port | CPU req/limit | Memory req/limit | `/data` claim |
| --- | --- | --- | --- |
| 8877 | 50m / 500m | 128Mi / 256Mi | 1Gi |

Memory peaked at 71 MiB through start-up and a search cycle against one
instance with 50 missing items.

## Traps

- **Service links stop the pod.** The Service `houndarr` makes Kubernetes
  inject `HOUNDARR_PORT=tcp://…`, which the app reads as its own port and
  rejects. The Deployment sets `enableServiceLinks: false`.
- **`/api/health` proves only that the web server answers.** A failing instance
  shows on Houndarr's dashboard, not in the probe or on the Glance tile.
- **A high skip count is normal.** Items on cooldown or over the hourly cap are
  logged as skipped.

## Bring-up

Instances live in the database, so they are added in the UI, with the keys from
`arr-apikeys`:

| Type | URL |
| --- | --- |
| Sonarr | `http://sonarr:8989` |
| Radarr | `http://radarr:7878` |
| Lidarr | `http://lidarr:8686` |

"Test Connection" must pass for each. Then confirm that a search on Houndarr's
Logs page has a matching entry under System → Tasks in that application.

## Metrics

Houndarr exports none. The Houndarr dashboard (`Services/houndarr.json`) counts
its searches, warnings and errors from its log lines in Loki, and sets them
beside the missing items and indexer queries that the \*arr exporters report
(`docs/design/arr-metrics.md`). A change to the `searched` log line upstream
empties the search panels, so check them after an image bump.
