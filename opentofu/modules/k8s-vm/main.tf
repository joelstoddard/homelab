# The plural data source, because the singular one errors before a
# postcondition can name the missing VM. Its items carry only the ids of the
# host and the primary IPv4, so each is a second lookup.
#
# The postconditions fail the plan when NetBox places the VM on another NUC
# than the per-NUC dir that declares it. A check block would only warn.
data "netbox_virtual_machines" "match" {
  filters = {
    name = [var.vm_name]
  }

  lifecycle {
    postcondition {
      condition     = length(self.results) > 0
      error_message = "NetBox has no VM named '${var.vm_name}'. Model it in NetBox first: platform=talos, assigned to the matching NUC, tags k8s + k8s-server/k8s-agent, vm_id/MAC per the convention above."
    }
    postcondition {
      condition     = try(self.results[0].device_id, null) != null
      error_message = "NetBox places '${var.vm_name}' on no device but this call placed it on '${var.node_name}'. Update NetBox or move the module call to the matching per-NUC dir."
    }
  }
}

data "netbox_device" "host" {
  id = local.nb_vm.device_id

  lifecycle {
    postcondition {
      condition     = self.name == var.node_name
      error_message = "NetBox places '${var.vm_name}' on '${self.name}' but this call placed it on '${var.node_name}'. Update NetBox or move the module call to the matching per-NUC dir."
    }
  }
}

# The MAC is read from NetBox, and must equal the convention below: a typo in
# NetBox would otherwise change the MAC of a running node.
data "netbox_mac_addresses" "nic" {
  filters = {
    virtual_machine = [var.vm_name]
    vminterface     = ["01"]
  }

  lifecycle {
    postcondition {
      condition     = lower(try(one(self.results).mac_address, "")) == local.convention_mac
      error_message = "NetBox records a MAC for '${var.vm_name}' interface 01 that is not ${local.convention_mac}. Correct NetBox."
    }
  }
}

locals {
  nb_vm = try(data.netbox_virtual_machines.match.results[0], null)

  is_server = startswith(var.vm_name, "k8s-server-")
  idx       = tonumber(substr(var.vm_name, length(var.vm_name) - 2, 2))

  # NetBox is the source of truth; these are the conventions the records
  # must follow (set when modelling the VM in NetBox):
  #   servers: vm_id = 100 + N, mac = 52:54:00:00:01:NN
  #   agents:  vm_id = 200 + N, mac = 52:54:00:00:02:NN
  vm_id    = local.is_server ? (100 + local.idx) : (200 + local.idx)
  role_tag = local.is_server ? "k8s-server" : "k8s-agent"

  convention_mac = format("52:54:00:00:%s:%02d", local.is_server ? "01" : "02", local.idx)

  # Workers balloon down to 4000 MB; the control plane keeps etcd fully
  # resident — docs/design/zram-swap.md, "Ballooning the workers".
  balloon_min_mb = local.is_server ? 0 : 4000
}

module "vm" {
  source = "../vm"

  node_name = var.node_name
  vm_name   = var.vm_name
  vm_id     = local.vm_id

  cores          = local.nb_vm.vcpus
  memory_mb      = local.nb_vm.memory
  balloon_min_mb = local.balloon_min_mb
  # NetBox stores disk in MB (decimal). The vm module expects GB.
  disk_size_gb = floor(local.nb_vm.disk / 1000)

  disk_datastore_id = var.disk_datastore_id
  network_bridge    = var.network_bridge
  mac_address       = lower(one(data.netbox_mac_addresses.nic.results).mac_address)
  iso_file_id       = var.iso_file_id

  tags        = ["k8s", local.role_tag]
  description = "k8s ${local.is_server ? "control-plane" : "worker"} node, managed by OpenTofu.${var.iso_file_id == null ? " Empty shell; Talos installer attaches separately." : " Boots the Talos ISO into maintenance mode."}"
}
