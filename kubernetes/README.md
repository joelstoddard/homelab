# kubernetes/

Flux CD, GitOps-managing what runs *on* the Talos cluster. The cluster itself
is bootstrapped by `ansible/roles/talos` (see
[`docs/talos-bootstrap.md`](../docs/talos-bootstrap.md)); this directory is
what Flux reconciles from `main`, and `make -C kubernetes` is the one-shot
install that gets Flux running in the first place.

## Status

- [x] Cluster bootstrap (Talos) — `ansible/roles/talos` + `playbooks/talos.yaml`
- [x] Flux CD bootstrap — this directory, `make -C kubernetes`
- [x] CNI — Cilium, kube-proxy-free (`cilium/`; seeded by the `talos` role,
      owned by Flux — see "Cilium")
- [x] LoadBalancer — Cilium LB-IPAM + L2 announcements (`cilium-lb/`, the
      pool CR is SOPS-encrypted — see "Cilium LB")
- [x] Remote access — Tailscale subnet router + exit node `homelab`
      (`tailscale/`; the tailnet policy is a private GitOps repo — see
      "Tailscale")
- [x] Storage — Longhorn across every worker (longhorn/; see "Longhorn")
- [x] Ingress — Traefik on a pinned LoadBalancer IP, wildcard TLS, shared
      middlewares (`traefik/` + `traefik-middlewares/` + `cluster-secrets/`) —
      see "Cluster secrets" and "Traefik"
- [x] Certificates — cert-manager, one Let's Encrypt wildcard over DNS-01
      (`cert-manager/` + `cert-manager-issuers/`) — see "cert-manager"
- [x] LAN services — seven off-cluster hosts (four Proxmox nodes, TrueNAS,
      Pi-hole, the router) behind Traefik on the wildcard certificate
      (`lan-services/`) — see "LAN services"
- [x] Observability — Alloy scraping/tailing every node into Prometheus and
      Loki, Grafana with dashboards from git (`monitoring/`, `alloy/`; see
      "Monitoring" and "Alloy")
- [x] Host monitoring — Alloy on the Proxmox hosts,
      exporters and receivers for Proxmox, Pi-hole, TrueNAS and the router
      (`host-monitoring/`, write routes in `monitoring/`) — see
      "Host monitoring"
- [-] Workloads — SearXNG, the first user-facing application (`searxng/`),
      Jellyfin in the shared media namespace (`media/`), the Glance start page
      on `home.<domain>` (`glance/`), and Home Assistant on
      `homeassistant.<domain>` (`home-assistant/`) — see "SearXNG", "Media",
      "Glance" and "Home Assistant"
- [-] Media egress — cluster-scoped Cilium policies gating the
      `egress.homelab/via: media-egress` label onto the `media-egress` Deployment's SOCKS5 proxy
      (`media-egress/`, `dependsOn: cilium, media-downloads`) — see "Media egress"
- [x] Pi-hole sync — an hourly CronJob copying the Pi-hole pair's lists,
      groups and clients from pihole-01 to pihole-02 (`nebula-sync/`) — see
      "nebula-sync"

## Layout

```
kubernetes/
├── Makefile                      # bootstrap: components -> sops-age -> sync, one CLUSTER per run
├── README.md                     # no kustomization.yaml and no manifest at this level
└── clusters/
    └── homelab/                  # the home cluster's tree; spec.path ./kubernetes/clusters/homelab
        ├── kustomization.yaml    # root of the flux-system Kustomization
        ├── flux-system/
        │   ├── kustomization.yaml
        │   ├── gotk-components.yaml      # `flux install --export`; generated, DO NOT EDIT
        │   └── gotk-sync.yaml            # GitRepository + Kustomization pointing at this repo
        ├── cilium/
        │   ├── ks.yaml                   # Flux Kustomization "cilium" -> ./kubernetes/clusters/homelab/cilium/app
        │   └── app/
        │       ├── kustomization.yaml    # namespace kube-system; values.yaml -> ConfigMap
        │       ├── ocirepository.yaml    # oci://quay.io/cilium/charts/cilium, tag = CILIUM_VERSION
        │       ├── helmrelease.yaml      # release "cilium", chartRef -> the OCIRepository
        │       └── values.yaml           # shared with ansible/roles/talos/tasks/cni.yaml
        ├── cilium-lb/
        │   ├── ks.yaml                   # Flux Kustomization "cilium-lb", dependsOn cilium, sops decryption
        │   └── app/
        │       ├── pool.sops.yaml        # CiliumLoadBalancerIPPool "lan"; spec (the LAN bounds) encrypted
        │       └── l2-policy.yaml        # CiliumL2AnnouncementPolicy "lan", workers only
        ├── cluster-secrets/
        │   ├── ks.yaml                   # Flux Kustomization "cluster-secrets", sops decryption, wait
        │   └── app/
        │       └── secrets.sops.yaml     # Secret "cluster-secrets" in flux-system: DOMAIN, TRAEFIK_LB_IP, ACME_EMAIL
        ├── cert-manager/
        │   ├── ks.yaml                   # Flux Kustomization "cert-manager", dependsOn cilium, wait
        │   └── app/
        │       ├── namespace.yaml        # cert-manager, no PodSecurity label
        │       ├── helmrepository.yaml   # https://charts.jetstack.io
        │       ├── helmrelease.yaml      # chart cert-manager v1.21.1, values from the ConfigMap
        │       └── values.yaml           # crds.enabled; DNS-01 self-checks pinned to public resolvers
        ├── cert-manager-issuers/
        │   ├── ks.yaml                   # Flux Kustomization, dependsOn cert-manager + cluster-secrets, postBuild
        │   └── app/
        │       ├── kustomization.yaml    # NO top-level namespace — it would be stamped onto the ClusterIssuers
        │       ├── secret.sops.yaml      # cloudflare-api-token (key api-token) in cert-manager
        │       ├── letsencrypt-staging.yaml     # ClusterIssuer, ACME staging directory
        │       └── letsencrypt-production.yaml  # ClusterIssuer, separate account key
        ├── traefik/
        │   ├── ks.yaml                   # Flux Kustomization, dependsOn cert-manager-issuers + cilium-lb + cluster-secrets, postBuild, wait
        │   └── app/
        │       ├── namespace.yaml        # traefik; unprivileged, so no PodSecurity label
        │       ├── helmrepository.yaml   # https://traefik.github.io/charts
        │       ├── helmrelease.yaml      # chart traefik 41.5.0, values from the ConfigMap
        │       ├── values.yaml           # 2 replicas, pinned LB IP, TLSStore/default, dashboard route
        │       └── certificate.yaml      # wildcard-tls: ${DOMAIN} + *.${DOMAIN}, production issuer
        ├── traefik-middlewares/
        │   ├── ks.yaml                   # Flux Kustomization, dependsOn traefik + cluster-secrets, postBuild — the Middleware CRD ships in the chart
        │   └── app/
        │       ├── kustomization.yaml    # namespace traefik (both CRs are namespaced, unlike the ClusterIssuers)
        │       ├── middlewares.yaml      # default-headers (HSTS), forward-auth (Authelia)
        │       └── serverstransport.yaml # lan-insecure: skips verifying the self-signed LAN backends (lan-services)
        ├── lan-services/
        │   ├── ks.yaml                   # Flux Kustomization "lan-services", dependsOn traefik + traefik-middlewares + cluster-secrets, postBuild
        │   └── app/
        │       ├── kustomization.yaml    # namespace lan-services
        │       ├── namespace.yaml        # lan-services; no PodSecurity label, this layer runs no pods
        │       ├── rumba.yaml            # Proxmox node: headless Service + EndpointSlice + IngressRoute
        │       ├── tango.yaml            # ditto
        │       ├── salsa.yaml            # ditto
        │       ├── samba.yaml            # ditto
        │       ├── voyager.yaml          # TrueNAS CORE
        │       ├── pihole-pair.yaml      # pihole-01, pihole-02, pihole-vip; the admin UI route on the VIP
        │       └── hubble.yaml       # the router; plain HTTP, no serversTransport
        ├── tailscale/
        │   ├── ks.yaml                   # Flux Kustomization "tailscale", sops decryption
        │   └── app/
        │       ├── namespace.yaml        # PodSecurity "privileged" — NET_ADMIN + a privileged sysctl init
        │       ├── rbac.yaml             # SA + Role on the tailscale-state Secret
        │       ├── secret.sops.yaml      # tailscale-auth: TS_AUTHKEY (OAuth client secret)
        │       ├── deployment.yaml       # one replica, Recreate, hostname homelab
        │       ├── secret-ingest.sops.yaml  # tailscale-ingest-auth: TS_AUTHKEY
        │       ├── ingest.yaml           # userspace device ingest: skylab's way in
        │       ├── secret-auth-client.sops.yaml  # TS_AUTHKEY, TS_TAILNET_TARGET_IP
        │       └── auth-client.yaml      # kernel-mode device auth-client: the way to Authelia
        ├── longhorn/
        │   ├── ks.yaml                   # Flux Kustomization "longhorn", dependsOn cilium, wait
        │   └── app/
        │       ├── namespace.yaml        # longhorn-system, PodSecurity "privileged"
        │       ├── helmrepository.yaml   # https://charts.longhorn.io
        │       ├── helmrelease.yaml      # chart longhorn 1.13.1, values from the ConfigMap
        │       └── values.yaml           # 3 replicas, hard zone anti-affinity, default class
        ├── longhorn-jobs/
        │   ├── ks.yaml                   # Flux Kustomization "longhorn-jobs", dependsOn longhorn
        │   └── app/
        │       ├── kustomization.yaml    # namespace longhorn-system
        │       ├── recurringjob-archive.yaml # weekly backup of Prometheus and Loki, kept a year
        │       ├── recurringjob-backup.yaml # nightly backup of every volume to Voyager
        │       └── recurringjob-trim.yaml # RecurringJob; the CRD ships in the chart, so it cannot share longhorn's pass
        ├── monitoring/
        │   ├── ks.yaml                   # Flux Kustomization "monitoring", dependsOn cilium + longhorn + cluster-secrets + traefik-middlewares, wait
        │   ├── archive/                  # not in Flux: pods that read a restored Prometheus or Loki backup, applied by hand
        │   └── app/
        │       ├── kustomization.yaml    # namespace monitoring; wires the three values.yaml generators + dashboards
        │       ├── namespace.yaml        # monitoring; no PodSecurity label (baseline default)
        │       ├── helmrepositories.yaml # prometheus-community + grafana-community
        │       ├── prometheus/           # HelmRelease + values: remote-write receiver, empty scrape config
        │       ├── loki/                 # HelmRelease + values: Monolithic mode, filesystem on a Longhorn PVC
        │       ├── grafana/              # HelmRelease + values: config from git, a 1Gi Longhorn volume for annotations, fixed prometheus/loki datasource UIDs
        │       ├── ingest/               # the off-cluster write paths: ingest-auth Middleware + Secret, two IngressRoutes
        │       ├── secret-grafana-admin.sops.yaml  # admin password
        │       └── dashboards/           # JSON dashboards as ConfigMaps, substitute disabled (see its README)
        ├── alloy/
        │   ├── ks.yaml                   # Flux Kustomization "alloy", dependsOn monitoring
        │   └── app/
        │       ├── kustomization.yaml    # namespace alloy; wires namespace, HelmRepository and the four sub-directories
        │       ├── namespace.yaml        # PodSecurity "privileged" — hostPath/hostPID/hostNetwork + root
        │       ├── helmrepository.yaml   # https://grafana.github.io/helm-charts
        │       ├── alloy/                # HelmRelease + values: the node-local DaemonSet, all 20 nodes
        │       ├── alloy-cluster/        # HelmRelease + values: one-replica Deployment for cluster-wide scrapes, prefers a Pi
        │       ├── alloy-events/         # HelmRelease + values: one-replica Deployment for Kubernetes events
        │       └── config/               # River configs, substitute disabled: config.alloy + cluster.alloy + events.alloy
        ├── host-monitoring/
        │   ├── ks.yaml                   # Flux Kustomization, dependsOn monitoring + cilium-lb + cluster-secrets, postBuild, sops
        │   └── app/
        │       ├── kustomization.yaml    # namespace host-monitoring; the blackbox/graphite/values/targets generators
        │       ├── namespace.yaml        # host-monitoring; no PodSecurity label (baseline default)
        │       ├── helmrepository.yaml   # https://grafana.github.io/helm-charts
        │       ├── pve-exporter.yaml     # Deployment + Service, multi-target /pve; secret-pve-exporter.sops.yaml holds the token
        │       ├── pihole-exporter.yaml  # Deployment + Service, Pi-hole v6 API; secret-pihole-exporter.sops.yaml holds the password
        │       ├── blackbox-exporter.yaml # Deployment + Service; blackbox/blackbox.yml: tcp_connect, http_2xx, dns_lookup
        │       ├── graphite-exporter.yaml # Deployment + Service + the LoadBalancer "graphite" (TCP 2003)
        │       ├── alloy-gateway/        # HelmRelease + values + the hand-written LoadBalancer "syslog" (UDP/TCP 514)
        │       ├── config/               # gateway.alloy, substitute disabled
        │       └── targets/targets.json  # the substituted probe/poll target list, mounted at /etc/alloy-targets
        ├── searxng/
        │   ├── ks.yaml                   # Flux Kustomization, dependsOn traefik + traefik-middlewares + cluster-secrets, postBuild, sops
        │   └── app/
        │       ├── kustomization.yaml    # namespace searxng
        │       ├── namespace.yaml        # searxng; no PodSecurity label (both pods satisfy "restricted")
        │       ├── config/               # settings.yml + limiter.toml, generated WITH a name hash so an edit rolls the pod
        │       ├── secret.sops.yaml      # SEARXNG_SECRET, the cookie-signing key
        │       ├── deployment.yaml       # one replica; base URL, limiter and Valkey URL as SEARXNG_* env
        │       ├── service.yaml          # searxng:8080, no scrape annotation (the metrics job is in alloy/)
        │       ├── valkey.yaml           # Deployment + Service; no persistence, 64 MB, allkeys-lru
        │       └── ingressroute.yaml     # Host(searx.<domain>), default-headers only — no auth middleware
        ├── glance/
        │   ├── ks.yaml                   # Flux Kustomization, dependsOn traefik + traefik-middlewares + cluster-secrets, postBuild, NO sops
        │   └── app/
        │       ├── kustomization.yaml    # namespace glance
        │       ├── namespace.yaml        # glance; no PodSecurity label (the pod satisfies "restricted")
        │       ├── config/               # glance.yml, generated WITH a name hash so an edit rolls the pod
        │       ├── deployment.yaml       # one replica; no command or env — the image entrypoint reads /app/config/glance.yml
        │       ├── service.yaml          # glance:8080, no scrape annotation (Glance exposes no metrics)
        │       └── ingressroute.yaml     # Host(home.<domain>), default-headers + forward-auth
        ├── home-assistant/
        │   ├── ks.yaml                   # Flux Kustomization, dependsOn traefik + traefik-middlewares + longhorn + cluster-secrets, postBuild, NO sops
        │   └── app/
        │       ├── kustomization.yaml    # namespace home-assistant; configuration.yaml generated WITH a name hash
        │       ├── namespace.yaml        # home-assistant, PodSecurity "privileged" — hostNetwork for mDNS/SSDP
        │       ├── pvc.yaml              # home-assistant-config, 10Gi, no storageClassName (Longhorn default)
        │       ├── config/               # configuration.yaml, mounted read-only over the claim via subPath
        │       ├── deployment.yaml       # one replica, Recreate, hostNetwork; init container seeds automations/scripts/scenes
        │       ├── service.yaml          # LoadBalancer on ${HOME_ASSISTANT_LB_IP}, externalTrafficPolicy Cluster
        │       └── ingressroute.yaml     # Host(homeassistant.<domain>), default-headers only — no auth middleware
        ├── orb-agent/
        │   ├── ks.yaml                   # Flux Kustomization, no dependsOn, sops decryption
        │   └── app/
        │       ├── kustomization.yaml    # namespace orb-agent
        │       ├── namespace.yaml        # orb-agent, PodSecurity "privileged" — hostNetwork for the LAN scan
        │       ├── secret.sops.yaml      # orb-agent-fleet: FLEET_AUTH_URL, FLEET_CLIENT_ID, FLEET_CLIENT_SECRET
        │       └── deployment.yaml       # one replica, Recreate, hostNetwork; Fleet-managed, args [run]
        ├── lancache/
        │   ├── ks.yaml                   # Flux Kustomization, dependsOn cilium + cilium-lb + cluster-secrets, postBuild, NO sops
        │   └── app/
        │       ├── kustomization.yaml    # namespace lancache
        │       ├── namespace.yaml        # lancache, PodSecurity "baseline" — the image starts as root
        │       ├── pv-cache.yaml         # NFS /mnt/Voyager/lancache, 500Gi, Retain, pre-bound, media-library's mount options
        │       ├── pvc-cache.yaml        # lancache-cache, bound by volumeName
        │       ├── deployment.yaml       # one replica, Recreate, amd64 only, digest-pinned; cache and logs on the NFS volume
        │       ├── service.yaml          # LoadBalancer on ${LANCACHE_LB_IP}, ports 80 + 443, externalTrafficPolicy Cluster
        │       └── cnp-egress.yaml       # egress default-deny: DNS + public addresses on 80/443 — the image is an open proxy
        └── nebula-sync/
            ├── ks.yaml                   # Flux Kustomization, dependsOn cilium + lan-services, sops decryption, NO postBuild
            └── app/
                ├── kustomization.yaml    # namespace nebula-sync
                ├── namespace.yaml        # nebula-sync, PodSecurity "restricted"
                ├── secret.sops.yaml      # nebula-sync: PIHOLE_PASSWORD, a copy of dns_pihole_web_password that `make lint` holds equal
                ├── cronjob.yaml          # hourly, digest-pinned; gravity tables only, pihole-01 -> pihole-02
                └── cnp-egress.yaml       # egress default-deny: cluster DNS + the two instances on 443
```

`flux-system/gotk-sync.yaml` declares a `GitRepository` for this repo
(`main`, anonymous HTTPS — the repo is public) and a `Kustomization` that
reconciles `./kubernetes/clusters/homelab` with `prune: true` and SOPS
decryption. Because that path includes `flux-system/`, Flux manages its own
controllers and sync objects from the first reconcile on.

Every layer path in this README is relative to `clusters/homelab/`. Each
cluster has its own tree under `clusters/` and its own sync, and
`kubernetes/` itself holds no `kustomization.yaml` and no manifest: a sync
pointed at it would apply every cluster's `flux-system/` onto one cluster
(`docs/design/skylab-flux.md`).

Everything Flux reconciles is listed in the tree's root,
`clusters/homelab/kustomization.yaml`. New
layers are added as further Flux `Kustomization` CRs (with `dependsOn` for
ordering) rather than by growing the root tree — see "Adding workloads".
`cilium/` is the first: the root tree applies only `ks.yaml`; that CR applies
`app/`.

## Inputs

| Input | Where | Why |
| --- | --- | --- |
| `CLUSTER` | `make` variable, default `homelab` | Picks the tree (`clusters/$CLUSTER`), the kube context and the age key; `skylab` is the only other value accepted. |
| kube context named `$CLUSTER` | `~/.kube/config` (merged by `make -C ansible kubeconfig`) | Every `kubectl` call pins `--context`; the operator's kubeconfig may hold unrelated clusters. |
| Age private key | Bitwarden item `homelab sops cluster` or `skylab sops cluster`, read by an unlocked `bw` | Lands in-cluster as the `sops-age` Secret so kustomize-controller can decrypt `*.sops.yaml`. Each cluster gets only its own key; `AGE_KEY_EXTRA_FILE` appends a second during a key switch. |
| `FLUX_VERSION` | repo-root `versions.env` | Pins `gotk-components.yaml`; `make lint` refuses a mismatch. |
| `CILIUM_VERSION` | repo-root `versions.env` | The chart the `talos` role seeds; `make lint` refuses a `cilium/app/ocirepository.yaml` tag that differs. |
| `DOMAIN` | `cluster-secrets/app/secrets.sops.yaml` | The root domain every route hangs off. Reaches manifests through Flux `postBuild` substitution, so this public repo never carries it. |
| `TRAEFIK_LB_IP` | same Secret | Traefik's pinned LoadBalancer address — inside the `cilium-lb` pool, reserved in NetBox. Bind9's wildcard record points at it, so it must not float. It has to be *substituted* rather than SOPS-encrypted: it lands in a `configMapGenerator` input, which kustomize reads before decryption applies. |
| `ACME_EMAIL` | same Secret | Let's Encrypt account contact on both `ClusterIssuer`s. |
| `RUMBA_IP` | same Secret | A Proxmox node's LAN address, hand-copied into `lan-services/app/rumba.yaml`'s `EndpointSlice`. |
| `TANGO_IP` | same Secret | Same, for `tango.yaml`. |
| `SALSA_IP` | same Secret | Same, for `salsa.yaml`. |
| `SAMBA_IP` | same Secret | Same, for `samba.yaml`. |
| `VOYAGER_IP` | same Secret | TrueNAS's LAN address, for `voyager.yaml` and the NFS PersistentVolumes in `media` and `lancache`. |
| `PIHOLE_01_IP` | same Secret | pihole-01's own LAN address (not the VIP), for `pihole-pair.yaml`. |
| `PIHOLE_02_IP` | same Secret | Same, for pihole-02. |
| `PIHOLE_VIP` | same Secret | The Pi-hole pair's keepalived VIP, equal to `dns_pihole_vip`, for the `host-monitoring` DNS probe and `pihole-pair.yaml`'s `pihole-vip`. |
| `ROUTER_IP` | same Secret | The router's LAN address, for `hubble.yaml`. |
| `NETBOX_URL` | same Secret | The NetBox Cloud tenant URL, for the Glance bookmark. Encrypted for the same reason the repo only ever refers to it as `$NETBOX_API` elsewhere: the tenant name identifies the account. |
| `INGEST_LB_IP` | same Secret | The address TrueNAS and the router send graphite and syslog to — reserved in the `cilium-lb` pool, shared by the two receiver Services. `RUMBA_IP`, `TANGO_IP`, `SALSA_IP`, `SAMBA_IP`, `VOYAGER_IP`, `PIHOLE_01_IP`, `PIHOLE_02_IP`, `PIHOLE_VIP` and `ROUTER_IP` are also the `host-monitoring` probe and poll targets. |
| `HOME_ASSISTANT_LB_IP` | same Secret | Home Assistant's pinned LAN address — reserved in the `cilium-lb` pool, the same pattern as `TRAEFIK_LB_IP` and `INGEST_LB_IP`, so mDNS/SSDP discovery keeps working across a pod reschedule. |
| `LANCACHE_LB_IP` | same Secret | The LANCache's pinned LAN address — reserved in the `cilium-lb` pool, and the address lancache-dns answers game CDN names with, so it must equal that setting and must not float. |
| `HOME_ASSISTANT_TOKEN` | same Secret | Long-lived access token for Home Assistant's `/api/prometheus`. Read at runtime by the `alloy` layer, never substituted. Minted under a user's profile → Security, so it dies with that user and with any rebuild that wipes the volume. |

## Bootstrap

```bash
make -C kubernetes            # or: make kubernetes / make homelab from the root
make -C kubernetes CLUSTER=skylab
```

`apply` (the default) runs `build` → `lint` → `components` → `secret` →
`sync` against one cluster, `CLUSTER` (default `homelab`):

1. **components** — server-side apply the tree's `gotk-components.yaml`;
   wait for the Flux CRDs to be Established and the four controller
   Deployments to be Available.
2. **secret** — `kubectl create secret generic sops-age
   --from-file=age.agekey=<the cluster's key file>`, piped through
   `kubectl apply` so it is idempotent. Must exist before the Kustomization
   first reconciles: kustomize-controller reads it at the start of every
   reconcile and errors otherwise.
3. **sync** — server-side apply the tree's `flux-system/`; wait for the
   `GitRepository` and `Kustomization` to be Ready.

Two phases because the CRs in `gotk-sync.yaml` cannot be applied until their
CRDs exist. Server-side apply with `--force-conflicts` throughout:
kustomize-controller drops the `kubectl` field manager when it takes the
objects over, so a later re-run with *changed* content would otherwise
conflict. Re-running on a healthy cluster is a no-op (seconds); Flux
re-asserts git on its next reconcile either way.

Other targets: `check` (server dry run once Flux is installed, client-side
validation before), `lint` (offline, over every `clusters/*` tree whatever
`CLUSTER` is; the guards are the functions of `../scripts/lint-kubernetes`,
run under the Ansible venv's Python, and every failure is reported in one
run: version pins, `kubectl kustomize` of each root and every
`*/app`, every `ks.yaml` and `gotk-sync.yaml` path inside its own tree, no
manifest at `kubernetes/` outside a tree, an `ENC[` sweep over every
`*.sops.yaml` — see "Secrets" — and skylab's security guards:
`nodePort.addresses`, the metadata deny, each app layer's default-deny
egress policy, and no `NodePort` or `LoadBalancer` Service),
`status` (`flux get all -A` + pods), `generate` (see "Upgrading"), and
`probe` (`CLUSTER=skylab` only: the NodePort and metadata-service probes of
`docs/design/skylab-security.md` against the live cluster, in a throwaway
`skylab-probe` namespace).

## Verify

```bash
make -C kubernetes status
flux --context homelab check
kubectl --context homelab -n flux-system get kustomization flux-system \
  -o jsonpath='{.status.conditions[?(@.type=="Ready")].message}'
```

Expect four controllers Running on worker nodes (control planes are tainted;
the Flux images are multi-arch so any of them may land on an arm64 Pi),
`flux check` fully green, and the Kustomization `Applied revision:
main@sha1:…`. `flux check` reports `bootstrapped: false` — expected, the
install is declarative rather than `flux bootstrap`.

## Cilium

Flux cannot install the CNI — its controllers are pods, and no pod gets an
IP until a CNI runs. So the `talos` role seeds it: right after
`talosctl bootstrap`, `tasks/cni.yaml` runs `helm install cilium` into
`kube-system` from `cilium/app/values.yaml` at `CILIUM_VERSION` — once, only
if the release is absent. `cilium/app/helmrelease.yaml` names the same
release, so helm-controller adopts it on its first reconcile (revision 2)
and owns it from then on. That adoption rolls every Cilium pod once: Flux
suffixes an OCIRepository chart's version with the artifact digest, which
changes the `helm.sh/chart` pod label the seed rendered. Fine on a fresh
cluster; the design doc covers the alternative if it ever matters.
Rationale and rejected alternatives:
[`docs/design/cilium-bootstrap.md`](../docs/design/cilium-bootstrap.md).

Consequences for day-2 work:

- **Change Cilium through git only.** Edit `values.yaml` or bump
  `CILIUM_VERSION` + the OCIRepository tag together (`make lint` enforces
  it); Flux rolls it out: the values ConfigMap carries
  `reconcile.fluxcd.io/watch: Enabled` (helm-controller only reacts to
  labelled ConfigMaps — otherwise the 1h interval) and `rollOutCiliumPods`
  restarts the agents on a config change (the chart default leaves them on
  the old config). The seed never re-runs on an existing release, so
  `apply-talos` cannot undo a Flux-driven change.
- `wait: true` on the `cilium` Kustomization: a layer with
  `dependsOn: cilium` starts only once the Cilium CRDs exist and the agents
  are Ready — what the LB-IPAM pool needs.
- Machine-config side (`cluster.network.cni.name: none`, `cluster.proxy.disabled`) lives
  in `ansible/roles/talos/templates/patches/cluster.yaml.j2` and reaches nodes only
  through the rebuild path (`docs/talos-bootstrap.md`, "Rebuild").

```bash
flux --context homelab get all -A                         # cilium Ready
helm --kube-context homelab -n kube-system history cilium # rev 1 seed, rev 2 Flux
kubectl --context homelab -n kube-system exec ds/cilium -c cilium-agent -- cilium-dbg status --brief
```

## Cilium LB

`cilium-lb/` gives `Service` type `LoadBalancer` an address: LB-IPAM (on by
default) allocates from the `CiliumLoadBalancerIPPool` `lan`, and the
`CiliumL2AnnouncementPolicy` `lan` has one worker per Service answer ARP for
it on the LAN (`l2announcements.enabled` in `cilium/app/values.yaml`; control
planes are excluded, they carry no workloads). No BGP, no `interfaces`
filter — Cilium's auto-detected device is the LAN NIC on both VMs and Pis.

The pool bounds are the NetBox IP range reserved for it — LAN addresses,
which this public repo does not carry in plaintext. So `pool.sops.yaml` is
SOPS-encrypted like a Secret would be, `spec` instead of `data`: the keys
stay readable, the values are `ENC[...]`, and kustomize-controller decrypts
the whole document before applying (it decrypts any resource carrying a
`sops.mac` field, not just Secrets — the `cilium-lb` Kustomization has its
own `decryption` block for that). To move the pool, change the range in
NetBox and then `sops cilium-lb/app/pool.sops.yaml`.

Two Cilium caveats: L2 mode is incompatible with `externalTrafficPolicy:
Local` (the IP may be announced from a node without a pod), and each
announced Service costs the agents `1 / leaseRenewDeadline` = 0.2 QPS against
the apiserver — raise `k8sClientRateLimit` in `values.yaml` before the
Service count nears 50.

```bash
kubectl --context homelab get ciliumloadbalancerippools,ciliuml2announcementpolicies
kubectl --context homelab -n kube-system get leases | grep cilium-l2announce   # one per announced Service
```

## Tailscale

`tailscale/` runs the tailnet node `homelab`: a subnet router for the LAN
prefix and an exit node, as a one-replica Deployment that any worker — NUC VM
or Pi — can host. It replaced a single LXC on one Proxmox node. Rationale:
[`docs/design/tailscale-router.md`](../docs/design/tailscale-router.md).

The node key lives in the `tailscale-state` Secret, created by containerboot
rather than by Flux, so a rescheduled pod is the *same* node and nothing needs
re-approving. Losing the Secret (deleting the namespace, rebuilding the
cluster) enrols a fresh `homelab`; delete the stale machine in the console.

The pod authenticates with an OAuth client secret (`auth_keys` scope, tag
`tag:homelab`, `?ephemeral=false&preauthorized=true` appended — ephemeral is
the default for these keys and would delete the node when it goes offline) in
`app/secret.sops.yaml`. The **tailnet policy is not in this repo**: it lives
in a private repo (deliberately unnamed here) and is applied by Tailscale's
GitOps action on merge. The router requires from it:

```hujson
"tagOwners":     { "tag:homelab": ["autogroup:admin"] },
"autoApprovers": { "routes": { "10.0.0.0/20": ["tag:homelab"] }, "exitNode": ["tag:homelab"] },
```

plus a grant letting members reach `*` (which includes `autogroup:internet`,
needed to use the exit node). The tag must exist in the applied policy before
the OAuth client can carry it.

```bash
kubectl --context homelab -n tailscale get pods -o wide
kubectl --context homelab -n tailscale logs deploy/tailscale | tail
kubectl --context homelab -n tailscale get secret tailscale-state   # exists once enrolled
```

## Longhorn

`longhorn/` is the cluster's block storage: every worker — NUC VM and Pi —
contributes `/var/lib/longhorn` on its EPHEMERAL partition, volumes have
three replicas on three physical hosts (`topology.kubernetes.io/zone`, set
by the machine config), and `longhorn` is the default StorageClass.
Rationale, the Talos prerequisites and the mixed-arch guards:
[`docs/design/longhorn.md`](../docs/design/longhorn.md).

Consequences:

- **Change Longhorn through git only** — `values.yaml` (watched ConfigMap)
  or the chart version in `helmrelease.yaml`. Before a bump, run the
  multi-arch image check in the design doc.
- Machine-config side (extensions, kubelet mount, zone labels) lives in
  `versions.env` + `ansible/roles/talos`; changes reach nodes via
  `make -C ansible apply-upgrade`.
- Pods on VMs get ~2,000 write IOPS at ~4 ms mean with all three
  replicas remote; pods on Pis ~900 write IOPS at ~8 ms — numbers in
  [`docs/design/longhorn.md`](../docs/design/longhorn.md).
- **The UI is an `Ingress` behind Traefik** (`longhorn.<domain>`, Authelia
  forward-auth — the UI has no authentication of its own and can delete
  volumes). So
  `ks.yaml` gained `dependsOn: cluster-secrets` for `${DOMAIN}` — but
  deliberately *not* `dependsOn: traefik`: an `Ingress` with no controller is
  inert and starts routing when Traefik appears, whereas making storage wait
  on ingress would let a broken `traefik` reconcile block Longhorn's.
- **The CSI components and `longhorn-manager` carry resource requests so they
  are not BestEffort.** Talos's OOM controller kills the `besteffort` cgroup
  first, and the chart ships these with no resources — so memory pressure from
  any other pod on the node takes out that node's storage transport, aborting
  the filesystem on every Longhorn volume mounted there. Requests only: a
  memory limit would let the kernel kill storage when the node is busiest.
  Changing them restarts the CSI components, which briefly pauses
  attach/detach. See [`docs/design/longhorn.md`](../docs/design/longhorn.md).
- **`longhorn-jobs/` is a separate layer** (`dependsOn: longhorn`) holding the
  weekly `filesystem-trim` RecurringJob. The `RecurringJob` CRD ships inside
  the chart, so a CR of that kind cannot be in the same apply pass — the same
  reason `traefik-middlewares` is split from `traefik`. Without the job a
  volume's allocation only grows: Prometheus held 17.4 GiB for 5.3 GiB of
  data. `removeSnapshotsDuringFilesystemTrim` in `values.yaml` is what lets a
  trim get past the snapshot a rebuild leaves behind, and without it the job
  reclaims almost nothing.

```bash
flux --context homelab get ks longhorn
kubectl --context homelab -n longhorn-system get nodes.longhorn.io          # 15, all schedulable
kubectl --context homelab -n longhorn-system get engineimages               # Deployed
kubectl --context homelab -n longhorn-system get pods -o wide | grep -E 'longhorn-manager|csi-plugin|engine-image'
kubectl --context homelab -n longhorn-system get ingress                    # class traefik
kubectl --context homelab -n longhorn-system port-forward svc/longhorn-frontend 8080:80   # UI, DNS-free fallback
```

## Monitoring

`monitoring/` holds the backends: Prometheus (a remote-write receiver only —
nothing in its own scrape config), Loki (Monolithic, filesystem on a
Longhorn PVC) and a Grafana whose config is all from git, whose 1Gi Longhorn
volume holds annotations only, whose datasources have fixed UIDs
(`prometheus`, `loki`) and whose dashboards come from git. Rationale:
[`docs/design/observability.md`](../docs/design/observability.md).

Consequences:

- **Dashboards are JSON in `monitoring/app/dashboards/<Folder>/`**, one
  ConfigMap each (see the README there). Provisioned dashboards are
  read-only in the UI: Save As, iterate, Export, commit.
- **Change the stack through git only** — each chart's `values.yaml`
  (watched ConfigMap) or its `helmrelease.yaml` version. Multi-arch check
  before a bump, as for Longhorn.
- The three `values.yaml` files are substituted (`${DOMAIN}`), so no other
  `$` may appear in them — comments included. The dashboards and the Alloy
  configs are exempt via `kustomize.toolkit.fluxcd.io/substitute: disabled`.
- Grafana authenticates itself: its Ingress carries `default-headers` only.
  The admin password is `monitoring/app/secret-grafana-admin.sops.yaml`.
- Prometheus and Alloy have UIs but no route: `port-forward` below.

```bash
flux --context homelab get ks monitoring
kubectl --context homelab -n monitoring get hr,pods,pvc,ingress
kubectl --context homelab -n monitoring port-forward svc/prometheus-server 9090:80   # Prometheus UI
kubectl --context homelab -n monitoring logs deploy/grafana -c grafana-sc-dashboard --tail=20   # sidecar loads
```

## Alloy

`alloy/` is the collector: a node-local Alloy DaemonSet on all 20 nodes (own
kubelet + cAdvisor, node metrics via the built-in unix exporter, pod logs
from `/var/log/pods`), a one-replica `alloy-cluster` for every cluster-wide
scrape (preferring a Pi, falling back to a VM), and a one-replica
`alloy-events` for Kubernetes events. Namespace is PodSecurity
`privileged`: hostPath, hostPID, hostNetwork, root.

Consequences:

- **To have a pod scraped, annotate it**: `prometheus.io/scrape: "true"`
  and `prometheus.io/port: "<n>"` (required), `prometheus.io/path` and
  `prometheus.io/scheme` optional. `job` becomes its `app.kubernetes.io/name`.
  The same on a Service works too.
- **A target behind a NetworkPolicy must admit the `alloy-cluster` pod**
  (namespace `alloy`, `app.kubernetes.io/instance: alloy-cluster`) on its
  metrics port; `longhorn/app/networkpolicy-metrics.yaml` is the template.
- **Everything else is River**: per-node scrapes and logs in
  `alloy/app/config/config.alloy`, cluster-wide scrapes in
  `alloy/app/config/cluster.alloy`. Edit, PR, the reloader applies it
  without a restart.
- The DaemonSet listens on the node's `:12345` (hostNetwork); the debug UI
  is `port-forward` to any one pod, or to `deploy/alloy-cluster` for the
  cluster-wide targets.

```bash
flux --context homelab get ks alloy
kubectl --context homelab -n alloy get pods -o wide                       # 20 + 2; alloy-cluster on an arm64 node
kubectl --context homelab -n alloy port-forward deploy/alloy-cluster 12345:12345   # UI: cluster-wide targets, pipeline
kubectl --context homelab -n alloy logs ds/alloy --tail=50 | grep -iE 'error|failed'
kubectl --context homelab -n alloy logs deploy/alloy-cluster --tail=50 | grep -iE 'error|failed'
```

## Host monitoring

`host-monitoring/` is everything that knows about a host outside the cluster:
`pve-exporter` and `pihole-exporter` polling APIs, `blackbox-exporter`
probing the router and every UI port, `graphite-exporter` receiving TrueNAS's
collectd stream, and a third Alloy (`alloy-gateway`) that scrapes all four
and runs the syslog receiver. The Proxmox hosts push
their own node metrics and journald in from an Alloy installed by the
`ansible/roles/alloy` role — the write routes below sit idle until
`make -C ansible apply TAGS=alloy` runs. Rationale:
[`docs/design/host-monitoring.md`](../docs/design/host-monitoring.md).

Consequences:

- **The two write routes are paths, not UIs.** `monitoring/app/ingest/`
  exposes only `prometheus.<domain>/api/v1/write` and
  `loki.<domain>/loki/api/v1/push`, both behind the `ingest-auth` Middleware;
  every other path on those hostnames is a 404. One credential, `hosts`,
  serves both — the deliberate exception to the per-service rule under
  "Traefik", because both sinks are write-only.
- **`INGEST_LB_IP` is the LAN face.** The `graphite` (TCP 2003) and `syslog`
  (UDP/TCP 514) Services share that one pinned address through
  `lbipam.cilium.io/sharing-key: ingest`. It is what TrueNAS's Reporting and
  syslog settings and the router's remote-log setting point at, so moving it
  means revisiting two UIs by hand.
- **A new host to instrument: tag it `alloy` in NetBox, then
  `make -C ansible apply TAGS=alloy`.** Nothing in this directory changes.
- **A new probe: one line in `host-monitoring/app/targets/targets.json`** —
  address as a `${VAR}` from `cluster-secrets`, `group` (`pve` or `probe`),
  `module` for a probe, and `instance` as the host's name.
- Syslog reaches Alloy on 1514, so the pod needs neither root nor
  `NET_BIND_SERVICE`; the hand-written `syslog` Service does the 514 → 1514
  mapping and keeps Alloy's `:12345` UI off the LAN.

```bash
flux --context homelab get ks host-monitoring
kubectl --context homelab -n host-monitoring get pods,svc          # two LB Services, one address
kubectl --context homelab -n host-monitoring logs deploy/alloy-gateway --tail=50
```

## SearXNG

`searxng/` is a private metasearch instance on `searx.<domain>`, and the
cluster's first user-facing application: one stateless pod, a Valkey the
bot-detection limiter needs, and an `IngressRoute` with no auth middleware.
Rationale: [`docs/design/searxng.md`](../docs/design/searxng.md).

Consequences:

- **No basic auth, deliberately.** A prompt on every keyword query makes a
  search engine unusable from the URL bar and breaks the OpenSearch
  registration flow, so the LAN and the tailnet are the boundary. This is the
  documented exception to the per-service rule under "Traefik".
- **Most settings are environment variables, not the config files.** Upstream
  gives `SEARXNG_*` overrides for the base URL, the limiter and the Valkey
  URL; `general.open_metrics` is the one key with no override, which is the
  only reason `settings.yml` exists here.
- **`app/config/` is generated with a name hash, on purpose.** SearXNG reads
  both files once at startup, so without the hash an edit lands on disk and
  the running pod ignores it. Do not add `disableNameSuffixHash` here.
- **The metrics scrape is explicit, in `alloy/app/config/cluster.alloy`.**
  `/metrics` is behind basic auth, which the `prometheus.io/scrape` path
  cannot carry, so the pod carries no annotation — do not add one, it would
  only log 401s.
- **One credential, two consumers.** `SEARXNG_OPEN_METRICS` in
  `cluster-secrets` is substituted into the settings file and read at runtime
  by Alloy through `remote.kubernetes.secret`. Rotating it is one `sops set`,
  two reconciles and `kubectl -n searxng rollout restart deploy/searxng`.
  The restart is not optional: the ConfigMap's name hash comes from the
  unsubstituted `${SEARXNG_OPEN_METRICS}`, so a new value never rolls the
  pod, and SearXNG reads its settings only at startup. Until it restarts,
  Alloy's scrape gets 401.
- **Nothing to add for DNS or TLS.** Bind9's wildcard resolves the name
  and `TLSStore/default` serves the certificate.

```bash
flux --context homelab get ks searxng
kubectl --context homelab -n searxng get pods,svc
kubectl --context homelab -n searxng exec deploy/valkey -- valkey-cli keys '*'   # limiter is live
```

## Media

`media/` is the shared namespace for everything that reads or writes the media
library: one read-write `PersistentVolume` over the export on `voyager`, one
claim, and every application deploying into it. Today it holds that volume,
Jellyfin on `jellyfin.<domain>`, Navidrome on `navidrome.<domain>`, Prowlarr, Sonarr, Radarr, Lidarr, Bazarr,
Seerr, Houndarr, SABnzbd and Recyclarr — the torrent client lives next door in
`media-downloads/`, reaching the internet through that namespace's VPN
egress. Seven have a metrics exporter —
everything but Seerr and Houndarr, which expose no Prometheus endpoint, and Recyclarr,
which exports its own — and FlareSolverr and Navidrome serve their own on
ports 8192 and 4533. Navidrome reads its own volume, `music`, not the library. Rationale:
[`docs/design/media-foundation.md`](../docs/design/media-foundation.md) for
the shared namespace and storage, with one document per application —
[`docs/design/jellyfin.md`](../docs/design/jellyfin.md),
[`docs/design/navidrome.md`](../docs/design/navidrome.md),
[`docs/design/arr-core.md`](../docs/design/arr-core.md),
[`docs/design/bazarr.md`](../docs/design/bazarr.md),
[`docs/design/seerr.md`](../docs/design/seerr.md),
[`docs/design/houndarr.md`](../docs/design/houndarr.md),
[`docs/design/sabnzbd.md`](../docs/design/sabnzbd.md),
[`docs/design/media-egress.md`](../docs/design/media-egress.md),
[`docs/design/recyclarr.md`](../docs/design/recyclarr.md) and
[`docs/design/arr-metrics.md`](../docs/design/arr-metrics.md).

Consequences:

- **One volume for the whole namespace, not one per application.** An \*arr
  import is a hardlink from the downloads tree into the library, and the
  linking process needs both trees under a single mount. A volume per
  application turns every import into a copy.
- **`hard`, not `soft`, because this mount is read-write.** A `soft` timeout on
  a write that later lands on the server is silent corruption. Talos has no
  host shell, so the cost is a node reboot if a mount wedges; `timeo=600,retrans=2`
  is what absorbs a short NAS outage.
- **Mount options must stay byte-identical to every other mount of this
  export.** Several are superblock properties, shared per client, server and
  export, so mismatched options mean the first pod on a node sets the policy.
- **NFSv4.1 is pinned, and the export must offer it.** Talos runs no `rpcbind`
  and no `rpc.statd`, so NFSv3 locking is unavailable. TrueNAS defaults to v3.
- **`storageClassName: ""` is not the same as omitting it.** Omitted means "use
  the default", which would hand the library volume to Longhorn and provision
  an empty one. Both the volume and its claim set it explicitly.
- **NFS ignores `fsGroup`, and the export maps writes to the tree's owner.**
  Reads come from the export's own permission bits; writes do not, because
  Mapall is configured — a pod writing as UID 1000 produces a file owned by
  `4294967294` mode `775`. See "Traps" in the design doc before reasoning about
  permissions here.
- **PodSecurity `baseline` is stated explicitly.** The LinuxServer.io \*arr
  images start as root and drop to `PUID`/`PGID`, which `restricted` forbids.
  The torrent client needs more than `baseline` and therefore gets its own
  namespace rather than relaxing this one.
- **One replica, `Recreate`, for every application here.** ReadWriteOnce plus
  SQLite: a rolling update deadlocks on the config volume and two pods corrupt
  the database.
- **Jellyfin carries no basic auth.** It has its own login, and a browser
  prompt breaks every native client. This is the second documented exception to
  the per-service rule under "Traefik".
- **The Jellyfin pod carries no metrics annotation; the exporter does.**
  Jellyfin serves no Prometheus endpoint, so annotating it would only log 404s —
  Traefik's per-service metrics cover its request rates. Playback and transcode data come from
  `jellyfin-exporter`, which polls the REST API and is scraped normally.
- **The exporter's useful collectors are off by default.** Only `media`,
  `playing`, `system` and `users` run unless enabled; `transcoding` carries the
  stream detail. `jellyfin_up` vanishes rather than reading zero when the API
  token is wrong, so health is keyed on `jellyfin_scrape_collector_success`.
- **One `exportarr` per application, and `up` is its health signal.** One
  exportarr process gathers one application, hence six more Deployments. In v2 a
  failing collector sends an invalid metric, which makes `/metrics` return HTTP
  500 and the target go `up == 0`; `<app>_collector_error` is only a descriptor
  and is never exported, so alerting on it alerts on nothing.
- **Two API-key secrets, pointing opposite ways.** `arr-apikeys` holds keys git
  *sets* on the four \*arr through the environment. Bazarr and SABnzbd accept no
  such override and mint their own, so `exporter-apikeys` holds keys *read back*
  from them — editing one there re-keys nothing, it only breaks the exporter.
  Being copies, they go stale if either key is regenerated in the UI, and the
  only symptom is that exporter reading `up == 0`.
- **Bazarr's exporter will outgrow the 10s annotation-path scrape timeout.** Its
  collector walks every series' subtitles. A large library reads as `up == 0`
  with a healthy exporter and an empty log; the fix is an explicit Alloy job
  with a longer timeout, as `searxng` and `home-assistant` have.
- **Nothing to add for DNS or TLS.** Bind9's wildcard resolves the name and
  `TLSStore/default` serves the certificate.
- **Pruning this layer deletes the Longhorn config claims in it** (reclaim
  policy `Delete`), taking Jellyfin's users and watch history with them.
  `media-library` is `Retain`, so the library itself survives.
- **One file per application, not per kind.** `jellyfin.yaml` bundles the
  Deployment, Service and IngressRoute together, unlike sibling layers that
  split by kind — deliberate, since `media` is a multi-application namespace
  and splitting eight applications by kind would produce roughly two dozen
  files.

```bash
flux --context homelab get ks media
kubectl --context homelab -n media get pods,pvc,svc
kubectl --context homelab get pv media-library                  # Bound, Retain
kubectl --context homelab -n media exec deploy/jellyfin -- ls /media
```

## Media egress

`media-egress/` (`dependsOn: cilium, media-downloads`) is cluster-scoped
`CiliumClusterwideNetworkPolicy` resources gating the label
`egress.homelab/via: media-egress` — the whole enrolment step for any pod, in any
namespace, that needs the SOCKS5 proxy the `media-egress` Deployment exposes on
`:1055` (`media-egress-socks5.media-downloads.svc.cluster.local`). Its own
layer because its CRs are cluster-scoped, the same reason
`cert-manager-issuers` sets no namespace. Prowlarr (`media/`) is the first
consumer outside `media-downloads` itself. Rationale, and why the label
enforces reachability without configuring an app's own proxy setting:
[`docs/design/media-egress.md`](../docs/design/media-egress.md), "Egress
by label".

Consequences:

- **`media-egress-clients` puts a labelled pod into default-deny egress**,
  admitting only DNS, the `media` namespace, and the SOCKS5 endpoint — so a
  labelled pod that never picked up its own proxy setting fails to reach the
  internet directly rather than leaking through it. The third rule admits the
  whole `media` namespace, not just the proxy, so a workload elsewhere in it
  with its own WAN egress is a bypass this policy does not close.
- **`media-egress-socks5-restrict` protects the listener, which takes no
  credentials.** It denies port-1055 ingress from anything not carrying the
  label, and denies no entity, because the kubelet's probes come from one.
  `enableDefaultDeny: {ingress: false}` on it is load-bearing: without that
  override Cilium's own default would put the `media-egress` pod itself into
  default-deny ingress and break the kubelet's probes and Alloy's `:9002`
  scrape.
- **qBittorrent and Prowlarr get the same guarantee, and it is Cilium's, not
  the kill switch's.** The nftables kill switch protects only the `media-egress`
  pod's own network namespace — nothing else runs there. A labelled pod
  reaches the SOCKS5 endpoint because tailscaled forwards it into the tunnel,
  and this policy's default-deny egress is what stops it reaching anything
  else, kernel-enforced the same way the kill switch is, just by a different
  mechanism.
- **SABnzbd is deliberately unlabelled.** Usenet needs no VPN.

```bash
flux --context homelab get ks media-egress
kubectl --context homelab get ciliumclusterwidenetworkpolicies
kubectl --context homelab -A get pods -l egress.homelab/via=media-egress
```

## Glance

`glance/` is the browser start page on `home.<domain>`: one stateless pod whose
entire configuration is `app/config/glance.yml`, listing every service with a
reachability dot, behind Authelia through the `forward-auth` middleware. Rationale:
[`docs/design/glance.md`](../docs/design/glance.md).

Consequences:

- **Tiles are static YAML in git.** Kubernetes service discovery was rejected:
  it wants a ClusterRole over several namespaces and scatters each tile's
  metadata into the layer that owns it. A new service does not appear until it
  is added here, which is the intended trade at a dozen tiles.
- **Every tile carries two URLs.** `url` is followed by the browser and is
  public; `check-url` is fetched by the pod and must be an in-cluster name,
  because CoreDNS forwards to the nodes' own resolvers and those are public
  ones that know nothing of the LAN wildcard. Nothing is handed over DHCP:
  the resolvers are set explicitly in the machine config
  (`docs/design/dns-chain.md`). `talosctl get resolverstatus` is the check.
  **A red tile is a wrong `check-url` until proven otherwise.**
- **The off-cluster probes reuse `lan-services`.** Its headless Services
  already resolve to the real LAN addresses, so no `${*_IP}` is copied in and
  `${DOMAIN}` is the only variable this layer needs.
- **`${DOMAIN}` and `${NETBOX_URL}` are the only `$` allowed in
  `app/config/glance.yml`, comments included.** Glance does its own `${VAR}`
  expansion with the same sigil and Flux runs first, so any other variable is
  silently blanked. A generator input is embedded verbatim, which is why
  comments count.
- **`app/config/` is generated with a name hash, on purpose.** Glance reads the
  file once at startup. Do not add `disableNameSuffixHash` here.
- **No `timezones:` on the clock.** Glance resolves named zones at startup and
  the image ships no tzdata, so one entry crash-loops the pod.
- **Behind Authelia forward-auth**, with no basic-auth Middleware or Secret
  of its own (`docs/design/authelia.md`). A device on neither the LAN nor the
  tailnet cannot log in, so the page opens there only. SearXNG is the exception to
  putting auth in front.
- **Nothing to add for DNS or TLS.** Bind9's wildcard resolves the name and
  `TLSStore/default` serves the certificate — and `home.` must NOT be added to
  `dns_passthrough_names`, which would break it.
- **No metrics endpoint, and no annotation.** Glance exposes none, so the
  dashboard (`monitoring/app/dashboards/Services/glance.json`) is built from
  Traefik, cAdvisor and kube-state-metrics. Traefik series match on the
  `service` label's `glance-glance-` prefix.

```bash
flux --context homelab get ks glance
kubectl --context homelab -n glance get pods,svc,cm
kubectl --context homelab -n glance get cm -o name | grep glance-config   # hashed name changes on every config edit
kubectl --context homelab -n glance exec deploy/glance -- \
  wget -qS -O /dev/null http://grafana.monitoring.svc/api/health 2>&1 | head -1
```

## Home Assistant

`home-assistant/` is the home automation server on `homeassistant.<domain>`:
one replica, `Recreate`, on `hostNetwork` in a PodSecurity `privileged`
namespace, because mDNS and SSDP multicast do not traverse a Service and
the container install supports no other network mode. Rationale:
[`docs/design/home-assistant.md`](../docs/design/home-assistant.md).

Consequences:

- **`hostNetwork`, not a pinned address, is what makes discovery work.** A
  `${HOME_ASSISTANT_LB_IP}` LoadBalancer from the `cilium-lb` pool still
  fronts it with `externalTrafficPolicy: Cluster`, giving it an address that
  survives the pod moving — but that address is unicast and mDNS/SSDP are
  not, so it fixes every inbound connection except discovery itself.
- **No basic auth.** Home Assistant has its own login, and a prompt in front
  breaks the companion app, webhooks and push. This is the third documented
  exception to the per-service rule under "Traefik", after SearXNG and
  Jellyfin.
- **Two replicas are impossible, not merely unwise.** The entity/device
  registries and the recorder database are both single-writer, and two live
  instances collide on the same mDNS name regardless.
- **`/config` is a Longhorn claim; `configuration.yaml` alone is git-owned.**
  It mounts read-only over the claim via `subPath`, with an init container
  seeding `automations.yaml`, `scripts.yaml` and `scenes.yaml` — supplying a
  config file stops Home Assistant writing its own defaults, and a missing
  `!include` target is a hard startup failure.
- **`configuration.yaml` holds only `default_config:` and the includes.** An
  `http:` block is migrated into `.storage` once and ignored forever after, and
  a `homeassistant:` block locks ALL core config to YAML on any one of its
  twelve keys — which greys out the location picker with "You cannot change
  these settings in the UI". Both blocks are therefore absent by design.
- **Metrics are an explicit scrape, like SearXNG's.** `prometheus:` in
  `configuration.yaml` serves `/api/prometheus` behind a bearer token, which
  the `prometheus.io/scrape` annotation path cannot carry — so the pod carries
  no annotation, and `alloy/app/config/cluster.alloy` reads
  `HOME_ASSISTANT_TOKEN` at runtime.
- **Trusted proxies, location and the URLs are set in the UI, and a rebuild
  that wipes the volume means setting them again.** Until trusted proxies are
  set, every request through the ingress returns HTTP 400 while the pinned
  address still serves — onboard on the pinned address, then Settings → System
  → Network, and confirm within five minutes or it reverts. Check the URLs
  afterwards under General: onboarding guesses them from the address you
  arrived on, and `internal_url` ends up in Home Assistant's mDNS records.
- **The whole layer is substituted.** `${DOMAIN}` and `${HOME_ASSISTANT_LB_IP}`
  are the only `$` permitted anywhere in it, comments included; the init
  container's shell script carries none at all, the same trap as Glance's
  comments.
- **The runtime keeps its default capability set.** `drop: [ALL]` breaks
  first boot: `s6-overlay` needs `CHOWN`/`SETUID`/`SETGID`/`DAC_OVERRIDE`
  during init, and the DHCP discovery integration needs `NET_RAW`.
- **Nothing to add for DNS or TLS.** Bind9's wildcard resolves the name
  and `TLSStore/default` serves the certificate.

```bash
flux --context homelab get ks home-assistant
kubectl --context homelab -n home-assistant get pods,pvc,svc
kubectl --context homelab -n home-assistant get svc home-assistant   # EXTERNAL-IP = the reserved address
```

## Orb agent

`orb-agent/` runs one Fleet-managed `netboxlabs/orb-agent` on the home LAN. The
NetBox Labs Console sends it a weekly Network discovery job, and NetBox
Assurance turns the findings into deviations against NetBox. Rationale:
[`docs/design/network-discovery.md`](../docs/design/network-discovery.md).

Consequences:

- **`hostNetwork` is load-bearing.** The scan must come from a real LAN
  address on the LAN segment; only then do ARP discovery and MAC addresses work.
- **The Console is the health check.** The agent's online status there is the
  only lasting signal: the pod can stay Running after a credential failure.
- **The job, its schedule and its targets live in the Console, not in git.**
  Change them there; this layer only keeps the agent running.
- **The Fleet client secret is shown once.** Rotating it means a new agent in
  the Console, then `sops kubernetes/clusters/homelab/orb-agent/app/secret.sops.yaml`.
- **Off switch: `replicas: 0` in git.** One replica: one agent for each Fleet
  client identity.
- **Never on skylab.** Skylab is a separate cluster, and it is not on the
  LAN.

```bash
flux --context homelab get ks orb-agent
kubectl --context homelab -n orb-agent get pods -o wide
kubectl --context homelab -n orb-agent logs deploy/orb-agent --tail=50
```

## LANCache

`lancache/` is the game download cache that the DNS chain's lancache-dns
containers send CDN hostnames to: one `lancachenet/monolithic` replica,
`Recreate`, on the pinned `${LANCACHE_LB_IP}`. Rationale and sizing:
[`docs/design/lancache.md`](../docs/design/lancache.md).

Consequences:

- **Ports 80 and 443, and only 80 caches.** 443 is the image's SNI
  passthrough for CDN hostnames that also serve HTTPS; without it those
  connections are refused.
- **Its own NFS dataset, not the media export.** `/mnt/Voyager/lancache`,
  500 GiB quota, Mapall `www-data`; `CACHE_DISK_SIZE` is 450g to stay under
  it. Logs are files on the same dataset (`logs/`), not stdout.
- **amd64 only.** Upstream publishes no other architecture.
- **No route, no auth.** Clients reach the pinned address directly because
  lancache-dns sends them there; nothing goes through Traefik.
- **Merge only once `LANCACHE_LB_IP` is in `cluster-secrets`.** An undefined
  key substitutes empty, and Cilium hands out a dynamic address lancache-dns
  does not know.

```bash
flux --context homelab get ks lancache
kubectl --context homelab -n lancache get pods,pvc,svc
kubectl --context homelab -n lancache get svc lancache   # EXTERNAL-IP = the reserved address
```

## nebula-sync

`nebula-sync/` keeps the DNS chain's Pi-hole pair filtering alike: an hourly
`CronJob` that copies the gravity tables (groups, adlists, domain lists,
clients and their group links) from pihole-01 to pihole-02 through the
Pi-hole API, then runs gravity on pihole-02. pihole-01 is written by
`opentofu/resources/pihole-config/` and by hand in its UI. Rationale:
[`docs/design/dns-chain.md`](../docs/design/dns-chain.md), "Lists and their
sync".

- **One way, gravity only.** `FULL_SYNC=false` and no `SYNC_CONFIG_*`, so the
  `dns` Ansible role stays the only writer of each instance's config.
- **Instance names, never the VIP.** `PRIMARY` and `REPLICAS` are the
  `lan-services` names `pihole-01` and `pihole-02`; the VIP can move to
  pihole-02.
- **Not substituted.** `PRIMARY` and `REPLICAS` append `$(PIHOLE_PASSWORD)`,
  which the kubelet expands from the Secret, so the layer has no `postBuild`.
  nebula-sync splits `REPLICAS` on commas and each entry on its first `|`,
  so the password must contain neither.
- **Egress is cluster DNS and the two instances on 443 only**, through
  `toServices` on the selectorless `lan-services` Services, plus Uptime
  Kuma on 3001 for the `push` container's heartbeat after a successful run.
- **An empty pihole-01 empties pihole-02.** Before rebuilding pihole-01,
  commit `spec.suspend: true` on the CronJob (Flux reverts a live suspend);
  the runbook is in `ansible/roles/dns/README.md`, "Rebuilding pihole-01".

```bash
flux --context homelab get ks nebula-sync
kubectl --context homelab -n nebula-sync create job --from=cronjob/nebula-sync nebula-sync-manual
kubectl --context homelab -n nebula-sync logs job/nebula-sync-manual -c nebula-sync
```

## Cluster secrets

`cluster-secrets/` is one SOPS-encrypted `Secret` in `flux-system` holding
`DOMAIN`, `TRAEFIK_LB_IP` and `ACME_EMAIL` (see "Inputs").

Its address keys are a copy of NetBox, because Flux cannot query NetBox at
reconcile time. `cluster-secrets/netbox.json` maps each key to a NetBox
object: a device or VM (its primary IPv4), a tagged IP, the prefix tagged
`lan`, or every Talos host at the site as a list of `/32`s.

- `make generate-secrets` writes the keys that differ from NetBox. Commit
  the result. Keys the mapping does not name (`DOMAIN`, passwords,
  `OPERATOR_IP`) are never touched.
- `make lint` fails while a mapped key differs, and names the key, never
  the value. It needs `NETBOX_API`, `NETBOX_TOKEN` and the age key, so CI's
  `lint-offline` does not run it.
- To re-address a host: change NetBox, run `make generate-secrets`, commit.
  To add an address key: add it to `netbox.json`, then generate.

Layers that need the Secret add:

```yaml
dependsOn:
  - name: cluster-secrets
postBuild:
  substituteFrom:
    - kind: Secret
      name: cluster-secrets
```

kustomize-controller substitutes `${DOMAIN}` and friends into the built
manifests *after* SOPS decryption. The Secret lives in `flux-system` because
`substituteFrom` resolves Secrets in the **consuming** Kustomization's
namespace, not in the namespace being written to; `wait: true` on the layer
is what makes a consumer's `dependsOn` mean "the keys are there".
Consumers: `cert-manager-issuers`, `traefik`, `longhorn`, `lan-services`,
`monitoring`, `host-monitoring`, `searxng`, `media`, `glance`,
`home-assistant`, `lancache`.

This is why the domain and the LB address are not simply SOPS-encrypted:
`TRAEFIK_LB_IP` has to reach Traefik's Helm values, which are a
`configMapGenerator` input that kustomize reads during the build, before
decryption is in scope. Substitution reaches both, and it keeps every future
app's ingress reviewable in a diff.

Three hazards come with it — an **undefined** variable resolves to the empty
string rather than passing through literally (so a typo'd key yields
`longhorn.` and a Ready Kustomization; assert on the rendered *value*, never
on the absence of `${`), envsubst destroys a classic `$apr1$` htpasswd hash
(hashes must be bcrypt), and comments inside a `configMapGenerator` input are
substituted too (unlike comments in an ordinary manifest, which kustomize
strips). A `substituteFrom` naming a Secret that does not exist is the one
case that errors loudly. Full reasoning:
[`docs/design/ingress-tls.md`](../docs/design/ingress-tls.md).

```bash
kubectl --context homelab -n flux-system get secret cluster-secrets \
  -o go-template='{{range $k,$v := .data}}{{$k}}{{"\n"}}{{end}}'   # keys only, never values
kubectl --context homelab -n longhorn-system get ingress \
  -o jsonpath='{.items[*].spec.rules[*].host}'    # longhorn.<domain>, not "longhorn."
```

## cert-manager

Two layers, not one. `cert-manager/` is the jetstack chart and its CRDs
(`crds.enabled: true` — the chart installs none otherwise), `wait: true`.
`cert-manager-issuers/` is the `letsencrypt-staging` /
`letsencrypt-production` `ClusterIssuer`s plus the zone-scoped Cloudflare API
token. Split because a `ClusterIssuer` cannot be applied until its CRD is
Established, and `wait: true` on the chart layer is what guarantees that —
the same reason `cilium` and `cilium-lb` are split.

Two things about this pair are load-bearing:

- **`dns01RecursiveNameserversOnly: true`** with public resolvers in
  `cert-manager/app/values.yaml`. Bind9 is authoritative for the
  whole wildcarded domain and returns NODATA for `TXT` rather than
  forwarding, so a DNS-01 self-check through cluster DNS would never see the
  record cert-manager just wrote at Cloudflare. Symptom without it: a
  `Challenge` stuck at `Waiting for DNS-01 challenge propagation`,
  indefinitely, with nothing wrong at Cloudflare.
- **`cert-manager-issuers/app/kustomization.yaml` sets no top-level
  `namespace:`.** kustomize's namespace transformer stamps
  `metadata.namespace` onto cluster-scoped CRs it does not recognise, and a
  CRD-defined `ClusterIssuer` is one (`Namespace` is exempt, which is why the
  sibling layers can set it). `secret.sops.yaml` carries its own namespace
  instead. Any future cluster-scoped CR needs the same care — check the
  `kubectl kustomize` output, not just the apply.

The wildcard `Certificate` is on **production**. It started on staging — Let's
Encrypt allows 5 duplicate certificates per week and a wildcard is easy to burn
through while debugging DNS-01 — and moved once that chain verified end to end.
Flipping back is the same one-line change to `traefik/app/certificate.yaml`.
Rationale, the CAA and token preflight, and the recovery path:
[`docs/design/ingress-tls.md`](../docs/design/ingress-tls.md).

```bash
kubectl --context homelab get clusterissuer
kubectl --context homelab get crd clusterissuers.cert-manager.io \
  -o jsonpath='{.status.conditions[?(@.type=="Established")].status}'
kubectl --context homelab -n cert-manager get deploy cert-manager \
  -o jsonpath='{.spec.template.spec.containers[0].args}' | tr ',' '\n' | grep dns01
```

## Traefik

`traefik/` is the cluster's ingress: the chart on a pinned LoadBalancer
address from the `cilium-lb` pool (`lbipam.cilium.io/ips`), `web` redirecting
permanently to `websecure`, and `TLSStore/default` serving the `wildcard-tls`
certificate. Two replicas spread over `topology.kubernetes.io/zone` (the
physical-host label, `ScheduleAnyway`). Rationale and the request path hop by
hop: [`docs/design/ingress-tls.md`](../docs/design/ingress-tls.md).

**Adding a service needs one route object and nothing else.** No
`Certificate`, no `tls.secretName`, no DNS record — Bind9 wildcards the
whole domain at Traefik's address, and the default TLSStore supplies the
certificate:

- Hand-written route → an `IngressRoute` with a `Host` rule on `websecure`
  and `tls: {}`.
- An upstream chart that only emits `Ingress` (Longhorn) → set
  `ingressClassName: traefik` plus the
  `traefik.ingress.kubernetes.io/router.entrypoints: websecure` and
  `router.tls: "true"` annotations. Both providers are on.
- Anything without authentication of its own → attach the `forward-auth`
  Middleware (Authelia on skylab; steps in
  [`docs/design/authelia.md`](../docs/design/authelia.md), "Adding a
  forward-auth service"), or, where Authelia cannot front it, **its own**
  basic-auth `Middleware` and `Secret` (never reuse another service's); no
  service in this tree takes that path. Attach
  `traefik-default-headers@kubernetescrd` for HSTS either way. The
  `Middleware`s live in the `traefik` namespace and serve every namespace. An
  `Ingress` annotation naming that qualified form resolves through the
  `kubernetesIngress` provider with nothing else enabled; a Traefik CR in
  another namespace referencing them by name + namespace needs
  `providers.kubernetesCRD.allowCrossNamespace: true`, which is set.
- The hostname comes from `${DOMAIN}`, so the layer needs
  `dependsOn: cluster-secrets` and `postBuild.substituteFrom` (see "Cluster
  secrets"). htpasswd lines must be **bcrypt** (`htpasswd -nB`).

`stsPreload` is deliberately absent from `default-headers`: `preload` asserts
a host wants to be on the public HSTS preload list, and these names are
LAN-only. The dashboard is `ingressRoute.dashboard` in the values, on
`websecure` with a `Host` rule and both middlewares, rather than a
hand-written route.

The `Middleware`s are **a layer of their own**, `traefik-middlewares/`
(`dependsOn: traefik`). `middlewares.traefik.io` ships inside the chart's
`crds/` directory, so a `Middleware` cannot be in the same pass that installs
the chart: kustomize-controller would fail it with `no matches for kind
"Middleware"` and `wait: true` would hold `traefik` red — the same reason
`cert-manager` and `cert-manager-issuers` are split. The consequence is
honest and transient: for the one reconcile between Traefik going Ready and
that layer applying, the dashboard route and Longhorn's `Ingress` name
middlewares that do not exist and Traefik refuses those routers. It heals
itself. Neither layer holds a `Secret`, so neither has a `decryption` block.
The middleware layer substitutes `cluster-secrets` for the `forward-auth` Middleware's Authelia
address, `https://auth.${DOMAIN}`, which home Traefik reaches through the
`tailscale` layer's `auth-client` device by `hostAliases`.

```bash
flux --context homelab get ks traefik
flux --context homelab get ks traefik-middlewares
kubectl --context homelab -n traefik get svc traefik -o wide      # EXTERNAL-IP = the reserved address
kubectl --context homelab -n traefik get certificate wildcard-tls
kubectl --context homelab -n traefik get certificate wildcard-tls \
  -o jsonpath='{.spec.dnsNames}'    # the domain and *.<domain> — an empty entry or a bare "*." means substitution missed
kubectl --context homelab get ingressroutes,middlewares,tlsstores -A
```

An `EXTERNAL-IP` stuck at `<pending>` is an LB-IPAM problem, not a Traefik
one — `kubectl -n traefik describe svc traefik` names the reason. This is the
cluster's first `LoadBalancer` Service, so it is also the first live exercise
of Cilium LB-IPAM and L2 announcement.

LAN DNS is not in this directory: the wildcard and its passthrough
exceptions are Bind9's zone, rendered by the `dns` Ansible role from
`dns_passthrough_names`. A name that is hosted publicly but missing from
the passthrough list fails confusingly — valid certificate, Traefik 404. See
`ansible/roles/dns/README.md`, "Adding a passthrough", and the design doc.

## LAN services

`lan-services/` fronts seven hosts that run no pods — the four Proxmox nodes
(`rumba`, `tango`, `salsa`, `samba`), TrueNAS (`voyager`), Pi-hole, and the
router — with Traefik, so each gets the wildcard certificate instead of its
own self-signed one (the router: instead of no TLS at all). Traefik cannot
route to a bare IP, so each backend is a headless `Service` paired with a
hand-maintained `EndpointSlice` naming its one real address, plus an
`IngressRoute`. It `dependsOn` **`traefik-middlewares` as well as
`traefik`**: every route here but the router's names the `default-headers`
Middleware, and Traefik refuses a router whose middleware is missing. The
dashboard route and Longhorn's `Ingress` do eat that transient, but neither
can avoid it — the dashboard route is rendered by the chart inside the
`traefik` layer, and pointing `longhorn` at ingress would let a broken
`traefik` block storage.
This layer is nothing but routing, so waiting one reconcile beats 404s on
seven hostnames. Also `dependsOn: cluster-secrets`, for `${DOMAIN}` and the
address variables.

`pihole-pair.yaml` adds the Pi-hole pair's two instances, `pihole-01` and
`pihole-02`, as a headless `Service` and `EndpointSlice` each: in-cluster
names, for `nebula-sync`, that reach one instance each rather than whichever
holds the VIP. A third, `pihole-vip`, names the VIP and carries the
`pihole.${DOMAIN}` route, so the admin UI is the instance holding the VIP.
Their addresses are `${PIHOLE_01_IP}`, `${PIHOLE_02_IP}` and `${PIHOLE_VIP}`:
an undefined key substitutes empty, the `EndpointSlice` fails validation, and
the whole layer stops applying.

Six of the seven backends serve a self-signed certificate: their routes use
the shared `ServersTransport` `lan-insecure` via
`serversTransport: traefik-lan-insecure@kubernetescrd`. The router speaks plain HTTP with no TLS
at all, so its route sets neither `scheme` nor `serversTransport`. None of
the seven carry basic auth — each already authenticates on its own. Full
reasoning: [`docs/design/ingress-tls.md`](../docs/design/ingress-tls.md).

```bash
flux --context homelab get ks lan-services
kubectl --context homelab -n lan-services get ingressroutes
kubectl --context homelab -n lan-services get endpointslices \
  -o custom-columns=NAME:.metadata.name,ADDR:.endpoints[*].addresses
```

## Adding workloads

1. Create a directory under `kubernetes/` holding a Flux `Kustomization` CR
   (namespace `flux-system`, `sourceRef` `GitRepository/flux-system`,
   `path` pointing at the manifests, `prune: true`, `dependsOn` any layer it
   needs first, `decryption` block if it carries `*.sops.yaml`). LAN values
   that are not secrets but must stay out of the public repo go the
   `cilium-lb/` way: SOPS-encrypt the resource's `spec`. A hostname, or any
   value that has to land in a `configMapGenerator` input, goes the
   `cluster-secrets` way instead: `${VAR}` plus `postBuild.substituteFrom`
   (see "Cluster secrets").
2. List the directory in `kubernetes/clusters/homelab/kustomization.yaml`.
3. `make -C kubernetes lint`, PR, merge. Flux picks it up within the
   `GitRepository` interval (1 m) and reconciles it.
4. Metrics: annotate the pod with `prometheus.io/scrape: "true"` and
   `prometheus.io/port`. Dashboard: a JSON file under
   `monitoring/app/dashboards/<Folder>/` plus a generator entry in its
   `kustomization.yaml` (see the README there).

Nothing speculative is pre-created: no `infrastructure/` / `apps/` split, no
notification or image-automation wiring. Add those when a consumer exists.

## Secrets

Kubernetes `Secret`s live next to their workload as `*.sops.yaml`. The
repo-root `.sops.yaml` rule for `kubernetes/` encrypts only `data`,
`stringData` and `spec` (the last for non-Secret resources whose values are
LAN addresses, see "Cilium LB"), so kustomize can still read
`apiVersion`/`kind`/`metadata`.
Decryption happens in-cluster: the Kustomization's `decryption.secretRef`
points at `sops-age`, the same Age key the operator uses locally.

```bash
sops kubernetes/clusters/homelab/<layer>/<name>.sops.yaml   # create / edit; never hand-edit
```

The repo is public: Secret names, namespaces and keys are visible, only the
values are protected. Choose names accordingly.

Always edit via `sops`. kustomize-controller does not verify the SOPS MAC by
default, so a hand-edited plaintext field would still deploy — but local
`sops -d` and `sops updatekeys` break on it.

**The repo-root `make lint-sops` fails on any file a `.sops.yaml` rule covers
that has no SOPS metadata or no encrypted value**, naming each one, and
`make -C kubernetes lint` runs it. CI runs it on every pull request. Nothing in the cluster
catches a missed `sops` pass: the decryptor skips a resource with no SOPS
metadata, so a wholly plaintext Secret applies cleanly and its layer reports
Ready, having published the values. This repo's history cannot be revoked,
so these offline checks are the last line of defence rather than a style
rule. CI runs on the pull request, after the push: a plaintext file on a
pushed branch is already public, so run `make lint-sops` before `git push`.

## Upgrading

Bump `FLUX_VERSION` in `versions.env` (the only place it lives), then:

```bash
sudo ./install.sh              # refreshes the flux CLI on the operator
make -C kubernetes generate    # flux install --export --version=$FLUX_VERSION
make -C kubernetes lint        # header now matches
```

PR every tree's regenerated `gotk-components.yaml`; Flux upgrades itself when the
merge lands on `main`. `make -C kubernetes` afterwards is still a no-op.

## Footguns

- **Never `kubectl delete kustomization flux-system`.** With `prune: true`
  its finalizer garbage-collects Flux's own CRDs and controllers — and every
  Kustomization/HelmRelease they own. Removing `flux-system` from
  `kubernetes/clusters/homelab/kustomization.yaml` on `main` has the same effect. To take Flux
  off the cluster deliberately, use `flux uninstall` (deletes the components,
  strips finalizers, removes CRDs and the namespace; workloads stay). Setting
  `spec.deletionPolicy: Orphan` on the `flux-system` Kustomization would
  guard against the accidental delete — not added by default.
- **Pruning `cilium/` removes the CNI.** Dropping it from the root
  `kustomization.yaml` on `main`, deleting the `cilium` Kustomization, or
  removing the HelmRelease uninstalls Cilium: every pod loses networking,
  Flux's controllers included, so Flux cannot fix it from git. Recovery is
  the seed path — `make -C ansible apply-talos TAGS=cni,health` — then
  restart the pods that were running. Same class as the `flux-system`
  footgun above.
- **Hand edits to the `GitRepository` / `Kustomization` are reverted** within
  a minute by self-management. `flux suspend kustomization
  flux-system` sticks: a suspended Kustomization never reconciles, so nothing
  re-applies the git version over it.
- **`sops-age` is not in git.** It is created by the Makefile from the
  operator's key; a fresh cluster needs `make -C kubernetes` (or the `secret`
  target) before any encrypted Secret can reconcile.
- **Pruning longhorn/ uninstalls Longhorn and every volume on it.** Longhorn's
  deleting-confirmation-flag refuses the uninstall until set — leave it
  unset. Same class as the cilium/ footgun.
- **Pruning traefik/ takes every route in the cluster with it.** Nothing is
  reachable by name until it reconciles back. No data is lost, so it is
  recoverable from git — unlike `cilium/` or `longhorn/` — but every service
  goes dark at once. Deleting the `cluster-secrets` Secret is quieter and
  nastier: the consuming layers fail substitution and stop reconciling, so
  already-applied routes keep serving while nothing in git can reach the
  cluster any more.
- **A `$` in `monitoring/app/*/values.yaml`** other than `${DOMAIN}` is
  substituted away, comments included. Dashboard JSON and River belong in
  `dashboards/` and `alloy/app/config/`, which are exempt.
- **Pruning `alloy/` stops all collection; pruning `monitoring/` deletes
  Prometheus's PVC** (Longhorn's reclaim policy is `Delete`); Loki's
  `storage-loki-0` claim is a StatefulSet template and survives an uninstall.
- **Addresses in `host-monitoring/` are only ever `${VAR}` from
  `cluster-secrets`.** `app/targets/targets.json` is where the list of them
  lives — the only generator input carrying any — and `pihole-exporter.yaml`
  and the two LoadBalancer Services take one each the same way. The other
  three generator inputs (blackbox config, graphite mapping, gateway values)
  are substituted too, so no stray `$` belongs in them.
- **The gateway's River must stay in `host-monitoring/app/config/`**, the
  nested kustomization with `substitute: disabled`. Defence in depth: the
  file holds no `$` today, but moved up a level, a future relabel rule using
  a capture group would have its `$1` replaced with the empty string. Its
  targets ConfigMap mounts at `/etc/alloy-targets`, not under `/etc/alloy` —
  the chart owns that path read-only and a nested mount fails.
- **A new probe's `module` must exist in `blackbox/blackbox.yml`**, or the
  scrape returns 400 with no other signal.
- **Pruning `media/` deletes the Longhorn config claims in it** (Longhorn
  reclaims with `Delete`), taking Jellyfin's users and watch history. The
  library volume is `Retain` and holds no data of its own, so the library on
  `voyager` survives any mistake made here.
- **Pruning `media-egress/` is the quietest footgun here.** It removes its
  `CiliumClusterwideNetworkPolicy` objects: the SOCKS5 proxy becomes reachable
  by every pod in the cluster and qBittorrent's and Prowlarr's egress
  lockdown both disappear — and nothing breaks, so nothing signals it
  happened.
