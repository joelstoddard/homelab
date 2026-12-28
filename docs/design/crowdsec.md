# CrowdSec on skylab

CrowdSec reads skylab Traefik's public access log, raises an alert when an
address abuses a public site, and bans it through the Traefik bouncer plugin.
Each alert reaches home Loki with the attacker's location, for the
`Security/CrowdSec` map. Visitors' addresses never reach home.

## Problem

1. **One place must see public traffic.** A tunnel route straight to each
   app needs a parser per app for detection and a bouncer per app for
   blocking.
2. **The real client is a header.** Every public request reaches skylab
   from cloudflared's pod. The visitor is in `CF-Connecting-IP`, which
   Cloudflare sets.
3. **Growth.** The public sites are small, and more will come. The defence
   must cover a new site with no new CrowdSec work.

## Design

```
visitor → Cloudflare → tunnel → cloudflared → Traefik `public`
  → crowdsec-bouncer Middleware (403 if banned) → the app
Traefik access log (node file) → CrowdSec agent → LAPI → decisions → bouncer
                                                   └→ alert → skylab Alloy → home Loki
```

1. **One public entry point.** Every tunnel hostname is an `IngressRoute`
   on Traefik's `public` entry point (`docs/design/skylab-traefik.md`).
   The bouncer is attached to the entry point, not to routes, so a new
   public route is covered with no change. Lint fails if the entry point
   loses it.
2. **The `crowdsec` layer** is the upstream chart, version pinned in its
   `HelmRelease`: one LAPI and the agent DaemonSet. The agent reads the
   `traefik` pods' log files through a read-only `/var/log` hostPath, so
   the namespace is PodSecurity `privileged`. Collections:
   `crowdsecurity/linux` (GeoIP enrichment, whitelists) and
   `crowdsecurity/traefik` (the parser, base HTTP scenarios, HTTP CVEs).
3. **Only `public` lines are judged.** `app/parser-traefik-public.yaml`
   runs first in s02-enrich. Its first node sets the client to
   `CF-Connecting-IP` on `public` lines. Its second node whitelists every
   other entry point: tailnet requests on `websecure` and home's
   forward-auth checks on `authz` are never judged, whatever header they
   carry, so the owner's own devices never reach the map or the blocklist.
4. **Bans.** Each alert bans the address for 4 hours (`profiles.yaml`).
   The community blocklist is on: LAPI registers with CrowdSec's Central
   API (CAPI), pulls its blocklist and shares the addresses skylab bans.
5. **State on `emptyDir`.** A LAPI restart drops local bans; repeat abuse
   raises a new ban, and LAPI pulls the blocklist when it starts. The CAPI
   credentials survive in a Secret the chart's pre-install Job writes.
6. **The bouncer** runs in stream mode: it pulls decisions each minute and
   checks requests against its cache, so no request waits on LAPI. Its key
   is the `crowdsec-bouncer` Secret, one value in two SOPS copies (`traefik`
   and `crowdsec` namespaces); LAPI registers it as bouncer `traefik`.
7. **Alerts to the map.** LAPI's HTTP plugin (`app/notification-loki.yaml`)
   posts each alert, in Loki's push format, to `loki.source.api` in skylab
   Alloy on port 3500, which forwards it home with `cluster="skylab"`. The
   line is JSON: `ip`, `country`, `latitude`, `longitude`, `as_name`,
   `scenario`, `decision`, `duration`.
8. **Visitors stay on skylab.** Traefik logs `CF-Connecting-IP`, which
   CrowdSec needs. Skylab Alloy blanks it in every pod line before the push.
   `public` keeps Traefik's default of untrusted forwarded headers: trusted,
   Traefik would log cloudflared's `X-Forwarded-For`, the visitor, as
   `ClientHost`, which is not blanked. The apps therefore see Traefik's own
   `X-Forwarded-Proto: http`: metachat builds its URLs from `PUBLIC_ORIGIN`,
   and joelst's `www` redirect must stay on `https`, which the rollout
   checks.
9. **Metrics.** LAPI and the agent carry the scrape annotations;
   `job="crowdsec"`. One alert per component fires when its `cs_info`
   series is missing for 15 minutes: without the agent nothing is judged,
   and without LAPI no new ban is made.

## Failure modes

1. **LAPI down.** The bouncer keeps its last decisions and lets everyone
   else through: `updateMaxFailure: -1`, `streamStartupBlock: false`. The
   plugin's defaults block all traffic on the first failed pull.
2. **Plugin catalog or GitHub down at a Traefik start.** Traefik downloads
   the plugin on each start. Without it the Middleware fails, and every
   public route with it. One Traefik replica means each start is already a
   short outage; Renovate bumps the plugin version in
   `kubernetes/clusters/skylab/traefik/app/values.yaml`.
3. **Middleware layer behind Traefik.** The Middleware CRD ships in the
   Traefik chart, so `crowdsec-bouncer` lives in `traefik-middlewares`. On
   a fresh cluster the public routes are refused until that layer applies.
4. **CAPI unreachable.** Local detection and bans keep working; the
   blocklist goes stale (`Blocklist age` on the dashboard).
5. **A public line without `CF-Connecting-IP`.** The client stays
   cloudflared's pod address, which the private-range whitelist drops: the
   line is not judged, and cloudflared is never banned.

## Adding a public site

Add its `IngressRoute` on `public` and its tunnel hostname
(`docs/design/skylab-traefik.md`, "A public route"). CrowdSec needs nothing.

## Checking the parser

The parser is checked by hand on a CrowdSec bump, in the image the chart
names: start it with `CROWDSEC_BYPASS_DB_VOLUME_CHECK=true` and
`COLLECTIONS=crowdsecurity/traefik`, copy the parser into
`/etc/crowdsec/parsers/s02-enrich/00-homelab-traefik-public.yaml`, and run
`cscli explain --type traefik --file <line>` on three JSON access-log lines
with documentation addresses (`203.0.113.0/24`) in `request_Cf-Connecting-Ip`.
Take each line's shape from a live Traefik pod (`kubectl logs`), never from
memory: Traefik writes `entryPointName` with a lowercase `e`, and a guessed
key passes the check while every real line is whitelisted.

1. `"entryPointName":"public"`: `source_ip` becomes the header's address,
   `geoip-enrich` runs, and `/.env` reaches `http-probing` and
   `http-sensitive-files`.
2. `"websecure"` and `"authz"`: `homelab/traefik-public-only` whitelists the
   line.

## Rejected alternatives

1. **Cloudflare's edge bouncers.** They block before skylab, but CrowdSec
   recommends a paid Workers plan for the Worker bouncer, and the classic
   bouncer is limited on the free plan. Detection here stays the same if
   one is added later; only the bouncer changes.
2. **A vendored plugin.** No start-up download, but Renovate cannot
   re-vendor source, and the repo's pins are Renovate's.
3. **A second credential to home Loki.** Alloy already pushes skylab's
   logs home; one path, one credential.
