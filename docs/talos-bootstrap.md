# Talos bootstrap

How the homelab Kubernetes cluster comes up: **12 VMs** (4 control-plane
`k8s-server-*`, 8 worker `k8s-agent-*`, spread two-or-three per NUC) and
**8 Raspberry Pis** (1 control-plane, 7 worker), all running
[Talos Linux](https://www.talos.dev/).

The two hardware classes reach Talos by different routes but converge on
the same config/bootstrap flow:

| Class | Boot route | Who drives it |
| --- | --- | --- |
| VMs (amd64) | Talos **ISO** on the CD-ROM, disk-first boot order | OpenTofu (`opentofu/`) |
| Pis (arm64) | **u-boot netboot** — dnsmasq offers boot only to Pis being provisioned; u-boot fetches the Talos kernel/initramfs over HTTP ([netbooting-pis.md](./netbooting-pis.md)) | Ansible `00-pxe` role |
| both | `talosctl apply-config` → `bootstrap` → `kubeconfig` → seed Cilium → `health` | Ansible `talos` role (`playbooks/talos.yaml`) |

Both routes land each node in **Talos maintenance mode** (running from
RAM, no config, waiting on the API). The `talos` role then pushes machine
configs, bootstraps etcd, pulls the kubeconfig, seeds the CNI and waits for
every node to be Ready.

> Talos nodes run no SSH and no Python. The `talos` role therefore runs
> from the operator workstation (`connection: local`) and talks to nodes
> over the Talos API — it is **not** part of the SSH-based `make apply`
> (`02-preflights`) flow.

## Versions — one source of truth

The Talos and Kubernetes versions live in repo-root
[`versions.env`](../versions.env). **Bump them there only.** Every consumer
reads that file:

| Consumer | How it reads `versions.env` |
| --- | --- |
| `ansible/roles/talos/defaults` | `lookup('file', …)` via `role_path` (Talos, Kubernetes, and the Cilium chart it seeds) |
| `ansible/roles/00-pxe/defaults` | `lookup('file', …)` via `role_path` |
| `opentofu/` | `Makefile` sources it → `TF_VAR_talos_version`, `TF_VAR_talos_schematic_id` |
| `kubernetes/` | `Makefile` sources it → `FLUX_VERSION` / `CILIUM_VERSION` drift guards in `lint` |
| `install.sh` | sources it → the version of every tool it downloads |

The two Image Factory schematic IDs live there too (`TALOS_SCHEMATIC_ID`,
`TALOS_PI_SCHEMATIC_ID`).

Bumping a version changes nothing on running nodes — see
[Rebuild / bumping versions](#rebuild--bumping-versions).

## Topology (control plane = 5, one per physical host)

The control plane (derived from the NetBox `k8s-controlplane` tag; see
Prerequisites 2) is **5 members, each on a distinct physical host**:

- `k8s-server-01..04` — the 4 control-plane VMs, one per NUC
  (rumba/tango/salsa/samba).
- `kosmos` — one Raspberry Pi.

This is deliberate: spreading the control plane across 5 separate machines
means the kube-apiserver / etcd quorum survives any single physical host
(and the guests co-located on it) going down. 5 is also an odd etcd
quorum. Everything else in `groups['talos']` — including the other 7 Pis —
is a worker. All Pis boot from a USB→NVMe SSD (Prerequisite 4), so etcd on
`kosmos` has fast, durable storage.

## Prerequisites

1. **Workstation tooling.** `sudo ./install.sh` (installs `talosctl`,
   `kubectl`, `helm`, `tofu`, `sops`, `age`, Docker, …). Then
   `make build` and `make bootstrap-secrets` per [setup.md](./setup.md).
   `talosctl` must be on `TALOS_VERSION`'s minor; the `talos` role refuses
   to render configs with any other.
2. **NetBox records (the source of truth).** Both OpenTofu and the Ansible
   inventory read NetBox; model the cluster there:
   - **12 VMs** — `platform=talos`, each pinned to its NUC, with the
     deterministic `vm_id`/MAC/IP convention from
     `opentofu/modules/k8s-vm/main.tf` (servers `vm_id 100+N`,
     `52:54:00:00:01:NN`; agents `vm_id 200+N`, `52:54:00:00:02:NN`).
     Tag each `k8s` + `k8s-server`/`k8s-agent`.
   - **8 Pis** — set `platform=talos` so they join the `talos` group (they
     already exist as devices tagged `pxe`).
   - **Control-plane membership** — tag the 5 control-plane nodes (the 4
     `k8s-server` VMs + `kosmos`) with **`k8s-controlplane`**. The role
     derives `talos_controlplane_hosts` from this tag; everything else in
     the `talos` group is a worker. (`talos_controlplane_netbox_tag`.)
   - **Control-plane VIP** — reserve a free LAN IP in NetBox and tag it
     **`talos-vip`**. The role looks it up for the kube-apiserver endpoint.
     (`talos_vip_netbox_tag`.)

   Confirm grouping: `ansible-inventory -i ansible/inventory --graph talos`
   should list all 20 nodes.
3. **No DHCP reservations needed.** dnsmasq runs in proxy mode (it does not
   assign IPs), so a node in maintenance mode has whatever lease the LAN's
   DHCP server gave it. The `talos` role finds it by ARP-scanning for the
   node's NetBox MAC, and the generated machine config pins the node to its
   NetBox IP via a MAC `deviceSelector` on install. (Override the maintenance
   address per node with `-e talos_node_ip=<ip> --limit <host>` if needed.)
4. **All Raspberry Pis boot from a USB→NVMe SSD**, not the SD card. etcd
   and the kubelet are write-heavy; SD cards wear out and are slow. The
   role installs Talos to `/dev/sda` (where the USB SSD enumerates) on
   every node. Attach the SSD before netbooting.

   The enclosures' Realtek RTL9210 bridge is a known hazard on upstream
   kernels: driven by UAS, sustained writes kill the Pi 4's xHCI controller
   ("Host System Error … HC died") and the disk disappears mid-install.
   Ubuntu survives only because the downstream Raspberry Pi kernel carries
   VL805 workarounds. The quirk `usb-storage.quirks=0bda:9210:u` is
   therefore applied twice: on the netboot cmdline for the installer
   (`talos_pi_usb_storage_quirks` in `00-pxe`), and baked into the Pi
   Image Factory schematic for the installed system (a Talos ≥ 1.10 install
   boots a UKI whose cmdline is fixed at build time). A different enclosure
   needs its own `VID:PID:u` in both places — see
   [`docs/design/talos-image-schematics.md`](design/talos-image-schematics.md).

5. **Raspberry Pi bootloader EEPROM (one-time, per Pi).** A Pi 4 netboots a
   kernel, not an EFI application, so the `00-pxe` role serves it a
   purpose-built u-boot over TFTP; the Pi only needs its EEPROM told to try
   the network first. That is the first step of the cutover playbook, which
   `make talos` runs for every Pi still on its old OS:

   ```bash
   make -C ansible check-pi-cutover EXTRA_VARS='{"pi_cutover_hosts": ["<Pi>"]}'   # dry run
   make -C ansible apply-pi-cutover EXTRA_VARS='{"pi_cutover_hosts": ["<Pi>"]}'   # stages BOOT_ORDER=0xf42, then installs
   ```

   `0xf42` reads right-to-left: network, then USB, then restart. The change
   is flashed by the firmware on the next boot; the current OS stays on the
   USB SSD as the fallback, so nothing is lost if netboot fails. From then
   on **dnsmasq decides per boot**: a Pi listed in `talos_pi_provision_hosts`
   is offered network boot and lands in Talos maintenance mode; any other Pi
   is ignored, times out, and boots whatever is on its disk. The PXE server
   is therefore never a boot dependency for the cluster — except while the
   temporary Talos 1.13 steady state is in effect, see
   [`design/pi-netboot-steady-state.md`](design/pi-netboot-steady-state.md).

   The netbooted kernel/initramfs and the on-disk installer must be the same
   Image Factory build: `talos_pi_schematic_id` (sbc-raspberrypi overlay +
   the USB quirk) is read by both roles from `versions.env`. The x86 VMs
   install from a schematic too
   (`talos_schematic_id`) — from Talos 1.14 installers come only through
   the Image Factory.

   References: Talos
   [single-board computers / rpi_generic](https://www.talos.dev/latest/talos-guides/install/single-board-computers/rpi_generic/),
   Raspberry Pi
   [bootloader configuration / BOOT_ORDER](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#BOOT_ORDER).

## Step 1 — boot the VMs (OpenTofu)

`opentofu/resources/*/talos.tf` stages the Talos amd64 ISO on each NUC;
`main.tf` attaches it to every k8s VM with disk-first boot order and
`started = true`. First boot finds a blank disk and falls through to the
ISO → maintenance mode. After install, the disk boots and the ISO is
ignored (no detach needed).

```bash
make -C opentofu check        # review the plan
make -C opentofu apply        # download ISO, create/boot the 12 VMs
```

> The first `apply` on a node that has no Talos ISO yet fails with the
> bpg/proxmox provider's *"Provider produced inconsistent final plan"*: the
> VM attributes depend on the ISO's id, which is only known once the ISO
> resource exists. The ISO does get created; run `apply` a second time and
> the VM changes go through cleanly. Scope runs with `LIMIT=<nuc>`.

## Step 2 — netboot the Pis (Ansible PXE)

The `00-pxe` role builds a netboot u-boot for the Pis, stages the Talos
arm64 kernel (unwrapped from its EFI zboot container) and initramfs, and
renders one shared u-boot dispatcher. dnsmasq offers "Raspberry Pi Boot"
only to the Pis in `talos_pi_provision_hosts`. The whole cutover — EEPROM,
gate, reboot, install, disk boot — is one command per batch:

```bash
make -C ansible apply-pi-cutover EXTRA_VARS='{"pi_cutover_hosts": ["Zond", "Mir"]}'
```

[netbooting-pis.md](./netbooting-pis.md) has the boot chain hop by hop and
the troubleshooting guide. The manual equivalent, if you want to watch each
step:

```bash
# Flag the Pi(s) to (re)install, then reboot them (SSH while on Ubuntu,
# `talosctl reboot` once on Talos, or a power-cycle).
make -C ansible apply-pxe TAGS=pxe-server EXTRA_VARS='{"talos_pi_provision_hosts": ["Buran"]}'
ssh admin@<buran-ip> sudo reboot
```

The Pi's firmware TFTPs `start4.elf` → `config.txt` → `u-boot.bin` (plus
`fixup4.dat` and the board DTB); u-boot fetches `/boot/uboot.scr` over HTTP,
then the kernel and initramfs, and `booti`s into maintenance mode. Follow along with `docker logs -f files-dnsmasq-1`
(DHCP/TFTP) and `docker logs -f files-caddy-1` (HTTP fetches — the only
telemetry, as the Pis have no serial console). Once the node is installed
(Step 3), take it out of the list and re-apply; on its next boot dnsmasq
ignores it and it boots Talos from the SSD:

```bash
make -C ansible apply-pxe TAGS=pxe-server EXTRA_VARS='{"talos_pi_provision_hosts": []}'
```

> `TAGS=pxe-server` runs only the PXE-server plays. Without it `pxe.yaml`
> also tries to Wake-on-LAN every PXE host and waits for it to reboot — Pis
> cannot be woken that way. (Don't use `LIMIT=localhost` for this: it skips
> the play that loads each NUC's SOPS `root_password`, and the preseed render
> then fails.)

Watch a node land in maintenance mode:
`talosctl -n <ip> --insecure dmesg | tail` (or the Proxmox/Pi console).

> **All of Steps 1–3 are one command from the repo root: `make homelab`.**
> Each stage is a no-op on a healthy fleet, so it is also the way to
> converge a drifted one. The steps below are the same thing taken apart.

## Step 3 — configure + bootstrap the cluster (Ansible Talos role)

Once **every** node is in maintenance mode:

```bash
make -C ansible check-talos   # dry run
make -C ansible apply-talos
```

Run it with **all** tags (or `TAGS=config,bootstrap,kubeconfig,cni,health`):
the `config` step derives the control-plane list and the VIP from NetBox;
running `bootstrap`, `cni` or `health` alone falls back to the role's
literal defaults.

This runs `playbooks/talos.yaml`. Configs are rendered with plain
`talosctl` from patches templated off NetBox, which stays the source of
truth (`docs/design/talos-machine-config.md`):

1. **config** (localhost, once) — resolves the VIP, its prefix length and
   control-plane membership from NetBox (see Prerequisites 2), generates
   the SOPS-encrypted secret bundle on first run (commit
   `ansible/roles/talos/files/secrets.sops.yaml` afterwards), renders the
   patches, and runs `talosctl gen config` + `machineconfig patch` →
   `ansible/.talos/clusterconfig/`.
2. **apply** (per node) — `talosctl apply-config --insecure` of each
   node's generated config to its maintenance IP. Nodes install to disk
   and reboot into secured mode.
3. **bootstrap** (localhost, once) — `talosctl bootstrap` etcd on the
   first control-plane node.
4. **kubeconfig** (localhost, once) — merges the cluster context into your
   `~/.kube/config` (other clusters' contexts are preserved).
5. **cni** (localhost, once) — the machine config ships no CNI (no flannel,
   no kube-proxy), so nothing can schedule yet. `helm install` seeds Cilium
   into `kube-system` from `kubernetes/clusters/homelab/cilium/app/values.yaml` at
   `CILIUM_VERSION` — only if the release is absent. Flux adopts and owns
   it afterwards (`kubernetes/clusters/homelab/cilium/`); this step never touches an existing
   release. Why this shape: [`design/cilium-bootstrap.md`](./design/cilium-bootstrap.md).
6. **health** (localhost, once) — `talosctl health` until etcd, the
   apiserver and every node are Ready. Last, because Ready needs the CNI.

From any other machine with `kubectl` and SSH to the operator (your
workstation, say), pull the same context into your own `~/.kube/config`
without installing Talos tooling — existing contexts win on a clash and
your current context is left alone:

```bash
make -C ansible kubeconfig OPERATOR_SSH=<user>@<operator>
kubectl --context homelab get nodes
```

> `apply-config --insecure` only works in maintenance mode. Re-running
> `apply-talos` against already-installed nodes will (harmlessly) report
> them as past maintenance mode and skip them. For day-2 config changes,
> use the secured path:
> ```bash
> talosctl --talosconfig ansible/.talos/clusterconfig/talosconfig \
>   apply-config --nodes <ip> \
>   --file ansible/.talos/clusterconfig/homelab-<host>.yaml
> ```

> **The render is not covered by CI.** Validate a rendered config locally
> with `talosctl validate --config ansible/.talos/clusterconfig/homelab-<host>.yaml --mode metal`.
> For a running node, the proof is a read-only
> `talosctl apply-config --dry-run` against it; see
> `docs/design/talos-machine-config.md` "Changing the render".

## Step 4 — Flux

Cluster up, kubeconfig in hand:

```bash
make -C kubernetes
```

installs Flux CD from the committed manifests and points it at this repo's
`main`; from then on
[`kubernetes/clusters/homelab/`](../kubernetes/clusters/homelab/) is
reconciled by Flux.
Its first reconcile adopts the Cilium release Step 3 seeded (same name,
same values; expect one rolling restart of the Cilium pods as Flux re-labels
them with its digest-suffixed chart version); LoadBalancer pool and workloads
follow as further layers. Part of `make homelab`; see the
[`kubernetes/README.md`](../kubernetes/README.md).

## In-place upgrade / day-2 config

Config changes and same-minor image changes (a patch bump, a schematic
change such as new system extensions) do not need a reinstall:

```bash
make -C ansible apply-upgrade EXTRA_VARS='{"upgrade_hosts": ["k8s-agent-01"]}'   # canary
make -C ansible apply-upgrade EXTRA_VARS='{"upgrade_hosts": "all"}'
```

> The Pi netboot asset refresh republishes the shared `uboot.scr`, so every
> Pi's *next* boot already uses the new build — the canary above proves the
> reboot path, not the assets.

`playbooks/upgrade.yaml` regenerates the configs, refreshes the Pi netboot
assets if a Pi is targeted, then per node — VM workers, worker Pis,
control-plane VMs, `kosmos`, one at a time — pushes the config over the
authenticated API (`apply-config`, no reboot for kubelet/label/install-image
changes), and if the node is not yet on `versions.env`'s build: VMs
`talosctl upgrade` (drain, A/B image swap, reboot, EPHEMERAL kept), Pis
`talosctl reboot` into the refreshed netboot image (they never boot their
disk — [`design/pi-netboot-steady-state.md`](design/pi-netboot-steady-state.md)).
Each node must be Ready and the cluster healthy before the next. Re-running
is a no-op. Budget 3–4 min per node.

**With Longhorn installed** (`kubernetes/clusters/homelab/longhorn/`), a VM's drain blocks on
Longhorn's instance-manager PodDisruptionBudgets while the node holds a
volume's last healthy replica — the roll then fails at the 15 m timeout
rather than proceeding, which is the safe outcome. A Pi reboot drains
nothing: its replicas go offline and rebuild afterwards. The roll waits,
after each node, for every volume to leave `degraded`/`faulted` (30 min
budget) before moving on — no manual watching of
`kubectl -n longhorn-system get volumes.longhorn.io` required. Prefer small
`upgrade_hosts` batches once volumes exist.

Multi-minor jumps still go through the rebuild below — Talos tests upgrades
between adjacent minors only.

The control-plane metrics patch
(`templates/patches/controlplane.yaml.j2`: `bind-address: 0.0.0.0` for scheduler and
controller-manager, `listen-metrics-urls: http://127.0.0.1:2381` for etcd) goes
out with `apply-upgrade` on the five control-plane nodes, but the play only
reboots a node when its Talos build changes; on an unchanged build it pushes
the config and Talos restarts the scheduler and controller-manager static
pods on the spot, while etcd reads its arguments only at start and Talos
refuses `talosctl service etcd restart` ("doesn't support restart operation
via API"). So follow it with one graceful reboot per control-plane node,
`talosctl -n <ip> reboot --wait`, checking `talosctl etcd status` and the
node's Ready condition before the next. After each, `up{job="etcd"}` for
that node is 1 (the node-local Alloy scrapes etcd on loopback, so a `curl`
of `:2381` from the LAN is refused) and `curl -k
https://<control-plane-ip>:10259/metrics` returns 403 (listening and
authenticating, not a connection refusal).
`docs/design/observability.md`.

## Rebuild / bumping versions

Talos only tests upgrades between adjacent minors and Kubernetes moves one
minor at a time, so a cluster that has fallen several releases behind is
quicker to **reinstall** than to walk forward (for anything smaller, see
"In-place upgrade" above). The pipeline reinstalls a node only from
maintenance mode, and nothing in `make homelab` puts an installed node back
there (`apply-config --insecure` is refused, `pi-cutover` skips Pis without
SSH). `make -C ansible apply-reset` is the missing step. From the operator:

**With Longhorn installed, `--wipe-mode all` destroys every replica on the
wiped nodes** — `"reset_hosts": "all"` deletes every volume in the cluster.
Back up first and reset storage nodes one at a time; see
[`design/longhorn.md`](design/longhorn.md) "Failure modes".

```bash
# 1. versions.env: TALOS_VERSION, KUBERNETES_VERSION (check the Talos
#    support matrix — each Talos minor supports a window of k8s minors).
sudo ./install.sh                              # talosctl / kubectl at the new versions

# 2. Prove the config generates before touching a node.
make -C ansible apply-talos TAGS=config        # renders ansible/.talos/ — touches no node (--check would skip the write)
talosctl validate --mode metal -c ansible/.talos/clusterconfig/homelab-<host>.yaml

# 3. New ISO on every NUC. Replaces the ISO resource and re-points each VM's
#    CD-ROM in place — the VMs keep running the installed system for now.
make -C opentofu check && make -C opentofu apply

# 4. Wipe. Opens the Pi netboot gate (fetching the new netboot assets),
#    resets every node with --wipe-mode all, waits for all of them to
#    reappear in maintenance mode, closes the gate.
make -C ansible apply-reset EXTRA_VARS='{"reset_hosts": "all"}'

# 5. Reinstall: same as a first build. The secret bundle is reused, so
#    the cluster CA and your kubeconfig/talosconfig survive.
make homelab
```

A subset works the same way (`"reset_hosts": ["Zond", "k8s-agent-01"]`);
for the whole fleet the control plane goes down with everything else, so
expect a full etcd bootstrap. Commit the refreshed `opentofu/resources/*/`
state files afterwards. If a VM lands at the UEFI shell instead of the ISO
after the wipe (stale OVMF boot entry), recreate that one VM with
`tofu apply -replace=module.<vm>.module.vm.proxmox_virtual_environment_vm.vm`
— `vm_id`/MAC are derived, so nothing else changes.

## Skylab

Skylab is a separate single-node cluster on Hetzner; every step names it
with `CLUSTER=skylab`, and every step is a full outage of its apps. Roll it
only after the home cluster has taken the same `versions.env` and is
healthy. Design: [`design/skylab-upgrades.md`](design/skylab-upgrades.md).

In-place upgrade (one Talos minor, one Kubernetes minor). The play renders
the config itself, at the running Kubernetes version, so `upgrade-k8s` alone
moves Kubernetes:

```bash
make -C ansible check-upgrade CLUSTER=skylab EXTRA_VARS='{"upgrade_hosts": "all"}'
make -C ansible apply-upgrade CLUSTER=skylab EXTRA_VARS='{"upgrade_hosts": "all"}'
```

`upgrade-k8s` fails after 20 minutes. It stops before changing anything if
it fails during its image pre-pull: pull the image it names with
`talosctl image pull --namespace system <image>` (kubelet) or
`--namespace cri` (control plane), then run `apply-upgrade` again.

Rebuild (multi-minor Talos jump, or a broken node):

```bash
# 1. Tailscale admin console: remove the skylab device, so the new
#    server takes the same MagicDNS name.
make -C opentofu skylab-rebuild                # image, render, replace
# 2. Wait for skylab to appear on the tailnet.
make -C ansible apply-talos CLUSTER=skylab     # bootstrap, Cilium seed, health
make -C kubernetes CLUSTER=skylab
make -C kubernetes probe CLUSTER=skylab
```

After a Cilium or coturn bump reconciles on skylab:
`make -C kubernetes probe CLUSTER=skylab`.

## Recovery

- **Lost `ansible/roles/talos/files/secrets.sops.yaml`.** The cluster CA
  and join tokens are gone; you cannot add nodes or regenerate matching
  configs. Recovery is a cluster rebuild: `make -C ansible apply-reset`
  every node (see above), delete `ansible/.talos/`, and re-run from Step 1.
- **A node won't leave maintenance mode.** Check it actually received its
  reserved DHCP IP and that `ansible/.talos/clusterconfig/homelab-<host>.yaml`
  exists; re-apply just that host with `--limit <host>`.
- **Nodes stay `NotReady` after bootstrap.** No CNI: check
  `kubectl -n kube-system get ds cilium`. If it is missing the seed did not
  run (helm not installed? `kube-system` release absent?) — re-run
  `make -C ansible apply-talos TAGS=config,cni,health`. If it exists but its
  pods crash, `kubectl -n kube-system logs ds/cilium -c cilium-agent`; the
  usual culprit is a values change that Talos rejects (capabilities, cgroup).
- **etcd unhealthy after bootstrap.** Confirm the control-plane VIP is free
  on the LAN and not handed out by DHCP, and that every control-plane
  node's config carries it (the render writes it from the `talos-vip`
  NetBox IP into `Layer2VIPConfig` and `machine.certSANs`, in
  `templates/patches/node.yaml.j2` and `controlplane.yaml.j2`).
- **A node returns from a hard power-off (OOM kill, power cut) with
  `exec format error` or other odd container failures.** containerd's
  content store can hold blobs that were never fsynced; image digests match
  a healthy node, so `talosctl image remove` + re-pull just reuses the same
  bad blob — removing both the tag and the digest reference, rebooting and
  pulling again did not help either (2026-09-14). Wipe EPHEMERAL:
  `talosctl reset --system-labels-to-wipe EPHEMERAL --graceful --reboot
  --wait` (STATE and the machine config survive; a control-plane node
  leaves and rejoins etcd; a worker was back Ready 30 s after the reboot).
  With Longhorn installed, also re-register the node's stale-`diskUUID`
  Longhorn disk in this order, each step a `kubectl patch` on the
  `nodes.longhorn.io` record: set the stale disk entry's own
  `allowScheduling: false` (the node-level flag is not enough: "Please
  disable the disk … first"), JSON-patch-remove the entry, then add a fresh
  entry with a new name and the same path (adding it first fails with
  "duplicate disk paths"). The validating webhook may need a retry: "spec
  and status of disks … are being syncing". Details in
  [`design/longhorn.md`](design/longhorn.md) "Failure modes".
