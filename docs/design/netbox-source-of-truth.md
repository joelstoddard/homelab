# NetBox as the source of network facts

A value that NetBox models is read from NetBox. A variable in this repo holds
a network fact only where a NetBox query makes no sense. A re-addressed host,
a moved gateway or a new control-plane node is one NetBox edit.

## The rule

1. **Read, never copy.** Ansible reads the dynamic inventory's hostvars, or
   queries the API for what the inventory cannot carry. No play keeps a
   second copy of an address in a group_vars or SOPS file.
2. **No literal fallback.** A missing NetBox answer stops the run with a
   message that names the NetBox object to add. A substituted value would
   reach live hosts: `upgrade.yaml` pushes any machine-config diff.
3. **NetBox is edited by hand.** Nothing in this repo writes to it. A read-only
   copy on skylab stands in when it is unavailable
   (`docs/design/netbox-mirror.md`).

## What comes from where

| Fact | NetBox source | Read by |
|---|---|---|
| Host address | primary IPv4 | `ansible_host` |
| Prefix length | mask on the primary IPv4 | `netbox_prefixlen` (inventory `compose`), `cidr_subnet` |
| Gateway | primary IPv4 of the device with role `wan-router` at the host's site | `gateway`, `netbox_gateways` in `group_vars/all.yaml` |
| DNS chain addresses | VMs tagged `bind9`, `pihole`, `lancache` | `dns_*_addresses` in `group_vars/dns.yaml` |
| Pi-hole VIP | the IP tagged `pihole-vip` | `roles/netbox/tasks/tagged-ips.yaml` |
| Talos VIP | the IP tagged `talos-vip` | `roles/netbox/tasks/tagged-ips.yaml` |
| Ingress address | the IP tagged `traefik-lb` | `tagged-ips.yaml`, as `dns_traefik_lb_ip` |
| LANCache address | the IP tagged `lancache-lb` | `tagged-ips.yaml`, as `dns_lancache_lb_ip` |
| Talos log receiver | the IP tagged `ingest-lb` | `tagged-ips.yaml`, as `talos_logging_address` (home cluster only) |
| Control plane | hosts tagged `k8s-controlplane` | `talos_controlplane_hosts` |
| Proxmox cluster name | the NUC's cluster | `proxmox_cluster_name` |
| Proxmox leader | the NUC tagged `proxmox-leader` | `proxmox_cluster_leader` |

OpenTofu reads the same objects through the NetBox provider's data sources:

| Fact | NetBox source | Read by |
|---|---|---|
| Proxmox API endpoint | primary IPv4 of the device tagged `proxmox-leader` | `opentofu/modules/proxmox-endpoint` |
| Container gateway | primary IPv4 of the `wan-router` device at the container's site | `opentofu/modules/dns-lxc` |
| k8s VM MAC | the MAC on the VM's interface `01` | `opentofu/modules/k8s-vm` |
| Size, placement, address | the VM record | `modules/k8s-vm`, `modules/dns-lxc` |

`modules/k8s-vm` also computes the MAC from the VM's name and fails the plan
when NetBox disagrees: a typo in NetBox would otherwise change the MAC of a
running node. The provider returns a device's `primary_ip4_id` and `site_id`
but leaves `primary_ip4` and `site_slug` null, so every lookup goes through
the ID.

A floating address belongs to no host, so the inventory cannot carry it. It
is an unassigned NetBox IP with a tag, and `tagged-ips.yaml` requires exactly
one record per tag: two would make the address depend on NetBox's result
order.

## Constraints

- **`hostvars[<target>].gateway` fails from a localhost play.** The gateway
  expression reads the other hosts, and Ansible does not expose them while it
  templates another host's variable. A localhost play that renders for a
  target uses `netbox_gateways[hostvars[<target>].site]`.
- **A site with statically addressed hosts needs exactly one `wan-router`
  device with a primary IPv4.** A site without one fails at the first use of
  `gateway`, by design.
- **Every primary IPv4 carries the LAN's real mask.** The mask is what the
  hosts are configured with.
- **The LoadBalancer tags sit on records the Kubernetes discovery created.**
  The cluster writes those records, so a discovery sync that drops a tag, or
  a rebuild that removes a record, leaves the tag on no address. The lookup
  then stops the run; it never substitutes. Re-tag the record, or tag a
  hand-made one.
- **`cluster-secrets` is a generated, checked copy.** Flux cannot query
  NetBox at reconcile time, so git holds a copy of 19 addresses. It is the
  one place the "read, never copy" rule bends, and the copy is guarded:
  `kubernetes/clusters/homelab/cluster-secrets/netbox.json` names the NetBox
  object behind each key, `make -C kubernetes generate-secrets`
  (`scripts/cluster-secrets`) writes the keys that differ, and
  `make -C kubernetes lint` fails while any does. The check also compares
  the plaintext `TS_ROUTES` of the tailscale Deployment with `LAN_PREFIX`.
- **CI cannot run that check.** It has no NetBox token and no age key, so
  drift is caught by `make -C kubernetes lint`, which `check` and `apply`
  run, not by a pull request.
- **The `cilium-lb` pool bounds are not derived.** The tagged LoadBalancer
  addresses must sit inside the pool, and nothing checks that.

## What stays local, and why

- **`dns_domain`.** NetBox models no DNS zone, and the hosts' own names sit
  one label below the zone, so it cannot be derived from a `dns_name`.
- **Versions, pins, tuning and policy.** `versions.env`, image digests, zram
  and Alloy settings, public resolvers, adlists, the VRRP ID.
- **Secrets.** Tokens, passwords, the Pi-hole client list.
- **Disk device per hardware class, locale, and the VM ID convention.** A
  NetBox custom field for each would add a model to maintain for values that
  never differ within a class.
- **The operator.** It has no NetBox entry (`docs/design/operator.md`), so
  dnsmasq's `dhcp-option=3` is the operator's own default route.
- **The `*.yaml.example` inventories.** They document the hostvars a
  NetBox-free environment must supply; no play falls back to them.

## Output redaction

Addresses that are not SOPS values are not covered by the `redact` callback's
SOPS rule, so the callback loads every NetBox address and name itself:
`docs/design/output-redaction.md`.
