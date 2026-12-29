# Forgejo's certificate delegation: skylab's cert-manager holds a token for
# acme_zone alone and writes the challenge there, so it can never edit the
# LAN domain's zone (docs/design/skylab-forgejo.md, "Name and certificate").
resource "cloudflare_dns_record" "forgejo_acme" {
  zone_id = var.lan_zone_id
  name    = "_acme-challenge.forgejo.${var.lan_zone}"
  type    = "CNAME"
  content = "_acme-challenge.forgejo.${var.acme_zone}"
  proxied = false
  ttl     = 1
  comment = "opentofu"
}

# Authelia's, the same delegation (docs/design/authelia.md).
resource "cloudflare_dns_record" "auth_acme" {
  zone_id = var.lan_zone_id
  name    = "_acme-challenge.auth.${var.lan_zone}"
  type    = "CNAME"
  content = "_acme-challenge.auth.${var.acme_zone}"
  proxied = false
  ttl     = 1
  comment = "opentofu"
}

# The NetBox mirror's, the same delegation (docs/design/netbox-mirror.md).
resource "cloudflare_dns_record" "netbox_mirror_acme" {
  zone_id = var.lan_zone_id
  name    = "_acme-challenge.netbox-mirror.${var.lan_zone}"
  type    = "CNAME"
  content = "_acme-challenge.netbox-mirror.${var.acme_zone}"
  proxied = false
  ttl     = 1
  comment = "opentofu"
}
