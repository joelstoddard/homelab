# Skylab metrics and logs

How skylab, the first **public cluster**, sends its metrics and logs to the
home cluster's Prometheus and Loki over the tailnet, without a route to the
LAN and without reach to any other home route. Flux
(`docs/design/skylab-flux.md`) carries the layer, and the security posture
(`docs/design/skylab-security.md`) owns the boundary it opens. Retention,
WAN volume and dashboards are
[Observability of skylab over the WAN](https://github.com/joelstoddard/homelab/issues/312).

## Problem

Skylab is one node that nobody else watches. When it breaks, the only view is
`talosctl` from the Mac. Four facts shape the design:

1. **Skylab has no tailnet path off itself.** `--accept-routes` is off on the
   node (`skylab-bootstrap.md`), and `tag:skylab` has no outbound grant
   (`skylab-security.md`). The home write routes sit behind a LAN address.
2. **Traefik routes by Host header.** Any grant to Traefik's `websecure`
   reaches every home route, Grafana, Longhorn and Home Assistant included,
   not only the two write-only sinks.
3. **The metadata service serves the machine config**, and the metadata deny
   does not cover `hostNetwork` pods (`skylab-security.md`).
4. **Pods cannot resolve MagicDNS names.** CoreDNS forwards to Talos host
   DNS, which does not use Tailscale's resolver.

## Design

### Path

```
skylab Alloy pod → node tailscale0 (Cilium SNAT to the node's 100.x)
  → tag:ingest device, Tailscale Serve TCP 443 passthrough
  → Traefik `ingest` entry point → ingest IngressRoutes + ingest-auth
  → Prometheus remote-write / Loki push
```

### Home side

1. **The ingest device.** A second Deployment in the home `tailscale` layer,
   hostname `ingest`, tagged `tag:ingest`, with its own state Secret. It runs
   in userspace mode (`TS_USERSPACE=true`): Serve dials out from the
   `tailscaled` process, so the pod needs no `NET_ADMIN` and no sysctl init
   container. `TS_SERVE_CONFIG` passes TCP 443 through to Traefik's `ingest`
   port. It advertises no routes.
2. **The `ingest` entry point.** A Traefik port with TLS from the default
   store, exposed on a ClusterIP Service only, never on the LoadBalancer.
   The two IngressRoutes in `monitoring/app/ingest/` list it beside
   `websecure`, and `restic-server`'s lists it alone (`backups.md`). No other
   route does. A request for any other Host matches no router and gets a 404.
3. **The credential.** A `skylab` line in `ingest-auth-users`. Its password
   is in the skylab `alloy` layer's `secret.sops.yaml`.

A route that names no entry point does not attach to `ingest`. Traefik
attaches such a route to every entry point unless one sets `asDefault`, and
the chart sets none, so `websecure` and `web` carry `asDefault: true`.

The Serve target is `traefik-internal.traefik.svc.cluster.local:443`, in
`tailscale/app/serve.json`. Serve forwards the TCP stream unopened, so
Traefik terminates TLS and the client validates the wildcard certificate.

### Tailnet policy

The private policy gains one grant: `tag:skylab` → `tag:ingest` on
443/tcp. It is the only outbound access `tag:skylab` has. `tag:ingest`
initiates nothing.

### Skylab side

An `alloy` layer runs Alloy as a DaemonSet of ordinary pods, not on
`hostNetwork`, so the metadata deny covers it. The namespace is PodSecurity
`privileged` for the `/var/log/pods` hostPath, as the home `alloy` layer is.
It collects:

1. metachat's `/metrics`, with its bearer token, as `job="metachat"`. The
   `Services/metachat` dashboard needs no change.
2. Forgejo's `/metrics`, with its bearer token, as `job="forgejo"`: the
   `gitea_*` counts and the Go process series. Forgejo serves TLS itself, so
   the scrape sets `server_name` to `forgejo.${DOMAIN}`.
3. Node metrics, from the unix exporter in-process over `/proc` and `/sys`
   hostPath mounts. `/proc/net` is the pod's own network namespace, so the
   `node_network_*`, `node_netstat_*`, `node_sockstat_*` and
   `node_nf_conntrack_*` series describe the pod and are dropped. The series carry `instance="skylab"`
   and `node="skylab"`: `Hosts/skylab.json` selects by `instance`, and the
   Kubernetes dashboards select nodes by `node` and count skylab among them
   under their `cluster` variable's All.
4. Authelia's telemetry endpoint, port 9959, as `job="authelia"`
   (`docs/design/authelia.md`), and the NetBox mirror's `/metrics`, port 8080,
   as `job="netbox"` (`docs/design/netbox-mirror.md`).
5. kube-state-metrics from its own layer, as `job="kube-state-metrics"`
   with `honor_labels`, as at home: restarts, readiness, limits and
   `gotk_resource_info`, so the home Kubernetes and Flux alerts cover skylab.
   Secrets and ConfigMaps are out of its collectors, so no informer on the
   public node holds their values.
6. The home annotation convention (`prometheus.io/scrape`,
   `prometheus.io/port`, job from the app label) for the pods in `traefik`,
   `cert-manager`, `cloudflared`, `flux-system` and `crowdsec`. Discovery keeps those
   namespaces only, the ones the egress policy opens, so an annotation
   elsewhere raises no target that the policy holds down. Cilium's
   annotated pods are on `hostNetwork`, behind the Talos firewall, and stay
   out.
7. A probe of joelst's Service from Alloy's built-in blackbox exporter, as
   `job="blackbox"`, `instance="joelst"`: nginx exports nothing. Its request
   counts come from the access log in Loki.
8. Every pod's logs, coturn's included, with `CF-Connecting-IP` blanked.
9. CrowdSec's alerts, which LAPI posts to `loki.source.api` on port 3500 as
   `job="crowdsec"` (`docs/design/crowdsec.md`).

It does not scrape the kubelet or cAdvisor. The Talos ingress firewall keeps
10250 closed to the pod CIDR (`skylab-security.md`), and a pod that is not on
`hostNetwork` reaches the kubelet from a pod address.

Every series and line carries the external label `cluster="skylab"`. Home
series carry none.

The ingest device's 100.x address is in skylab's SOPS `cluster-secrets` as
`INGEST_TAILNET_IP`. The pod's `hostAliases` map `prometheus.${DOMAIN}` and
`loki.${DOMAIN}` to it, and Alloy writes to those names: the SNI validates
the wildcard certificate and the Host header matches the write routes. A URL
that names the address sends the address as Host, which no route matches.

The `skylab` password is in the layer's `secret.sops.yaml`. metachat's
bearer token is one `cluster-secrets` key, substituted into a Secret here.
Forgejo's is another, substituted into a Secret in each of the two layers.

### Egress

The `alloy` namespace carries a default-deny egress policy that allows only:

1. kube-dns on 53/udp and 53/tcp.
2. The `kube-apiserver` entity on 6443/tcp, for pod discovery.
3. Each scraped pod on its metrics port: metachat 8080, Forgejo 3000,
   Authelia 9959, NetBox 8080, kube-state-metrics 8080, joelst 8080, Traefik 9100,
   cert-manager 9402, cloudflared 2000, Flux 8080 and CrowdSec 6060. Where a namespace has
   an ingress policy, it admits Alloy on that port.
4. `INGEST_TAILNET_IP` on 443/tcp.

A missing `INGEST_TAILNET_IP` substitutes empty, which makes the policy and
the pod's `hostAliases` invalid, so the layer fails instead of running open.

### Checks

The path holds on the live node when all of these do:

1. `cilium-dbg status --verbose` lists `tailscale0` among its devices, with
   masquerading `IPTables [IPv4: Enabled]`, and `ipMasqAgent` is off. Its
   default non-masquerade list holds `100.64.0.0/10`, so pod traffic would
   leave untranslated and the ingest device would drop it.
2. From an ordinary pod, with `curl --resolve` naming the ingest address and
   the certificate verified: a write route answers 401 without the
   credential and 400 for a junk body with it, a 200 kB body included, which
   passes the 1280 MTU. Any other Host or path answers 404.
3. `up{cluster="skylab"}` is present in the home Prometheus, and
   `{cluster="skylab"}` returns lines in Loki.

`make -C kubernetes lint` has two checks:

1. Skylab's `alloy` namespace carries a default-deny egress policy.
2. In the home tree, only the two ingest IngressRoutes and `restic-server`'s
   name the `ingest` entry point, and `web` and `websecure` carry `asDefault: true`.

## Rejected alternatives

1. **Accept the subnet route and grant Traefik's address on 443**, as the
   Ashburn server does. It undoes the bootstrap decision, and through the
   Host header it reaches every home route.
2. **Serve HTTPS with path mounts straight to Prometheus and Loki.** It
   skips Traefik and `ingest-auth`, which leaves the tailnet ACL as the only
   gate, and it needs tailnet HTTPS certificates.
3. **The home cluster pulls.** Home pods cannot reach the tailnet, and
   `tag:homelab` would have to initiate, which the policy tests deny.
4. **Alloy on `hostNetwork`.** It avoids the SNAT and MTU questions, but it
   can read the machine config from the metadata service and no
   NetworkPolicy limits its egress.
5. **The Tailscale Kubernetes operator for the ingest device.** CRDs and a
   controller to run one proxy.
6. **Reusing the `metachat` credential.** It names one app, and it leaves
   with the Ashburn push path.

## Consequences

1. The `Services/metachat` dashboard has no data from the DNS switch until
   the `alloy` layer lands. The push is not in the cutover gate.
2. A compromised skylab pod reaches two write-only sinks, and only with the
   `skylab` password. It writes samples or lines and reads nothing. The third
   route, `restic-server`, has its own password and does return data: skylab's
   own encrypted backups, which it can add to and cannot delete.
3. If the push breaks, Alloy buffers in its write-ahead log and then drops.
   Absence of `up{cluster="skylab"}`, not a 0, is the signal, and
   `infra-skylab-metrics-stopped` and `infra-skylab-logs-stopped` alert on it
   after 15 minutes.

## Failure mode if you change this

1. Add `ingest` to another route, or let an entry-point-less route attach to
   it, and skylab reaches that route.
2. Move Alloy to `hostNetwork`, and it can read the cluster CA keys.
3. Enable `ipMasqAgent` on skylab's Cilium with its defaults, and the push
   stops with no error on skylab's side.
4. Widen `tag:skylab`'s grant past `tag:ingest`:443, and every host process
   and `hostNetwork` pod on skylab reaches the new destination. Only the
   per-namespace egress policies and coturn's deny list still hold.
