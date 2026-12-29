# Traefik on skylab

Skylab's one entry point: for the services tailnet members reach, Forgejo,
Authelia (`docs/design/authelia.md`) and the NetBox mirror
(`docs/design/netbox-mirror.md`), and for the public sites the Cloudflare
Tunnel carries.

## Problem

1. **Tailscale Serve forwards one port to one target.** The node's Serve
   config passes TCP 443 to a single address, so a second tailnet service
   cannot share 443 without something that routes by name.
2. **A public service without its own login needs forward-auth.** The
   Cloudflare Tunnel routes to one Service per hostname and cannot ask an
   identity provider, or a bouncer, before each request. A proxy on skylab
   can, for both paths.

Tailscale Services (one tailnet address per service) solves the first
problem and not the second, so a proxy is the entry point for both paths.

## Design

```
tailnet client → <name>.${DOMAIN} (Bind9 → skylab's tailnet address)
  → Tailscale Serve on the node, TCP 443 → 127.0.0.1:30444
  → Traefik websecure (TLS for <name>.${DOMAIN}) → the app's Service
```

1. **The `traefik` layer** is the upstream chart, pinned in its
   `HelmRelease`, one replica, `websecure` as the only exposed entry point
   and the default. No dashboard, no Kubernetes Ingress provider: routes are
   `IngressRoute`s, each in its app's namespace beside its certificate.
2. **NodePort 30444**, `talos_traefik_nodeport` in
   `roles/talos/vars/skylab.yaml`, is Serve's target. Skylab's
   `nodePort.addresses: ["127.0.0.0/8"]` keeps it off the public address
   (`docs/design/skylab-security.md`, "NodePorts").
3. **TLS ends at Traefik.** Each app keeps one cert-manager `Certificate`
   per name, DNS-01 through a permanent `_acme-challenge.<name>` CNAME into
   the challenge zone (`docs/design/skylab-forgejo.md`, "Name and
   certificate"). Skylab issues no wildcard: the home cluster issues
   `*.${DOMAIN}`. Traefik watches the Secrets and serves a renewed
   certificate without a restart. Apps behind it serve plain HTTP.
4. **Policy.** Traefik admits the host on 8443 and 8444 (Serve's
   connections through the NodePorts) and 8080 (the kubelet's `/ping` probes). Its egress is
   kube-dns, the API server for the CRD provider's watch, and each backend
   on its app port. Each backend admits Traefik's pods by namespace and
   label.
5. **A pinned ClusterIP, 10.96.0.200**, in the static band of the Service
   range. In-cluster OIDC clients reach the issuer `https://auth.${DOMAIN}`
   through Traefik, by `hostAliases` naming that address, so they validate
   Authelia's real certificate; no resolver on skylab answers the name.
   `spec.clusterIP` is immutable: the upgrade that first pins it fails until
   the Service is deleted once (`docs/design/authelia.md`, "Live traps").
   Traefik admits each such client's pods on 8443, and the client's egress
   policy allows Traefik's pods on 8443.
6. **A second entry point, `authz`**, on NodePort 30445
   (`talos_traefik_authz_nodeport`), which Serve forwards tailnet 8443 to. It
   keeps `X-Forwarded-*` headers, which `websecure` strips, and routes only
   Authelia's `/api/authz/` API: home Traefik's forward-auth checks
   (`docs/design/authelia.md`, "The home path").
7. **A third entry point, `public`**, for the Cloudflare Tunnel: plain HTTP
   on port 8200, exposed only on the ClusterIP Service `traefik-internal`
   (port 80), never on the NodePort Service, and not a default, so no
   tailnet route joins it (lint-enforced). Traefik admits only cloudflared's
   pods on it, so the `CF-Connecting-IP` it carries is Cloudflare's own.
   Each public hostname is an `IngressRoute` on `public` in its app's
   namespace, with no TLS: Cloudflare terminates it. The CrowdSec bouncer
   Middleware is attached to the entry point, so it judges every public
   route (`docs/design/crowdsec.md`).
8. **The access log** is JSON on stdout with query strings dropped and one
   header kept, `CF-Connecting-IP`, the visitor. Skylab Alloy ships every
   pod log home and blanks that header's value first, so a visitor's
   address never reaches home Loki.

```
visitor → Cloudflare edge → tunnel → cloudflared
  → traefik-internal:80 → Traefik public (route by Host) → the app's Service
```

## Adding a route

### A tailnet route

1. A `Certificate` for `<name>.${DOMAIN}` in the app's layer, and its
   `_acme-challenge` CNAME in `opentofu/resources/cloudflare/acme.tf`.
2. An `IngressRoute` on `websecure`, `tls.secretName` the certificate's
   Secret.
3. Traefik's egress policy gains the app's port; the app's ingress policy
   admits Traefik.
4. A Bind9 record for the name at skylab's tailnet address, the `forgejo`
   record's pattern (`ansible/roles/dns/README.md`).

### A public route

1. An `IngressRoute` on `public` only, in the app's namespace, matching the
   hostname, with no `tls`.
2. Traefik's egress policy gains the app's port; the app's ingress policy
   admits Traefik.
3. The hostname in `local.hostnames` in
   `opentofu/resources/cloudflare/hostnames.tf`, whose tunnel route and
   proxied record target `traefik-internal` (`docs/design/skylab-ingress.md`).
