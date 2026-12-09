# The same three lookups as modules/k8s-vm/main.tf, for the same reason.
data "netbox_virtual_machines" "match" {
  filters = {
    name = [var.name]
  }

  lifecycle {
    postcondition {
      condition     = try(self.results[0].primary_ip4_id, null) != null
      error_message = "NetBox has no VM named '${var.name}' with a primary IPv4. Model it in NetBox first; without an address the container would fall back to DHCP."
    }
    # The per-NUC dir decides the node; a NetBox placement elsewhere fails the plan.
    postcondition {
      condition     = try(self.results[0].device_id, null) != null
      error_message = "NetBox places '${var.name}' on no device but this call placed it on '${var.node_name}'. Update NetBox or move the module call to the matching per-NUC dir."
    }
  }
}

data "netbox_device" "host" {
  id = local.nb_vm.device_id

  lifecycle {
    postcondition {
      condition     = self.name == var.node_name
      error_message = "NetBox places '${var.name}' on '${self.name}' but this call placed it on '${var.node_name}'. Update NetBox or move the module call to the matching per-NUC dir."
    }
  }
}

data "netbox_ip_address" "primary4" {
  id = local.nb_vm.primary_ip4_id

  lifecycle {
    postcondition {
      condition     = strcontains(self.address, "/")
      error_message = "NetBox's primary IPv4 for '${var.name}' is not in CIDR form."
    }
  }
}

# The LAN gateway: the wan-router device at the container's site
# (docs/design/netbox-source-of-truth.md).
data "netbox_devices" "router" {
  filters = {
    role    = ["wan-router"]
    site_id = [data.netbox_device.host.site_id]
  }

  lifecycle {
    postcondition {
      condition     = try(one(self.results).primary_ip4_id, null) != null
      error_message = "NetBox has no single wan-router device with a primary IPv4 at the site of '${var.node_name}'."
    }
  }
}

data "netbox_ip_address" "gateway" {
  id = one(data.netbox_devices.router.results).primary_ip4_id
}
