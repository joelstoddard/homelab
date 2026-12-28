# Makefile chain

The root `Makefile` is a thin orchestrator over one `Makefile` per layer:
`ansible/`, `opentofu/` and `kubernetes/`. `make help` in each directory
lists its targets; this doc holds what the help text cannot: why the chain is
ordered as it is, and which choices are load-bearing.

## `make homelab`

```
make homelab → check-env install ansible opentofu dns talos kubernetes
```

The prerequisite list is the execution order. Each stage needs what the one
before it made:

| Stage | Runs | Needs |
| --- | --- | --- |
| `check-env` | Three existence checks: `NETBOX_API`, `NETBOX_TOKEN`, the age key file. | Nothing. It fails before any layer does, with the fix in the message. |
| `install` | `sudo ./install.sh` | Nothing. |
| `ansible` | `apply-pxe`, then `apply` | The binaries and the Python that `install` lands. |
| `opentofu` | `tofu apply` in every `resources/*/` | The Proxmox API token that `ansible` mints. |
| `dns` | `apply-dns`, then `tofu apply` in `resources/pihole-config/` | The containers `opentofu` creates. |
| `talos` | `apply-pi-cutover`, then `apply-talos` | Every VM and Pi: its health check waits for all 20 nodes. |
| `kubernetes` | Flux install and sync | The kubeconfig that `talos` merges. |

`pihole-config` writes to the Pi-hole API, which exists only once `apply-dns`
has installed Pi-hole. So `opentofu/Makefile` leaves that directory out of its
default loop and runs it only with `LIMIT=pihole-config`.

Standalone targets (`make ansible`, `make opentofu`) do not run `check-env`.

## Every stage is a no-op on a healthy fleet

This is the test of the chain: `make homelab` on the running homelab finishes
without a reboot or a reinstall. The WOL role leaves hosts that answer SSH
alone, `pi-cutover` skips Pis with no SSH (they run Talos), `apply-talos`
tolerates installed nodes and a bootstrapped etcd, `tofu apply` plans no
change, and the Flux server-side applies change nothing. A new stage must keep
that property.

## `.NOTPARALLEL`

The stages depend on each other, so `make -j4 homelab` must not start two at
once. Nothing is gained by running them in parallel.

## Environment

The root `Makefile` reads `NETBOX_API` and `NETBOX_TOKEN` from
`$NETBOX_ENV` (default `~/.config/netbox/env`) when the shell has not set
them, and exports both, with `SOPS_AGE_KEY_FILE`, to every layer. So a `make`
from a shell that never sourced the file works, and a cron job needs no
wrapper. A value the shell exports wins over the file.

That sourcing happens only in the root `Makefile`: `make -C ansible …` from a
bare shell needs the variables exported.

`NETBOX_API` is the only name for the NetBox URL. The inventory plugin reads
it, and `opentofu/Makefile` passes it on as `TF_VAR_netbox_url`.

## `LIMIT` means two things

In `ansible/` it is `--limit`, a host pattern. In `opentofu/` it is the name
of one `resources/<dir>/`. A `LIMIT` given to the root reaches both, so scope
a root-level run to one layer: `make ansible LIMIT=tango`.

`TAGS`, `VERBOSITY` and `EXTRA_VARS` reach only Ansible. A playbook honours
`LIMIT` and `TAGS` only where its line in the `PLAYBOOK_<name>` table of
`ansible/Makefile` says so: the Talos lifecycle playbooks take neither,
because their localhost and SOPS plays need the whole inventory.

## `opentofu/Makefile`

- **Every real target runs `tofu init` first.** It is quick once providers
  are cached, and a fresh operator's `make homelab` must not stop on missing
  plugins.
- **Secrets stay scoped to one directory.** Each `resources/<dir>/secrets.env`
  is sourced in a subshell around that directory's `tofu` run, so one
  resource's values never reach the next.
- **`check` runs every directory.** `tofu plan -detailed-exitcode` exits 2
  for "changes present"; the loop collects it and goes on, so one directory
  with drift cannot hide the ones after it.
- **`apply` retries once** on the Proxmox provider's "inconsistent final
  plan", which a not-yet-created Talos ISO causes on a fresh node.

## `kubernetes/Makefile`

- **`lint` is split.** `lint-offline` is every check that needs no age key
  and no NetBox token, so CI can run it. `lint` adds the checks that decrypt
  or query NetBox.
- **The offline guards are Python, not recipes.** `lint-offline` runs
  `scripts/lint-kubernetes`, then the root `lint-sops`. The script holds one
  function per guard, each with unit tests in `scripts/test_lint_kubernetes.py`,
  and runs every guard before it exits, so one run names every failure. The
  guards over `kubectl kustomize` output parse the rendered YAML; the guards
  over files that Flux substitutes read lines, because those files are not
  always valid YAML.
- **`lint-offline` runs under the Ansible venv's Python**
  (`LINT_PYTHON ?= ../ansible/.venv/bin/python3`), the one place PyYAML is
  already installed. `make -C ansible venv` builds that venv from PyPI alone,
  with no Galaxy collection, so a Galaxy outage does not stop the Kubernetes
  lint.
- **`lint` covers every `clusters/*` tree**, whatever `CLUSTER` is; `apply`,
  `check` and `status` act on `CLUSTER` alone.
- **Every `kubectl` call names `--context`.** The operator's kubeconfig may
  hold other clusters.

See [`kubernetes/README.md`](../kubernetes/README.md).

## No `tailscale/Makefile`

GitHub Actions applies the tailnet policy from the private policy repo, so it
has no place in `make homelab`. The router is a Flux layer under
`kubernetes/`.

## Adding a layer

1. Give the directory a `Makefile` whose default target is idempotent.
2. Add its target to the root's `homelab:` list, after the stages whose
   output it needs.
3. Add it to the root's `.PHONY` list, to `help`, and to `lint` and `check`
   where it has those targets.
