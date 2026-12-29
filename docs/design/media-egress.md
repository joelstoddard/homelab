# VPN egress in `media-downloads`

The `media-egress` Deployment owns this namespace's route to the internet: a Tailscale
tunnel to a Mullvad exit node, an nftables kill switch scoped to its own
network namespace, and a SOCKS5 listener on `:1055` served by a separate
`gost` container. It runs no other application of its own. `media-downloads`
(`docs/design/media-foundation.md`, "Two namespaces") is `privileged`
PodSecurity for `NET_ADMIN` — needed by three containers:
`killswitch` and `iprules` to program the netns, and `tailscale` itself to
program routes into `tailscale0`. qBittorrent, an ordinary pod in the
same namespace, needs nothing more than `baseline` itself, and `gost`, the
pod's one long-running application container, holds no capability of its own.

qBittorrent and Prowlarr (`media`) both carry the label
`egress.homelab/via: media-egress` and reach the internet only through the SOCKS5
listener, with one exception for Prowlarr ("altHUB is direct"): a `CiliumClusterwideNetworkPolicy` in `kubernetes/clusters/homelab/media-egress/`
denies either pod any other egress. Neither shares the `media-egress` pod's own network
namespace, so the kernel-enforced kill switch that protects the tunnel does
not extend to them — they get a different, equally kernel-enforced guarantee
instead. See "The VPN boundary" for what the kill switch actually covers and
"Egress by label" for what protects everyone else.

## The VPN boundary

The `media-egress` pod runs three init containers and one long-running container, and
their order is the fail-closed design. A `killswitch` init container runs to
completion first and installs an nftables ruleset — its own `inet
ts-killswitch` table, so neither it nor tailscaled can reconcile the other
away — that drops everything except loopback traffic, replies on an
already-open connection, the cluster CIDRs, and anything
tailscaled itself sends as root.

Every rule in that ruleset carries a `counter`, and so does an explicit final
`drop` that duplicates the chain policy. A policy has no counter, so without
the explicit rule a packet nobody accepted is indistinguishable from a packet
no rule ever saw — which is precisely the distinction bring-up turned on.

The ruleset also carries one exception the design did not anticipate:
`meta skuid 0 accept`, last of the accepts. tailscaled's fwmark covers its
tunnel-bypass sockets but not the plain HTTPS it uses to reach the control
plane and exchange the OAuth key, which runs before any tunnel exists, so
without a uid-scoped hole the daemon cannot bootstrap through the kill switch
that depends on it. That hole is scoped to root deliberately: `gost`, the
pod's one long-running application container, dials out as uid 1000, so
`meta skuid 0` exempts tailscaled's own bootstrap traffic and nothing a
proxy client asks for — see "Inside the ruleset" for what that buys.

The tailscale container runs in kernel networking (`TS_USERSPACE: "false"`):
a real `tailscale0` interface, a real default route in route table 52, and
`gost` — not tailscaled — serving SOCKS5 on `:1055` from the same network
namespace. That split exists because tailscaled's own SOCKS5 implementation
serves `CONNECT` alone and answers *command not supported* for `BIND`, which
leaves a torrent client with tracker announces and nothing else (see
"Rejected, and why"). `gost` implements `BIND` and `UDP ASSOCIATE`, so putting
it in front of a kernel-mode tunnel is what makes a peer connection possible
at all.

A TUN device means table 52's
`0.0.0.0/0` catches the pod's own outbound traffic to cluster destinations
too, not just a proxied client's. An `iprules` init container runs between
`killswitch` and `tailscale` and sends the pod and Service CIDRs and the home
LAN to `lookup main`, at a preference (5100) below
tailscaled's own 5270 and outside the 52xx range it reconciles — see "Traps"
for what happens without it. It does not relax `media-downloads` to
`baseline`, though: the kill switch and the `iprules` carve-out both need
`NET_ADMIN`, and so does `tailscale`, to program routes into
`tailscale0` — and that is what keeps this namespace `privileged` (see
"Inside the ruleset").

`tailscale` is a native sidecar (`restartPolicy: Always` on an init
container): `gost` is a `spec.containers` entry, and the kubelet holds it back
until `tailscale`'s `startupProbe` passes `/healthz` — a `gost` started
before the tunnel exists would bind `:1055` and proxy nothing anywhere. Its
`livenessProbe` restarts a wedged tailscaled, which is safe to take because a
tailscaled that isn't running answers no SOCKS5 connection at all: `gost` has
nothing to dial through, so the gap it leaves is dead air, not a leak.

The rules survive all of that because they live in the network namespace,
which outlives any one container, rather than in the route table tailscaled
reconciles. Nothing else shares this namespace: the kill switch's protection
is scoped to the `media-egress` pod's own traffic — tailscaled's bootstrap connections
and every dial `gost` makes on a SOCKS5 client's behalf — not to qBittorrent's or
Prowlarr's, neither of which runs here.

Node identity persists in the `media-egress-tailscale-state` Secret — the pattern
`docs/design/tailscale-router.md` already proves, under a name unique to this
node so it never shares a key with the subnet router. A rescheduled pod is
then the same tailnet node, `media-egress`, and does not consume a second Mullvad
device slot.

Three things to design around:

- **No port forwarding.** Mullvad withdrew it and the Tailscale integration does
  not reintroduce it, so the client will be connectable-out only: it leeches
  faster than it seeds, and ratio-sensitive private trackers are a poor fit. No
  port-forward plumbing will be built. Verify before relying on this.
- **A proxied dial only goes into the tunnel while a tailnet route covers its
  destination — and the kill switch is a second, local backstop.** With
  the exit node applied that route is `0.0.0.0/0`, so every proxied dial
  outside the cluster and the home LAN goes into the tunnel. Kernel mode's
  routing tradeoff is that table 52's default route also catches the pod's
  own cluster traffic, so an `iprules` init container sends the pod and
  Service CIDRs and the home LAN (`10.0.0.0/20`) to `lookup main` (see
  "Inside the ruleset"). A home-LAN dial therefore leaves by `eth0`, where
  the kill switch has no accept for it: `gost` dials as uid 1000, so
  `meta skuid 0` does not cover it, and the dial fails locally and shows on
  the final `drop` counter instead of failing at the exit node. The tunnel-route guarantee holds only while a route
  to the destination exists, though: an exit node missing from the netmap
  entirely — never applied, retired, an expired subscription, an ACL change —
  leaves nothing to route into, and a proxied dial goes out directly over
  `eth0` instead. There the kill switch is the only thing left
  standing between that dial and the home address, and it holds: `eth0` is
  not `tailscale0`, `gost` is not uid 0, and nothing else in the ruleset
  accepts it — fail-closed by the kernel, not by hoping a route stays
  missing. See "Choosing the exit node" for how that failure is told apart
  from the exit node merely being unreachable, and what closes it. Either
  way, the test is what matters: a leak test and a reachability test must
  **both** pass, because each passes on its own in exactly the
  misconfiguration the other catches.
- **A cross-repo prerequisite.** The device needs a tag and Mullvad
  exit-node access in the tailnet policy, which lives in a private repository.
  `tag:media-downloads` was added there on 2026-09-19, granted
  `autogroup:internet` and nothing else; per `docs/design/tailscale-router.md`,
  this repo documents the interface only.

## Egress by label

The `media-egress` Deployment's `gost` container serves SOCKS5 on `:1055`,
sharing the tailscale container's network namespace, so its default route is
whatever `tailscale0` gives it — the pinned exit node — fronted by the
`media-egress-socks5.media-downloads.svc.cluster.local` Service.
`kubernetes/clusters/homelab/media-egress/` (`dependsOn: media-downloads`) is a separate,
cluster-scoped policy layer that decides who may reach it. Enrolment for any
pod, in any namespace, is one label — `egress.homelab/via: media-egress` — and nothing
else. qBittorrent and Prowlarr (`kubernetes/clusters/homelab/media/app/prowlarr.yaml`) both
carry it, and for both it is the only mechanism: neither pod shares the
tunnel's own network namespace, so this label is not a fallback path for
workloads the kill switch can't reach — it is how every consumer of this
namespace's VPN reaches the internet.

**The label enforces; it does not route.** Applying it does not rewrite a
pod's default route — the application still has to be told, on its own terms,
to use the proxy. qBittorrent needs its own SOCKS5 proxy set under Options →
Connection, and Prowlarr needs the same under Settings → General → Proxy: the
*global* proxy, deliberately, rather than a per-indexer setting, so there is no
per-indexer tag to forget — every indexer query and every one of Prowlarr's
own vendor calls goes through it or is denied outright, altHUB's excepted
("altHUB is direct"). An unconfigured
qBittorrent or Prowlarr fails the same way: no error, no warning, just a
tracker or indexer that never hears from it. What the label buys is the
failure mode: the companion
`CiliumClusterwideNetworkPolicy` (`media-egress-clients`) puts a labelled pod
into default-deny egress and admits only DNS, the SOCKS5 endpoint, and the
rest of the `media` namespace — so a pod that never picked up its proxy
setting cannot reach the tracker directly at all. That turns a silent leak
into a loud connection failure, which is the most this label was ever meant
to do.

**That failure mode only covers a direct connection out of the pod.** The
third egress rule admits the whole `media` namespace, not just the SOCKS5
endpoint, so a labelled pod can still reach any other workload there — and if
one of those has its own unrestricted WAN egress, the label buys nothing
against a fetch made on the labelled pod's behalf. Nothing in `media` does
that today, but FlareSolverr, Prowlarr's standard companion for
Cloudflare-gated indexers, would be exactly that the day it lands there: an
indexer's Cloudflare-gated fetch would egress through it over the WAN, inside
this policy, with nothing to flag it.

**qBittorrent and Prowlarr get the same guarantee, and it is Cilium's, not the
kill switch's.** `media-egress-clients` puts a labelled pod into default-deny
egress at the eBPF layer, kernel-enforced exactly as much as the kill switch
is — a different mechanism with a different failure surface, not an
application setting standing in for one. The kill switch protects only the
`media-egress` pod's own network namespace; nothing else runs there, so its narrow,
destination-scoped accepts and its uid-0-scoped `meta skuid 0` hole have no
bearing on what qBittorrent or Prowlarr can reach. A pod that reaches the
SOCKS5 listener does so because `gost` dials out through `tailscale0`; if it
reaches for anything else, Cilium is what stops it, not
`kubernetes/clusters/homelab/media-downloads/app/config/ruleset.nft`.

**`UDP ASSOCIATE` needs an egress rule the SOCKS5 port does not imply.**
DHT, uTP and UDP trackers are most of what a healthy swarm uses, and SOCKS5
carries UDP only through `UDP ASSOCIATE`, which a client negotiates on `:1055`
and the proxy then relays on an **ephemeral UDP port of its own choosing**.
So `media-egress-clients` admits UDP 1024-65535 to the proxy pod alongside
TCP 1055. Trimming that range to the one port the handshake uses reads as
tidier and is the quietest failure in this layer: the association still
succeeds, every datagram through it is dropped, and the only evidence is
`cilium-dbg monitor --type drop` on the client's node. A torrent then knows
about a thousand seeders, connects to none, and keeps announcing to its
tracker throughout, because an announce is a plain `CONNECT` over TCP.
`gost` runs as `socks5://:1055?bind=true&udp=true` (plus the bypass in
"Traps"); both flags are off by
default, and `udp=true` without the egress range buys nothing. Confirm at
bring-up (below) that a datagram actually round-trips, not merely that the
association is granted.

Another policy in the layer, `media-egress-socks5-restrict`, protects the listener
itself. It takes no credentials, so without this policy it is an open proxy
onto the VPN for the whole cluster; the policy denies port-1055 ingress from
anything not carrying the label. It denies no entity, for the reason below.
**`enableDefaultDeny: {ingress: false}` on that policy is load-bearing.** Cilium defaults
`enableDefaultDeny.ingress` to `true` whenever a policy carries `ingressDeny`
rules and no plain `ingress` rules — which would put the `media-egress` pod itself
into default-deny ingress and take out the kubelet's probes and Alloy's
scrape of `:9002`, neither of which this policy has any business touching.
Deleting that one field re-arms both silently: the policy still looks
correct, and the symptom shows up as the `media-egress` pod going unready.

SABnzbd is deliberately outside all of this: Usenet needs no VPN, so it is the
one download path in the media stack left unlabelled and untouched by any
of these policies.

Verified live before Prowlarr was wired to it: the SOCKS5 listener binds and
a client dialing through it egresses via the pinned exit node, proving the
listener and the exit node both work. It said nothing about where hostname
lookups happen; see the DNS trap below for that.

### altHUB is direct

Prowlarr reaches one indexer, altHUB, without the proxy. altHUB refuses an
account that uses a second address ("IP slot limit exceeded"), and Prowlarr
forces Redirect for Usenet indexers, so the \*arr applications download every
NZB from the home address. Searches through the VPN are the second address:
one search and one download are enough for a 403, after which Sonarr pauses
altHUB altogether. Two halves make the exception, and neither works alone:

1. `media-egress-althub` admits Prowlarr to `api.althub.co.za` on 443, by
   `toFQDNs`. Its dns rule sends all of Prowlarr's lookups through Cilium's DNS
   proxy.
2. `api.althub.co.za` in Prowlarr's `proxyBypassFilter`, which is database
   state. Without it altHUB sees the VPN address again, with no other symptom
   than the 403s.

altHUB is behind Cloudflare, so the admitted addresses also serve other sites.
What keeps Prowlarr's other traffic on the VPN is its global proxy; for those
few addresses the policy does not back it up. A `serverNames` rule would, but a
pod it selects hangs at network setup (#869).

## FlareSolverr

FlareSolverr (`kubernetes/clusters/homelab/media/app/flaresolverr.yaml`) solves Cloudflare
challenges on Prowlarr's behalf, and it must egress through the same exit
node Prowlarr uses. That is not a privacy preference: a Cloudflare clearance
cookie is bound to the IP address that solved the challenge, so a cookie
FlareSolverr earns from one address is worthless the moment Prowlarr presents
it from another. Both carry `egress.homelab/via: media-egress`, so both are
pinned to the one exit node the layer offers.

**`PROXY_URL` makes FlareSolverr the one client in this layer whose routing
is declarative rather than database state.** qBittorrent's and Prowlarr's
proxy settings live in their own SQLite config, set once by hand and silent
if unset; FlareSolverr's `PROXY_URL` environment variable is
read at container start, so its routing is committed alongside the label
that permits it, and a redeploy cannot drift the two apart the way a
forgotten UI checkbox can.

FlareSolverr deliberately has no `IngressRoute`. It is an unauthenticated
fetcher of arbitrary URLs with nothing behind it but a status page, so the
only consumer is Prowlarr, over `.svc`; putting it behind the wildcard
certificate would publish an open fetcher to anything that can resolve the
domain.

`media-egress-flaresolverr-restrict` narrows the remaining surface to Prowlarr.

**Neither policy denies the `host` or `remote-node` entities, and neither can.**
A `fromEntities` deny covers the kubelet, which probes from the node, so denying
those entities on a port a container also serves its probe on leaves that pod
permanently NotReady and its Service without an endpoint. Both workloads here
are in exactly that position: gost answers the proxy and its probe on 1055,
FlareSolverr answers its API and its probe on 8191. The symptom is a readiness
probe timing out against a port the container is demonstrably listening on,
which reads as a broken application rather than a policy.

The residue is that host-network pods — the Alloy collectors — can
reach both. They are ours, which is the only reason that is tolerable.

**Chrome does not resolve a `socks5://` target locally, so FlareSolverr adds
no DNS exposure beyond the one already documented.** Chromium's own
documentation is explicit about this: for a SOCKS proxy, "the hostname for
these URLs will be resolved by the proxy server, and not locally by Chrome."
It would not have mattered either way — the proxy server here is `gost`,
which resolves through the pod's own resolver, so
the lookup takes the same cluster-DNS-then-WAN path regardless of which side
does it. FlareSolverr inherits the design-wide DNS leak "Traps" already
covers, and nothing more.

**Metrics are on their own port.** `PROMETHEUS_ENABLED` starts FlareSolverr's
exporter on 8192, which the deny on 8191 does not cover, so Alloy scrapes it
and Uptime Kuma checks `/metrics` there through the Service. Neither needs
the fetcher's port.

**It runs on a Pi, unlike the rest of the media stack.** It keeps no SQLite
database, which is what holds the others on amd64. On 2026-12-24 two
overlapping solves reached its memory limit on a worker VM. Chromium's
program pages were then evicted and re-read in a loop, 42 GB in ten minutes,
and the NUC's disk stalled for the etcd member beside it. A Pi has 7 GB
allocatable and its own disk, and no worker Pi runs etcd.

**Bring-up is partly database state, not manifest.** FlareSolverr must be
registered in Prowlarr under Settings → Indexers → Proxies, given a tag, and
that tag applied to each indexer that needs it — none of which a Kustomize
resource can express.

## Inside the ruleset

`kubernetes/clusters/homelab/media-downloads/app/config/ruleset.nft` is the whole kill switch,
and the `killswitch` init container applies it with `nft -f` before anything
that could leak exists. tailscaled works in the `filter` and `nat` tables and
owns the chains it prefixes with `ts-`, so `inet ts-killswitch` is one thing
neither side can reconcile away from the other. The rules outlive that
container because they live in
the pod's network namespace, which the pause container holds open, and because
they are not in route table 52, so tailscaled's reconciler never touches them
and a dead or restarting daemon blackholes egress rather than opening it.

The container is `registry.k8s.io/build-image/distroless-iptables:v0.9.7`
purely for `nft`. The tailscale image ships only the iptables compatibility
binaries, and a rule written through those would sit in the shared `filter`
table that tailscaled manages. That image has no shell, which is why the
ruleset is a file in a ConfigMap rather than a command line; the ConfigMap is
generated with a name hash, so editing the ruleset rolls the pod instead of
leaving the old rules in a namespace nobody restarts. The container runs as
root with its own `NET_ADMIN`, because netlink refuses the write without both —
this is the one thing the `privileged` namespace label exists for.

The file opens by creating the table and immediately deleting it, so a retried
init container converges instead of appending a second copy of every accept.
`nft` applies the whole file as one transaction, so there is no window in which
the table is missing.

The accepts, in order, and why each is there:

- `oifname "lo"` — tailscaled's own local API talking to itself.
- `ct state established ct direction reply` — replies to the kubelet's own
  probes and to a SOCKS5 client's already-open connection. Belt-and-braces
  rather than load-bearing: Cilium routes host-to-local-pod traffic via
  `cilium_host`, so a probe already arrives with a pod-CIDR source that a
  later rule covers. The `reply` direction is stated explicitly, because a
  `RELATED` accept could match a brand-new outbound flow created by a
  conntrack helper expectation.
- `meta mark and 0xff0000 == 0x80000` — tailscaled's traffic to the control
  plane and DERP. The mask and value are tailscaled's `LinuxFwmarkMask` and
  `LinuxBypassMark`; the trap below records why this is necessary but not
  sufficient.
- `oifname "tailscale0"` — the tunnel's own interface. tailscaled creates a
  real `tailscale0` interface, and this is what lets `gost`'s own dials leave
  through the tunnel rather than being caught only by the `skuid` accept
  below.
- `ip daddr 10.244.0.0/16` and `ip daddr 10.96.0.0/12` — the cluster's pod and
  Service CIDRs, so cluster DNS and the apiserver Service answer. These are the cluster's real values:
  the `talos` role overrides neither `podSubnets` nor `serviceSubnets`, so
  the Kubernetes defaults stand.
- `meta skuid 0` — last of the accepts, and it covers only tailscaled's own
  bootstrap traffic: control plane and DERP,
  before any tunnel exists and before its fwmark applies. `gost` — the
  process that makes every proxied dial, and the one a dial takes when the
  exit node is lost — runs as uid 1000, not 0, so this rule does not cover it: a
  proxied dial has to clear `tailscale0` or the cluster-CIDR accepts, or the
  chain's final `drop` takes it.

**The kill switch governs every proxied dial.** `gost`
dials as uid 1000, so `meta skuid 0`
doesn't cover it, and the accepts above it are what a proxied connection
actually has to clear — `tailscale0` for anything the tunnel can route, the
cluster-CIDR accepts for nothing else, and the final `drop` for
everything not covered, LAN destinations included. That is why this
namespace pays the `privileged` PodSecurity cost for `NET_ADMIN`, on three
containers: `killswitch`, `iprules` and `tailscale`.

## Choosing the exit node

The node is `de-dus-wg-101.mullvad.ts.net`, and it is **not** set through
`TS_EXTRA_ARGS`, because it cannot be. At first enrolment there is no netmap,
so `tailscale up --exit-node=<hostname>` fails outright with *cannot resolve
exit node by hostname while Tailscale is starting up; please use its Tailscale
IP address instead* — and a Mullvad node's address is exactly the thing this
repo should not hard-code.

`tailscale set --exit-node=<hostname>` after enrolment does work and persists
in preferences, but a runtime-only step is lost silently the moment the state
Secret is recreated. So it is a `postStart` lifecycle hook on the tailscale
container, retrying `tailscale set` until the backend reaches `Running`,
which makes every start re-assert the node and keeps its name in exactly one
place.

The hook is bounded at 300 seconds by the `timeout` wrapping it, matching the
startupProbe's own budget below — bounded by wall clock, not by a counted
number of attempts, since it retries every 5 seconds inside that window. The
kubelet withholds a container's `Running` state until a `postStart` hook
returns, so an unbounded retry would wedge the pod.

Exhaustion exits non-zero, so the kubelet records a `FailedPostStartHook`
event and never marks the container `Running` — the postStart contract, not
the kill switch, is what keeps a pod with no exit node from ever serving a
proxy client: no `Running`, no `Ready`, and — since `tailscale` is a native
sidecar — `gost` never starts either, so there is no
`media-egress-socks5` endpoint to dial.
That costs no availability beyond what was already lost: `tailscale set`
stores a preference and does not wait for the node, so exhausting the loop
means tailscaled never reached a state worth serving from either way. This is
the fail-closed case at startup; the residual risk is losing the exit node
after the pod is already Ready, which the `readinessProbe` below exists for.

`TS_EXTRA_ARGS` still carries `--advertise-tags=tag:media-downloads`. An OAuth
client secret used as an auth key must request its tags, or enrolment is
rejected.

**A pinned node is not the console's "best available in Germany".** That
option re-picks when a node drops; a pinned node does not, and what happens
next depends on why it's gone.

If `de-dus-wg-101` is merely unreachable — DERP down, the node itself
offline — the tailnet route to it still exists, so a proxied dial still goes
into the tunnel and simply fails: dead air, not a leak.

If it drops out of the netmap entirely — the subscription lapses, the ACL
changes, the node is retired — no route covers the destination, and
a proxied dial for it leaves via `eth0` instead.
It doesn't get out: `eth0` is not `tailscale0`, `gost` is not uid 0, and
nothing else in the ruleset accepts a dial to an arbitrary destination, so
the kill switch drops it — fail-closed by the kernel, not by hoping the route
stays missing. The
`readinessProbe` still exists for this case, but for availability rather than
containment: it polls `tailscale status --json` for an online exit node and
withdraws the `media-egress-socks5` endpoint the moment there isn't one, so a
client sees a closed connection instead of a proxy that accepts and then
silently drops everything it's asked to carry.

Both cases present the same way from outside the pod: torrent egress stops
working. Run `tailscale exit-node list` inside the pod before debugging
anything else — the two are indistinguishable without it, and only one of
them is safe to leave alone.

## The rest of the tailscale container's settings

`TS_AUTH_ONCE` is `true`, so `TS_EXTRA_ARGS` and its neighbours apply at first
enrolment only: editing them changes nothing on a pod that is already enrolled,
and re-enrolling it means deleting the state Secret.

`TS_ACCEPT_DNS` is `false`. containerboot already defaults to false, and the
value is stated anyway because a change of default would be invisible and
expensive: a tailnet DNS configuration pushed alongside an exit node rewrites
`/etc/resolv.conf`, and this pod must keep resolving cluster names. The
metadata consequence is in the traps below.

`TS_DEBUG_FIREWALL_MODE` is `nftables`.
Auto-detection picks legacy iptables, whose `filter`
table the Talos kernel does not expose — the reason
`docs/design/tailscale-router.md` records — so without this override
tailscaled's own route-programming into `tailscale0` would fail to install,
the same failure mode this setting exists to prevent for the subnet router.

There is still **no** sysctl init container, unlike `kubernetes/clusters/homelab/tailscale/`.
The router forwards LAN clients' traffic into the tunnel and needs
`net.ipv4.ip_forward` for that; this pod originates only its own traffic —
including `gost`'s proxied dials — and forwards nothing on any other
pod's behalf, so there is nothing for a forwarding sysctl to support, even
with a second container sharing the namespace and a real `tailscale0`.

`TS_ENABLE_HEALTH_CHECK` and `TS_ENABLE_METRICS` put `/healthz` and `/metrics`
on `TS_LOCAL_ADDR_PORT`, default `[::]:9002`. The pod's single
`prometheus.io/scrape` annotation names that port — tailscaled is the only
thing in this pod exposing metrics.

The `startupProbe` on `/healthz` gates the pod's readiness and, as a native
sidecar, whether the kubelet starts `gost` at all — `tailscale` must pass it
before either. Its budget is five
minutes, because a first authentication against the control plane is slower
than a reconnect. The `livenessProbe` then restarts a wedged tailscaled
rather than leaving a tunnel that is up in name only, which is safe to take
because a tailscaled that isn't running answers no SOCKS5 connection at all —
`gost` has nothing to dial through, so the gap is dead air, not a leak, the
same guarantee the `readinessProbe` extends to a tailscaled that is running
but has lost its exit node.

The tailscale container's limits are the subnet router's figures, and they
are a floor rather than a guess. wireguard-go encrypts in userspace, so
throughput is CPU-bound and a throttled container delays the `/healthz`
handler into a liveness restart.

## Traps

- **Prowlarr's `proxyBypassLocalAddresses` does not treat `.svc.cluster.local`
  as local.** With the global proxy on and no bypass filter, Prowlarr tries to
  reach Sonarr through the tunnel — which cannot route to a cluster address —
  and presents it as `Unable to complete application test, cannot connect to
  …` against the \*arr application. That points at the application, not at the
  proxy, which is what makes this the trap most likely to cost time: the fix is
  `proxyBypassFilter` set to
  `*.svc.cluster.local,*.cluster.local,localhost,api.althub.co.za`, and it only
  takes effect on restart.
- **`iprules` is what closes the return-path trap.**
  With a TUN device, an exit node's `0.0.0.0/0` in route table 52 catches the
  pod's own *new outbound* connections to cluster destinations too — DNS to
  CoreDNS, containerboot's calls to the apiserver — while a reply on an
  already-open connection keeps working via conntrack, which is what makes a
  missing carve-out read as intermittent rather than as a routing fault:
  `lookup kubernetes.default.svc on 10.96.0.10:53: no such host`,
  containerboot crash-looping. `iprules` is the dedicated fix — `ip rule` entries at a
  preference below tailscaled's own that send the pod and Service CIDRs
  into `lookup main` before table 52 ever sees them.
  Deleting that container silently reopens this exact failure.
- **Inside this pod, rules see the Service address; Cilium policy does not.**
  Cilium's socket LB covers the host namespace only
  (`docs/design/cilium-per-packet-lb.md`), so a pod's connection keeps its
  Service address through the pod's own netfilter and routing, and Cilium
  translates it per packet as it leaves the pod. The kill switch and the
  `ip rule`s therefore match `10.96.0.0/12`: containerboot reaches the
  apiserver as `10.96.0.1:443`, and DNS goes to the kube-dns ClusterIP. A
  `CiliumNetworkPolicy` runs after that translation, so it must select
  endpoints, never the Service CIDR.
- **Filtering needs a routing half too.** The kill switch decides what may
  leave; a separate `ip rule` set, in the `iprules` init container, decides
  which way it goes — tailscaled owns host routing (table 52, the exit
  node's `0.0.0.0/0`) and the kill switch doesn't touch it. Reasoning about
  this pod's traffic from `ruleset.nft` alone
  is incomplete without also reading the `iprules` script.
- **tailscaled's fwmark does not cover its own bootstrap.** The mark is set on
  tunnel-bypass sockets, not on the control-plane and OAuth-exchange HTTPS that
  runs before any tunnel exists, so a default-deny ruleset whose only
  tailscaled accept is the fwmark blocks the daemon from ever starting —
  measured as 253 drops to TCP 443 and `tailscale up` timing out at 60s with no
  control connection attempted. The approved fix is `meta skuid 0 accept` last
  among the accepts, scoped to root deliberately: tailscaled runs as uid 0
  and is the only process that needs this hole, and `gost` — the process
  that makes every proxied dial — runs as uid 1000 and gets none of it.
- **`--exit-node` by hostname is impossible at first enrolment.** There is no
  netmap yet, so `tailscale up --exit-node=<hostname>` refuses with *cannot
  resolve exit node by hostname while Tailscale is starting up* and asks for a
  Tailscale IP instead. It therefore cannot live in `TS_EXTRA_ARGS`; the
  `postStart` hook applies it afterwards, which also makes it self-healing when
  the state Secret is recreated.
- **qBittorrent answers an unknown hostname with 401, and neither Traefik nor
  the credentials are at fault.** The application validates the `Host` header,
  and a rejected hostname is indistinguishable from a rejected password — which
  is what makes it worth writing down. It bites twice: `qbittorrent.${DOMAIN}`
  through Traefik, and `qbittorrent.media-downloads.svc.cluster.local` when an
  \*arr registers the download client. Both names must be whitelisted in the
  WebUI settings, which are written at runtime into the config volume, so this
  is a bring-up step and cannot be a manifest.
- **The kill switch does not cover the tunnel's own DNS metadata.** `TS_ACCEPT_DNS`
  is `false`, so tailscaled's own lookups — the control plane, DERP — are
  resolved by cluster DNS and leave over the home WAN rather than through the
  tunnel, the same trade `docs/design/tailscale-router.md` records for the
  subnet router.
- **DNS leaks over the home WAN too, and it's not just tailscaled's own
  metadata.** The trap above covers tailscaled's own control-plane and DERP
  lookups; a proxied client's hostname leaks the same way, because `gost` —
  not tailscaled — resolves them, for a different reason. `gost` runs in its
  own container with its own copy of the pod's resolver config, entirely
  independent of `TS_ACCEPT_DNS`: it looks up a SOCKS5 client's target
  through CoreDNS, then its public upstream, over the home WAN, before the
  connection that follows ever reaches the tunnel. Every tracker and indexer
  hostname a proxied application looks up is visible from the home address
  even though the connection itself goes out via Mullvad. Nothing in this
  repo closes it — `gost` has no equivalent of `TS_ACCEPT_DNS` to give up,
  and this pod still needs cluster-name resolution regardless.
- **The egress policy covers indexer traffic and Prowlarr's own calls to its
  vendor alike, which is why the proxy setting is global.** `media-egress-clients`
  admits DNS, the SOCKS5 endpoint and, for Prowlarr, the rest of the `media`
  namespace and altHUB ("altHUB is direct") — nothing else. A tag-scoped, per-indexer proxy would leave
  Prowlarr's own update and health checks against its vendor's endpoints on a
  separate code path, denied with nothing to route them; the global proxy
  under Settings → General covers both, which is why bring-up set it there
  rather than per indexer. The same policy means Prowlarr cannot reach
  `qbittorrent.media-downloads.svc:8080` either — registering qBittorrent as
  a download client from inside Prowlarr fails; the \*arr applications
  register it directly instead and are unaffected.
- **"Use proxy for BitTorrent purposes" does not proxy peer connections.**
  That checkbox covers trackers; peer traffic is governed by a separate
  setting, `Session\ProxyPeerConnections`, which qBittorrent defaults to
  **false** and which is absent from `qBittorrent.conf` until it is set. Left
  at the default, qBittorrent announces through the tunnel and then dials
  every peer the tracker and DHT give it straight out of the pod — 658
  distinct addresses in 100 seconds on one torrent. Only
  `media-egress-clients` stands between that and a torrent swarm seeing the
  home address, which is the entire case for the label. The failure looks
  exactly like a dead VPN from inside the UI: trackers green, peers zero. See
  "Bring-up" for the keys to confirm.
- **One undeliverable datagram ends a `gost` UDP relay for good.** The relay
  loop returns on the first failed send and closes both sockets, discarding
  the error unlogged, while the SOCKS5 control connection stays open. The
  client sees a live association and every later datagram vanishes:
  qBittorrent's DHT gets replies for its first seconds, then none, and its
  node table ages out to 0 over about half an hour. libtorrent sends DHT
  queries to `0.0.0.0:0` from bogus node entries within the first minute of
  a session; `bypass=0.0.0.0/32,::/128` on the listener drops those before the
  send, which is the only thing standing between the DHT and this trap. A
  datagram to a name that fails to resolve, or to `0.0.0.0:0` without the
  bypass, reproduces it; a round trip that still answers after one is the
  check. Any other failed send (an IPv6 destination with no IPv6 route, for
  one) ends the relay the same way, and upstream (`go-gost/x`,
  `internal/net/udp/relay.go`) has no option for it.
- **`cilium-dbg monitor --related-to <endpoint>` is how a direct dial becomes
  visible.** Run it on the client's node, against the endpoint id from
  `cilium-dbg endpoint list`; `Policy denied ... identity <id>->world` naming
  peer addresses is a client that never picked up its proxy setting, and a
  quiet capture is one that did. The client logs nothing either way.
- **The kill switch does not protect qBittorrent.** It covers only
  traffic inside the `media-egress` pod's own network namespace;
  qBittorrent runs in its own pod and gets Cilium's eBPF egress policy
  instead — kernel-enforced the same as the kill switch, just a different
  mechanism with a different failure surface. Reasoning about qBittorrent's or
  Prowlarr's traffic by reading `ruleset.nft` reasons about the wrong pod; see
  "Egress by label".
- **`enableDefaultDeny: {ingress: false}` on `media-egress-socks5-restrict` is not
  tuning, it is what keeps the `media-egress` pod reachable at all.** Cilium defaults
  `enableDefaultDeny.ingress` to `true` on any policy carrying `ingressDeny`
  rules and no plain `ingress` rules. Without the explicit override, the `media-egress`
  pod goes into default-deny ingress and the kubelet's probes and Alloy's
  `:9002` scrape both fail — neither of which the policy is trying to
  restrict. Deleting the field is invisible in review; the symptom is the
  `media-egress` pod going unready.

## Bring-up

`media-downloads` merged at `replicas: 0`, so merging it started nothing and
leaked nothing. The tunnel and kill-switch mechanics below are unchanged by
moving them into their own pod — the corrections in "What the first run
actually cost" still hold — but extracting the tunnel means qBittorrent's and
Prowlarr's own path through it needs its own check.

Scaling the `media-egress` Deployment up re-enrols it as a brand-new tailnet node, not
a continuation of qBittorrent's old one: `TS_HOSTNAME` is `media-egress` and
`TS_KUBE_SECRET` is `media-egress-tailscale-state`, both different from what the
co-located pod used. The old state Secret was never committed to git, so
Flux has nothing to prune, and the old `qbittorrent` tailnet node keeps its
Mullvad device slot until someone deletes it by hand in the console.
Re-enrolment also needs the `tailscale-auth` OAuth key to still be usable —
a single-use key means this node never enrols and the VPN stays down until a
fresh key is minted.

Verified 2026-09-26:

1. The node enrolled as `media-egress`, the pinned exit node applied
   (`tailscale exit-node list` in the pod), and the `readinessProbe` passed —
   proof the cluster-CIDR and apiserver exclusions in the ruleset didn't
   swallow containerboot's own traffic.
2. **Leak test.** The SOCKS5 listener binds under `TS_USERSPACE: "true"` and a
   proxied dial egresses via the pinned exit node — the userspace-mode repeat
   of the check "Egress by label" recorded under kernel networking, and the
   assumption the whole design rested on.
3. **Kill-switch test.** Killing the `tailscale` container stopped the
   `media-egress` pod's own egress rather than letting it dial out over its
   own route, confirming the kill switch's guarantee — not qBittorrent's or Prowlarr's, since
   neither shares this pod's namespace.
4. **Client configuration.** Neither application routes anything until it is
   told to, on its own terms — the label enforces, it does not route:
   - **Prowlarr**: Settings → General → Proxy. SOCKS5,
     `media-egress-socks5.media-downloads.svc.cluster.local`, port 1055 — the
     global proxy, not a per-indexer setting (see "Egress by label"). Also set
     `proxyBypassFilter` (above, "Traps") before relying on any application
     test that names another `.svc` host, with `api.althub.co.za` in it
     ("altHUB is direct").
   - **qBittorrent**: Options → Connection → Proxy Server. SOCKS5, same host
     and port, with *Use proxy for peer connections* enabled — the one
     setting that decides whether peer traffic leaves through the tunnel —
     and *Use proxy for hostname lookups* disabled: `gost` resolves every
     proxied name through CoreDNS anyway (the DNS trap above), so the setting
     buys nothing. Confirm all of it in
     `/config/qBittorrent/qBittorrent.conf` rather than from the UI:
     `Proxy\Type=SOCKS5`, `Proxy\Profiles\BitTorrent=true`,
     `Session\ProxyPeerConnections=true` and
     `Proxy\HostnameLookupEnabled=false` must all be present.
5. **Client egress test.** An unlabelled pod's connection to `:1055` was
   refused, settling the `NotIn`/`DoesNotExist` selector question empirically
   rather than from source: the label is genuinely the control. With the
   label applied and both applications configured per the previous step,
   Prowlarr and qBittorrent each failed closed on a direct connection and each
   reached the internet through the proxy.
6. **Regression check.** Nothing about the `media-egress` pod suffered for the
   `media-egress-socks5-restrict` ingress deny: zero restarts, and Prometheus
   reports `up=1` for its `:9002` scrape — the host-identity path the
   `enableDefaultDeny` trap above warns about stayed intact.
7. **UDP ASSOCIATE, end to end.** A labelled pod negotiates an association on
   `:1055`, sends a DNS query and a DHT ping through the relay port `gost`
   hands back, and gets both answers. Granting the association proves nothing
   on its own — that half succeeds over the TCP control connection whatever
   the UDP policy says, which is why the check is a round-trip and not a
   handshake.

qBittorrent's own Web UI password, hostname whitelist and registration with
Sonarr, Radarr and Lidarr are ordinary workload bring-up, not VPN bring-up —
covered in `docs/design/arr-core.md`, "Bring-up".

### What the first run actually cost

Three failures, in this order, none of which the design predicted correctly.
First tailscaled never enrolled at all: the kill switch's only tailscaled
accept was the fwmark, which does not cover the pre-tunnel control-plane HTTPS,
and `tailscale up` timed out at 60s. Then, with the exit node finally up,
containerboot crash-looped on `no such host` for the apiserver — the
return-path trap, in the outbound direction rather than the predicted reply
direction. Last, `--exit-node` in `TS_EXTRA_ARGS` turned out to be unusable at
first enrolment at all.

**The per-rule counters are what made any of this diagnosable.** `nft list
table inet ts-killswitch` showing 253 drops on the final rule and zero hits on
the fwmark accept is a different diagnosis from a tunnel that never came up,
and from the outside the two failures look identical. Every rule keeps its
counter for that reason, and the final `drop` is written out explicitly rather
than left to the chain policy, because a policy cannot count.

**Cilium keeps no such counter per rule, and a SOCKS5 UDP relay is where that
costs most.** A denied datagram leaves nothing in the proxy's log, the
client's log or the policy's status — only
`cilium-dbg monitor --type drop` on the client's node names it. Reach for
that before believing a proxy is at fault for UDP that goes nowhere.

### Outstanding after the move to gost

The tunnel and kill switch involve kernel networking, a
routing half, and a second process making every proxied dial, so
nothing verified above can be assumed to hold without checking it
directly:

1. The node still enrols as `media-egress` and the pinned exit node still
   applies (`tailscale exit-node list` in the pod), with `iprules`
   running between `killswitch` and `tailscale` in the init sequence.
2. A proxied HTTP client still egresses via the pinned exit node, through
   `gost`'s SOCKS5 listener.
3. The one that motivated all of this: with a torrent added, qBittorrent
   actually connects to peers and downloads, not just to trackers. It does,
   but only to peers that accept incoming connections: Mullvad forwards no
   port, so the client is firewalled, and most dials through `gost` to a
   tracker's peer list time out. A public Ubuntu ISO with 494 seeds reached
   1 peer at about 50 KB/s. A torrent with HTTP web seeds downloads at full
   speed through the proxy.

## Rejected, and why

- **Transparent, label-only routing for other pods, with no per-app proxy
  setting** — would need Cilium Egress Gateway, which is not enabled on this
  cluster, plus a gateway node whose own `tailscale0` carried the exit node,
  dragging that node's own internet egress — image pulls included — through
  the VPN along with everything the gateway was meant to cover. The node
  needn't be control-plane and the kubelet reaches the apiserver over
  KubePrism on localhost, so etcd and kubelet traffic are not actually at
  risk, but the rest of the claim still holds. The label-plus-proxy-config
  split is a weaker guarantee, but keeps the blast radius to the labelled
  pods themselves.

- **A standalone `media-egress` pod that every workload routes through** — this
  layer's shape, and the trade it makes explicit rather than hides. A
  network namespace belongs to one pod, so giving qBittorrent the
  kernel-enforced kill switch directly would require co-locating it with the
  tunnel; a separate `media-egress` pod trades that for a tunnel any labelled
  workload can use without its own tailnet node, its own Mullvad device slot,
  or its own copy of the ruleset. What protects qBittorrent instead of the
  kill switch is not an application setting standing in for a kernel one — it
  is the same `CiliumClusterwideNetworkPolicy` mechanism that protects
  Prowlarr, covering qBittorrent's own traffic too, so both consumers share
  one guarantee rather than qBittorrent alone holding a stronger one. The cost
  is real: a torrent client needs more of SOCKS5 than `CONNECT`, and
  tailscaled's own SOCKS5 server offers only that regardless of which pod
  serves it (see the userspace-mode entry below).

- **Userspace-mode tailscaled serving SOCKS5 directly** — no host route at
  all; every proxied dial goes through tailscaled's own netstack, which would
  close the LAN-reach gap in `meta skuid 0 accept` and the
  direct-system-dial leak when an exit node drops out of the netmap
  entirely, without relying on the kill switch for either. Rejected because
  tailscaled's SOCKS5 server serves `CONNECT` alone, answering *command not
  supported* for `BIND`. A tracker announce is a plain `CONNECT` and works;
  DHT and uTP are UDP and have no path at all, so a torrent reaches its
  tracker, learns about a swarm, and stays at zero. No BitTorrent client can
  use tailscaled's SOCKS5 server for peer traffic, which is what it exists to
  carry. `gost`, running kernel-mode tailscale as a native sidecar and
  serving `BIND` and `UDP ASSOCIATE` itself as uid 1000, is what makes peer
  connections possible, while the kill switch — not netstack's absence of a
  host route — closes the LAN-reach gap and the dropped-exit-node leak (see
  "Inside the ruleset" and "The VPN boundary").
