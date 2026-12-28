# Docs

Longer-form documentation for this homelab. The repo-root [`README.md`](../README.md)
is the front door — short, action-oriented. These docs go deeper for when
something breaks at 2am or someone (likely future-me) needs to reconstruct
the mental model from scratch.

## Index

| Doc | What it covers | Read when |
| --- | --- | --- |
| [setup.md](./setup.md) | Zero-to-`make homelab` on a new operator workstation. | First time, or rebuilding a workstation. |
| [architecture.md](./architecture.md) | The four layers, the data flow from NetBox → playbooks, secrets model, host topology. | Building a mental model, or onboarding someone else. |
| [pxe-flow.md](./pxe-flow.md) | What actually happens between "WOL packet" and "Debian login prompt": DHCP-proxy, iPXE chainload, preseed render, late-command. | Debugging a stuck install, or extending PXE to a new OS. |
| [netbooting-pis.md](./netbooting-pis.md) | The Raspberry Pi 4 → Talos path hop by hop: EEPROM, the dnsmasq gate, u-boot, the install, Talos from disk — with the cutover playbook and every failure seen so far. | Cutting a Pi over, or a Pi that won't netboot / won't install / came back on the wrong OS. |
| [skylab-cutover.md](./skylab-cutover.md) | Moving joelst and metachat from the Ashburn server to skylab: the parity gate, the DNS switch, the 7-day rollback window and the cleanup. | Running the cutover, or rolling it back. |
| [talos-bootstrap.md](./talos-bootstrap.md) | Bringing up the Kubernetes cluster: VM ISO boot (OpenTofu) + Pi arm64 netboot (PXE), then `talosctl` config/bootstrap/kubeconfig via the `talos` role. | Bootstrapping or rebuilding the cluster, or debugging a node stuck in maintenance mode. |
| [makefile.md](./makefile.md) | Why the root → subdir `make` chain is ordered as it is, how the environment and `LIMIT`/`TAGS`/`EXTRA_VARS` reach each layer. | Adding a new layer, or wondering why `make homelab` did/didn't do a thing. |
| [design/](./design/) | Why a non-obvious mechanism is the way it is — one doc per concept (Cilium bootstrap, Longhorn, the Tailscale router, ingress and TLS, and more), cited from the code that depends on it. | Before changing something that looks odd on purpose. |

## Conventions

- Hostnames in examples use `<host>.example.com`. The real fleet's FQDNs
  live in NetBox; they're deliberately kept out of the public repo.
- Internal IPs use the documentation ranges (`192.168.1.0/24`,
  `10.0.0.0/24`) where the real subnet would normally appear.
- Code excerpts cite `path:line` so you can jump straight to the source.
  Anything stated as "the role does X" is intended to be verifiable
  against current code — if you find drift, the source is the truth and
  the doc is wrong.

## Not in here

- **Plans and specs** live under `.claude/` and are not committed; a plan is
  spent once executed. The decisions that come out of one are committed as a
  [`design/`](./design/) doc.
- **The AI assistant guidance** lives in [`CLAUDE.md`](../CLAUDE.md). It
  duplicates some architecture detail by design, but it's the spec for
  Claude's behaviour, not for human readers.
- **Inventory mechanics** (NetBox plugin contract, group derivation, static
  fallback) live in [`ansible/inventory/README.md`](../ansible/inventory/README.md).
  That doc is closer to the code it describes.
