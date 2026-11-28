# Operator playbook

## Intent

The operator workstation is a Raspberry Pi 4 on Raspberry Pi OS (Trixie),
reached from an iPad over its USB-C port and from anywhere over Tailscale.
Its first setup was done by hand. This playbook puts that state in git, so a
reflashed or replaced operator is rebuilt by `make -C ansible apply-operator`
instead of from memory.

## Goals

- One playbook, `ansible/playbooks/operator.yaml`, on `hosts: localhost`: the
  operator is the only machine that runs this repo, so it configures itself.
- Apply exactly the hand-made state, nothing new:
  1. An ECM-only USB Ethernet gadget (`usb-ecm-gadget.service`), replacing
     `rpi-usb-gadget`'s `g_ether`, which an iPad enumerates but passes no
     traffic through. The unit binds after NetworkManager, so the shared-mode
     DHCP server answers the host's first requests.
  2. A DNS name for the Pi on the USB link (`operator`, `operator.internal` →
     `10.12.194.1`) in NetworkManager's shared-mode dnsmasq.
  3. Tailscale from its apt repo, `--accept-routes` on, and
     `tailscale-local-routes.service` (ip rule 5260 `lookup main
     suppress_prefixlength 0`), so the LAN stays local at home and goes
     through the subnet router away.

## Non-goals

- A role, NetBox modelling, or per-machine options. Deferred until a second
  kind of operator exists.
- The Tailscale login (needs a browser) and the login shell (dotfiles).
- Replacing `install.sh`, which installs Ansible and stays the first step.

## Constraints

- The gadget parts assume a Pi 4 with `rpi-usb-gadget` already enabled by
  cloud-init (`rpi.enable_usb_gadget: true`), which creates the NetworkManager
  "USB Gadget (shared)" connection the playbook relies on.
- Swapping `g_ether` for the ECM gadget takes effect on the next boot; the
  playbook enables the unit but does not start it.

## Approaches

1. **One playbook (picked).** Least to build; matches the other playbooks.
2. **An `operator` role.** Proposed so a non-Pi operator could reuse it;
   dropped for now to keep the first pass simple.
3. **A doc only.** Not code, so a reflash still depends on a person.

## Verification

The live Pi already holds every change, so `make -C ansible check-operator`
on it must report no changes. Any reported change is a mismatch between the
code and the Pi.
