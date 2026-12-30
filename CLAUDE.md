# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Infrastructure-as-Code homelab managing bare-metal servers (Intel NUCs running Proxmox, Raspberry Pis) and a Kubernetes cluster (planned — not yet bootstrapped). NetBox is the source of truth for the deployed network, all docs point to `192.168.1.0/24`  for IPAM and `example.com` as the root domain name.

## Commands

All commands run from `ansible/` unless noted. A Python venv is required first.

```bash
# Setup
cd ansible && make build          # Create venv + install deps (Python 3.13+)
make venv                         # The venv + pip deps alone, no Galaxy collection

# Linting
make lint                         # ansible-lint on all playbooks

# Dry runs
make check-pxe                    # Dry run PXE playbook
make check                        # Dry run main playbook

# Apply
make apply-pxe                    # Deploy PXE infrastructure + WOL
make apply                        # Deploy main infrastructure

# Utilities
make ping                         # Test host connectivity
make console                      # Interactive ansible-console
make clean                        # Stop containers, remove cache/retry files
```

All make targets accept: `LIMIT=<host>`, `TAGS=<tag>`, `VERBOSITY=-vvv`, `EXTRA_VARS='key=val'`.

The root `Makefile` delegates to subdirectory Makefiles; `ansible/`, `opentofu/` and `kubernetes/` exist. `make homelab` runs `install ansible opentofu dns talos kubernetes`; `dns` is `make -C ansible apply-dns` then `make -C opentofu apply LIMIT=pihole-config`. The tailnet policy is not in the chain (applied by CI from a private repo — see the Kubernetes section).

CI is `.github/workflows/lint.yaml`: `make lint-sops` (every file a `.sops.yaml` rule covers is encrypted, to exactly its rule's recipients, via `scripts/sops-recipients`), `make -C opentofu fmt` and `tofu validate` per resource dir, `make -C ansible venv` (the venv from PyPI alone, no Galaxy collection), `make -C kubernetes lint-offline` (`lint` minus the checks that decrypt or query NetBox: `scripts/lint-kubernetes`, one tested function per guard, every failure reported in one run, under the venv's Python for PyYAML via `LINT_PYTHON`; then `lint-sops`), `make -C ansible build lint`, and `make test` (every directory's `test_*.py` under the venv's `coverage run -m unittest`, failing below the branch-coverage floor `fail_under` in `.coveragerc` — a ratchet, raised as tests land and never lowered; YAML task files are outside its measure), on every pull request. `.github/workflows/mutation.yaml` runs `make mutation` weekly: cosmic-ray against each `.py` module's own tests, failing below the kill-rate ratchet `MUTATION_FLOOR` in the root `Makefile` (`docs/design/mutation-testing.md`). It holds no age key and no NetBox token, so a check that needs either stays out of `lint-offline`.

Testing is dry runs against the live fleet, then a live check of the behaviour. Unit tests cover only small, self-contained logic (the `talos` role's filter and task files, the dashboard `vendor.py` and `hosts.py`, and a layout check over every dashboard), as `test_*.py` beside the code. Lint proves syntax only, so a change is verified by its dry run (`make -C ansible check*`, `make -C opentofu check` — exit 0 is no changes, 2 is changes — or `flux build kustomization <layer>`), then by exercising what it does after apply. Templated decision logic in a role (a Jinja comparison that picks a branch) is tested by dry-running it against a host on each side of the decision; lint never evaluates it (#304).

## Architecture

### Ansible (ansible/)

Two stages, two playbook entry points:

- **`pxe.yaml`** — provisions baremetal by network-booting target hosts (iPXE chainload for x86, u-boot for the Pis). Targets `hosts: pxe` (devices tagged `pxe` in NetBox). Per-OS group membership (`proxmox` and `talos` now, planned `truenas`) is derived from NetBox `platform.slug` and drives the boot path: Proxmox hosts get a Debian netinstall + per-host preseed — only those in `proxmox_install_hosts`, which a probe play sets to the NUCs answering no SSH and a closing play after WOL sets back to `[]`, because the preseed carries the root password hash and Caddy serves the whole LAN; every other NUC's files are deleted and dnsmasq ignores it. No SSH is not proof of "not installed", so the preseed itself reboots without writing when the disk holds a partition table: only a blank disk is installed, and only a NUC named in `proxmox_reinstall_hosts` (EXTRA_VARS, and powered off first) is wiped; Talos hosts (the arm64 Pis) get a purpose-built u-boot over TFTP that fetches the Talos kernel/initramfs over HTTP and boots into maintenance mode — offered only to Pis listed in `talos_pi_provision_hosts`; every other Pi is ignored by dnsmasq and falls through to its local disk.
- **`playbooks/main.yaml`** — runs against PXE-installed hosts via the `02-preflights` orchestrator. Targets `hosts: pxe:!talos` over SSH with `become`; the orchestrator dispatches per-OS work via `'<group>' in group_names` guards (currently `proxmox` and `alloy`; TrueNAS later). The alloy dispatch reaches the NUCs, the only hosts both `pxe` and `alloy`-tagged; `make -C ansible apply TAGS=alloy` runs that dispatch alone.
- **`playbooks/talos.yaml`** — bootstraps a Kubernetes cluster: the home cluster, or skylab with `make -C ansible apply-talos CLUSTER=skylab`. Runs `connection: local`, driving nodes over the Talos API (`talosctl`) because Talos nodes have no SSH or Python. This is why the Talos lifecycle is its own play rather than a branch of `02-preflights`. A cluster's hosts are the `talos` group at the NetBox site its `roles/talos/vars/<cluster>.yaml` names (`docs/design/skylab-bootstrap.md`). Dispatches the `talos` library's `config`/`apply`/`bootstrap`/`kubeconfig` tasks.
- **`playbooks/reset.yaml`** — wipes named Talos nodes back to maintenance mode (`talosctl reset --wipe-mode all`, working the Pi netboot gate around it) so `talos.yaml` can reinstall them. The rebuild path for version bumps; deliberately not part of `make homelab`. See `docs/talos-bootstrap.md` "Rebuild / bumping versions".
- **`playbooks/upgrade.yaml`** — rolls a config change / new installer image onto RUNNING Talos nodes one at a time (authenticated apply-config; talosctl upgrade for VMs, reboot into refreshed netboot assets for Pis; health between nodes). `make -C ansible apply-upgrade EXTRA_VARS='{"upgrade_hosts": [...]|"all"}'`. The day-2 path; `reset.yaml` is for multi-minor jumps.
- `reset.yaml` and `resize.yaml` act on the home cluster only, and `upgrade.yaml` on the `CLUSTER` it is given (`make -C ansible apply-upgrade CLUSTER=skylab`, which also rolls Kubernetes with `upgrade-k8s`): `"all"` means the talos hosts at that cluster's site, and `roles/talos/tasks/cluster-targets.yaml` refuses any other target by name (`docs/design/skylab-upgrades.md`).
- **`playbooks/resize.yaml`** — picks up a Proxmox hardware change (memory, cores, balloon device) on RUNNING Talos VMs one at a time: halt, stop, start, gated on node Ready + no degraded Longhorn volume + cluster health, then verifies the guest's own reported total. It cycles a VM with any pending Proxmox config key (read with `pvesh` on its NUC) or whose guest sees outside its running balloon minimum..NetBox `memory` (`roles/talos/tasks/resize-decision.yaml`). `make -C ansible apply-resize EXTRA_VARS='{"resize_hosts": [...]|"agents"|"all"}'`, after `make -C opentofu`. Renders no machine config (a power cycle pushes none), so unlike the other Talos playbooks it needs only a talosconfig — the rendered one, else `~/.talos/config`. Refuses control-plane targets unless `resize_allow_controlplane=true`: the agents run overcommitted on zram and etcd must stay resident (`docs/design/zram-swap.md`).
- **`playbooks/pi-cutover.yaml`** — drives a Pi the rest of the way to Talos: EEPROM → netboot into maintenance → install to `/dev/sda` → boot from disk. One-way for the old OS. It probes SSH to build its own pending set, so Pis already on Talos (which answer none) are skipped and the play is safe to re-run — which is why the root `make talos` target calls it before `apply-talos`. Narrow it with `EXTRA_VARS='{"pi_cutover_hosts": [...]}'`, NOT `--limit`: the localhost plays would be skipped. See `docs/netbooting-pis.md`.
- **`playbooks/dns.yaml`** — configures the DNS chain's containers (NetBox tag `dns`, plus `pihole`/`lancache`/`bind9` per link), which `main.yaml` cannot reach. A localhost play first fails unless every configured link has two hosts; the play then runs `serial: 1`, so both instances of a link are never down at once. `make -C ansible apply-dns`. A last play, after every host, asserts the Pi-hole pair runs one FTL version and exactly one instance holds the VIP; it delegates to both instances whatever the `--limit`. The chain is every client's only resolver — see `docs/design/dns-chain.md`.
- **`playbooks/operator.yaml`** — configures the operator workstation itself (`hosts: localhost`), today a Pi 4 on Raspberry Pi OS: an ECM-only USB gadget replacing `rpi-usb-gadget`'s `g_ether` (bound after NetworkManager, so the iPad gets DHCP), the name `operator` on the USB link, and Tailscale from its apt repo with `--accept-routes` plus ip rule 5260 (`lookup main suppress_prefixlength 0`) so the LAN stays local at home. Files are copied verbatim from `playbooks/files/operator/`. No role and no NetBox entry, deliberately, until a second kind of operator exists. `make -C ansible check-operator` / `apply-operator`, run on the operator. See `docs/design/operator.md`.

Roles split into two layers:

- **Numbered orchestrators** (`00-pxe`, `01-wake-on-lan`, `02-preflights`) are
  OS-agnostic lifecycle phases; the number encodes execution order, and a later
  phase takes the next free number when it lands. Each numbered role dispatches
  into per-OS task libraries based on group membership.
- **OS-named libraries** (`proxmox`, `talos`, future `truenas`) are non-numbered
  and contain task files invoked via `include_role: tasks_from: ...` from the
  numbered orchestrators (or, for `talos`, from `playbooks/talos.yaml`).

Current implementation:

- `00-pxe` — PXE server. Runs dnsmasq (DHCP-proxy + TFTP: the x86 `ipxe.efi`
  chainloader for the NUCs; the Pi 4 boot firmware, `config.txt` and a
  purpose-built `u-boot.bin` for the Pis, offered only to hosts in
  `talos_pi_provision_hosts`) and Caddy (HTTP for
  kernels, initrds, per-host iPXE scripts, preseeds, the shared u-boot
  dispatcher `boot/uboot.scr` and the Talos assets) in Docker. Per-OS
  dispatchers under `tasks/`: `proxmox.yaml` (Debian netinstall) and
  `talos.yaml` (builds u-boot on the operator, unwraps the Talos arm64 zboot
  kernel, renders the dispatcher); future `truenas.yaml`.
- `01-wake-on-lan` — Sends WOL magic packets at the end of `pxe.yaml` to bring
  up sleeping target hosts.
- `02-preflights` — OS-agnostic orchestrator. Generic hygiene first:
  `resolv.yaml` writes `/etc/resolv.conf` with the Pi-hole pair's VIP
  (`dns_pihole_vip`, the NetBox IP tagged `pihole-vip`) ahead of a public fallback,
  because only the DNS chain answers the LAN domain the hosts push metrics
  and logs to.
  `zram.yaml` (tag `zram`, proxmox-group only) then gives the hypervisors a
  compressed in-RAM swap device via `systemd-zram-generator`, because the
  preseed installs them with no swap at all and the kernel's only answer to
  memory pressure was OOM-killing a QEMU process; the tuning is deliberately
  aggressive and `zram_swappiness` is the dial to turn back — see
  `docs/design/zram-swap.md`. Then
  the `proxmox` library's `debian-to-pve`, `cluster`, `api-token`, and
  `monitoring-token` tasks for proxmox-group hosts, and the `alloy` role for
  alloy-group hosts. Further Debian hygiene (admin user, fail2ban) is
  planned, not yet implemented.
- `proxmox` — OS library. Four task files: `debian-to-pve.yaml` (Debian →
  Proxmox VE conversion: adds the Proxmox apt repo, installs `pve-manager`,
  configures `vmbr0` bridge networking, reboots into the Proxmox kernel),
  `cluster.yaml` (`pvecm create` on the leader, `pvecm add` on followers via
  `expect`-driven SSH; preflights against existing guests; verifies quorum),
  `api-token.yaml` (bootstraps a `root@pam!terraform` API token, persisted
  to `inventory/group_vars/proxmox.sops.yaml` for downstream automation), and
  `monitoring-token.yaml` (mints a read-only `alloy@pve` token with role
  `PVEAuditor` on `/` for the cluster's `pve-exporter`, persisted alongside
  the terraform token as `pve_exporter_token`).
- `talos` — OS library driving the Talos Kubernetes cluster from the operator
  workstation (Talos has no SSH/Python). Config generation uses plain
  `talosctl`: `config.yaml` resolves the VIP
  (NetBox IP tagged `talos-vip`, via `uri`, not `nb_lookup`, which segfaults
  in the forked worker on macOS), each node's prefix length and gateway (the
  mask on its primary IPv4, the `wan-router` device at its site) and control-plane membership (NetBox tag
  `k8s-controlplane`, within the cluster's site), generates/reuses the SOPS-encrypted secret bundle at
  `roles/talos/files/secrets.sops.yaml`, renders `templates/patches/` from
  NetBox/inventory, and runs `talosctl gen config` + `machineconfig patch`
  into the git-ignored `ansible/.talos/clusterconfig/`; the configs
  reproduce talhelper's multi-document shape, and any change must dry-run
  as `No changes` on every node first (`docs/design/talos-machine-config.md`).
  Then `apply.yaml`
  (`talosctl apply-config --insecure` per node in maintenance mode),
  `bootstrap.yaml` (`talosctl bootstrap` etcd on the first control-plane
  node), `kubeconfig.yaml` (merge into `~/.kube/config`), `cni.yaml` (the
  machine config ships no CNI — `cni.name: none`, kube-proxy disabled — so
  this `helm install`s Cilium from
  `kubernetes/clusters/homelab/cilium/app/values.yaml` at
  `CILIUM_VERSION`, once, only if the release is absent; Flux owns it after
  that) and `health.yaml` (`talosctl health`, last, because Ready needs the
  CNI). That order is load-bearing: `docs/design/cilium-bootstrap.md`. Cluster
  identity lives in `roles/talos/defaults/main.yaml` (expressions over
  NetBox, with no literal fallback), not in a group_vars file, because the `localhost`
  config/bootstrap plays are not members of the `talos` inventory group.
  Nodes carry `topology.kubernetes.io/zone` = physical host (NUC from NetBox
  for VMs, the Pi itself) and a kubelet bind mount of `/var/lib/longhorn` —
  Longhorn's prerequisites (`docs/design/longhorn.md`).
  Invoked from `playbooks/talos.yaml`. See the role README and
  `docs/talos-bootstrap.md`.
- `alloy` — OS library installing Grafana Alloy on the hosts outside the
  cluster (the four NUCs, NetBox tag `alloy` → group `alloy`): apt repo,
  one `config.alloy` template, journald access, service, plus
  `smartctl_exporter` from `trixie-backports` on loopback, which that Alloy
  scrapes (`job="smartctl"`, the SMART row of each `Hosts/<host>.json`).
  Dispatched from `02-preflights`, with `make -C ansible apply TAGS=alloy` as the targeted run; the read-only
  PVE token the cluster's exporter uses comes from the `proxmox` library's
  `monitoring-token` task.
- `dns` — OS library for the DNS chain, invoked from `playbooks/dns.yaml`:
  `bind9.yaml` (the apt package, authoritative for the LAN domain, forwarding
  over DoT only, every template `validate:`d by `named-checkconf` /
  `named-checkzone`) and `lancache.yaml` (the upstream `lancache-dns` image,
  digest-pinned, whose `named.conf.options` must never name a `dnstool`
  placeholder, even in a comment), `pihole.yaml` (the unattended upstream
  installer, unpinned, then a compare-and-set of seven `pihole.toml` keys:
  upstreams lancache pair then Bind9 under `strict-order`, `LOCAL`
  listening, port 80 redirecting to 443; no wildcard or passthrough lines,
  which Bind9 serves; the web password on stdin from
  `dns_pihole_web_password`) and `keepalived.yaml`
  (unicast VRRP, VRID `dns_pihole_vrid` 53, preempt, a `pi.hole` health
  check, floating `dns_pihole_vip`). `metrics.yaml` opens BIND's statistics
  channel on loopback on both BIND links and runs `prometheus-bind-exporter`
  beside it; the BIND ACLs must never admit cluster node addresses, which
  every subnet-routed tailnet client shares. `resolv.yaml` asserts that no link resolves
  through the chain itself. Every container must run Debian 13, and the role
  asserts it: Debian 12's BIND 9.18 rejects `tls` in `forwarders` and its
  `docker-compose` is the Python v1. The six container addresses and the VIP
  and the two LB addresses come from NetBox (`group_vars/dns.yaml`; the tags
  `pihole-vip`, `traefik-lb`, `lancache-lb`); the domain, the web password and
  the passthrough names are in `group_vars/dns.sops.yaml`, with skylab's
  tailnet address (`dns_skylab_tailnet_ip`), the target of the two static
  records, `forgejo` and `netbox-mirror`, which shadow the wildcard. See `roles/dns/README.md`.
- `netbox` — one task file, `tagged-ips.yaml`: sets a fact to the address of
  the one NetBox IP carrying a tag, for the floating addresses no host owns,
  and fails unless exactly one record carries it. NetBox is the only source
  of network facts and no value has a literal fallback:
  `docs/design/netbox-source-of-truth.md`.
- Post-cluster orchestrators (external services, extras, tests) are planned,
  not yet implemented and so not yet numbered. Cluster bootstrap is
  deliberately not one of them: it is the `talos` library +
  `playbooks/talos.yaml`, because it drives nodes from `localhost` over the
  Talos API rather than over SSH.

Per-host secrets (e.g., `root_password`) live in `ansible/inventory/host_vars/<hostname>.sops.yaml`, SOPS+Age encrypted. Each play loads them via a `community.sops.load_vars` pre-task that maps the NetBox-capitalized inventory hostname to the lowercase filename on disk. Recipients are configured in the repo-root `.sops.yaml`: one named age key per holder (each device, an offline `recovery` key in Bitwarden, each cluster), listed per rule; add or retire one with `make sops-updatekeys`, plus `make sops-rotate` on retirement (`updatekeys` keeps the data key). See `docs/design/sops-recipients.md`.

Ansible output is redacted by the `redact` stdout callback (`ansible.cfg`, `ansible/plugins/callback/redact.py`): at start-up it decrypts every `*.sops.yaml` under `ansible/` into memory and reads every NetBox IP address, DNS name and zone (addresses are NetBox data, not SOPS values), then every message `Display` prints or logs (results at any verbosity, `--diff`, warnings, failures) has those values and any opaque 24+-character token replaced by `<REDACTED sha256:xxxxxxxx>`. The rules live in `ansible/plugins/redact_rules.py`, shared with the `talos_redact` filter. Without the Age key it warns once and redacts by shape only. It does not cover output printed before callbacks load (the NetBox inventory's `-v` lines), ad-hoc `ansible`, or an `ANSIBLE_STDOUT_CALLBACK` override. Keep `no_log` anyway. See `docs/design/output-redaction.md`.

A second callback, `annotate` (`ansible/plugins/callback/annotate.py`), posts a Grafana Operator annotation through `scripts/annotate` for every playbook run that changed something and was not `--check`; OpenTofu applies (`scripts/annotate-tofu`) and `make -C kubernetes apply` do the same. It never fails a run. See `docs/design/observability.md`, "Change annotations".

Inventory is dynamic from NetBox via the `netbox.netbox.nb_inventory` plugin (`ansible/inventory/netbox.yaml`). The plugin reads `NETBOX_API` and `NETBOX_TOKEN` from the environment; export them in your shell (or via direnv / shell rc / per-session `export`) before running `make`. MAC addresses (for WOL and dnsmasq allowlist) come from NetBox's `dcim/mac-addresses/` table; `mac_address` and `fqdn` are surfaced as runtime hostvars via `inventory/group_vars/all.yaml`. All group_vars live inventory-adjacent at `ansible/inventory/group_vars/` (so they load for any playbook regardless of its directory): `all.yaml` for repo-wide defaults plus runtime aliases, `nucs.yaml`/`pis.yaml` for hardware-class disk paths, `proxmox.yaml` to override `ansible_user=root` for the Proxmox conversion phase. See `ansible/inventory/README.md` for the seeding flow when adding a new PXE-managed host.

### OpenTofu (opentofu/)

Provisions Proxmox resources on the PXE-installed fleet. The 12 k8s VMs are
declared per-NUC under `resources/{rumba,tango,salsa,samba}/` via the
`modules/k8s-vm` wrapper (NetBox-driven sizing and MAC, the MAC checked against the convention; deterministic vm_id), which
builds an empty UEFI shell with `modules/vm`. For Talos, `resources/*/talos.tf`
stages the Talos amd64 ISO on each node via `modules/talos-image` and threads
its file ID into the VMs, which then boot the ISO disk-first into Talos
maintenance mode. The 12 VMs must be modelled in NetBox (platform `talos`,
per-NUC placement, deterministic vm_id/MAC/IP per the convention in
`modules/k8s-vm/main.tf`) so both OpenTofu and the Ansible inventory can see
them — NetBox is the source of truth, not a generator script. The Proxmox
API endpoint is the primary IPv4 of the NetBox device tagged `proxmox-leader`
(`modules/proxmox-endpoint`), and a container's gateway is the `wan-router`
device at its site; neither is a variable. The
`talos_version` comes from repo-root `versions.env` (the Makefile injects it as
`TF_VAR_talos_version`). `modules/vm` sets `reboot_after_update = false`: the
provider's own reboot is a hard `qmstop` + `qmstart` fired at every changed VM
in parallel, so a geometry change (memory, cores, balloon device) is left
pending in the Proxmox config and picked up serially by
`make -C ansible apply-resize` — see `docs/design/zram-swap.md`. Worker VMs
carry a balloon with a 4500 MB minimum (`balloon_min_mb` in
`modules/k8s-vm`); control-plane VMs carry none, so etcd stays resident.
The six LXCs of the DNS chain sit beside the VMs, in `dns.tf`: Bind9 and
lancache-dns in `resources/{rumba,salsa}/`, `pihole-01` in `resources/tango/`
and `pihole-02` in `resources/samba/`; the folder is the node, as for the
VMs. Each is a `modules/dns-lxc` call (size and address from NetBox, a
plan that fails on a NetBox placement elsewhere, VM ID `310 + N` / `320 + N` / `330 + N`
for Bind9 / lancache-dns / Pi-hole) wrapping `modules/lxc`, unprivileged,
with Quad9 as its own resolver; each `dns.tf` stages the Debian 13 template
once for every container on its node. See
`docs/design/dns-chain.md`, "Containers".
`resources/proxmox-storage/` is the cluster-wide Proxmox storage `voyager`,
Voyager's SMB share `proxmox`, for ISO images only; the images OpenTofu stages
stay on `local`, so no VM needs Voyager to start. The Makefile refuses to run
it without its `secrets.env`. See `docs/design/proxmox-storage.md`.
`resources/pihole-config/` holds the Pi-hole pair's adlists, groups and
clients (`dklesev/pihole` provider) and writes them to **pihole-01 only**,
by its NetBox address and never the VIP; nebula-sync copies them to
pihole-02. It creates nothing on Proxmox, adopts the installer's seeded
StevenBlack list with an `import` block, and is left out of the Makefile's
default loop (it needs Pi-hole installed by `apply-dns` first): it runs only
with `LIMIT=pihole-config`, which the root `make dns` does. Its
`secrets.env` holds the web password and the client set. See
`docs/design/dns-chain.md`, "Lists and their sync".
`resources/skylab/` is the public cluster's one node on Hetzner Cloud
(`hetznercloud/hcloud`): a `cx33` server from a Talos snapshot with the talos
role's rendered config as `user_data`, a primary IPv4, a TURN-only firewall
and the `application-data` Volume (one subdirectory per app). Every billable resource is gated by `count` on NetBox
placing skylab at a site whose name is a Hetzner `eu-central` city. Main
places it at Nuremberg, so every blanket apply manages the live node; a build
window edits the record on a NetBox branch read through `NETBOX_HEADERS`
(`TF_VAR_netbox_headers`).
`make -C opentofu skylab-image` uploads the snapshot and is never part of
`apply`; `make -C opentofu skylab-rebuild` replaces the server from it (after
its tailnet device is removed; the primary IP and Volume survive); `secrets.env` holds `HCLOUD_TOKEN`, and the Makefile refuses to run
the directory without it. See `docs/design/skylab-provisioning.md`. The same
gate covers skylab's DNS-only `turn` record (`cloudflare/cloudflare`), which
points at the primary IP.
`resources/cloudflare/` is ungated: the remotely managed Cloudflare Tunnel
(every route to skylab Traefik's `public` entry point, ending in `http_status:404`), the
token data source as a sensitive output, and one proxied record per hostname
in `hostnames.tf`, each marked `comment = "opentofu"`. Zones and IDs are in
`secrets.env`, and the Makefile refuses to run the directory without it. Never move a proxied
record into `resources/skylab/`: the gate closing deletes it.
`acme.tf` holds Forgejo's, Authelia's and the NetBox mirror's permanent
DNS-only `_acme-challenge` CNAMEs from the LAN domain's zone into the challenge
zone (`docs/design/skylab-forgejo.md`, `docs/design/authelia.md`).
See `docs/design/skylab-ingress.md`.

### Kubernetes (kubernetes/)

The cluster is bootstrapped by the `talos` role + `playbooks/talos.yaml` (see
above and `docs/talos-bootstrap.md`). `kubernetes/` holds Flux CD, one tree
per cluster under `kubernetes/clusters/<cluster>/`; the home tree is
`kubernetes/clusters/homelab/`, every layer path below is relative to it,
and `kubernetes/` itself holds no `kustomization.yaml` and no manifest
(`docs/design/skylab-flux.md`). `make -C kubernetes` (`CLUSTER=homelab`
by default, which picks the tree, kube context and age key) installs the
tree's committed `flux-system/gotk-components.yaml`
(`flux install --export`, pinned by `FLUX_VERSION` in `versions.env`), lands
the cluster's own age key (Bitwarden item `<cluster> sops cluster`, read by
`bw` on stdin, never a file; refused unless Bitwarden is unlocked and the
read holds a key) as the `sops-age` Secret, and applies `gotk-sync.yaml`
— a `GitRepository` for this public repo's `main` plus a `Kustomization`
reconciling `./kubernetes/clusters/homelab` with `prune: true` and SOPS
decryption. The path includes `flux-system/`, so Flux manages itself after
merge. Declarative install, not `flux bootstrap` (which pushes to `main` and
needs a write token). `make -C kubernetes lint` checks every
`clusters/*` tree whatever `CLUSTER` is. Skylab's tree,
`kubernetes/clusters/skylab/`, holds `flux-system`, its own `cilium` (no
LB-IPAM pool or L2, `nodePort.addresses: ["127.0.0.0/8"]`),
`cilium-policies` (the metadata-service deny), `cluster-secrets`,
`cert-manager`, `cert-manager-issuers` (one DNS-01 `ClusterIssuer`,
`cnameStrategy: Follow`, its token scoped to the challenge zone alone),
`cloudflared`, `traefik-middlewares` (the CrowdSec bouncer `Middleware`, split out
because its CRD ships in the Traefik chart), `crowdsec` (the upstream chart judging
Traefik's `public` access log only, the client from `CF-Connecting-IP` by
`app/parser-traefik-public.yaml`; 4 h bans through the bouncer on the `public`
entry point, stream mode and fail open; community blocklist on; LAPI on
`emptyDir`; each alert posted with its GeoIP location to skylab Alloy's
`loki.source.api` on 3500 for the `Security/CrowdSec` map,
`docs/design/crowdsec.md`), `traefik` (the tailnet entry point and the tunnel's: Tailscale Serve
forwards 443 to its `websecure` NodePort 30444 and 8443 to its `authz`
NodePort 30445 (forward-auth checks, forwarded headers kept) on loopback, TLS ends there
with one certificate per name, routes are `IngressRoute`s beside each app's
certificate; its Service's ClusterIP is pinned to 10.96.0.200, which in-cluster
OIDC clients name for `auth.${DOMAIN}` through `hostAliases`, and the pin
landing on an existing Service needs that Service deleted once; the
`public` entry point, plain HTTP on the ClusterIP Service `traefik-internal`
only, admitting only cloudflared, carries every tunnel hostname as an
`IngressRoute`, and Alloy blanks the `CF-Connecting-IP` its access log keeps,
`docs/design/skylab-traefik.md`), `authelia` (the identity provider at
`https://auth.${DOMAIN}`, tailnet and LAN only: one replica, `Recreate`, plain
manifests, SQLite on a static `local` PV over `application-data/authelia`,
which must exist before the first pod, in-memory sessions so a restart logs
everyone out, secrets as files under `/secrets` from a Secret with
substitution disabled, egress kube-dns only; forward-auth for home services
with no login of their own and OIDC for the apps that speak it,
`docs/design/authelia.md`), `joelst`, `metachat` (the server, plus
coturn on `hostNetwork` in a `privileged` `metachat-turn` namespace,
`docs/design/skylab-migration.md`) and `forgejo` (chart 17.3.1 on a static
`local` PV over `application-data/forgejo` on the Hetzner Volume, plain
HTTP behind skylab's Traefik, signing in through Authelia OIDC with no
auto-registration (the local admin is break glass), with the hourly
`forgejo-mirror` reconciler;
`ALLOWED_DOMAINS` must keep
`api.github.com`, and a mirror's GitHub token is rotated in the UI because
the API has no field for it, `docs/design/skylab-forgejo.md`), `netbox` (a mirror of
NetBox Cloud at `https://netbox-mirror.${DOMAIN}`, tailnet only: a nightly job
restores a Cloud backup beside the live database and swaps it in;
`NETBOX_ROLE` in `config/netbox.env` is `mirror`, read-only, or `primary`, and
setting it back to `mirror` discards every edit at the next import; unmodified
community image, with the plugins installed to the Volume by an init container,
never built into an image, as their licence forbids distribution; no pod may set
`fsGroup`; `docs/design/netbox-mirror.md`), plus `alloy` (one
pod-network Alloy pushing metachat's, Forgejo's, Authelia's and NetBox's metrics, the
annotated pods of `traefik`, `cert-manager`, `cloudflared` and `flux-system`
(only those namespaces, which its egress policy opens), a joelst probe,
`kube-state-metrics` (its own layer, no Secret or ConfigMap collectors),
node metrics and pod logs home as `cluster="skylab"`, through the tailnet device `ingest` named by
`hostAliases`; no kubelet scrape, which the Talos firewall blocks;
`docs/design/skylab-monitoring.md`), and `backup` (a nightly root CronJob over
the whole `application-data` Volume: `snapshot_sqlite.py` copies each live
SQLite database, then restic pushes to home's append-only `restic-server`
through the `ingest` device; an app on PostgreSQL must leave its own dump in
its directory, `docs/design/backups.md`); `lint` runs its security guards and
`make -C kubernetes probe CLUSTER=skylab` its live probes
(`docs/design/skylab-security.md`). New layers are Flux
`Kustomization` CRs listed in the tree's root
`kubernetes/clusters/homelab/kustomization.yaml`, each pointing at its own
`./kubernetes/clusters/homelab/<layer>/app`;
Kubernetes Secrets are `*.sops.yaml` with only `data`/`stringData` encrypted
(`.sops.yaml` rule; `spec` too, for CRs whose values are LAN addresses). The first layer is `cilium/`: an `OCIRepository` +
`HelmRelease` that adopts the release the `talos` role seeded (same name,
namespace and `values.yaml`; the OCIRepository tag must equal
`CILIUM_VERSION` — `make -C kubernetes lint` enforces it). Change Cilium via
git only; the seed never re-runs on an existing release. `cilium-lb/`
(`dependsOn: cilium`) is the LB-IPAM pool + L2 announcement policy; the
pool's bounds are LAN addresses, so `app/pool.sops.yaml` has its `spec`
SOPS-encrypted (Flux decrypts any resource with a `sops.mac` field), never
plaintext. `descheduler/` (`dependsOn: cilium`) is the upstream chart as a
one-replica Deployment, deschedule-only, never rebalancing: it evicts a pod
in `CrashLoopBackOff` with 5+ restarts and removes Failed pods older than an
hour, except Job pods. The `states: [CrashLoopBackOff]` filter is
load-bearing — restart counts never reset, so without it every healthy pod
with an old crash history is evicted. A replacement can land on the same
broken node. See `docs/design/descheduler.md`. `tailscale/` is the subnet router / exit node `homelab` as a
one-replica `Recreate` Deployment (node key in the `tailscale-state` Secret,
so a rescheduled pod is the same node; namespace labelled PodSecurity
`privileged` for the sysctl init container + `NET_ADMIN`; auth = OAuth
client secret in `app/secret.sops.yaml`; `TS_ROUTES` is the plaintext LAN
prefix). The tailnet policy lives in a private repo (not named in this public
repo), applied by GitOps; this repo documents only the `tag:homelab`
interface. See `docs/design/tailscale-router.md`. The same layer runs
`auth-client` (`tag:auth-client`), a kernel-mode device with
`TS_TAILNET_TARGET_IP` set to skylab, behind the ClusterIP Service
`auth-client` pinned to 10.96.0.200: home Traefik and home OIDC clients map
`auth.${DOMAIN}` to it with `hostAliases`, the home cluster's only path to
Authelia (`docs/design/authelia.md`). `longhorn/`
(`dependsOn: cilium`, `wait: true`) is the block storage: HelmRepository +
HelmRelease 1.13.1 with values in a watched ConfigMap, namespace PSA
privileged; every worker's `/var/lib/longhorn` on EPHEMERAL, 3 replicas with
hard zone anti-affinity (`topology.kubernetes.io/zone` = physical host, from
the machine config), default StorageClass. Talos prerequisites (extensions,
kubelet mount) are in `versions.env` + the talos role. Pin the chart version
in the HelmRelease only; re-run the multi-arch image check in
`docs/design/longhorn.md` before bumping. See `docs/design/longhorn.md`.
`longhorn-jobs/` (`dependsOn: longhorn`) carries Longhorn's `RecurringJob`
CRs, split out for the reason `traefik-middlewares` is split from `traefik`:
the CRD ships inside the chart, so a CR of that kind cannot be in the same
apply pass. `backup` copies every volume nightly to an NFS export on Voyager,
except Prometheus and Loki (group `no-backup`), which `archive` copies weekly
and keeps for a year; `monitoring/archive/` holds the pods that read a restored
one, applied by hand, never by Flux. `filesystem-trim` names both groups. A
new volume is covered with no change. Voyager's ZFS snapshots hold the history. See `docs/design/backups.md`.
Ingress and TLS are five more layers. Root order is
`cluster-secrets` → `cert-manager` → `cert-manager-issuers` → `traefik` →
`traefik-middlewares` (the
full list is `flux-system`, `cilium`, `cilium-lb`, `descheduler`, `cluster-secrets`, `cert-manager`,
`cert-manager-issuers`, `traefik`, `traefik-middlewares`, `lan-services`,
`tailscale`, `longhorn`, `longhorn-jobs`, `monitoring`, `alloy`,
`host-monitoring`, `searxng`, `media`, `media-downloads`, `media-egress`, `glance`,
`home-assistant`, `actual`, `uptime-kuma`, `ntfy`, `it-tools`, `bentopdf`, `changedetection`, `spliit`, `sure`, `dawarich`, `paperless`, `metube`, `immich`, `guacamole`, `orb-agent`, `lancache`, `nebula-sync`, `restic-server`).
`cluster-secrets/` is one SOPS Secret in `flux-system` holding `DOMAIN`,
`TRAEFIK_LB_IP` and `ACME_EMAIL`. Its 19 address keys are a copy of NetBox,
because Flux cannot query it: `cluster-secrets/netbox.json` names the NetBox
object behind each key, `make -C kubernetes generate-secrets`
(`scripts/cluster-secrets`) writes the keys that differ, and
`make -C kubernetes lint` fails while any does. Never hand-edit an address
key; change NetBox, then generate. Consumers (`cert-manager-issuers`,
`traefik`, `longhorn`) add `dependsOn: cluster-secrets` +
`postBuild.substituteFrom`, so the domain and the LAN address reach
manifests at reconcile time and never appear in git — SOPS could not cover
the LB IP, which lands in a `configMapGenerator` input. Substitution runs
*after* decryption, so htpasswd hashes must be bcrypt (`htpasswd -nB`):
envsubst replaces a classic `$apr1$` hash with an empty string. A `$WORD`
written in a *comment* inside a substituted layer's `values.yaml` is eaten
too — a `configMapGenerator` input is embedded verbatim, whereas kustomize
strips comments from ordinary manifests. `cert-manager/` (chart + CRDs,
`wait: true`) is split from `cert-manager-issuers/` (the staging/production
`ClusterIssuer`s + a zone-scoped Cloudflare token) because a CR cannot be
applied before its CRD is Established; `cert-manager-issuers/app/kustomization.yaml`
sets no top-level `namespace:`, because kustomize's namespace transformer
stamps one onto cluster-scoped CRs it does not recognise — `ClusterIssuer`
is one, `Namespace` is exempt — so any new cluster-scoped CR needs the same
treatment. `dns01RecursiveNameserversOnly: true` with public resolvers is
load-bearing, not tuning: Bind9 is authoritative for the wildcarded domain
and returns NODATA for TXT, so a DNS-01 self-check through cluster
DNS hangs at `Waiting for DNS-01 challenge propagation` indefinitely.
`traefik/` is the ingress on a pinned LB IP from the `cilium-lb` pool, `web`
redirecting to `websecure`, `TLSStore/default` serving `wildcard-tls` — the
cluster's only certificate, so a new service needs one `IngressRoute` (or a
plain `Ingress` with the `router.entrypoints` / `router.tls` annotations)
and nothing else: no `Certificate`, no `tls.secretName`, no DNS record.
`websecure` keeps Traefik's 60 s `readTimeout`, which cuts any request body
still arriving at 60 s; a second TLS entrypoint, `uploads` (Service port 8443,
`readTimeout: 1h`), carries only the four Proxmox routes and Immich's, so an
ISO upload goes to `https://<node>.${DOMAIN}:8443` and the Immich mobile app
to `https://immich.${DOMAIN}:8443`. A third, `ingest`, is on the
ClusterIP Service `traefik-internal` only and carries only the two write
routes of `monitoring/app/ingest/` and `restic-server`'s: skylab reaches it through the tailnet
device `ingest`, a second, userspace Deployment in the `tailscale` layer
(`tag:ingest`, Serve passing TCP 443 through). `web` and `websecure` set
`asDefault: true` so a route naming no entry point never joins it; lint
enforces both (`docs/design/skylab-monitoring.md`). The shared `default-headers` middleware, the shared `forward-auth`
Middleware (Authelia on skylab at `https://auth.${DOMAIN}:8443/api/authz/forward-auth`,
skylab Traefik's `authz` entry point, which keeps the forwarded headers,
reached through the `auth-client` device; it fails closed, and a device off both the LAN and the
tailnet cannot log in, `docs/design/authelia.md`; it fronts every service
with no login of its own except Spliit and SearXNG, and the only basic-auth
Middleware is `ingest-auth`) live in the `traefik` namespace
but in their own layer, `traefik-middlewares/`
(`dependsOn: traefik, cluster-secrets`, substituted for Authelia's
address): the `Middleware` CRD ships inside the chart's `crds/`
directory, so a CR of that kind cannot be in the same apply pass — the same
reason `cert-manager` and `cert-manager-issuers` are split. Other namespaces
reference them as `traefik-<name>@kubernetescrd`; an `Ingress` annotation
naming that qualified form resolves through the `kubernetesIngress` provider
with nothing else set, while a Traefik CR referencing them by name +
namespace needs `providers.kubernetesCRD.allowCrossNamespace`.
`lan-services/` (`dependsOn: traefik, traefik-middlewares, cluster-secrets`,
substituted) fronts the seven off-cluster LAN hosts — the four Proxmox nodes,
TrueNAS, Pi-hole and the router — so each gets the wildcard certificate
instead of its own self-signed one, or none at all. Traefik cannot route to a
bare IP, so every backend is a headless `Service` (no selector — there is no
pod to select) paired with a hand-maintained `EndpointSlice` naming its one
address: a re-addressed host needs its NetBox address changed and
`make -C kubernetes generate-secrets`, not just a DHCP change. `pihole-pair.yaml` adds the Pi-hole pair's instances, `pihole-01` and
`pihole-02` (`${PIHOLE_01_IP}`, `${PIHOLE_02_IP}`), the same way, as
in-cluster names for nebula-sync, plus `pihole-vip` (`${PIHOLE_VIP}`), which
carries the `pihole.${DOMAIN}` admin UI route. `auth.yaml` routes
`auth.${DOMAIN}` over HTTPS to the `auth-client` Service, verifying skylab's
certificate through its own ServersTransport, so LAN clients off the tailnet,
the NUCs included, reach Authelia; never TLS passthrough, which HTTP/2
coalescing turns into a 404 (`docs/design/authelia.md`, "The LAN path").
The wildcard `Certificate` is on `letsencrypt-production`. LAN DNS is not in
this tree: Bind9 serves the zone's apex and `*` wildcard at
`dns_traefik_lb_ip`, plus an NS delegation per publicly-hosted name in
`dns_passthrough_names` (`ansible/roles/dns/README.md`, "Adding a
passthrough"), and a missing passthrough gives a valid certificate and a
Traefik 404. See `docs/design/ingress-tls.md`.
`monitoring/` (`dependsOn: cilium, longhorn, cluster-secrets,
traefik-middlewares`, `wait: true`) is Prometheus as a remote-write-only
TSDB, Loki Monolithic on Longhorn and a Grafana whose config is all from
git (its 1Gi Longhorn volume holds annotations, not config), signing in
through Authelia (OIDC, group `admins` → Admin) beside the local admin, and whose dashboards
are JSON under `monitoring/app/dashboards/<Folder>/` (one ConfigMap per
file, sidecar-loaded, read-only in the UI; datasource UIDs `prometheus` /
`loki` are fixed). `alloy/` (`dependsOn: monitoring`, PSA privileged) is
the collector: a node-local Alloy DaemonSet on all 20 nodes scraping its own
kubelet/cAdvisor, exporting node metrics in-process and tailing
`/var/log/pods` (`alloy/app/config/config.alloy`); one `alloy-cluster`
replica scraping every cluster-wide target — pods and Services annotated
`prometheus.io/scrape` + `prometheus.io/port`, the control plane, Longhorn,
SearXNG, Home Assistant, Dawarich, Guacamole, the descheduler — on a Pi by preferred (not required) arm64
affinity (`cluster.alloy`); a one-replica `alloy-events`; and a privileged `smartctl-exporter` DaemonSet on the arm64 nodes (`/dev/sda;sntrealtek`, `job="smartctl"`). No Prometheus
Operator, no CRDs: those two River files are the only place scrape config
lives. `alloy-cluster` is an ordinary pod, so a NetworkPolicy-protected
target admits it by namespace + pod label. The three `monitoring` values files
are substituted, so `${DOMAIN}` is the only `$` allowed in them; dashboards
and River sit in nested kustomizations whose ConfigMaps carry
`kustomize.toolkit.fluxcd.io/substitute: disabled`. Control-plane component
metrics need the talos role's control-plane patch (`bind-address`,
`listen-metrics-urls`). Alerting is provisioned from `monitoring/app/alerting/`
through Grafana's alerts sidecar, contact point `ntfy` via the in-cluster
Service, and kube-state-metrics exports Flux Ready state as `gotk_resource_info`.
Every dashboard has five change toggles: Flux (Flux's `grafana` Provider),
NetBox (its change log), Operator (`scripts/annotate`), Proxmox (the
`proxmox-annotations` CronJob, reading the NUCs' journal in Loki, OpenTofu's
token excluded) and kubectl (a Loki query over kube-apiserver's audit events:
a person's writes at `Metadata` level, from the talos role's control-plane
audit policy). After a change no tool records — a `talosctl` action, a UI
edit — run `make annotate MSG="what changed"`.
See `docs/design/observability.md`, "Change annotations".
`host-monitoring/` (`dependsOn: monitoring, cilium-lb, cluster-secrets`,
substituted) is the fleet outside the cluster: `pve-exporter`,
`pihole-exporter` and `blackbox-exporter` poll and probe Proxmox, Pi-hole and
the router, `graphite-exporter` receives TrueNAS's collectd stream, and a
third Alloy (`alloy-gateway`) scrapes all four, plus the
`prometheus-bind-exporter` the `dns` role runs on each Bind9 and
lancache-dns container (`job="bind"`, `:9119`), and Voyager's `smartctl_exporter` (`job="smartctl"`, runbook in `docs/design/host-monitoring.md`), and runs the syslog receiver;
the two receivers share one pinned `${INGEST_LB_IP}` through
`lbipam.cilium.io/sharing-key`, syslog on 1514 in the pod so it needs neither
root nor NET_BIND_SERVICE. Another Alloy, `alloy-talos`, takes the Talos
nodes' machine and kernel logs on TCP 5170 of the same address
(`job="talos"`, labelled `node`/`service`/`level`, `auditd` and the dashboard's
API polls dropped), alone with the experimental stability flag that
`otelcol.receiver.tcplog` needs; `loadBalancerSourceRanges` from
`TALOS_NODE_SOURCE_RANGES` (the 20 node `/32`s, deny-all when missing), no
NodePort and a CiliumNetworkPolicy keep the LAN and pods from sending, so a
new or re-addressed node needs `make -C kubernetes generate-secrets` after NetBox. The Alloys on the
Proxmox hosts push
in through `prometheus.${DOMAIN}/api/v1/write` and
`loki.${DOMAIN}/loki/api/v1/push` — `monitoring/app/ingest/`, one `hosts`
credential behind the `ingest-auth` basic-auth Middleware, because a pushing
Alloy cannot follow Authelia's login and both sinks are write-only; skylab
holds its own `skylab` line. Addresses are
only ever `${…}` from `cluster-secrets`, listed in
`host-monitoring/app/targets/targets.json`; the gateway's River sits in
`app/config/` with substitution disabled and its targets mount at
`/etc/alloy-targets`, outside the chart's read-only `/etc/alloy`. The Pis'
Talos API probes (`tcp_connect`, port 50000) are not in that file: `alloy-cluster`
discovers the arm64 nodes and probes them through the same exporter. No ICMP
probes: PodSecurity baseline forbids `NET_RAW`. See
`docs/design/host-monitoring.md`.
`searxng/` (`dependsOn: traefik, traefik-middlewares, cluster-secrets`,
substituted) is the first user-facing app: one stateless SearXNG pod on
`searx.${DOMAIN}` plus a Valkey for the bot-detection limiter, and the
documented exception to forward-auth — a prompt on every
keyword query makes a search engine unusable and breaks the OpenSearch flow.
Most settings are `SEARXNG_*` env vars on the Deployment; `settings.yml`
exists only because `general.open_metrics` has no env override. That password
is one `cluster-secrets` key with two consumers: substituted into the settings
file, and read at runtime by the `alloy` layer's explicit `searxng` scrape
through `remote.kubernetes.secret` — the annotation path cannot carry basic
auth, so the pod carries no `prometheus.io/scrape`. `GRANIAN_WORKERS` is
pinned to 1 because the engine counters live in the worker process. See
`docs/design/searxng.md`.
`glance/` (`dependsOn: traefik, traefik-middlewares, cluster-secrets`,
substituted, and the only app layer with **no `decryption`** — it carries no
`*.sops.yaml`) is the browser start page on `home.${DOMAIN}`: one stateless
pod configured by `app/config/glance.yml` plus `app/stats/stats.yml`, behind
Authelia through the shared `forward-auth` Middleware, with no basic-auth
Middleware or Secret of its own, so it opens on the LAN and tailnet devices only. The theme is the
dotfiles' ash-plus palette in monochrome. Tiles are static YAML in git,
grouped by what each service does, chosen
over Kubernetes service discovery, which wants a ClusterRole over several
namespaces and scatters each tile's metadata into the layer that owns it.
Every tile carries two URLs: a public `url` the browser follows, and an
in-cluster `.svc` `check-url` the pod probes — the cluster cannot resolve the
LAN wildcard, the same constraint that kept a blackbox probe off
`searx.${DOMAIN}`. The off-cluster probes reuse the `lan-services` headless
Services. Skylab's public sites are probed at their real URLs; its tailnet
services, which the pod cannot reach, show `up{cluster="skylab"}` from
`app/stats/skylab.yml`. `${DOMAIN}`, `${NETBOX_URL}`, `${WEATHER_LOCATION}`,
`${METACHAT_URL}` and `${JOELST_URL}` (personal or unnamed in this repo,
so encrypted in `cluster-secrets`) are the only `${}` permitted anywhere in
`glance.yml`, comments included: Glance does its own `${VAR}` expansion with
the same sigil, Flux runs first, and an unknown variable is silently blanked.
The live Prometheus widgets are Go templates, which use `$` too, so they sit
in `stats.yml`, a separate ConfigMap with substitution disabled, pulled in by
`$$include` (Flux's escape, reaching Glance as `$include`); its `${DOMAIN}` is
Glance's own, from a `DOMAIN` env var Flux substitutes into the Deployment.
Verify with `flux build kustomization glance`, which renders with the live
secrets. Two Glance-specific traps: the Traefik
tile needs `alt-status-codes: [404]` because that Service publishes only the
entrypoints and a Host-less request matches no router; and a clock must carry
no `timezones:` list, because Glance resolves named zones at startup while the
image ships no tzdata. The TrueNAS capacity bar reads CORE's unmapped collectd
names and breaks on the move to SCALE. See `docs/design/glance.md`.
`home-assistant/` (`dependsOn: traefik, traefik-middlewares, longhorn,
cluster-secrets`, substituted, no `decryption`) is the home automation
server on `homeassistant.${DOMAIN}`: one replica, `Recreate`, on
`hostNetwork` in a PodSecurity `privileged` namespace, because mDNS and
SSDP multicast do not traverse a Service and the container install
supports no other network mode. A pinned `${HOME_ASSISTANT_LB_IP}` from
the `cilium-lb` pool gives it a LAN address that survives the pod moving,
with `externalTrafficPolicy: Cluster` — Cilium announces a Service address
from every node matching the L2 policy, and `Local` would have nodes
without the endpoint drop what they receive. `/config` is a Longhorn
claim; `configuration.yaml` alone is git-owned, mounted read-only over it,
with an init container seeding `automations.yaml`, `scripts.yaml` and
`scenes.yaml` because supplying a config file stops Home Assistant writing
its own defaults and a missing `!include` target is a hard startup
failure. That init script contains no `$`: the layer is substituted, so a
shell variable would be eaten, the same trap as Glance's comments. That
file holds only `default_config:` and the includes, deliberately: an
`http:` block is migrated into `.storage` once and then ignored forever,
and a `homeassistant:` block locks ALL core config to YAML on any one of
its twelve keys, which greys out the location picker. Trusted proxies,
location and the URLs are therefore set in the UI and survive in
`.storage`, and a rebuild that wipes the volume means setting them again.
No auth middleware — Home Assistant has its own login, as do SearXNG,
Jellyfin, the four \*arr applications and qBittorrent. Two replicas are
impossible, not merely unwise. A second container, `matter-server`, is the
Matter controller: it has no login, so it listens on loopback only and the
integration's URL is `ws://localhost:5580/ws`; its fabric keys are on their own
claim. See `docs/design/home-assistant.md`.
`actual/` and `uptime-kuma/` (`dependsOn: traefik, traefik-middlewares, longhorn,
cluster-secrets`, substituted; `decryption` on `actual/` alone, for its OIDC
client secret) are Actual, the finance
manager, on `actual.${DOMAIN}`, and Uptime Kuma, a status page with no
notifications, on `uptime.${DOMAIN}`. Each is one replica, `Recreate`, a
preferred arm64 affinity and a Longhorn RWO volume (2Gi / 1Gi),
running as uid 1000 on a read-only root. Both keep SQLite on Longhorn,
never on Voyager: SQLite corrupts on NFS. Uptime Kuma pins
`UPTIME_KUMA_DB_TYPE=sqlite` and sits behind `forward-auth` with its own
login turned off in its UI, its monitors are UI state, held only in the
nightly backup, and they reach targets by `.svc` name or address because cluster DNS
cannot resolve the LAN wildcard. Actual keeps its own login and also signs in
through Authelia (OIDC). See `docs/design/actual.md` and
`docs/design/uptime-kuma.md`.
`ntfy/` (`dependsOn: traefik, traefik-middlewares, longhorn, cluster-secrets`,
substituted, `decryption`) is the push-notification server on `ntfy.${DOMAIN}`
that Grafana alerting posts to through the in-cluster Service, never the public
hostname. One replica, `Recreate`, uid 1000 on a read-only root, SQLite cache
and auth databases on a Longhorn RWO volume. Auth is deny-all with users
declared from the `ntfy-auth` Secret, whose substitution is disabled so Flux
does not strip `$` from the bcrypt hashes; the container receives only the two
hash/ACL keys, not the plaintext passwords beside them. `upstream-base-url:
https://ntfy.sh` is the iOS wake-up relay and the one third-party dependency.
A `CiliumNetworkPolicy` limits egress to cluster DNS and `ntfy.sh:443`. See
`docs/design/ntfy.md`.
`it-tools/` (`dependsOn: traefik, traefik-middlewares, cluster-secrets`,
substituted, no `decryption`) is ShareVB's maintained IT-Tools fork on
`it-tools.${DOMAIN}`, not the stale upstream: one static app pod plus four
helpers (network utils, HTML-to-PDF, cors-anywhere, a WebSocket TCP/UDP
bridge) under `/svc/<name>` on the same hostname, all behind `forward-auth`,
so `tools-settings.json` holds URLs and never a credential (the app serves it
publicly). Every helper route adds `strip-cookie`, deleting the domain-wide
Authelia cookie, because cors-anywhere forwards headers to the sites it
fetches. Traefik's `sanitizePath` turns `/https://host` into `/https:/host`
and refuses to put `//` back, so the cors route rewrites it to `host:443`;
those replacements are `$${1}` in git. `helpers-egress` allows only DNS and
the `world` entity (cluster pods, nodes and LB addresses are unreachable)
and denies TrueNAS NFS plus the Kubernetes and Talos API ports everywhere,
because the control-plane VIP is `world` to Cilium. Every `/svc/*` rule also
matches `Sec-Fetch-Site: same-origin`, so no other site can drive a helper
with the session. No Docker image downloader: Talos has no Docker
socket. See `docs/design/it-tools.md`.
`bentopdf/` (`dependsOn: traefik, traefik-middlewares, cluster-secrets`,
substituted, no `decryption`) is BentoPDF's upstream `bentopdf-simple` image
on `bentopdf.${DOMAIN}`, behind `forward-auth`: one stateless
nginx pod, uid 101 on a read-only root with three `emptyDir`s it cannot
start without. Every tool runs in the browser, and the advanced ones
(PyMuPDF, Ghostscript, CoherentPDF, OCR) load WASM from jsDelivr, a
deliberate trade-off: self-hosting it means our own image. See
`docs/design/bentopdf.md`.
`changedetection/` (`dependsOn: traefik, traefik-middlewares, longhorn,
cluster-secrets`, substituted, no `decryption`) is changedetection.io on
`changedetection.${DOMAIN}`, behind `forward-auth`, watching
product prices and stock: the app (uid 1000, 1Gi Longhorn datastore,
`Recreate`) and `sockpuppetbrowser`, a Chrome started `--no-sandbox` that only
the app may reach. Both pods fetch any URL a watch names, so
`fetchers-egress` allows DNS and the internet and denies `${LAN_PREFIX}` (the
whole LAN, from `cluster-secrets`) and the Kubernetes and Talos API ports.
Changes go to ntfy's `changedetection` topic as the write-only ntfy user
`changedetection`; its Apprise URL and the watches are UI state on the volume.
See `docs/design/changedetection.md`.
`metube/` (`dependsOn: traefik, traefik-middlewares, cluster-secrets`,
substituted, no `decryption`) is MeTube, a yt-dlp front end, on
`metube.${DOMAIN}`, behind Authelia `forward-auth`: one pod as uid 1000 on a
read-only root (the image's nightly yt-dlp update is root-only and stays off,
so a site change waits for the next image). Videos, temp files and the JSON
queue state share one NFS PersistentVolume over Voyager's own `metube`
dataset (500 GiB quota, Mapall `metube`); no Longhorn claim. `metube-egress`
allows DNS and the internet and denies `${LAN_PREFIX}` and the Kubernetes and
Talos API ports, as changedetection's does; downloads leave from the home IP,
not `media-egress`. See `docs/design/metube.md`.
`spliit/` (`dependsOn: traefik, traefik-middlewares, longhorn,
cluster-secrets`, substituted, `decryption`) is Spliit, shared expenses, on
`spliit.${DOMAIN}`, with **no auth Middleware**: the one documented exception
among services without a login, because each group is an unguessable link
meant to be shared. It has its own plain PostgreSQL 18 `Deployment` (uid 70,
`Recreate`, 2Gi Longhorn) with a `postgres-exporter`
sidecar, reachable only from Spliit and `alloy-cluster`; `secret-db.sops.yaml`
holds the password and both connection URLs, substitution disabled. Spliit
runs `prisma migrate deploy` on every start. Sure and Dawarich follow the same
one-PostgreSQL-per-app pattern until the HA database (#173). See
`docs/design/spliit.md`.
`sure/` (`dependsOn: traefik, traefik-middlewares, longhorn, cluster-secrets`,
substituted, `decryption`) is Sure, personal finance on trial against Actual,
on `sure.${DOMAIN}` with its own login and Authelia (OIDC), CSV import only (no SimpleFIN, Plaid
or OpenAI). The Rails `web` and Sidekiq `worker` are two containers of one
`Recreate` pod because both mount the RWO `sure-storage` claim; `web` runs
`db:prepare` on every start. Its own PostgreSQL (Spliit's pattern) and a
Valkey queue with `noeviction`, never `allkeys-lru`, since an evicted key is a
lost job. `RAILS_FORCE_SSL=false` keeps the `/up` probes from being redirected;
`RAILS_ASSUME_SSL=true` keeps cookies secure. Never regenerate
`SECRET_KEY_BASE`: the encryption keys derive from it. See
`docs/design/sure.md`.
`dawarich/` (`dependsOn: traefik, traefik-middlewares, longhorn,
cluster-secrets`, substituted, `decryption`) is Dawarich, location history, on
`dawarich.${DOMAIN}` with its own login and Authelia (OIDC); the phone posts over the tailnet with
an API key. One Rails container with Sidekiq embedded, whose entrypoint copies
`public_dist` into an `emptyDir` `public/` and migrates and seeds on every
start — the seed creates the admin `demo@dawarich.app` / `safepassword` on an
empty database, deleted by hand after every fresh install. Its own PostGIS
(`imresamu/postgis` 17, the multi-arch build; 5Gi, volume on the image's
`VOLUME` path `/var/lib/postgresql/data`, `PGDATA` its `pgdata` subdirectory —
mounted anywhere else, an anonymous node-disk volume hides the claim) and a `noeviction` Valkey; the Sure `TMPDIR` init container.
`APPLICATION_HOSTS` must name every `Host` it is reached by, or Rails answers
403; `/api/v1/health` is exempt, so the probes use it. Its Yabeda `/metrics`
needs basic auth, so `cluster.alloy` scrapes it explicitly on the Service name
with `DAWARICH_METRICS_PASSWORD` from `cluster-secrets`. See
`docs/design/dawarich.md`.
`paperless/` (`dependsOn: traefik, traefik-middlewares, longhorn,
cluster-secrets`, substituted, `decryption`) is Paperless-ngx on
`paperless.${DOMAIN}` with its own login and Authelia (OIDC). Documents live on Voyager's own
`paperless` dataset (Mapall user `paperless`, one NFS PersistentVolume mounted
by `subPath` as `media/`, `consume/` and `export/`; the consume folder is also
an SMB share for the scanner and is polled every 30 s, as NFS has no inotify).
The index and SQLite are on Longhorn. Rootless as uid 1000 on a read-only root,
except a root init container that chowns `/run` with `CHOWN` alone, because
s6-overlay refuses a `/run` it does not own — so the namespace stays
`baseline`. A Valkey broker; the first superuser `admin` comes from
`secret.sops.yaml`. See `docs/design/paperless.md`.
`immich/` (`dependsOn: traefik, traefik-middlewares, longhorn,
cluster-secrets`, substituted, `decryption`) is Immich, the central photo
store, on `immich.${DOMAIN}` with its own login and Authelia (OIDC,
auto-registration off), machine learning off and no ML Deployment. The library
is Voyager's own `immich` dataset (Mapall `immich`, one NFS PersistentVolume at
`/data`); its own PostgreSQL on Immich's VectorChord image is on Longhorn with
the claim at the image's `VOLUME`, `/var/lib/postgresql` (not the compose
file's `/data` subdirectory), plus a `noeviction` Valkey. The server needs
`enableServiceLinks: false`: the Service `immich` injects `IMMICH_PORT`, which
the server reads as its port. Settings are `IMMICH_CONFIG_<KEY>` env vars,
locked in the UI. The route is also on `uploads`, so the mobile app uses
`https://immich.${DOMAIN}:8443`. The API and the job worker are two
Deployments (`IMMICH_WORKERS_INCLUDE`), so a job burst cannot starve or
OOM-kill the API. `alloy-cluster` scrapes both metrics ports
(8081, 8082) explicitly. See `docs/design/immich.md`.
`guacamole/` (`dependsOn: traefik, traefik-middlewares, longhorn,
cluster-secrets`, substituted, `decryption`) is Apache Guacamole on
`guacamole.${DOMAIN}`: VNC and RDP desktops of personal computers in the
browser, no SSH by decision. Three workloads: the web app, `guacd` and its own
PostgreSQL (Spliit's pattern, schema loaded by an init container from the
Guacamole image). The header extension signs in whoever `Remote-User` names,
so the route carries `forward-auth` and the `guacamole` policy, which admits
Traefik and the pod's node and not Glance, is part of the login, with a required anti-affinity against the
`hostNetwork` workloads Home Assistant and orb-agent; `guacadmin` is
reachable by `kubectl port-forward` only. `guacd` reaches TCP 3389 and 5900 on
`${LAN_PREFIX}` and nothing else, with the servers in `cluster-secrets`
denied, and has no DNS, so a connection names an address. Connections are UI
state in the database, stored passwords in plain text. Guacamole exports no
metrics: a `sql_exporter` sidecar in the `postgres` pod serves `guacamole_*`
counts from its history tables on 9399, scraped explicitly by `alloy-cluster`
(`job="guacamole"`), never through the REST API, which needs ingress to the
web app. Pin the release tag:
`latest` is an amd64-only nightly. See `docs/design/guacamole.md`.
`orb-agent/` (`decryption`, no `dependsOn`, not substituted) is the LAN
discovery agent for NetBox Assurance: one `netboxlabs/orb-agent` replica,
`Recreate`, Fleet-managed, on `hostNetwork` in a PodSecurity `privileged`
namespace, so ARP and MAC discovery see the real LAN segment. The NetBox Labs
Console owns the scan job, its schedule and the deviations; nothing about
them lives in this repo. `dnsPolicy: Default`, because CoreDNS answers PTR
queries for the `lan-services` addresses with cluster names. The Fleet
credentials are `app/secret.sops.yaml`. See `docs/design/network-discovery.md`.
`media/` (`dependsOn: traefik, traefik-middlewares, longhorn, cluster-secrets`,
substituted) is the shared namespace for Jellyfin and the future \*arr
stack: one read-write `PersistentVolume` over the TrueNAS export, mounted at
`/media` by every workload that lives here so an \*arr import can hardlink
into the library instead of copying it. Read-write forces
`mountOptions: hard`, replacing the `soft` the old read-only volume used — a
`soft` timeout on a write that later lands on the server is silent
corruption, a risk `soft` never carried while the mount was read-only.
Jellyfin keeps read-only semantics anyway, through `readOnly: true` on its
own volumeMount rather than a second PersistentVolume. The namespace is PSA
`baseline`, not `restricted`, because the LinuxServer.io \*arr images start
as root and drop to `PUID`/`PGID` through s6-overlay. Jellyfin serves
`jellyfin.${DOMAIN}` from here at `replicas: 1`: its config volume was staged
through the NFS export out of the standalone `jellyfin/` layer on 2026-09-19,
verified, and that layer deleted. Prowlarr, Sonarr, Radarr, Lidarr, Bazarr, Seerr and
SABnzbd are deployed alongside it, each on its own Longhorn `/config` claim;
the torrent client lives in `media-downloads/`, an ordinary pod behind that
namespace's standalone `media-egress` Deployment. Seerr is the request portal on `seerr.${DOMAIN}` and, like Recyclarr,
not a LinuxServer image: it runs as uid 1000 so
its claim needs `fsGroup`, config is at `/app/config`, and probes use
`/api/v1/status/appdata` because `/api/v1/status` reaches the GitHub API. It
must be Seerr (`seerr/seerr`, the renamed Jellyseerr) and not upstream
Overseerr, which is Plex-only; mounting the claim hides the image's
`config/DOCKER` marker, and that absence is how Seerr detects the volume, so
restoring it causes the warning it looks like it would fix. Bazarr
is the one application here that ships `auth.type` null, so its UI is open
until Settings > General > Security is set to Form, and its probes use
`/manifest.webmanifest` because every catch-all path answers 401 once that is
set to Basic. SABnzbd is the Usenet client and lives here, not in
`media-downloads`, because Usenet needs no VPN; its hostname check refuses
`sabnzbd.${DOMAIN}` until a login is set, exempts the `.svc.cluster.local`
name the *arr use, and accepts the kubelet's IP `Host`, so probes hit
`/robots.txt`. Its provider credentials and API key are in `sabnzbd.ini` on
the claim, not in git — there is no env override. Recyclarr 9 is a
server: one Deployment that syncs the TRaSH quality profiles and custom
formats into Sonarr and Radarr at 04:00 from `config/settings.yml`, with no
Service or route, state on the `recyclarr-state` claim and a generated API key
it refuses to start without (nothing calls the API). Its config is a
ConfigMap with substitution disabled; instance names must be unique **across**
services. Its alerts are two Loki rules on its per-job log line, because its
sync metric's series start at the first job of each status and reset with the
pod.
See `docs/design/recyclarr.md`. Houndarr searches the \*arr for missing items in capped batches, on
`houndarr.${DOMAIN}` behind Authelia `forward-auth` in its own proxy mode. It
trusts `Remote-User` from the whole pod range, so `cnp-houndarr.yaml` is part
of the login; its instances and master key are state on `houndarr-data`. See
`docs/design/houndarr.md`. The \*arr stack's design is split across
`docs/design/media-foundation.md` (shared namespace, storage, ingress policy),
`docs/design/arr-core.md` (Prowlarr, Sonarr, Radarr, Lidarr),
`docs/design/bazarr.md`, `docs/design/seerr.md`, `docs/design/houndarr.md`,
`docs/design/sabnzbd.md`, `docs/design/media-egress.md`, `docs/design/recyclarr.md` and
`docs/design/arr-metrics.md`.
Navidrome, also in `media/`, serves the main music library to Subsonic apps
on phone and tablet; computers play the same files with foobar2000 over a
read-only SMB share. It reads Voyager's own `music` dataset (Mapall `music`,
one NFS PersistentVolume, `readOnly` at `/music`), never the media export's
`Music`, which is Lidarr's and Jellyfin's. SQLite is on Longhorn; scans are
hourly, as NFS has no inotify. It keeps its own login, with no Authelia and no
`ND_EXTAUTH_*`: Subsonic apps cannot follow the redirect, and a trusted header
would let other pods sign in as any user. The first visitor becomes the admin, so
a rebuilt `/data` needs its route removed first. See `docs/design/navidrome.md`.
`media-egress/` (`dependsOn: cilium, media-downloads`) is cluster-scoped
`CiliumClusterwideNetworkPolicy` resources gating the label
`egress.homelab/via: media-egress`: any labelled pod, in any namespace — qBittorrent
and Prowlarr both carry it — gets default-deny egress limited to DNS, the
`media` namespace, and the SOCKS5 proxy the `media-egress` Deployment exposes on
`:1055` — the label enforces that boundary on *direct* egress only (the third
rule admits the whole `media` namespace, not just the proxy) and does not
configure an app's own proxy setting. Prowlarr is the first consumer outside
`media-downloads` itself, and its searches of altHUB alone go direct, through
`media-egress-althub` and its proxy bypass list; see
`docs/design/media-egress.md`, "Egress by label".
`lancache/` (`dependsOn: cilium, cilium-lb, cluster-secrets`, substituted, no
`decryption`) is the LANCache HTTP cache the DNS chain's lancache-dns sends
game CDN names to: one `lancachenet/monolithic` replica, `Recreate`,
digest-pinned because upstream tags nothing but `latest`, amd64-only because
that is all upstream publishes, PSA `baseline` because it starts as root. A
LoadBalancer on the pinned `${LANCACHE_LB_IP}` serves port 80 (the cache) and
443 (the image's SNI passthrough — some CDN hostnames also serve HTTPS, and
lancache-dns redirects whole names, so without 443 those connections are
refused). The cache lives on its own NFS dataset (`/mnt/Voyager/lancache`,
500 GiB quota, Mapall `www-data`) with media-library's mount options;
`CACHE_DISK_SIZE` 450g keeps nginx under the quota, `UPSTREAM_DNS` is Quad9
and must never be the chain (it would resolve the CDNs to itself). The image
proxies to any Host or SNI name, so a `CiliumNetworkPolicy` limits its egress
to public addresses on 80/443 plus DNS. A missing
`LANCACHE_LB_IP` substitutes empty, Cilium hands out a dynamic address, and
every game download fails while the layer reports Ready. nginx logs only to
files on the dataset, so two follower containers (`access-log`, `error-log`;
the same image, `tail -F` to stdout) put them in Loki; the access log is the
image's `cachelog-json` and `access-log` drops the `/lancache-heartbeat`
probe lines. The follower command needs its `trap 'exit 0' TERM`: a shell as
PID 1 ignores SIGTERM and stalls every `Recreate` rollout. Hit rate is LogQL
on `Network/lancache.json`, not a metric. See `docs/design/lancache.md`.
`nebula-sync/` (`dependsOn: cilium, lan-services`, `decryption`, NOT
substituted) is an hourly `CronJob` copying the Pi-hole pair's gravity tables
(groups, adlists, domain lists, clients) one way from pihole-01 to pihole-02
through the `lan-services` names, then running gravity on pihole-02:
`FULL_SYNC=false` and no `SYNC_CONFIG_*`, because the `dns` role owns each
instance's config. The image is digest-pinned and multi-arch; the namespace
is PSA `restricted`; a `CiliumNetworkPolicy` limits egress to cluster DNS,
the two Services on 443 via `toServices`, and Uptime Kuma's push endpoint. The password is
`PIHOLE_PASSWORD` in `app/secret.sops.yaml`, a copy of
`dns_pihole_web_password` (the only source; Flux decrypts only its own
layer) that `make -C kubernetes lint` fails on if it differs, appended to `PRIMARY` and
`REPLICAS` as `$(PIHOLE_PASSWORD)` — kubelet expansion, which is why the
layer has no `postBuild`. An empty, rebuilt pihole-01 would wipe pihole-02:
commit `spec.suspend: true` first (`ansible/roles/dns/README.md`,
"Rebuilding pihole-01").
`restic-server/` (`dependsOn: traefik, cluster-secrets`, substituted,
`decryption`) is restic's `rest-server`, append-only, over Voyager's
`backups/skylab` dataset: the target of skylab's backups. It is the third and
last route allowed on the `ingest` entry point and on no other, with its own
htpasswd login. Pruning runs here, on the share, with `--keep-within`, never a
`--keep-daily` count. See `docs/design/backups.md`.
Never `kubectl delete kustomization flux-system` — prune would remove Flux
itself; use `flux uninstall`. Pruning `cilium/` removes the CNI; pruning
`traefik/` takes every route in the cluster. See `kubernetes/README.md`.

### Infrastructure Hosts

- **NUCs** (4): rumba, tango, salsa, samba — Proxmox hypervisors
- **Pis** (8): kosmos, vostok, soyuz, zond, salyut, mir, voskhod, buran
- **Kubernetes cluster** (Talos): 4 control-plane VMs + 8 worker VMs on the NUCs, plus 1 control-plane Pi (`kosmos`) + 7 worker Pis. Control plane = 5, one per physical host.

Naming theme: Hosts are named after space programs. Specific MAC addresses, LAN
IPs, and any offsite/cloud hosts live in NetBox; the static
`ansible/inventory/*.yaml.example` files document the bootstrap
fallback schema for environments without NetBox.

## Key Conventions

- Ansible collections are pinned in `ansible/collections/requirements.yaml`; Python deps in `ansible/requirements.txt`.
- Group vars in `ansible/inventory/group_vars/` (inventory-adjacent so they load for every playbook) — default SSH user is `admin` with key-based auth, overridden to `root` for the `proxmox` group during the Debian → Proxmox conversion phase.
- Jinja2 templates in role `templates/` dirs generate per-host configs (iPXE scripts, Debian preseeds, dnsmasq).
- Commit messages follow `type: Description` format (e.g., `chore: Add PXELINUX...`).
- Cluster identity (`proxmox_cluster_name`, `proxmox_cluster_leader`) is read
  from NetBox in `group_vars/proxmox.yaml`: the NUC's cluster, and the one NUC
  tagged `proxmox-leader`. The leader runs `pvecm create`; followers run
  `pvecm add <leader>`.
- Talos cluster identity lives in `roles/talos/defaults/main.yaml` — NOT a
  group_vars file — because the Talos bootstrap runs from `localhost`, which is
  not in the `talos` inventory group. NetBox is the source of truth: the
  control-plane VIP comes from the NetBox IP tagged `talos-vip`, and
  control-plane membership from the `k8s-controlplane` tag; a missing answer
  stops the render. The control plane is 5 nodes, one per physical host
  (the 4 `k8s-server` VMs + the `kosmos` Pi), so the quorum survives any single
  host failure.
- Renovate (Mend-hosted app, `renovate.json5`) opens PRs for outdated pins, grouping paired versions;
  nothing automerges. Paired versions, the Talos cap and the unmanaged pins:
  `docs/design/renovate.md`. A new pin that no built-in manager reads gets a
  `# renovate: datasource=… depName=…` comment on the line above it.
- The Talos/Kubernetes/Flux/Cilium versions have a single source of truth in
  repo-root `versions.env`. Every consumer reads it: the `talos` and `00-pxe`
  role defaults (file lookup via `role_path`), `opentofu/Makefile` (sourced →
  `TF_VAR_talos_version`), `kubernetes/Makefile` (sourced), `scripts/lint-kubernetes` (read → lint drift
  guards against `gotk-components.yaml`, the Cilium `OCIRepository` tag and the
  Alloy HelmReleases), and
  `install.sh` (sourced, with the operator tool pins `SOPS_VERSION`, `TOFU_VERSION`, `HELM_VERSION` and `HCLOUD_UPLOAD_IMAGE_VERSION`, which CI reads too). Bump it there only. The home cluster's two Image Factory schematic
  IDs (`TALOS_SCHEMATIC_ID`, `TALOS_PI_SCHEMATIC_ID`) live there too, read by
  the `talos` and `00-pxe` roles and exported to OpenTofu as
  `TF_VAR_talos_schematic_id`; both schematics carry Longhorn's
  `iscsi-tools` + `util-linux-tools` extensions. Skylab's third,
  `TALOS_SKYLAB_SCHEMATIC_ID`, adds the `tailscale` extension and is read by
  the talos role's `vars/skylab.yaml`.
