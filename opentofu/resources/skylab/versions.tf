terraform {
  required_version = ">= 1.7.0"
  required_providers {
    hcloud = {
      source  = "hetznercloud/hcloud"
      version = "~> 1.71.0"
    }
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.30.0"
    }
    netbox = {
      source  = "netboxlabs/netbox"
      version = "~> 0.1.1"
    }
  }
}
