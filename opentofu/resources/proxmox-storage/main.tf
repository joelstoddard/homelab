# The ISO library every Proxmox node shares: Voyager's SMB share 'proxmox'
# (docs/design/proxmox-storage.md).

data "netbox_devices" "voyager" {
  filters = {
    name = ["Voyager"]
  }

  lifecycle {
    postcondition {
      condition     = try(one(self.results).primary_ip4_id, null) != null
      error_message = "NetBox has no single device named 'Voyager' with a primary IPv4."
    }
  }
}

data "netbox_ip_address" "voyager" {
  id = one(data.netbox_devices.voyager.results).primary_ip4_id
}

resource "proxmox_storage_cifs" "voyager" {
  id       = "voyager"
  server   = split("/", data.netbox_ip_address.voyager.address)[0]
  share    = "proxmox"
  username = "proxmox"
  password = var.smb_password

  # ISOs only: a guest whose disk is here would stop when Voyager does.
  content = ["iso"]
}
