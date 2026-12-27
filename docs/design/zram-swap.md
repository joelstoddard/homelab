# zram swap on the Proxmox hosts

Why the hypervisors run a compressed in-RAM swap device, how it is tuned, and
which dial to turn if guest latency suffers.

## Problem

The NUCs install without swap: the preseed sets
`partman-basicfilesystems/no_swap` and wipes any swap signature it finds
(`ansible/roles/00-pxe/templates/preseed-debian.cfg.j2`). A hypervisor with no
swap leaves the kernel one response to memory pressure — the OOM killer — and
it picks the largest anonymous consumer, which on these hosts is always a QEMU
process.

On 16 GB NUCs carrying 4 + 5 + 5 GB of Talos VMs with ballooning off, that
came due repeatedly over September 2026:

| Date | Host | Killed |
| --- | --- | --- |
| 2026-09-07 | rumba | operator VM (during the Cilium rebuild) |
| 2026-09-11 | rumba | `k8s-server-01` (observability stack landed) |
| 2026-09-11 | rumba | `k8s-agent-02` (Beyla, ~360 MiB a node) |
| 2026-09-12 | salsa | `k8s-agent-06` |
| 2026-09-13 | rumba | `k8s-agent-01` |

A hard kill is not a restart. It can leave a corrupt Talos image behind that
survives an image remove and a re-pull, and only an EPHEMERAL wipe clears it
(`docs/talos-bootstrap.md`, "Recovery"), so each event costs a node rebuild.

Right-sized VMs and a balloon minimum on every worker are the fix (the
overcommit and ballooning sections below). zram is the floor underneath
both: somewhere for the kernel to reclaim to before it starts killing
guests.

## Design

`systemd-zram-generator` (Debian trixie main, so it is in the Proxmox VE 9
base) reads `/etc/systemd/zram-generator.conf` at every daemon-reload and
emits a `dev-zram0.swap` unit wired into `swap.target`. The package is
declarative and ships as part of systemd's own ecosystem, so there is no init
script to maintain and nothing to enable — a generated unit cannot be
`systemctl enable`d and does not need to be.

Settings live in `ansible/roles/02-preflights/defaults/main.yaml`:

| Setting | Value | Reason |
| --- | --- | --- |
| `zram_size` | `ram` | A virtual cap, not a reservation. The device costs physical RAM only for what it actually holds, after compression. |
| `zram_compression_algorithm` | `lz4` | Swapping live guest RAM is latency-bound, not throughput-bound. lz4 reaches a lower ratio than zstd and decompresses several times faster. |
| `zram_swap_priority` | `100` | Above any disk swap added later, so zram always fills first. |
| `zram_swappiness` | `180` | The kernel maximum is 200. A high value reclaims anonymous pages ahead of page cache, which is correct when swap is RAM-backed and faster than the disk the cache would be re-read from. |
| `zram_page_cluster` | `0` | zram is genuinely random access. Swap readahead only spends cycles decompressing neighbouring pages that nothing asked for. |

Scope is the `proxmox` group — the four NUCs. The DNS chain's LXCs are excluded: an
unprivileged container cannot load the module, and its swap belongs to the
host. The Talos guests are out of scope too: Talos 1.13 cannot create a zram
device, and its own swap support is zswap in front of a disk swap volume
(`SwapVolumeConfig` + `ZswapConfig`), which these guests do not configure.

The tasks sit in `02-preflights` rather than in the `proxmox` library because
this is generic Debian hygiene, alongside `resolv.yaml`. Only the group gate
is Proxmox-specific.

### Consequences

- **The kernel now pages cold guest RAM out continuously**, not only under
  pressure. That is what swappiness 180 buys, and it is also the risk: etcd
  runs on the five control-plane nodes and Raft is sensitive to fsync latency.
  If leader elections start appearing in the etcd logs with no matching
  network fault, lower `zram_swappiness` to 100 and re-apply. That is the
  first dial, and it is one variable.
- **Changing the config restarts the swap device, and the restart runs
  `swapoff`.** swapoff pulls every stored page back into uncompressed RAM,
  which is the worst available move on a host that is already short of
  memory. Re-tune when the host is quiet, or reboot it instead. The first
  apply is safe: there is nothing stored yet.
- **Swap usage needs no new monitoring.** The Alloy unix exporter on each NUC
  already ships meminfo, so `node_memory_SwapTotal_bytes` and
  `node_memory_SwapFree_bytes` reach Prometheus the moment the device exists
  (`docs/design/observability.md`).
- **Disk swap stays off.** The preseed is unchanged; a fresh install picks up
  zram from `02-preflights` instead of getting a swapfile on the boot SSD.

### Rejected

- **A disk swapfile** (`geerlingguy.swap`). NVMe swap is orders of magnitude
  slower than compressed RAM and writes guest memory churn onto the boot SSD.
- **`zram-tools`.** A shell init script, where the generator is declarative
  and already part of systemd.
- **zstd compression.** A better ratio, but the extra decompression latency
  lands directly on the critical path of a guest page fault.
- **zswap in front of a disk swapfile.** zswap's one gain over zram is
  writing cold pages out to disk when its pool fills. Over 7 days in
  November 2026 the zram device peaked at 1.6 GB of 16 GB, with host memory
  PSI under 0.03 %, so the pool never comes near full. The cost is the disk
  swapfile rejected above, plus writeback I/O with no pressure behind it.
  Revisit when the compressed share nears the 3 × 6 GB row of the
  overcommit table: there zram fills with cold pages it can never evict.
- **Swap on the Talos agents.** Talos offers only zswap over a
  `SwapVolumeConfig` partition. The agents' EPHEMERAL spans the whole disk,
  so making room means wiping all eight and rebuilding their Longhorn
  replicas. Guest swap would also land on the same NUC SSD, behind the
  balloon and host zram, and host zram would recompress the guest's already
  compressed pool. Under kubelet `LimitedSwap` only Burstable pods swap.
- **More host RAM, and right-sized VMs.** Both correct. The VMs were sized
  afterwards; more host RAM is a purchase rather than a task, and remains the
  only way to fit another guest. zram is what runs until then, and it stays
  useful afterwards.

## Deliberate overcommit: agents at 5 GB

With zram in place the hosts can carry more guest memory than they have
physical RAM. The worker VMs are 5000 MB in NetBox; the four control-plane
VMs are 4000.

### Why 5000 MB

The 4000 MB agents OOMed while Beyla and the larger Alloy pods ran
(`docs/design/observability.md`, "The observability diet"). After the diet,
over 10 days at 6000 MB, the agents peaked at 2.05–2.95 GB used (MemTotal
minus MemAvailable) of the 5.75 GB they see, with no guest swap and no OOM
kill. At 5000 MB a guest sees 4.77 GB, which leaves about 1.8 GB above the
highest peak.

The 1 GB per agent is mostly page cache, and it is the room the DNS chain's
containers need (`docs/design/dns-chain.md`). The room is demand, not free
RAM: a guest fills its allocation with cache over days, so a host settles
at near-zero MemAvailable and zram holds the difference. Day 1 after a
power cycle is therefore an upper bound, not the steady state:

| tango | 6000 MB agents | 5000 MB agents, day 1 |
| --- | --- | --- |
| Host MemAvailable | 109 MB (lowest 41 MB) | 1431 MB (lowest 1425 MB) |
| zram, uncompressed | 5674 MB | 1249 MB |
| Host PSI memory, highest 5 min | — | 0.00 % |

The steady state is the next table's 4 + 5 + 5 row. Six DNS containers
allocated 3–6 GB across the four NUCs add 0.75–1.5 GB of demand per host,
which puts the compressed share at 18–26 %: under the 31 % that 6000 MB
agents carry with memory PSI at 0.00 %. An LXC's allocation is a cgroup limit
rather than touched memory, so their real demand is lower.

### The measurement it rests on

A cgroup squeeze on a live worker (`memory.high` on its `qemu.slice` scope,
768 MB, 60 s) pushed 855.7 MB of real Talos guest memory into zram and it
compressed to 339.3 MB:

| | |
| --- | --- |
| Compression ratio | **2.52x raw, 2.32x effective** (allocator overhead included) |
| Host PSI `some` during reclaim | 0.00 → 1.75 % |
| Kubernetes impact | none — node stayed Ready, no pod disruption |

Guest memory is mostly page cache, which is both the coldest thing on the
node and the most compressible. Repeat the squeeze after any workload shift
that changes that mix.

### What the ratio allows

Fitting demand `W` into physical `T` needs `S` swapped at ratio `r`, where
`(W − S) + S/r ≤ T`. At the measured 2.32x, on a 15.5 GB host carrying
~2.3 GB of Proxmox itself:

| Per-host config | Demand | Compressed | Share of guest RAM |
| --- | --- | --- | --- |
| 3 × 4 GB | 14.3 GB | — | 0 % |
| **4 + 5 + 5** | 16.3 GB | **1.4 GB** | **10 %** |
| 4 + 6 + 6 | 18.3 GB | 4.9 GB | 31 % |
| 3 × 6 GB | 20.3 GB | 8.4 GB | 47 % |
| 3 × 8 GB | 26.3 GB | 19.0 GB | 79 % |

79 % leaves ~1.7 GB resident per VM, which is thrashing rather than
headroom — 8 GB per VM is not available on a 16 GB host at this ratio.

### Why the control plane is excluded

etcd is the one workload that must stay fully resident: Raft is sensitive to
fsync latency, and compressed pages on the critical path show up as leader
elections. Keeping the control-plane VMs at 4000 MB also keeps one
uncompressed node per physical host. The same reason keeps them off the
balloon: a balloon takes guest pages away outright, which etcd survives no
better than having them compressed. `playbooks/resize.yaml` refuses
control-plane targets unless `resize_allow_controlplane` is set.

### The failure mode to watch

kubelet advertises the guest's full memory and cannot see host overcommit, so
the scheduler will pack pods the host may not be able to back. When a host
runs out, the OOM killer takes a QEMU process — the whole node, not a pod —
and Kubernetes handles node loss far worse than eviction. zram is what makes
that unlikely rather than impossible; the overcommit is deliberately kept to
10 % of guest RAM to preserve the margin, and new guests on the hosts raise
it.

Watch host PSI (`some` sustained above a few per cent), zram `DATA` against
the 15.5 GB device, and per-service latency from Traefik's `traefik_service_request_duration_seconds` histogram.
Roll back by returning NetBox to 6000 MB and re-running the resize; the
resize treats a guest that sees more than NetBox as a shrink and cycles it.

## Ballooning the workers

Without a balloon device the host cannot take back guest memory: a worker
fills its 5000 MB with page cache over days and zram has to hold the
difference. Each worker VM therefore carries a virtio balloon with a
4500 MB minimum (`memory.floating` in `opentofu/modules/vm`, set by
`opentofu/modules/k8s-vm` from the VM's role); the control-plane VMs carry
`floating = 0`, which removes the device. Proxmox's autoballooning
(`pvestatd`) keeps host memory use at 80 %: above it, balloons inflate
towards their minimums, below it they deflate back towards `memory`. Talos
loads `virtio_balloon` whenever the device exists.

### Why 4500 MB

The hosts sit above 80 % at all times, so the minimum is what a worker gets,
not a floor it rarely reaches. At a 4000 MB minimum a guest sees 3.95 GB. On
2026-12-26 a worker used 3.44 GB of that, and the 0.5 GB left did not hold
the program files its pods were running: they were evicted and re-read at up
to 2.6 GB/s. 4500 MB adds 0.5 GB of page cache per worker.

The cost is 1 GB of demand per host. With 4000 MB minimums the hosts had at
least 1.0 GB MemAvailable over the week before, held at most 1.5 GB in zram,
and showed memory PSI of 0.02 %; zram has carried 5.7 GB uncompressed at
0.00 % (the overcommit section above). Salsa has the least room.

### The trial it rests on

k8s-agent-01 on rumba, at `memory: 5000` and `balloon: 4000`, power-cycled:

| | Before | Ballooned, day 1 |
| --- | --- | --- |
| Host MemAvailable | 1096 MB | ~2200 MB |
| Guest MemTotal | 4768 MB | 3768 MB |
| Guest MemAvailable | — | ~2450 MB |
| Guest PSI memory | — | 0.00 |
| OOM kills | — | none |

Autoballooning reclaimed straight to the minimum. Like the overcommit table,
day 1 overstates the gain: the rest of the host's guests still fill their
caches over the following days, and whenever host use drops under 80 %
the balloons deflate and the worker's cache grows back. Judge it on host
MemAvailable and zram `DATA` after several days with every worker
ballooned.

### Rolling it back

Set `balloon_min_mb` to 0 in `opentofu/modules/k8s-vm`, `make -C opentofu
apply`, then `make -C ansible apply-resize EXTRA_VARS='{"resize_hosts":
"agents"}'`. Removing the device pends until a power cycle like adding it
does.

### Applying a geometry change

Proxmox holds a memory change, and adding or removing a balloon device, as a
PENDING config: the running QEMU process keeps its old geometry and a
guest-side reboot re-enters the same process, so only a full stop and start
applies it. `reboot_after_update` is therefore
`false` in `opentofu/modules/vm` — the provider's own reboot is a hard
`qmstop` + `qmstart` fired at every changed VM in parallel, which is the hard
kill that can leave a corrupt Talos image behind (`docs/talos-bootstrap.md`,
"Recovery").

A new balloon minimum is not pending, yet it does not reach a running guest
either. Proxmox shows it as the current value, but sends it to QEMU only when
autoballooning is off (`shares: 0`) or when the VM starts, and `pvestatd`
never grows a balloon while the host is above 80 %. Compare `balloon` with
`balloon_min` in `qm status <vmid> --verbose`: the guest is below its minimum
while the first is the smaller.

To raise a running guest without a restart, run this on its NUC after the
apply:

```bash
pvesh create /nodes/$(hostname)/qemu/<vmid>/monitor --command "balloon 4500"
```

`pvestatd` then holds the balloon at the new minimum. `qm monitor` is
interactive and hangs in a script.

So `tofu apply` only writes the config, and
`make -C ansible apply-resize EXTRA_VARS='{"resize_hosts": "agents"}'` picks
it up: halt, stop, start, one node at a time, gated on node Ready, no
degraded Longhorn volume, and cluster health — the same gates
`playbooks/upgrade.yaml` uses. It verifies the guest's own reported total
afterwards, because a node returning proves only that it booted.

The resize reads each VM's config on its NUC (`pvesh get
/nodes/localhost/qemu/<vmid>/pending`). Any pending key forces the cycle,
since a balloon device leaves `memory` unchanged. Otherwise a guest is
sized when it sees between its running balloon minimum (or `memory`, with
no balloon) and NetBox `memory`, less `talos_resize_tolerance_mb` for the
firmware reservation; the same check, with nothing left pending, is the
verification after the cycle (`ansible/roles/talos/tasks/resize-decision.yaml`).
