provider "proxmox" {
  endpoint  = module.proxmox_endpoint.endpoint
  api_token = var.proxmox_api_token
  insecure  = var.proxmox_insecure
}

provider "netbox" {
  server_url = var.netbox_url
  api_token  = var.netbox_token
}

module "proxmox_endpoint" {
  source = "../../modules/proxmox-endpoint"
}
