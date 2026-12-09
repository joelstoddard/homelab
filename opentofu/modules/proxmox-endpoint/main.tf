# The Proxmox API endpoint, from NetBox: the primary IPv4 of the one device
# tagged proxmox-leader (docs/design/netbox-source-of-truth.md).

data "netbox_devices" "leader" {
  filters = {
    tag = ["proxmox-leader"]
  }

  lifecycle {
    postcondition {
      condition     = try(one(self.results).primary_ip4_id, null) != null
      error_message = "NetBox has no single device tagged 'proxmox-leader' with a primary IPv4."
    }
  }
}

data "netbox_ip_address" "leader" {
  id = one(data.netbox_devices.leader.results).primary_ip4_id
}

output "endpoint" {
  description = "Proxmox VE API endpoint of the cluster leader."
  value       = "https://${split("/", data.netbox_ip_address.leader.address)[0]}:8006"
}
