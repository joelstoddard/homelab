locals {
  # Skylab Traefik's public entry point, which routes by Host to each app
  # (docs/design/skylab-traefik.md). Plain HTTP inside the cluster: an origin
  # that redirects to HTTPS loops.
  public_origin = "http://traefik-internal.traefik.svc.cluster.local:80"

  # One tunnel route and one proxied record per entry, each with an
  # IngressRoute on public. www has its own, because joelst's nginx
  # redirects it to the apex by Host.
  hostnames = {
    joelst     = { zone_id = var.joelst_zone_id, name = var.joelst_zone, service = local.public_origin }
    joelst-www = { zone_id = var.joelst_zone_id, name = "www.${var.joelst_zone}", service = local.public_origin }
    metachat   = { zone_id = var.metachat_zone_id, name = "metachat.${var.metachat_zone}", service = local.public_origin }
  }

  tunnel_cname = "${cloudflare_zero_trust_tunnel_cloudflared.skylab.id}.cfargotunnel.com"
}

resource "cloudflare_dns_record" "hostname" {
  for_each = local.hostnames

  zone_id = each.value.zone_id
  name    = each.value.name
  type    = "CNAME"
  content = local.tunnel_cname
  proxied = true
  ttl     = 1
  comment = "opentofu"
}
