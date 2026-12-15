# Ingress and TLS on the Talos cluster

How a LAN or tailnet client reaches a cluster service at
`https://<name>.example.com` with a publicly-trusted certificate and no
per-service TLS configuration. Layers:
`kubernetes/clusters/homelab/{cluster-secrets,cert-manager,cert-manager-issuers,traefik,traefik-middlewares}/`,
plus `lan-services/` for hosts outside the cluster; LAN DNS
`ansible/roles/dns/` (`docs/design/dns-chain.md`); first in-cluster consumer
`kubernetes/clusters/homelab/longhorn/`.

## Problem

Nothing in the cluster is reachable by name, and nothing needs to be public —
which rules out HTTP-01, since the CA has to connect to the name being
certified. So: DNS-01 at the domain's Cloudflare zone, one wildcard, LAN DNS
pointing it at the cluster. The repo is public, so neither the domain nor the
LoadBalancer address may appear in plaintext, and that address lands in
Traefik's Helm values — a `configMapGenerator` input kustomize reads before
decryption is in scope, out of SOPS's reach.

## The request path

```
client → Pi-hole VIP → lancache-dns → Bind9: * IN A 192.168.1.x  (every name under the domain)
       → 192.168.1.x: Traefik's Service, pinned by lbipam.cilium.io/ips, ARP'd by Cilium L2
       → :80 web, 301 → https → :443 websecure, TLS from TLSStore/default → wildcard-tls
         (:8443 uploads, the same TLS, for the Proxmox routes only — "Request timeouts")
       → router: an IngressRoute Host rule, or a plain Ingress
       → middlewares: traefik-default-headers@kubernetescrd, traefik-longhorn-auth@kubernetescrd
```

Every router is served the default store's wildcard: **adding a service is one
route object, nothing else.** A router needs no `tls` section at all — the
chart leaves `ports.websecure.tls.enabled` at its default, so entrypoint TLS
covers any router without one, which is why the dashboard route and all seven
`lan-services` routes carry none. `tls: {}` and the `router.tls: "true"`
annotation are for putting a route on the HTTPS entrypoint from the *Ingress*
side (Longhorn), not a prerequisite for the certificate.

That path starts at Pi-hole, so it is a LAN path. A **tailnet** client resolves
these names only if the tailnet pushes a split-DNS nameserver for the domain at
Pi-hole — a private tailnet-policy change (`docs/design/tailscale-router.md`),
not here. Until it lands, a remote client gets NXDOMAIN, not a routing error.

## Why five layers

- **`cluster-secrets`** — the Secret, in `flux-system`: `substituteFrom` resolves
  Secrets in the *consuming* Kustomization's namespace, not the target's. With
  `wait: true`, a consumer's `dependsOn` means the keys are there.
- **`cert-manager`** — chart and CRDs only, `dependsOn: cilium` (the webhook
  needs pod networking on its first reconcile), `wait: true`.
- **`cert-manager-issuers`** — the two `ClusterIssuer`s and the Cloudflare token.
- **`traefik`** — chart, `TLSStore/default`, the wildcard `Certificate`, the
  per-service basic-auth Secrets; two replicas spread over
  `topology.kubernetes.io/zone`.
  Both providers stay on: `kubernetesCRD` for hand-written routes,
  `kubernetesIngress` for charts that only emit an `Ingress` (Longhorn is the
  first). `wait: true`.
- **`traefik-middlewares`** — the shared `default-headers`, the shared
  `forward-auth` (Authelia on skylab, `docs/design/authelia.md`), and one
  basic-auth `Middleware` per other service without a login of its own;
  `dependsOn: traefik, cluster-secrets`, substituted for Authelia's address.

**Two of those five layers exist only because of one hazard, the `cilium` /
`cilium-lb` call again: a CR cannot be applied before its CRD is Established,
and kustomize-controller applies a built manifest in one pass, without pausing
for a CRD that same pass installs.** So no layer holds both a CRD's installer
and a CR of that kind; `wait: true` on the installing layer is the guarantee,
and `dependsOn` is how the CR layer collects on it.

- `ClusterIssuer` needs `clusterissuers.cert-manager.io` — hence
  `cert-manager` / `cert-manager-issuers`.
- `Middleware` (`traefik.io/v1alpha1`) needs `middlewares.traefik.io`, which
  ships **inside the Traefik chart's `crds/` directory** — so it arrives with
  the `HelmRelease` in the `traefik` layer. Listing `middlewares.yaml` there
  too would fail that layer's first reconcile with `no matches for kind
  "Middleware"`, and `wait: true` would hold it red. Hence
  `traefik-middlewares`.

The Traefik case costs one transient gap the cert-manager one does not: between
Traefik going Ready and `traefik-middlewares` applying a reconcile later, the
chart's dashboard route and Longhorn's `Ingress` name middlewares that do not
exist yet, and Traefik refuses a router whose middleware is missing. Those two
routes fail for that window, then heal with no intervention. The alternative —
one layer, red forever — is not a trade.

A third CRD-consumer is not split, deliberately: the wildcard `Certificate`
lives in the `traefik` layer, whose `dependsOn: cert-manager-issuers` already
puts `certificates.cert-manager.io` a layer behind it.

One trap comes with the cert-manager split in particular: **kustomize's namespace transformer stamps
`metadata.namespace` onto cluster-scoped CRs it does not recognise.** The built-in cluster-scoped kinds are exempt (`Namespace` among
them), but kustomize cannot know a CRD-defined `ClusterIssuer` is one. A
top-level `namespace:` therefore produces namespaced `ClusterIssuer`s silently,
at build time, and with `wait: true` the layer would never report Ready,
blocking the wildcard `Certificate` behind it. So
`cert-manager-issuers/app/kustomization.yaml` sets **no** top-level namespace
while its siblings do (`secret.sops.yaml` carries its own), as does
`cilium-lb/app/kustomization.yaml`. `traefik-middlewares` is the safe shape of
the same split — a `Middleware` is namespaced, so its `app/kustomization.yaml`
sets `namespace: traefik` like any ordinary layer. The distinction is the CR's
scope, not the split: the next cluster-scoped CR needs the same care — check
the build, not just the apply.

`longhorn` gains `dependsOn: cluster-secrets` (it needs `${DOMAIN}`) but **not**
`dependsOn: traefik`, despite now serving an `Ingress`: an `Ingress` with no
controller is inert — accepted, unrouted, live the moment Traefik appears —
whereas the inverse edge would let a broken `traefik` reconcile block Longhorn's,
and storage that cannot reconcile is worse than a UI that 404s.

## Substitution: cluster-secrets and postBuild

`cluster-secrets/app/secrets.sops.yaml` holds `DOMAIN`, `TRAEFIK_LB_IP` and
`ACME_EMAIL`. Consumers (`cert-manager-issuers`, `traefik`, `longhorn`) declare
`postBuild.substituteFrom`, and kustomize-controller substitutes into the built
manifests **after** SOPS decryption. Three hazards, all from running last:

1. **An undefined variable becomes the empty string — it does not pass through
   literally.** Substitution is envsubst over a lookup map built from the
   `substituteFrom` sources, and a key that is not in the map resolves to
   nothing: a typo'd `DOMIAN` renders `longhorn.${DOMAIN}` as `longhorn.` and
   `*.${DOMAIN}` as `*.`. Nothing errors, the manifest is valid YAML, the
   Kustomization goes Ready, and an ACME order goes out for a name nobody
   asked for. (Flux's strict-substitution feature gate turns an undefined
   variable into an error; it is not enabled here.) Literal pass-through is the
   *other* failure: a layer that declares no `substituteFrom` at all, so no
   substitution runs over it. So **asserting that `${` is absent is a false
   all-clear** — it holds on precisely the typo it was meant to catch. Assert
   on the rendered *value*:

   ```bash
   kubectl --context homelab -n traefik get certificate wildcard-tls \
     -o jsonpath='{.spec.dnsNames}'                  # the domain and *.<domain>
   kubectl --context homelab -n longhorn-system get ingress \
     -o jsonpath='{.items[*].spec.rules[*].host}'    # longhorn.<domain>
   ```

   One related case *does* fail loudly, and is the exception that proves the
   rule: a `substituteFrom` naming a Secret that does not exist errors the
   Kustomization outright, because the map itself cannot be built.
2. **envsubst destroys a classic htpasswd hash.** In `$apr1$…`, `apr1` is a
   valid identifier, so it becomes the empty string — after decryption, so SOPS
   gives no protection. **Hashes must be bcrypt** (`htpasswd -nB`): `$2y$05$…`
   starts with a digit, is not an identifier, survives. Symptom: a permanent
   `401` with a correct password.
3. **Comments in a `values.yaml` reach envsubst.** kustomize strips comments
   from ordinary manifests, so the `$apr1$` example written *in a comment* in
   `traefik-middlewares/app/middlewares.yaml` is harmless — doubly so, as that
   layer declares no `substituteFrom` at all. A `configMapGenerator` input is
   embedded verbatim, comments included, so a `$WORD` in a comment in
   `traefik/app/values.yaml`, `longhorn/app/values.yaml` or any future
   substituted layer's values file is silently eaten — a mangled comment, or a
   mangled value if the sigil migrates out of one. None carries `$` today.

## Headers and basic auth

The `Middleware`s live in `traefik` and serve every namespace as
`traefik-<name>@kubernetescrd`. Two paths reach that name, and only one of them
involves a flag: an `Ingress` annotated
`traefik.ingress.kubernetes.io/router.middlewares` (the `kubernetesIngress`
provider — Longhorn's route) names the qualified form directly and needs nothing
enabled, while a Traefik CR in another namespace referencing them by name +
namespace goes through `kubernetesCRD`, which is what
`providers.kubernetesCRD.allowCrossNamespace: true` permits. Both stay on.

Basic auth is load-bearing, because neither the Traefik dashboard nor the
Longhorn UI authenticates on its own — but they get **one middleware and one
Secret each**, never a shared pair. A single credential across both means a leak
from either exposes both, and neither can be rotated without disrupting the
other. They are also not equivalent risks: the dashboard is read-only, so its
credential guards *confidentiality* — the dashboard is a complete routing map,
every internal hostname, address and port on one page, on a LAN that carries
other people's devices. Longhorn's guards *integrity*: that UI can delete
volumes.

Per-service passwords stop reuse; they do not give per-user identity, revocation
or MFA, and they are a stopgap rather than an auth system. The `forward-auth`
Middleware is the replacement: Authelia on skylab, with a second factor
(`docs/design/authelia.md`, #150). Glance is behind it, and each remaining
basic-auth service moves to it by the steps in that document, deleting its
Middleware and Secret.

**The rule is scoped to services with no login of their own**, and more of them
clear that bar than not. Jellyfin, SearXNG, Home Assistant, the four \*arr
applications and qBittorrent all authenticate themselves, so their routes carry
`default-headers` alone; `dashboard-auth`, `longhorn-auth`, `it-tools-auth`,
`bentopdf-auth` and `changedetection-auth` are the whole of this layer's basic
auth, and `forward-auth` covers Glance. A credential in front of an application
that already has one is a second prompt and no security — the four \*arr
middlewares and qBittorrent's were removed on that basis on 2026-09-20
(`docs/design/media-foundation.md`, "Ingress and auth").

**Spliit is the one service without a login that carries no basic auth.** Each
of its groups lives at an unguessable link meant to be passed to the people who
share the costs, and a credential in front would have to be passed with it. It
holds names and amounts, and it is reachable from the LAN and the tailnet only.
The open "create group" page is the cost: anyone who can reach it can add a
group (`docs/design/spliit.md`). Revisit this if Spliit is ever published.

`default-headers` sets HSTS (`stsSeconds: 31536000`, `stsIncludeSubdomains`)
plus `frameDeny`, `contentTypeNosniff`, `browserXssFilter`. **`stsPreload` is
deliberately absent**: `preload` asserts a host is eligible for and wants to be
on the public HSTS preload list baked into browsers, and these LAN-only names
will never be submitted to it — commitment with no upside.

HSTS during the staging-certificate window is the obvious worry, and it is not a
problem. Serving HSTS over an untrusted chain locks nobody out, because RFC 6797
requires a user agent to ignore an STS header unless it arrived over an
error-free secure transport — clicking through a
certificate interstitial records **no** HSTS state. And the state is keyed to the
serving host, so a header from `traefik.example.com` pins only that host and
names beneath it, never the apex `example.com` or `www.example.com`.

## Off-cluster LAN backends

`kubernetes/clusters/homelab/lan-services/` fronts seven hosts that are not pods — the four
Proxmox nodes, TrueNAS, Pi-hole, and the router — with the same wildcard
certificate every in-cluster route gets. An `IngressRoute`'s `services` entry
names a `Service`, and Traefik has no notion of routing straight to a bare
IP; the only way to point at an off-cluster address is a headless `Service`
(`clusterIP: None`, no selector — there is no pod to select) paired with a
hand-maintained `EndpointSlice` naming that one real address. Nothing else
about these `Service`s differs from an ordinary one.

Six of the seven backends serve a self-signed certificate Traefik does not
trust by default (the four Proxmox nodes on 8006, TrueNAS on 443, Pi-hole on
443); their routes carry `scheme: https` plus
`serversTransport: traefik-lan-insecure@kubernetescrd`, the `ServersTransport`
in `traefik-middlewares/app/serverstransport.yaml` (`insecureSkipVerify:
true`, negotiated only on the Traefik→backend leg — the browser leg still
terminates on the wildcard). The seventh, the router, speaks plain HTTP with
no TLS at all; its route sets neither `scheme` nor `serversTransport`, and
Traefik forwards that leg in cleartext. The browser leg is still encrypted,
which a direct connection to the router is not.

That `serversTransport` reference and a `Middleware` cross-namespace
reference are two different shapes, easy to cross: `serversTransport` is one
provider-qualified string (`traefik-<name>@kubernetescrd`), while the
`default-headers` reference on the same route is a structured `name`/
`namespace` pair with no `@` suffix.

None of these routes carry basic auth. Every one of the seven backends
authenticates on its own (a Proxmox login, TrueNAS's login, Pi-hole's
password, the router's), and all seven are already reachable by IP on the
LAN today — the hostname adds TLS and a memorable name, not new exposure.
That is a different call from the Traefik dashboard or Longhorn, neither of
which has a login of its own.

The router's route uses its own `hubble-headers` Middleware, in
`lan-services/app/hubble.yaml`, not `default-headers`. The two differ in one
header: `X-Frame-Options` is `SAMEORIGIN`, the value the router sends
itself, where `default-headers` sets `DENY`. The router's settings pages
submit every Apply as a form post into a hidden same-origin iframe. Under
`DENY` the browser refuses that frame's response, the page spins on
"Applying Settings…" indefinitely, and the router applies nothing. The same
request body sent with `fetch()` through the same route does apply, which is
what isolates the header. Any other backend whose UI saves through a frame
needs the same treatment.

One caveat worth having on record: Pi-hole and the router are reachable
under names that the DNS chain itself resolves. If Traefik is down, those names go
down with it — DNS still answers, nothing behind it does — so the fallback
for that specific outage is the plain IP, not the hostname. Fine to accept,
worth knowing before the day it matters.

Two ways one of these routes can look broken while being correct, both worth
checking before touching a manifest:

- **A blank panel rather than a 404.** `default-headers` sets
  `frameDeny: true`, which is `X-Frame-Options: DENY` — and that blocks
  *same-origin* framing too, not just third-party. An admin UI built out of
  frames renders empty through Traefik while working perfectly by IP. The fix
  is a per-route `Middleware` setting `customFrameOptionsValue: SAMEORIGIN`
  in place of `frameDeny`, not dropping the headers.
- **The name never reaches Traefik at all.** An explicit record in Bind9's
  zone shadows the wildcard, so the client gets the real host and its
  self-signed certificate instead of the route. The `dns` role adds no record
  for a `lan-services` host, so it can only come from a manual edit: `dig` the
  name against the Pi-hole VIP and expect the Traefik address before
  concluding the route is at fault.

## Request timeouts

`websecure` keeps Traefik's default `readTimeout` of 60 s. That bounds the
*whole* request, body included, so any upload still arriving at 60 s is cut.
A measured run through the Grafana route (`curl --limit-rate 1k`, a body the
backend streams and discards) cut at 61 s on both protocols, with 499
`Client Closed Request` over HTTP/1.1 and 502 over HTTP/2. A 30 s control
completed on both.

Large uploads go through a second TLS entrypoint, `uploads`, defined in
`traefik/app/values.yaml` with `transport.respondingTimeouts.readTimeout: 1h`.
It listens on container port 9443 and is published as port 8443 on the same
LoadBalancer Service and pinned address as `websecure`. It serves the same
`TLSStore/default` wildcard. Only the four Proxmox node routes in
`lan-services/` list it, beside `websecure`. To upload an ISO or template,
open the node's UI at `https://<node>.example.com:8443` instead of the
default port. The hour covers the slowest realistic path, a 6 GB ISO over a
remote tailnet link at about 20 Mbit/s (around 40 minutes).

Every route names its entrypoints explicitly. `web` and `websecure` carry
`asDefault: true`, so a route with none attaches to those two only, and never
to `uploads` or `ingest`.

A third TLS entrypoint, `ingest` (container port 8444), is on the ClusterIP
Service `traefik-internal` alone, never on the LoadBalancer. The tailnet
device `ingest` forwards to it, and only the two write routes of
`monitoring/app/ingest/` list it; `make -C kubernetes lint` enforces both
that and the two `asDefault` lines. See `docs/design/skylab-monitoring.md`.

The trade-off is confined to port 8443. Traefik sets no separate header
timeout, so a client that sends its headers slowly can hold a connection
there for up to an hour. That is accepted, because the address is on the LAN
(`cilium-lb` pool), reached from outside only through the tailnet. Every
other route keeps the 60 s bound. `writeTimeout` (0, no limit) and
`idleTimeout` (180 s) stay at their defaults on both entrypoints, so large
downloads and idle keep-alives are unaffected.

## Access logs

Traefik writes one JSON access line per request to stdout
(`accessLog` in `traefik/app/values.yaml`). The node-local Alloy tails it
from `/var/log/pods` like any pod log, so in Loki the lines carry
`namespace="traefik"`. Query them with `| json` on `RequestHost`,
`DownstreamStatus` or `RouterName`. This is where a request cut by a timeout,
or refused by a basic-auth Middleware, becomes visible after the fact.

Three fields settings keep secrets out:

- **Headers** stay at the chart's `drop`, so no `Authorization` or `Cookie`
  value is logged.
- **Query strings** are dropped from `RequestPath`. Some clients put an API
  key there, such as Jellyfin's `api_key` and SignalR's `access_token`.
- **The basic-auth user name** is kept in `ClientUsername`. The password
  never is.

Kubelet probes hit `/ping` on the internal `traefik` entrypoint. Internal
resources are not logged (`addInternals` is false), so probes add no lines.

Volume is sized from the request rate,
`sum(rate(traefik_entrypoint_requests_total[...]))`, measured on 2026-11-13:
0.21 req/s averaged over 24 h and 0.41 req/s over one hour. A line is about
1 KB, so that comes to roughly 17 to 33 MiB a day. Against Loki's other
ingest of 73 MiB a day (`docs/design/observability.md`), the lines add a
quarter to a half. On the 20Gi
Loki volume under 30-day retention (0.6 GiB used), that fits. Most of the
lines come from the NUC Alloys' `prometheus-write` and `loki-push` routes,
about 80 % of all requests. A Traefik router's per-route `observability`
setting can stop those two from logging if the volume ever matters.

## LAN DNS: the wildcard and its two traps

The bare domain plus a wildcard gives the shortest names; the accepted cost is
both traps below. Bind9's zone (`ansible/roles/dns/templates/db.zone.j2`)
carries an apex and a `*` record at `dns_traefik_lb_ip`, and each
`dns_passthrough_names` entry becomes an NS delegation plus a BIND forward zone
(all in `ansible/inventory/group_vars/dns.sops.yaml`, SOPS-encrypted; they hold
real network data). The delegation takes the name out of the wildcard, and the
forward zone sends it to the public upstreams — `docs/design/dns-chain.md`,
"Design".

**Trap 1 — DNS-01 self-checks.** Bind9 is *authoritative* for the whole
domain: every name under it is answered from the zone and none are forwarded,
so a `TXT` query returns NODATA from the wildcard rather than a referral. A
self-check that asked the LAN chain would therefore get NODATA for
`_acme-challenge.example.com` and conclude the record had not propagated — while
it sits at Cloudflare, correct. Expect a `Challenge` stuck at
**`Waiting for DNS-01 challenge propagation`** indefinitely; search that string,
this is its cause.

**Cluster DNS does not reach that NODATA.** CoreDNS forwards to each node's
resolvers, and all of them are public: Quad9 and Cloudflare on the VMs (#213),
Talos's built-in `1.1.1.1` and `8.8.8.8` on the Pis
(`talosctl get resolverstatus`). They read the record from Cloudflare
correctly. The two settings below are therefore
insurance today rather than the only thing between here and a hung order — and
they become load-bearing the day cluster DNS is pointed at the LAN's own
resolver. Do not remove them on the grounds that challenges currently pass.
Hence `dns01RecursiveNameservers:
"1.1.1.1:53,9.9.9.9:53"` + `dns01RecursiveNameserversOnly: true` in
`cert-manager/app/values.yaml`.

**Trap 2 — a missing passthrough gives a valid certificate and a Traefik 404.**
The wildcard certificate legitimately covers the public name, so TLS is perfect
and the site is simply gone: it reads as "that site is down", not "DNS is wrong".
Any LAN-visible breakage of a publicly-hosted name after an `apply-dns` is this
until proven otherwise — a LAN `dig` must return the public answer, not the LB
IP. Two guards in the `dns` role: `named-checkzone` validates the rendered
zone, so a malformed entry fails the apply, and a per-name check fails when
the wildcard still answers a passthrough name.

## Staging first

`traefik/app/certificate.yaml` is on `letsencrypt-production`, but it landed on
`letsencrypt-staging` first and any rebuild should do the same. Production allows
5 duplicate certificates per registered domain per week; a wildcard over the
whole zone is one certificate, easy to re-request five times while debugging
DNS-01, and the lockout lasts a week. The staging window is where a wrong token
scope, a CAA record and trap 1 all surface, and it costs nothing to spend it.

The two issuers differ only in ACME directory and `privateKeySecretRef` —
separate account keys mean separate accounts, so staging never touches
production's rate-limit state. Both stay declared: switching either way is one
line in `issuerRef.name`, which makes staging the rollback as well as the
rehearsal. Deleting `wildcard-tls` forces a fresh order, and repeating that
against production is what burns the limit.

## Preflight for a rebuild

A rebuild re-creates all of this from git except what lives outside it:

1. **CAA.** `dig CAA example.com +short` — empty, or a set including
   `letsencrypt.org`, is fine. A restrictive set that excludes Let's Encrypt
   (Cloudflare's Advanced Certificate Manager can add one) blocks issuance, and
   the failure looks nothing like a CAA problem. Fix it at Cloudflare with
   `0 issue "letsencrypt.org"` + `0 issuewild "letsencrypt.org"`.
2. **The Cloudflare API token.** `Zone → DNS → Edit` plus `Zone → Zone → Read`,
   Zone Resources scoped to the single zone. Cloudflare cannot scope below zone
   level, so the token can rewrite any record in that zone — including the A
   records fronting the public services; zone scoping is the only blast-radius
   limit there is.
3. **The LoadBalancer address.** Reserve it in NetBox inside the `cilium-lb`
   pool range, described as Traefik's: NetBox stays the IPAM source of truth
   even though Flux cannot query it, and the address must not float — the
   Bind9 wildcard points at it.

Then the encrypted inputs: `cluster-secrets/app/secrets.sops.yaml` (the three
keys above), `cert-manager-issuers/app/secret.sops.yaml` (`api-token`),
one `traefik/app/secret-<service>-auth.sops.yaml` per basic-auth service
(`users`, bcrypt), and the `dns`
role's `dns_passthrough_names` in
`ansible/inventory/group_vars/dns.sops.yaml`. The role's `dns_traefik_lb_ip`
is not a secret in git: it is the NetBox IP tagged `traefik-lb`.

## Known limitations

- **`externalTrafficPolicy: Cluster`** (chart default, kept). `Local` would
  preserve client IPs but needs a Traefik pod on whichever node holds the LB
  address, which 2 replicas across 15 workers cannot guarantee — and Cilium
  documents L2 mode as incompatible with `Local`. Cost: SNAT'd client addresses
  in the access logs.
- **Resources are sized from 14 days of use** (to 2026-11-13): a 55 MiB
  peak working set and 10m p95 CPU per pod give requests `25m`/`64Mi`. The
  `500m`/`256Mi` limits stay: every route in the cluster goes through
  Traefik, so its burst room is cheap insurance. Metrics are scraped by the
  `alloy` layer via pod annotations — `docs/design/observability.md`.
- **Startup ordering is not enforced.** Traefik may become Ready before
  `wildcard-tls` exists, log a missing-certificate error and serve its internal
  self-signed certificate; it should pick the real Secret up when cert-manager
  writes it. Documented rather than worked around.
- **A plaintext `*.sops.yaml` is caught by `make -C kubernetes lint` and
  `make lint-sops`, which CI runs on every pull request, and by nothing in
  the cluster.** A missed `sops` pass does not fail loudly at decryption. kustomize-controller's decryptor skips
  any resource carrying no SOPS metadata, so a plaintext Secret applies
  cleanly and the layer goes green — with the domain, the LoadBalancer
  address, a live Cloudflare DNS-edit token and the bcrypt hashes published in
  a public repo's permanent history, which no later commit can revoke. Hence
  the `ENC[` sweeps, offline, naming every file that fails them. A layer's
  secrets are therefore only as safe as those checks.
