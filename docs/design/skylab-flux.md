# Two Flux clusters in one repo

How this repo runs one Flux installation per cluster: the home cluster and
skylab, the first **public cluster**. The bootstrap design
(`docs/design/skylab-bootstrap.md`) ends at a healthy skylab with Cilium
seeded and hands over to `make -C kubernetes`; this design is what that
target reconciles. Security posture and day-2 upgrades are separate designs.

## Problem

The home Flux syncs `./kubernetes/clusters/homelab` with `prune: true`, and
that tree's `kustomization.yaml` lists every home layer. Skylab needs its own Flux from
the same public repo, its own Cilium values, its own substitution keys and a
decryption key, without either cluster ever reconciling the other's tree.

Three facts shape the design:

1. **Both clusters' sync objects are `flux-system/flux-system`.** Applying one
   cluster's `flux-system/` onto the other repoints that cluster's sync at the
   wrong tree, and the next reconcile prunes every layer it owned, Cilium
   included.
2. **Flux generates a root when `spec.path` has none.** The generator
   (`fluxcd/pkg`, `kustomize/kustomize_generator.go`, `scanManifests`) walks
   the path recursively, includes every file that parses as a manifest, and
   adds any subdirectory holding a `kustomization.yaml` as one resource
   without descending into it.
3. **Every `*.sops.yaml` is public ciphertext.** A cluster holding the
   operator key can decrypt the whole repo's history, which no rotation
   revokes.

## Design

### Layout

```
kubernetes/
  Makefile, README.md        # no kustomization.yaml, no manifests
  clusters/
    homelab/
      flux-system/           # gotk-components.yaml, gotk-sync.yaml
      kustomization.yaml     # lists every home layer's ks.yaml
      cilium/ ks.yaml app/
      ...                    # every home layer
    skylab/
      flux-system/
      kustomization.yaml
      cilium/ cilium-policies/ cluster-secrets/ cert-manager/
      cert-manager-issuers/ cloudflared/ joelst/ metachat/ forgejo/
```

Each cluster's `gotk-sync.yaml` syncs `./kubernetes/clusters/<cluster>`, and
every `ks.yaml` under it points at `./kubernetes/clusters/<cluster>/<layer>/app`.
The two trees are the same shape; a further public cluster is one more
directory.

### Skylab's layers

| Layer | Holds |
|---|---|
| `flux-system` | Controllers and sync objects |
| `cilium` | Its own copy: LB-IPAM and L2 announcements off, `operator.replicas: 1`, `nodePort.addresses` (`docs/design/skylab-security.md`), and `ipam.mode: kubernetes`, so pod addresses come from `talos_pod_subnet`, the source the Talos firewall's 6443 pod rule names |
| `cilium-policies` | The cluster-wide metadata-service deny (`docs/design/skylab-security.md`); every app layer depends on it |
| `cluster-secrets` | Skylab's substitution keys only (`METACHAT_ZONE`, `METACHAT_METRICS_TOKEN`, `DOMAIN`, `INGEST_TAILNET_IP`, the real hostnames) |
| `cert-manager` | The chart and its CRDs, for Forgejo's certificate alone |
| `cert-manager-issuers` | The DNS-01 `ClusterIssuer` and its Cloudflare token for the second zone (`docs/design/skylab-forgejo.md`) |
| `cloudflared` | `docs/design/skylab-ingress.md` |
| `joelst`, `metachat` | `docs/design/skylab-migration.md`; `metachat` holds `metachat-turn` |
| `forgejo` | Forgejo and its mirror reconciler |
| `alloy` | The push to the home Prometheus and Loki (`docs/design/skylab-monitoring.md`) |

Skylab's Traefik carries the tailnet path only (the tunnel terminates TLS
and cloudflared reaches the Services directly, `docs/design/skylab-traefik.md`),
and skylab runs no Longhorn (Talos mounts the `application-data` Volume), no
Tailscale layer (a system extension) and no Prometheus or Loki: its `alloy`
layer pushes home (`docs/design/skylab-monitoring.md`). cert-manager runs
only because Forgejo serves its own HTTPS on the tailnet; it is split from
its issuers for the home cluster's reason, that a `ClusterIssuer` cannot be
applied before its CRD is Established.

`DOMAIN` is the LAN domain's name, which Forgejo's hostname is built from. It
is a name, not an address.

Cilium is two copies, not a base and an overlay: it is the only layer both
clusters run. `clusters/skylab/cilium/app/values.yaml` is the skylab Cilium
values path the `talos` role seeds from.

Skylab's `cluster-secrets` carries no LAN fact; the home Secret's addresses
never reach a public cluster.

### Decryption: the skylab key

The skylab key lives in Bitwarden (item `skylab sops cluster`), like the home
cluster's (`docs/design/sops-recipients.md`). One `.sops.yaml` rule, placed
before the general `kubernetes/` rule, encrypts
`kubernetes/clusters/skylab/.*\.sops\.ya?ml` to the device keys and the
skylab key; no other rule lists the skylab key. Skylab's
`sops-age` Secret holds only the skylab key, so a compromised skylab decrypts
skylab's own secrets and nothing else.

Skylab files decrypted only on the operator (the `talos` role's
`vars/skylab.sops.yaml` and `files/skylab/secrets.sops.yaml`, the tofu
`secrets.env` files) stay on the operator key: the cluster never needs its
own PKI or the Cloudflare API token.

### Make

`make -C kubernetes CLUSTER=homelab|skylab`, default `homelab`, as
`make -C ansible apply-talos CLUSTER=skylab`. `CLUSTER` sets the kube
context, the tree (`clusters/$(CLUSTER)`) and the Bitwarden item the `secret`
target loads (`homelab sops cluster` or `skylab sops cluster`). `apply`, `check` and `status` act on one cluster.

`lint` stays offline and checks both trees whatever `CLUSTER` is, so a
home-only change cannot break skylab unseen:

1. Both `gotk-components.yaml` headers at `FLUX_VERSION`, both Cilium
   `OCIRepository` tags at `CILIUM_VERSION`.
2. `kubectl kustomize` builds each cluster root and every `clusters/*/*/app`.
3. Every `ks.yaml` `path:` and each `gotk-sync.yaml` path stays inside its
   own `clusters/<cluster>/`.
4. `kubernetes/` itself holds no `kustomization.yaml` and no manifest.
5. The existing SOPS checks, over both trees.

The root `make homelab` never touches skylab, and there is no `make skylab`
chain: skylab's bring-up waits on a tailnet join and a NetBox-branch apply
gate, so its steps are `CLUSTER=skylab` targets in `docs/skylab-cutover.md`.

### Versions

Both clusters run one `FLUX_VERSION` and one `CILIUM_VERSION` from
`versions.env`. `make generate` writes both `gotk-components.yaml` copies. A
merge to `main` reaches both clusters at once; whether skylab canaries
upgrades is the day-2 design's call.

### Renovate

Renovate's `flux` and `kubernetes` managers match every
`kubernetes/clusters/*` tree, so skylab's layers get PRs with no extra
configuration. A shared bump (`FLUX_VERSION`, `CILIUM_VERSION`) is one PR
that reaches both clusters on merge; there is no per-cluster grouping
(`docs/design/renovate.md`).

### No root above the trees

`kubernetes/` and `kubernetes/clusters/` hold no `kustomization.yaml` and no
manifest. A sync pointed at either would make Flux generate a root (fact 2
above) that includes every `clusters/<cluster>/`, so it would apply each
cluster's `flux-system/` onto one cluster and repoint its sync (fact 1).
`make -C kubernetes lint` fails on any manifest outside a cluster tree and on
any Flux path that leaves its own tree.

## Rejected alternatives

1. **`kubernetes/skylab/` nested under the home tree.** No home path moves,
   but the two clusters differ in shape and the home root sits one level
   above another cluster's tree.
2. **Shared `kubernetes/apps/` with per-cluster overlays** (the upstream Flux
   example). Only Cilium is shared, so the overlay machinery serves one layer.
3. **A separate repo for skylab, public or private.** Splits the single
   `versions.env` and the one-role bootstrap, which reads the Cilium values
   from the same checkout; a private repo also needs a read token in the
   cluster.
4. **One age key for both clusters.** A compromised public cluster decrypts
   every home secret in the public history.
5. **The home `cluster-secrets` reused on skylab.** Puts LAN addresses on a
   public cluster.
6. **Per-cluster version pins.** Two sets of drift guards before any need to
   canary; the day-2 design can split them.
7. **A `make skylab` chain.** It would block on the tailnet join, and the
   runbook already orders the steps.

## Failure mode if you change this

1. Add a `kustomization.yaml` or a manifest at `kubernetes/`, or point a sync
   at it, and one cluster applies both trees: the other cluster's
   `flux-system/` repoints its sync and the next reconcile prunes everything.
2. Point a `ks.yaml` `path:` into the other cluster's tree and that layer is
   applied to the wrong cluster.
3. Put the operator key in skylab's `sops-age` Secret and a compromised
   skylab decrypts every secret in the repo's history.
4. Encrypt a skylab file to the operator key alone and skylab's Flux fails to
   decrypt it; the layer stays not Ready.
5. Bump `FLUX_VERSION` and regenerate one `gotk-components.yaml` and lint
   fails; regenerate neither and both clusters stay where they are.
