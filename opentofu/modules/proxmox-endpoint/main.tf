# The Proxmox API endpoint, from NetBox: the primary IPv4 of the one device
# tagged proxmox-leader (docs/design/netbox-source-of-truth.md).

data "netbox_device" "leader" {
  tag_slug = "proxmox-leader"

  lifecycle {
    postcondition {
      condition     = self.primary_ip4_id != null
      error_message = "The NetBox device tagged 'proxmox-leader' (${self.name}) has no primary IPv4."
    }
  }
}

data "netbox_ip_address" "leader" {
  id = data.netbox_device.leader.primary_ip4_id
}

output "endpoint" {
  description = "Proxmox VE API endpoint of the cluster leader."
  value       = "https://${split("/", data.netbox_ip_address.leader.ip_address)[0]}:8006"
}
