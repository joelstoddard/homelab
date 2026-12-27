# Forgejo on skylab

How Forgejo runs on skylab, the first **public cluster**, as a pull mirror of
every GitHub repository: storage, deployment, the reconciler that mirrors new
repositories, access over the tailnet, its certificate, and the failover
procedure. Provisioning (`docs/design/skylab-provisioning.md`), bootstrap
(`docs/design/skylab-bootstrap.md`) and Flux (`docs/design/skylab-flux.md`)
end at a healthy cluster. Forgejo is not part of the cutover gate
(`docs/skylab-cutover.md`).

Hostnames are placeholders: `forgejo.${DOMAIN}` is under the LAN domain,
`DOMAIN` in skylab's `cluster-secrets`, and `example.org` stands for the
second Cloudflare zone.

## Problem

Every repository, this one included, lives only on GitHub. If GitHub is down,
or the account is lost, there is no other copy to clone from or push to. The
copy must live off the home LAN, mirror new repositories without anyone
adding them, and turn into a writable repository in one step when needed.
Skylab has no route to the LAN, so the home cluster's Traefik and wildcard
certificate cannot front it.

## The constraint

**A pull mirror is a replica, not a point-in-time backup.** Forgejo syncs with
`git fetch` and a forcing refspec, so a force-push on GitHub rewrites the
mirror's history on the next sync, and Hetzner Volumes have no snapshots
([research](https://github.com/joelstoddard/homelab/blob/research/forgejo-mirror/docs/research/forgejo-mirror.md),
§2, §4). Forgejo covers GitHub being unavailable and the account being lost.
It does not cover a bad change made on GitHub.

## Design

### Storage

A 10 GB Hetzner Volume, the minimum size, against about 21 MB of
repositories. The Volume is `application-data`, shared by skylab's apps:
each app has its own subdirectory and its own PersistentVolume, Forgejo's at
`forgejo/`. One shared Volume, not one per app, because Talos selects disks
by attribute and two Volumes of the same size are indistinguishable without
their Hetzner IDs; the choice is revisited when the Volume grows.

**OpenTofu** creates it in `opentofu/resources/skylab/`, behind the same
NetBox-branch `count` as the server:

1. `hcloud_volume`, `size = 10`, in the server's location, with
   `lifecycle { prevent_destroy = true }`. No `server_id` and no
   `automount`.
2. `hcloud_volume_attachment`, joining the Volume to `hcloud_server`.

The attachment is a separate resource, so a rebuild, which replaces the
server (`docs/design/skylab-upgrades.md`), re-attaches the same Volume.
Shutting skylab down through the NetBox gate fails the plan at the Volume
instead of deleting the mirror. Deleting the Volume takes a PR that removes
`prevent_destroy`.

**Talos** mounts it through an `ExistingVolumeConfig` named
`application-data` in skylab's patches (`templates/patches/skylab/`), at
`/var/mnt/application-data`. It selects the partition labelled `u-forgejo`:
a `UserVolumeConfig` named `forgejo` provisions a partition with that
label, Talos cannot rename a provisioned user volume, and removing a
`UserVolumeConfig` does not wipe its partition. The label is visible only in
`talosctl`.

**Kubernetes** sees Forgejo's subdirectory as a static `local`
PersistentVolume at `/var/mnt/application-data/forgejo`, with the node affinity a `local` volume requires, a
`forgejo-local` StorageClass (`kubernetes.io/no-provisioner`,
`WaitForFirstConsumer`) and `persistentVolumeReclaimPolicy: Retain`. No CSI
driver runs, and no Hetzner API token is in the cluster.

`playbooks/reset.yaml` refuses skylab, so no reset can wipe the Volume.

**Cost:** €0.57/month excl. VAT (€0.0572 per GB since April 2026, from
third-party notices; Hetzner's own price page is unread). Skylab totals
€9.56/month against the €12.49 ceiling.

### Deployment

A `kubernetes/clusters/skylab/forgejo/` layer (`dependsOn: cilium-policies,
cert-manager-issuers, cluster-secrets`, substituted, SOPS decryption), in a
PodSecurity `restricted` namespace:

1. `HelmRepository` (OCI, `code.forgejo.org/forgejo-helm`) and a
   `HelmRelease` for chart 17.3.1. The chart's default app version is
   Forgejo v15, the LTS line (EOL July 2027).
2. Rootless image, one replica, `strategy: Recreate`. The chart warns
   against more of either.
3. SQLite. The database sits on the Volume beside the repositories, so the
   Volume is the whole instance.
4. `persistence.storageClass: forgejo-local`, binding the static PV.
5. A memory request of 256 Mi and no limit until the first full sync is
   measured, as for Alloy and Prometheus. That makes it Burstable, so it can
   swap under `LimitedSwap`: about request ÷ node memory × swap, roughly
   64 Mi of the 2 GiB swap volume.
6. The HTTP Service is the chart's default `ClusterIP`, behind skylab's
   Traefik (see "Access").

The image is multi-arch, so the server type does not constrain it.

### Configuration

Set through `gitea.config.<section>`:

| Section | Key | Value | Why |
|---|---|---|---|
| `server` | `PROTOCOL` | `http` | TLS ends at skylab's Traefik (`docs/design/skylab-traefik.md`). |
| `server` | `ROOT_URL` | `https://forgejo.${DOMAIN}/` | Clone URLs name the tailnet hostname. |
| `server` | `DISABLE_SSH` | `true` | Git over HTTPS with a token. SSH would need a second Serve port and grant. |
| `service` | `DISABLE_REGISTRATION` | `true` | Accounts are created by hand. |
| `service` | `REQUIRE_SIGNIN_VIEW` | `true` | Private repositories are mirrored. |
| `migrations` | `ALLOWED_DOMAINS` | `github.com,api.github.com` | The instance's only job is GitHub mirrors. A GitHub migration calls the API host before it clones. |
| `mirror` | `DEFAULT_INTERVAL` | `8h` (default) | |
| `metrics` | `ENABLED` | `true` | `Services/forgejo.json` and the Glance widget read it (`skylab-monitoring.md`). |
| `metrics` | `TOKEN` | from the `forgejo-metrics` Secret | `/metrics` ignores `REQUIRE_SIGNIN_VIEW`, and every tailnet member reaches the port. |

### Access

Over the tailnet only, at `forgejo.${DOMAIN}`:

1. **Tailscale Serve on the node**, configured by `TS_SERVE_CONFIG`. The JSON
   reaches the Tailscale system extension through
   `ExtensionServiceConfig.configFiles`, mounted at a path whose parent
   exists in the extension's rootfs (for example
   `/etc/tailscale-serve.json`). Serve passes TCP on 443 through to
   Traefik's NodePort on `127.0.0.1`, and Traefik routes `forgejo.${DOMAIN}`
   to Forgejo's plain-HTTP Service (`docs/design/skylab-traefik.md`).
   Skylab's `nodePort.addresses: ["127.0.0.0/8"]` serves the NodePort there
   and not on the public address (`docs/design/skylab-security.md`).
2. **Every tailnet member** reaches `tag:skylab` on 443/tcp. Grants narrow it
   as the tailnet grows. Forgejo's login gates each person.
3. **No Talos firewall rule.** `tailscaled` takes Serve ports in its netstack
   before packets reach `tailscale0`, and the hop to `127.0.0.1` is on
   loopback, which Talos trusts. The tailnet ACL is the only gate.
4. **The `forgejo` NetworkPolicy** admits Traefik's pods, the host (the
   kubelet's probes) and the reconciler's pods.

### Sign-in through Authelia

Forgejo is an OIDC client of Authelia (`docs/design/authelia.md`), through
the chart's `gitea.oauth`: one source, `authelia`, discovered at
`https://auth.${DOMAIN}/.well-known/openid-configuration`, with scopes
`email,profile,groups`. Its client ID and secret are the `forgejo-oidc`
Secret (`secret-oidc.sops.yaml`); Authelia holds the secret's digest.

1. **No auto-registration** (`oauth2_client.ENABLE_AUTO_REGISTRATION:
   false`, `ACCOUNT_LINKING: login`). The first OIDC login links to the
   existing admin account, which owns the mirrors and signs the reconciler
   in. Admin is not derived from `groups`.
2. **The local password stays** as break glass: if Authelia is down or
   misconfigured, the admin signs in with `forgejo-admin`.
3. **The back-channel** (discovery, token, keys) goes through skylab's
   Traefik under the issuer's own name: `global.hostAliases` maps
   `auth.${DOMAIN}` to Traefik's pinned ClusterIP
   (`docs/design/skylab-traefik.md`), so Forgejo validates Authelia's real
   certificate. The `forgejo` egress policy allows Traefik's pods on 8443,
   and Traefik's ingress policy admits Forgejo's.

Forgejo is not on the Cloudflare Tunnel and has no public hostname.

### Name and certificate

1. **cert-manager on skylab**, with a DNS-01 `ClusterIssuer` and
   `cnameStrategy: Follow` (`docs/design/skylab-flux.md`).
2. **`_acme-challenge.forgejo.${DOMAIN}` is a permanent CNAME into
   `example.org`**, a second Cloudflare zone, owned by
   `opentofu/resources/cloudflare/` (`docs/design/skylab-ingress.md`).
   Skylab's Cloudflare token is scoped to `example.org` only. Cloudflare
   tokens scope to a whole zone, never to a record, so a token for the
   `${DOMAIN}` zone could rewrite every record in it; the second zone limits
   a leaked token to issuing certificates for `forgejo.${DOMAIN}`. The token
   is a SOPS Secret in `cert-manager-issuers`, encrypted to the skylab key.
3. **Resolution.** One Bind9 record in the DNS chain's zone maps
   `forgejo.${DOMAIN}` to skylab's tailnet address and shadows the LAN
   wildcard. The address is pinned in the Tailscale admin console, so a
   rebuild keeps it, and it lives in SOPS. The tailnet's DNS server is the
   Pi-hole VIP, so LAN and tailnet clients both resolve the name; only
   tailnet clients can reach it.
4. **Renewal.** cert-manager renews 30 days before expiry, and Traefik
   serves the renewed Secret without a restart.

### Credentials

`forgejo-admin`, a SOPS Secret encrypted to the skylab key (the OIDC
client's Secret is under "Sign-in through Authelia"):

1. `username`, `password`: the admin user, through the chart's
   `gitea.admin.existingSecret`. The mirrors belong to this user.
2. `github-token`: a fine-grained personal access token with access to all
   repositories, `Contents: read` and `Metadata: read`, and a 1-year expiry.

**Rotation has two parts**, because Forgejo keeps each mirror's token in that
repository's own git remote and its API has no field to change it
(`EditRepoOption` on v15 carries `enable_prune` and `mirror_interval` only):

1. A SOPS edit of `github-token`, which the reconciler uses to list GitHub
   and to create new mirrors.
2. For each existing mirror, the new token as the password under Settings >
   Repository > Mirror settings. A mirror left on an expired token stops
   syncing and keeps what it has.

### The reconciler

A `CronJob`, `forgejo-mirror`, running hourly with
`concurrencyPolicy: Forbid`. It runs the official `python` Alpine image,
pinned by digest, with a standard-library script (`reconciler/mirror.py`)
from a ConfigMap carrying `kustomize.toolkit.fluxcd.io/substitute: disabled`.
Python keeps the script free of the shell `$` that Flux substitution would
blank.

Each run:

1. Pages through GitHub `GET /user/repos?affiliation=owner&visibility=all&per_page=100`.
   `affiliation=owner` covers the account's own repositories, forks
   included, and no organisation's.
2. Lists Forgejo's repositories through the API, authenticating with the
   admin credentials (basic auth).
3. For each GitHub repository with no Forgejo repository of its name, calls
   `POST /api/v1/repos/migrate` with `service: github`, `mirror: true`,
   `private: true` and the GitHub token. Forgejo keeps an empty repository
   after a failed migration, so the script deletes it and the next run
   retries.
4. For every mirror, new or old, sets `enable_prune: false`, so a branch
   deleted on GitHub stays. Doing it on every run repairs a mirror whose
   first run died between the two calls.
5. Exits non-zero if any call fails, after trying every repository.

A repository deleted on GitHub is left in Forgejo, and so is one converted
for failover, which is no longer a mirror. The first run is the bulk import.

The script reaches Forgejo over plain HTTP at the `forgejo-http` Service,
in-cluster; TLS ends at skylab's Traefik.

### Failover

While GitHub is down, convert a repository only when you need to push to it:

1. `POST /api/v1/repos/{owner}/{repo}/convert`, or the repository's
   settings. Conversion is one-way.
2. From a tailnet device, `git remote add forgejo
   https://forgejo.${DOMAIN}/<owner>/<repo>.git`, then push with a Forgejo
   token.

Repositories you leave alone stay mirrors and catch up when GitHub returns.

When GitHub is back:

1. Push each converted repository's branches to GitHub.
2. Delete the converted repository in Forgejo.
3. The next reconciler run creates its mirror.

Both Flux installations keep running the last revision they applied while
GitHub is down, and neither is repointed.

### Losing the GitHub account

If the owner's GitHub account (`joelstoddard`) is banned or lost for good,
Forgejo becomes the Flux origin. Skylab's Flux repoints its `GitRepository`
to the in-cluster Forgejo Service. The home cluster's Flux cannot reach
Forgejo: `forgejo.${DOMAIN}` resolves to a tailnet address, and the LAN has
no path into the tailnet (`docs/design/skylab-bootstrap.md`, alternative 8).
That path is a known gap, designed as part of the rebuild that follows the
loss.

### Verified on the live cluster

Checked on skylab on 2026-12-08:

1. The `UserVolumeConfig` mounts the Volume: Forgejo's `/data` is the second
   disk, 9.9 GiB, and `forgejo.db` sits on it beside the repositories.
2. The rootless image (uid 1000) writes the `local` volume through
   `fsGroup: 1000`: the kubelet makes the volume root group-writable and
   setgid for gid 1000.
3. The Tailscale extension applies the Serve config. From a tailnet device,
   443 on skylab's tailnet address serves Forgejo with a Let's Encrypt
   certificate for `forgejo.${DOMAIN}`. Serve passes TCP through rather than
   terminating TLS, so the tailnet's HTTPS setting is irrelevant.
4. From skylab's public address, 443, 3000 and 30443 time out, and
   `make -C kubernetes probe CLUSTER=skylab` passes.
5. One reconciler run mirrors every owned repository, private ones and forks
   included, as a private mirror, in under a minute for about 21 MB.
6. A branch deleted on GitHub stays in its mirror: a branch pushed to this
   repository reaches the mirror at the next sync, and a sync after its
   deletion on GitHub leaves it there. Such a branch never leaves the
   mirror, which is read-only.

### Not yet verified

1. That a fine-grained token with access to all repositories sees
   repositories created after the token. If not, use a classic token with the
   `repo` scope.
2. That the token set under Mirror settings takes effect at the next sync,
   at the first rotation.
3. Forgejo's real swap use under `LimitedSwap`.

## Rejected alternatives

1. **The hcloud CSI driver.** It needs a read-write Hetzner API token in the
   cluster, for one Volume that Talos can mount from its own config.
2. **Skylab's local disk.** It is gone with a rebuilt server.
3. **A `git bundle` copy to TrueNAS as a backup of the backup.** Out of scope
   for this map; the constraint above records what the mirror does not cover.
4. **A public hostname on the Cloudflare Tunnel.** A backup needs no public
   surface.
5. **PostgreSQL.** A second stateful workload on skylab, for one instance
   with few users.
6. **A dedicated Forgejo API token for the reconciler.** It can only be minted
   by hand after Forgejo first starts, a bootstrap step that cannot be code.
7. **A shell reconciler with `curl` and `jq`.** Shell variables use the `$`
   that Flux substitution blanks, the trap recorded for Glance and Home
   Assistant.
8. **Converting every repository at the start of an outage.** Conversion is
   one-way, and repositories nobody touches recover on their own as mirrors.
9. **Repointing Flux at Forgejo during an outage.** It needs a read
   credential and a procedure for an outage that costs nothing while Flux
   runs the last revision.
10. **A classic `repo` token.** It grants write access to every repository.
11. **The node's `<host>.<tailnet>.ts.net` name with Tailscale's
    certificate.** The name is not `forgejo.${DOMAIN}`, and HTTPS on the
    tailnet publishes the tailnet's name to Certificate Transparency logs.
12. **A token for the `${DOMAIN}` zone.** It can rewrite every record in the
    zone, not only the challenge.
13. **HTTP-01 with a firewall opened and closed by hooks.** It needs a public
    record pointing at skylab and a Hetzner write token on skylab, a superset
    of the DNS-01 credential.
14. **Plain HTTP.** HSTS with `includeSubdomains` on `${DOMAIN}` names makes
    browsers refuse it.
15. **Caddy, or a separate TLS proxy pod.** Stock Caddy images carry no
    Cloudflare DNS module, and a proxy pod is a second workload for what
    Forgejo does itself.

## Failure mode if you change this

1. **Turning pruning on** makes a branch deleted on GitHub disappear from the
   mirror within one sync.
2. **Removing `prevent_destroy`** lets a NetBox change delete the live copy of
   every repository off GitHub. The last nightly backup at home remains
   (`docs/design/backups.md`).
3. **Widening the `UserVolumeConfig` disk selector** lets it match the system
   disk.
4. **Adding a `$` to the reconciler** without substitution disabled on its
   ConfigMap blanks it silently at reconcile time.
5. **Removing `ALLOWED_DOMAINS`** lets anyone with the admin login make the
   node fetch from arbitrary hosts. Dropping `api.github.com` from it fails
   every migration with `migration can only call allowed HTTP servers`.
6. **Unpinning skylab's tailnet address** breaks the Bind9 record at the next
   rebuild: `forgejo.${DOMAIN}` resolves to a dead address.
7. **Giving the cert-manager token the `${DOMAIN}` zone** lets a compromised
   skylab rewrite every record in the LAN domain.
