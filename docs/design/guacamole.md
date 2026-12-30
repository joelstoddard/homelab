# Guacamole

Guacamole opens the desktop of a personal computer in a browser tab, on
`guacamole.${DOMAIN}`, from the LAN or the tailnet. It is for desktop work on
a machine that is out of reach: files, settings, a shutdown. It does no SSH,
by decision, and it is not for games: the screen arrives as compressed images.

The layer is three workloads in the `guacamole` namespace:

| Workload | Image | Job |
| --- | --- | --- |
| `guacamole` | `guacamole/guacamole` | the web app and its API |
| `guacd` | `guacamole/guacd` | opens the VNC and RDP sessions |
| `postgres` | `postgres` (Spliit's pattern) | users, connections, history |

Both Guacamole images are pinned to the release tag. Upstream's `latest` is an
amd64-only nightly build.

## Login

Authelia is the only login on the route. The route carries the shared
`forward-auth` Middleware, and the header extension (`HTTP_AUTH_HEADER`) signs
in whoever `Remote-User` names, with no password. Traefik overwrites that
header with Authelia's answer, so a browser cannot set it.

A pod that reaches port 8080 directly can set it. The `guacamole` policy in
`app/cnp.yaml` is therefore part of the login: it admits Traefik, and the pod's
own node for the kubelet's probes. The node is trusted not to send the header,
and a required anti-affinity keeps the web app and `guacd` off the nodes that
run Home Assistant and orb-agent, the `hostNetwork` workloads the scheduler
can place.

Glance is left out, unlike Houndarr's policy, because a sign-in here reaches
stored desktop passwords. The start page carries a plain link with no health
check. Never remove the policy while the header extension is on.

`POSTGRESQL_AUTO_CREATE_ACCOUNTS` creates a database account at a user's first
sign-in, with no rights. An administrator grants them.

The schema ships one account, `guacadmin`, with a known default password. A
request that carries `Remote-User` never reaches the password check, so
`guacadmin` cannot sign in through the route. It signs in through
`kubectl port-forward`, which connects inside the pod and carries no header.
That is the break-glass path, and the bring-up below changes the password.
An Authelia user named `guacadmin` would be that administrator: never create
one.

## What guacd reaches

`guacd` connects to whatever address a connection names. Its policy allows
TCP 3389 (RDP) and 5900 (VNC) to `${LAN_PREFIX}` and nothing else: no DNS, no
internet, no pod. Cluster nodes are not `world` to Cilium, so the prefix does
not admit them.

An `egressDeny` names the servers whose addresses `cluster-secrets` holds: the
four NUCs, Voyager, the router and the six DNS containers with the Pi-hole
VIP. Proxmox serves VM consoles from port 5900 up.

The prefix, and not one address per target, keeps a new desktop out of NetBox,
`cluster-secrets` and this policy. The cost is the residual reach: any other
LAN host that listens on 3389 or 5900.

No DNS means a connection names an address, never a hostname. A DHCP
reservation is a convenience: without one, the router's client list gives the
current address and the connection is edited to match.

## Targets

A target runs its own remote desktop server; this repo manages none of them.

| Target | Server | Protocol |
| --- | --- | --- |
| Linux on a wlroots compositor (Hyprland) | `wayvnc` | VNC |
| macOS | Screen Sharing | VNC |
| Windows (Pro editions) | built in | RDP |

Each server requires a password. Pod traffic leaves the cluster from a node
address, so a target's firewall cannot tell Guacamole from any other pod.

## State

Connections, users and history are rows in PostgreSQL, on the `postgres-data`
claim (2Gi, Longhorn), covered by the nightly backup
(`docs/design/backups.md`). Nothing about a connection is in git.

**A stored connection password is plain text in the database.** A connection
with the field left empty asks at every connect.

No session recording and no file transfer: neither has storage.

## Schema

The schema ships inside the Guacamole image. An init container of the
`postgres` pod writes it to an `emptyDir` at `/docker-entrypoint-initdb.d`,
and PostgreSQL loads that directory on an empty data directory only.

A Guacamole release can change the schema. Its `upgrade-pre-VERSION.sql`
scripts are in the release's `guacamole-auth-jdbc` archive, under
`postgresql/schema/upgrade/`, and are applied by hand with `psql` before the
new image starts. Check the release notes on every bump; Renovate groups the
two Guacamole images into one pull request that says so.

The entrypoint loads the schema only into a data directory it creates. A
`postgres` pod that is Ready with no `guacamole_user` table lost its first
start: delete the claim and the pod, and the next start loads it.

## Metrics

Guacamole exports none, and its one third-party exporter reads the REST API,
which means a pod admitted to the web app's port: the thing the login policy
exists to prevent. The counts come from the database instead. A `metrics`
sidecar in the `postgres` pod, `burningalchemist/sql_exporter`, runs the
queries in `app/config/sql_exporter.yml` over loopback and serves them on
9399:

| Series | Reads |
| --- | --- |
| `guacamole_sessions_active` | history rows with no end time, per connection |
| `guacamole_sessions_started_total` | history rows, per connection |
| `guacamole_session_seconds_total` | length of ended sessions, per connection |
| `guacamole_last_session_start_timestamp_seconds` | newest session start |
| `guacamole_users_signed_in` | users with an open sign-in record |
| `guacamole_logins_total` | sign-in records; Guacamole writes many per browser session |
| `guacamole_connections` | defined connections, per protocol |
| `guacamole_users` | accounts |

The pod's scrape annotation names the postgres-exporter port, so
`alloy-cluster` scrapes 9399 explicitly, as `job="guacamole"`
(`alloy/app/config/cluster.alloy`). The dashboard is
`Services/guacamole.json`.

The counts are only as true as the history tables. A session cut off by a
crash of the web app keeps its empty end time and stays active in the series.

The exporter refuses a config file with no DSN, so the file carries one with
no password and `SQLEXPORTER_TARGET_DSN` replaces it. The target has no name:
a named target adds an `up` series of the exporter's own.

## Resources

| Workload | Port | CPU req/limit | Memory req/limit |
| --- | --- | --- | --- |
| `guacamole` | 8080 | 20m / 1 | 288Mi / 768Mi |
| `guacd` | 4822 | 10m / 1 | 32Mi / 512Mi |
| `postgres` | 5432 | 20m / 500m | 64Mi / 256Mi |
| its `exporter` | 9187 | 5m / 100m | 16Mi / 64Mi |
| its `metrics` | 9399 | 5m / 100m | 16Mi / 64Mi |

Idle, the web app holds 250 MiB and `guacd` 11 MiB. Both run on a read-only
root with `/tmp` as their only writable path, as uid 1001 and uid 1000.

## Traps

- **Service links break the web app.** The Service `guacd` makes Kubernetes
  inject `GUACD_PORT=tcp://…`, which the image reads as guacd's port. The
  Deployment sets `enableServiceLinks: false`.
- **Five failed sign-ins ban an address for five minutes.** The image's
  brute-force extension counts by client address, which
  `REMOTE_IP_VALVE_ENABLED` takes from Traefik's forwarded header.

## Bring-up

1. Sign in once at `guacamole.${DOMAIN}`, which creates the account.
2. `kubectl -n guacamole port-forward deploy/guacamole 8080:8080`, then sign
   in at `http://localhost:8080` as `guacadmin`.
3. Change the `guacadmin` password and store it in Bitwarden.
4. Give the account from step 1 every system permission.
5. Create one connection per target: protocol, address, port.
