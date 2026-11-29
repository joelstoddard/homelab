module "lxc" {
  source = "../lxc"

  node_name        = var.node_name
  vm_id            = local.vm_id
  hostname         = var.name
  template_file_id = var.template_file_id
  tags             = ["dns", local.link]

  cores     = local.nb_vm.vcpus
  memory_mb = local.nb_vm.memory_mb
  # NetBox stores disk in MB (decimal); the module takes GB.
  disk_size_gb      = floor(local.nb_vm.disk_size_mb / 1000)
  disk_datastore_id = "local"

  static_ipv4_cidr = data.netbox_ip_address.primary4.ip_address
  ipv4_gateway     = split("/", data.netbox_ip_address.gateway.ip_address)[0]
  # Never the chain itself, or a cold rebuild cannot resolve apt.
  dns_servers     = ["9.9.9.9", "149.112.112.112"]
  ssh_public_keys = var.ssh_public_keys

  # The API token may set nesting but not keyctl, which needs root@pam.
  nesting = local.link == "lancache"
}
