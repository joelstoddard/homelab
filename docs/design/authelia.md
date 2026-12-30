# Authelia on skylab

One identity provider for the homelab (#150): forward-auth for the services
that have no login of their own, and OpenID Connect for the apps that speak
it. It runs on skylab, `kubernetes/clusters/skylab/authelia/`, behind
skylab's Traefik, at the issuer `https://auth.${DOMAIN}`, and only tailnet
members and LAN clients reach it.

Hostnames are placeholders: `${DOMAIN}` is the LAN domain, in each cluster's
`cluster-secrets`.

## Problem

Without a shared identity, each service with no login of its own sits behind
its own basic-auth Middleware (`docs/design/ingress-tls.md`), and each app
with a login keeps its own users. Per-service passwords stop reuse; they give
no per-user identity, no revocation and no second factor.

Success is one login, with a second factor, that opens every service in
scope, and an outage of the provider that fails closed.

## Decisions

1. **Authelia.** Forward-auth and OIDC in one small binary, with its whole
   configuration in YAML, so users, clients and access rules live in git
   under SOPS. Kanidm needs oauth2-proxy beside it for forward-auth and is
   configured by CLI; Authentik needs PostgreSQL, a worker, about 1 GB of
   memory and keeps its configuration in its database.
2. **Scope.** Forward-auth for every service with no login of its own, plus
   native OIDC for the apps that support it. Apps whose OIDC needs a
   third-party plugin or a preview build keep their own login (the table
   below).
3. **Tailnet and LAN only.** No public hostname, no Hetzner firewall rule, no
   tunnel route. Skylab itself is reached as Forgejo is
   (`docs/design/skylab-forgejo.md`, "Access"); LAN clients come in through
   home Traefik ("The LAN path").
4. **The issuer is `https://auth.${DOMAIN}`**, the name it keeps if it ever
   goes public, so no client, redirect URI or cookie changes then.
5. **Skylab's Traefik is the entry point** (`docs/design/skylab-traefik.md`).
   Forward-auth for a future public service needs a proxy on skylab, since
   cloudflared cannot make the check; one proxy serves the tailnet path and
   the tunnel path.
6. **The shared `application-data` Volume.** Authelia's state sits in
   `authelia/` beside Forgejo's `forgejo/` (`docs/design/skylab-forgejo.md`,
   "Storage"), so Talos never has to tell two Volumes apart.
7. **Filesystem notifier.** There is no mail server or relay (#683); a
   password-reset or device-registration link is written to a file on the
   Volume and read with `kubectl exec`.
8. **No backup in this layer.** Skylab's nightly `backup` job covers the whole
   Volume (`docs/design/backups.md`). Restore the database rather than start
   an empty one: it holds every 2FA registration and every OIDC subject ID,
   and without them each OIDC client sees a new subject for the same user and
   each account is re-linked by hand.

## Request paths

```
LAN or tailnet browser, NUC
  → auth.${DOMAIN}: Bind9 wildcard → home Traefik's LB address
    (a tailnet device through the homelab subnet router)
  → home Traefik websecure (wildcard certificate), IngressRoute auth
  → re-encrypted, serverName auth.${DOMAIN}
  → Service auth-client, 10.96.0.200:443
  → tailnet device auth-client (kernel mode, TS_TAILNET_TARGET_IP = skylab)
  → Tailscale Serve on skylab, TCP 443 → Traefik NodePort on 127.0.0.1
  → skylab Traefik (certificate for auth.${DOMAIN}) → authelia:9091

Home Traefik forward-auth, home OIDC back-channel
  → hostAliases auth.${DOMAIN} → Service auth-client, 10.96.0.200:443
  → tailnet device auth-client (kernel mode, TS_TAILNET_TARGET_IP = skylab)
  → skylab, Serve 443 → skylab Traefik → authelia:9091

Skylab in-cluster OIDC client (Forgejo)
  → hostAliases auth.${DOMAIN} → skylab Traefik's ClusterIP, 10.96.0.200:443
  → skylab Traefik → authelia:9091
```

TLS ends at skylab's Traefik on every path, and every client connects by the
name `auth.${DOMAIN}`, so each one validates the real Let's Encrypt
certificate. Cluster DNS on neither cluster resolves the LAN wildcard, which
is why pods use `hostAliases`, the pattern skylab's Alloy uses for `ingest`
(`docs/design/skylab-monitoring.md`).

Both clusters pin 10.96.0.200, in the static band of the Service range (its
first 256 addresses, which dynamic allocation avoids): the home `auth-client`
Service and skylab's Traefik Service. A client's `hostAliases` block is
therefore the same on either cluster.

### The browser path

1. Skylab's half: Tailscale Serve passes tailnet 443 to skylab Traefik.
2. A cert-manager `Certificate` for `auth.${DOMAIN}` in the layer, DNS-01
   through the permanent `_acme-challenge.auth` CNAME into the challenge
   zone, in `opentofu/resources/cloudflare/acme.tf`.
3. An `IngressRoute` for `auth.${DOMAIN}` on skylab's `websecure`.

### The LAN path

Browsers and the NUCs (Proxmox's OIDC realm, #703) reach skylab through
home Traefik, because a LAN client off the tailnet has no route to skylab's
tailnet address.

1. **No Bind9 record.** `auth` falls to the LAN wildcard, home Traefik's LB
   address, unlike `forgejo`, which keeps its tailnet record. Tailnet devices
   resolve through the same chain and arrive through the `homelab` subnet
   router.
2. **One `IngressRoute`**, `kubernetes/clusters/homelab/lan-services/app/auth.yaml`,
   on `websecure`: `Host(auth.${DOMAIN})` to the `auth-client` Service on 443
   over HTTPS. The client sees the wildcard certificate, as for every home
   service; the `auth` ServersTransport sends `serverName: auth.${DOMAIN}`, so
   home Traefik verifies skylab's own certificate on the second hop.
3. **Not TLS passthrough.** An `IngressRouteTCP` on `HostSNI` failed in
   browsers with Traefik's `404 page not found`: the wildcard certificate
   covers `auth` at the same address as every home service, so HTTP/2
   connection coalescing reuses an open connection (to `rumba`, say) and the
   request reaches the HTTP routers, never the SNI match. Traefik answers
   404, not 421, so the browser never retries on a new connection.
4. **Port 443 only.** The `authz` port, 8443, is not on the route, so the
   forwarded-header trust below stays limited to home Traefik.

Two costs come with it:

1. **Browser logins depend on the home cluster.** Home Traefik, the
   `auth-client` pod and the subnet router are on every browser's path,
   including a tailnet device away from home signing in to skylab's Forgejo.
   Skylab's in-cluster clients use `hostAliases` and are unaffected.
2. **Home Traefik sees login traffic in clear.** TLS ends there and starts
   again, so the login form passes through home Traefik's memory, as every
   home service's traffic does. Its access log drops query strings.

### The home path

The home cluster has no route into the tailnet of its own: the `homelab`
router carries the tailnet into the LAN, not the other way. The `tailscale`
layer therefore runs a second kernel-mode device, `auth-client`
(`kubernetes/clusters/homelab/tailscale/app/auth-client.yaml`):

1. **Kernel mode with `TS_TAILNET_TARGET_IP`.** containerboot DNATs
   everything the pod receives to skylab's tailnet address. Only kernel mode
   forwards a pod's traffic that way; userspace mode would need a TCP
   forwarder beside it. The cost is `NET_ADMIN` and a privileged init
   container setting `net.ipv4.ip_forward` in the pod's own network
   namespace, which the namespace's PodSecurity `privileged` label already
   admits for the router. The DNAT takes the kubelet's probes and
   Prometheus's scrapes too, so the pod has neither: a probe on port 9002
   reaches skylab, times out, and restarts the pod every 90 seconds.
2. **`tag:auth-client`**, with its node key in the `tailscale-auth-client-state`
   Secret, so a rescheduled pod is the same node. Its auth key and the target
   address (a copy of `dns_skylab_tailnet_ip`) are in
   `app/secret-auth-client.sops.yaml`.
3. **The tailnet policy** (the private repository; this repo documents the
   interface only) owns `tag:auth-client` and grants it `tag:skylab` on
   8443/tcp for forward-auth and on 443/tcp for the home OIDC clients'
   back-channel. The 443 grant also reaches Forgejo's route, which Forgejo's
   login gates.
4. **The `auth-client` Service** on 10.96.0.200, ports 443 and 8443. Home
   Traefik names it through `deployment.hostAliases` in its values; an OIDC
   client pod does the same.
5. **The `authz` entry point.** Forward-auth sends the protected request's
   host, path and method as `X-Forwarded-*` headers. Skylab's `websecure`
   trusts no source, so it replaces them, and Authelia would judge
   `auth.${DOMAIN}` instead of the protected host. The Middleware therefore
   calls `https://auth.${DOMAIN}:8443/api/authz/forward-auth`: Serve passes
   tailnet 8443 to Traefik's `authz` entry point (NodePort 30445,
   `talos_traefik_authz_nodeport`), which keeps forwarded headers
   (`forwardedHeaders.insecure`) and routes only `/api/authz/` to Authelia.
   Three layers keep anyone else from setting those headers: only
   `tag:auth-client` may reach tailnet 8443, the NodePort binds loopback
   only, and Traefik's ingress policy admits port 8444 from the host alone.
   Home Traefik sets the headers itself (`trustForwardHeader: false`), and
   its own `websecure` strips any a client sends.

## Configuration

`app/config/configuration.yml`, generated into a ConfigMap with a name hash,
so an edit rolls the pod.

1. **One replica, `Recreate`.** SQLite and in-memory sessions are
   single-instance. A pod restart logs every user out, which a single-user
   homelab accepts; Redis is for more than one replica.
2. **Plain manifests, not the Helm chart.** The chart is beta, subject to
   breaking changes, and its `appVersion` trails the app; one binary needs a
   Deployment, a Service and a ConfigMap. The image is the multi-arch
   `authelia/authelia`, pinned by digest.
3. **Storage.** SQLite at `/data/db.sqlite3` on a static `local` PV at
   `/var/mnt/application-data/authelia` (`authelia-local` StorageClass,
   `Retain`). It holds 2FA registrations, OIDC subject IDs, consent and
   refresh tokens, and regulation state. Authelia recommends PostgreSQL for
   production; SQLite is its supported single-instance store and keeps a
   database off skylab.
4. **Secrets as files.** The `authelia` Secret (`app/secret.sops.yaml`) is
   mounted at `/secrets`, one file per key. The JWT, session,
   storage-encryption and OIDC HMAC secrets reach Authelia through
   `AUTHELIA_*_FILE` variables; the OIDC signing key and each client's
   secret digest reach `configuration.yml` through the `template` filter
   (`X_AUTHELIA_CONFIG_FILTERS=template`, `{{ secret "/secrets/..." }}`); the
   users file is `/secrets/users.yml`.
5. **Substitution.** The layer substitutes `${DOMAIN}`, so that is the only
   `$` allowed in `configuration.yml`, comments included. The Secret carries
   `kustomize.toolkit.fluxcd.io/substitute: disabled`, because argon2id and
   PBKDF2 digests contain `$` and envsubst would blank them.
6. **`server.disable_healthcheck: true`.** By default Authelia writes
   `/app/.healthcheck.env` for the image's own health check. Under a
   read-only root that write fails at start-up, and the log says nothing
   useful about why. The kubelet probes `/api/health` instead.
7. **`ntp.disable_startup_check: true`.** The egress policy allows DNS alone,
   so the start-up NTP check cannot reach a server and fails the start; Talos
   keeps the node's clock synced.
8. **Policy.** Egress is kube-dns alone: the store, the users file and the
   notifier are local files. Ingress admits Traefik's pods and the host (the
   kubelet's probes) on 9091, and skylab's Alloy on 9959 for
   `job="authelia"`.
9. **Pod.** PodSecurity `restricted` namespace, uid 1000, read-only root,
   all capabilities dropped, no service-account token.

## Access rules

`default_policy: deny`, and `two_factor` on every rule that admits anyone. WebAuthn and TOTP are
both enabled; regulation bans a user for 10 minutes after 3 failures in 2 minutes.

| Domains | Subject | Policy |
|---|---|---|
| `longhorn`, `traefik`, `rumba`, `tango`, `salsa`, `samba` `.${DOMAIN}` | `group:admins` | `two_factor` |
| the same hosts | anyone else | `deny` |
| `*.${DOMAIN}` | any user | `two_factor` |

Rules match in order, and a rule applies only when every criterion matches,
its subject included: a user outside `admins` skips the first rule, so the
second denies them before the catch-all can admit them. Both rules share one
YAML anchor, so a new admin tool is one more entry in it; any other protected
service needs no rule.

### Adding a user

A user is one entry under `users:` in the `users.yml` key of
`app/secret.sops.yaml`. Only the argon2id hash reaches the file:

1. Run `docker run --rm -it <the Deployment's image> authelia crypto hash
   generate argon2` and type the password at Authelia's own prompt, so it
   never reaches shell history or an argument list.
2. Take the `Digest:` line and add the entry with `sops`:

   ```yaml
   users:
     <user>:
       displayname: <name>
       email: <address>
       password: "<the $argon2id$ digest>"
       groups: [admins]   # omit for a non-admin
   ```

3. The file is read at start-up (`watch: false`) and a Secret change does not
   roll the pod, so after Flux applies it run
   `kubectl --context skylab -n authelia rollout restart deploy/authelia`.
   That logs everyone out.

The first second factor is registered at `https://auth.${DOMAIN}`; the
confirmation link lands in the notifier file:
`kubectl --context skylab -n authelia exec deploy/authelia -- cat /data/notification.txt`.

## Consumers

**OIDC, native in the app's current release, with an Authelia client
guide** (https://www.authelia.com/integration/openid-connect/clients/):

| Service | Wired | Gotcha |
|---|---|---|
| Forgejo | yes (skylab) | PKCE S256; `groups` claim available but not used for admin |
| Grafana | yes (#702) | the `grafana` claims policy puts the claims in the ID token: Grafana does not fetch userinfo the standard way |
| Paperless-ngx | yes (#704) | `client_secret_basic`; groups must pre-exist |
| Actual | yes (#705) | no PKCE (`require_pkce: false`); the first OIDC user becomes the owner, permanently |
| Sure | yes (#706) | the email must be verified and match a user |
| Dawarich | yes (#707) | no Authelia guide: the client follows Dawarich 1.24's source; `OIDC_PKCE_ENABLED=true` |
| Proxmox VE | yes (#703) | the redirect URI is the page's origin, so every NUC name is listed with and without `:8443`; the realm lives in `/etc/pve`, outside git |
| Immich | yes (#163) | mobile redirect URI `app.immich:///oauth-callback`; settings are `IMMICH_CONFIG_OAUTH_*` env vars, locked in the UI |
| Open WebUI | #166 | `ENABLE_OAUTH_SIGNUP`; roles from `groups` |
| NetBox mirror | yes (#148) | client ID and secret must hold no characters needing URL escaping; NetBox sends no PKCE challenge; NetBox creates no accounts, so only the linked admin gets in |

**Forward-auth, no usable login of their own:**

| Service | Wired |
|---|---|
| Glance | yes (#208) |
| Longhorn UI | yes (#696) |
| Traefik dashboard | yes (#697) |
| IT-Tools | yes (#698); `strip-cookie` keeps the session cookie off the helpers |
| BentoPDF | yes (#699) |
| changedetection.io | yes (#700); its own single password stays off |
| Uptime Kuma | yes (#701); its built-in auth is disabled in its UI |
| MeTube | yes (#164) |
| Houndarr | yes (#783); it reads `Remote-User`, and its own login is off |
| Guacamole | yes (#171); it reads `Remote-User`. Its OIDC is the implicit flow only, so it is not used |
| Shlink web client | #168; its API key is exposed to anyone who reaches it |
| netboot.xyz web UI | #152 |

**Out of scope, each keeps its own login:**

1. Jellyfin and Home Assistant: OIDC only through third-party plugins.
2. Seerr: OIDC only in a preview build.
3. Pterodactyl: no OIDC.
4. SearXNG: the documented exception; any auth in front breaks keyword
   search (`docs/design/searxng.md`).
5. Navidrome: Subsonic apps cannot follow the redirect
   (`docs/design/navidrome.md`).
6. The \*arr applications, qBittorrent, SABnzbd, ntfy, Spliit: no OIDC.

### Adding a forward-auth service

1. The route's middlewares become `default-headers` and `forward-auth`, both
   in namespace `traefik` (an `Ingress` annotation names
   `traefik-forward-auth@kubernetescrd`). The `forward-auth` Middleware is in
   `traefik-middlewares/app/middlewares.yaml`, which is why that layer
   substitutes `cluster-secrets`.
2. A service that carried a basic-auth Middleware loses it and its Secret;
   the app's own login, if any, is turned off.
3. An admin tool joins the first access rule; anything else is covered by
   `*.${DOMAIN}`.
4. The hostname must be under `${DOMAIN}`: the session cookie is set on
   `${DOMAIN}`, and a host outside it never sees it.

### Adding an OIDC client

1. **Generate the secret:** `docker run --rm <image> authelia crypto hash
   generate pbkdf2 --variant sha512 --random --random.length 72
   --random.charset rfc3986`. It prints the random password and its digest.
2. **Skylab side:** the digest as a new key, `oidc-<client>-digest`, in
   `app/secret.sops.yaml`, and a client under `identity_providers.oidc.clients`
   in `configuration.yml` following Authelia's guide for the app, with
   `client_secret: {{ secret "/secrets/oidc-<client>-digest" | msquote }}`,
   `authorization_policy: two_factor` and the app's exact redirect URIs. The
   ConfigMap change rolls the pod, which picks up the new Secret key.
3. **Client side:** the plaintext secret in the app's own SOPS Secret,
   encrypted to its cluster's key (a home client's secret is a copy that
   lives only in the home tree). The issuer is `https://auth.${DOMAIN}`
   (discovery at `/.well-known/openid-configuration`).
4. **Reaching the issuer:** the pod's `hostAliases` map `auth.${DOMAIN}` to
   10.96.0.200. If the app's namespace carries an egress policy, admit the
   backend, not the Service address, because Cilium policy sees the backend
   a Service resolves to: at home the
   `tailscale-auth-client` pods in `tailscale` on 443; on skylab Traefik's
   pods on 8443, with Traefik's ingress policy admitting the app (Forgejo's
   pattern).
5. **Linking.** Turn auto-registration off where the app allows it and link
   the first OIDC login to the existing account, so a local admin stays as
   break glass. For Actual, sign in as the intended owner first.

Forgejo is the worked example: `kubernetes/clusters/skylab/forgejo/app/values.yaml`
(`gitea.oauth`, `oauth2_client`), `secret-oidc.sops.yaml`, and its client in
`configuration.yml`.
Grafana is the home example:
`kubernetes/clusters/homelab/monitoring/app/grafana/values.yaml`
(`auth.generic_oauth`, `envValueFrom`, `hostAliases`) and
`secret-oidc.sops.yaml` beside it.

### Home clients

Each home client keeps its local login as break glass. The client secret is
`client-secret` in the layer's `secret-oidc.sops.yaml` (`grafana-oidc`,
`actual-oidc`, `sure-oidc`, `dawarich-oidc`, `immich-oidc`), except Paperless's, which is
`PAPERLESS_OIDC_SECRET` in `paperless-secrets`, expanded by the kubelet into
`PAPERLESS_SOCIALACCOUNT_PROVIDERS` as `$(PAPERLESS_OIDC_SECRET)`; Flux's
substitution leaves `$(...)` alone. Proxmox VE's is `proxmox_oidc_client_key`
in `ansible/inventory/group_vars/proxmox.sops.yaml`. Steps outside git:

1. **Grafana.** None. Group `admins` maps to Admin, anyone else to Viewer;
   the local admin keeps the login form.
2. **Paperless-ngx.** Sign in locally as `admin`, then connect Authelia from
   the profile's connected accounts. Auto-signup is off, so an unconnected
   OIDC login creates no user.
3. **Actual.** In Settings, switch the server to OpenID once ("Start using
   OpenID"). The owner signs in first: the first OIDC user becomes the
   server owner, permanently.
4. **Proxmox VE.** The realm is cluster-wide, in `/etc/pve/domains.cfg`, so
   it is created once on any NUC, with the client key on stdin rather than
   the command line:

   ```
   pveum realm add authelia --type openid --issuer-url https://auth.${DOMAIN} \
     --client-id proxmox --client-key "$key" \
     --username-claim preferred_username --scopes 'openid email profile groups' \
     --autocreate 1 --groups-claim groups --groups-overwrite 1
   pveum group add admins-authelia
   pveum acl modify / --groups admins-authelia --roles Administrator
   ```

   PVE suffixes a claimed group with the realm, so Authelia's `admins` is
   `admins-authelia`, and only groups that already exist are joined. An
   Authelia user outside `admins` is created with no permissions.
   `--username-claim` cannot change after creation; `preferred_username`
   makes users `<authelia user>@authelia`. `root@pam` and the `pam` realm stay
   as break glass, and `pam` stays the default realm. The NUCs reach the
   issuer through the LAN path.
5. **Sure and Dawarich.** The Authelia user's email must equal the existing
   account's email: Sure's `AUTH_JIT_MODE=link_only` and Dawarich's
   `OIDC_AUTO_REGISTER=false` attach an OIDC login to that account and never
   create one.
6. **Immich.** Create the admin locally first, with the Authelia user's
   email: auto-registration is off, so an OIDC login links to the user with
   that email and never creates one.

Each app's local login stays on. Turning it off
(`AUTH_LOCAL_LOGIN_ENABLED=false` for Sure,
`ALLOW_EMAIL_PASSWORD_LOGIN=false` for Dawarich,
`PAPERLESS_DISABLE_REGULAR_LOGIN` for Paperless) is a separate change, once
OIDC login is proven on each.

## Accepted consequence: no login from outside

A device that is neither on the LAN nor on the tailnet cannot reach
`auth.${DOMAIN}`, so it cannot log in. Every forward-auth service, Glance
included, is usable from the LAN and from tailnet devices only.

## Failure modes

1. **Fails closed.** If Authelia, skylab, home Traefik or the `auth-client` path is down,
   home Traefik's forward-auth check errors and the protected service returns
   an error, never the app. OIDC logins fail; sessions already inside an app
   last as that app keeps them. The blackbox probe `http_auth` (instance
   `auth`) watches the LAN path, and `infra-probe-failing` fires after
   10 minutes (`docs/design/host-monitoring.md`).
2. **A restart logs everyone out**, including the rollout after a user edit.
3. **Volume loss** loses 2FA registrations and OIDC subject IDs (see
   "Decisions").

### Break glass

1. **Skylab or the tailnet path down:** `kubectl --context homelab -n <ns>
   port-forward svc/<service> <port>` reaches any protected home service
   without Traefik.
2. **Authelia misconfigured:** Forgejo's local admin (`forgejo-admin`)
   signs in with its local password, independent of Authelia.
3. **Lost second-factor device:**
   `kubectl --context skylab -n authelia exec deploy/authelia -- authelia
   storage user totp delete <user> --config /config/configuration.yml`, and
   `authelia storage user webauthn delete <user> --all` the same way; the
   user registers a new device at the next login.

## Going public later

One pull request, and no client changes:

1. A tunnel hostname for `auth` in `opentofu/resources/cloudflare/`, routed
   to skylab's Traefik rather than straight to a Service.
2. `auth` added to the passthrough names (`dns_passthrough_names`), and the
   `lan-services` `auth` route and ServersTransport deleted, so every client takes the tunnel.
3. Skylab's `websecure` trusts cloudflared's forwarded headers, so
   Authelia's regulation sees the client's address rather than cloudflared's.
   The `authz` entry point is unchanged.

Clients, redirect URIs, cookies and storage stay as they are. A public
service without its own login takes the same Middleware, in-cluster.

## Live traps

1. **The skylab Traefik Service must be deleted once when its ClusterIP pin
   first lands.** `spec.clusterIP` is immutable, so the Helm upgrade that adds
   10.96.0.200 fails against the existing Service. Delete it
   (`kubectl --context skylab -n traefik delete svc traefik`) and reconcile
   the HelmRelease; the tailnet routes are down until it is recreated. A
   rebuilt cluster creates it pinned and needs nothing.
2. **`/var/mnt/application-data/authelia` must exist before the first pod.**
   The kubelet does not create a `local` PV's path, and the pod stays in
   `ContainerCreating` with a mount error naming it. Create the directory once
   from a privileged pod on the node; `fsGroup: 1000` makes it writable.
