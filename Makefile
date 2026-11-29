.POSIX:
.PHONY: default help homelab install bootstrap-secrets ansible opentofu dns talos kubernetes kubeconfig \
        build dev lint lint-sops test mutation sops-updatekeys sops-rotate check clean check-env annotate
.NOTPARALLEL:

LIMIT ?=
TAGS ?=
VERBOSITY ?=
EXTRA_VARS ?=

# Secrets locations. Override by exporting from the calling shell.
NETBOX_ENV        ?= $(HOME)/.config/netbox/env
SOPS_AGE_KEY_FILE ?= $(HOME)/.config/sops/age/keys.txt

# Source $(NETBOX_ENV) if it exists, so operators who keep their
# NetBox credentials in a config file don't need to re-export them in
# their shell on every new session. The file is plain shell — KEY=value
# with optional `export`, identical to what you'd put in .zshrc — so we
# evaluate it via $(shell .) rather than `include`-ing it as Make
# syntax. Operator env vars win: we only apply file values to variables
# that are still unset after Make imports the environment.
ifneq (,$(wildcard $(NETBOX_ENV)))
_NB_FILE_URL   := $(shell . $(NETBOX_ENV) && echo $$NETBOX_URL)
_NB_FILE_API   := $(shell . $(NETBOX_ENV) && echo $$NETBOX_API)
_NB_FILE_TOKEN := $(shell . $(NETBOX_ENV) && echo $$NETBOX_TOKEN)
NETBOX_URL     := $(or $(NETBOX_URL),$(_NB_FILE_URL))
NETBOX_API     := $(or $(NETBOX_API),$(_NB_FILE_API))
NETBOX_TOKEN   := $(or $(NETBOX_TOKEN),$(_NB_FILE_TOKEN))
endif

# The Ansible NetBox inventory plugin reads NETBOX_API; opentofu/Makefile
# reads NETBOX_URL. Alias both ways: an exported empty NETBOX_URL would
# shadow the sub-make's own `?=` fallback.
NETBOX_API := $(or $(NETBOX_API),$(NETBOX_URL))
NETBOX_URL := $(or $(NETBOX_URL),$(NETBOX_API))

export NETBOX_API NETBOX_TOKEN NETBOX_URL SOPS_AGE_KEY_FILE

default: help

help:
	@echo "Homelab orchestration."
	@echo
	@echo "Top-level targets:"
	@echo "  homelab           - One command: install -> ansible -> opentofu -> dns -> talos -> kubernetes."
	@echo "  install           - Host prerequisites via install.sh (idempotent, needs sudo)."
	@echo "  bootstrap-secrets - Interactively write the operator's age key + NetBox env."
	@echo "  ansible           - PXE-install hosts, then convert Debian -> Proxmox."
	@echo "  opentofu          - Provision Proxmox guests (LXCs, k8s VMs on the Talos ISO) via OpenTofu."
	@echo "  dns               - Configure the DNS chain, then the Pi-hole pair's adlists, groups and clients."
	@echo "  talos             - Cut the Pis over to Talos, configure every node, bootstrap etcd, merge kubeconfig."
	@echo "  kubernetes        - Bootstrap Flux CD (components, sops-age key, self-managing sync)."
	@echo
	@echo "Dev / maintenance:"
	@echo "  build             - Set up dev environments in subdirs."
	@echo "  dev               - Install / refresh dependencies."
	@echo "  lint              - Lint everything."
	@echo "  test              - Every directory's test_*.py, under the branch-coverage floor in .coveragerc."
	@echo "  mutation          - Mutation-test the Python modules (cosmic-ray), under MUTATION_FLOOR. Slow; weekly in CI."
	@echo "  lint-sops         - Every file a .sops.yaml rule covers is SOPS-encrypted, to exactly its"
	@echo "                      rule's recipients. Offline, no key."
	@echo "  sops-updatekeys   - Re-encrypt every SOPS file to its rule's recipients."
	@echo "  sops-rotate       - Give every SOPS file a new data key (after retiring a recipient)."
	@echo "  kubeconfig        - Merge the cluster context into ~/.kube/config (OPERATOR_SSH=user@host)."
	@echo "  annotate          - Mark a manual change on every dashboard: MSG=\"what changed\" [SOURCE=manual]."
	@echo "  check             - Dry-run everything."
	@echo "  clean             - Clean caches and retry files."
	@echo
	@echo "Required env (sourced from $(NETBOX_ENV) if it exists):"
	@echo "  NETBOX_API / NETBOX_TOKEN  - NetBox dynamic inventory."
	@echo "  SOPS_AGE_KEY_FILE          - default: $(SOPS_AGE_KEY_FILE)"

# Interactively land ~/.config/sops/age/keys.txt + ~/.config/netbox/env.
# Idempotent — won't overwrite existing files unless FORCE=1 is passed.
bootstrap-secrets:
	./bootstrap-secrets.sh $(if $(FORCE),--force)

# Canonical "empty disk to running services" target. Each step is
# idempotent — re-running on a healthy fleet should be a no-op that
# exercises every role's idempotency guarantees.
#
#   ansible   PXE server up; NUCs netbooted Debian → Proxmox (SSH-managed hosts).
#   opentofu  Proxmox guests: LXCs, the 12 k8s VMs booted from the Talos ISO.
#   dns       The DNS chain's containers configured, then the Pi-hole pair's
#             adlists, groups and clients written to pihole-01.
#   talos     Pis cut over to Talos; every node configured; etcd bootstrapped;
#             kubeconfig merged. Needs both stages above: the health check at
#             the end waits for all 20 nodes.
homelab: check-env install ansible opentofu dns talos kubernetes

# install.sh is idempotent and cheap to re-run; we invoke it every
# time rather than gating on a sentinel, which keeps the chain
# resilient against half-bootstrap states.
install:
	sudo ./install.sh

ansible:
	$(MAKE) -C ansible

# Placeholder layers skip with a notice so the chain keeps working; a
# subdir gains a Makefile and `make homelab` extends itself without
# touching this file. opentofu/ and kubernetes/ both exist now and keep
# the guard so a future layer can be added the same way.
opentofu:
	@if [ -f opentofu/Makefile ]; then \
		$(MAKE) -C opentofu; \
	else \
		echo ">> opentofu/ Makefile not present; skipping."; \
	fi

# pihole-config writes to the Pi-hole API, so it runs only once apply-dns has
# installed Pi-hole; opentofu/Makefile leaves it out of its default loop.
dns:
	$(MAKE) -C ansible apply-dns
	$(MAKE) -C opentofu apply LIMIT=pihole-config

# The Talos cluster. pi-cutover skips Pis that are already on Talos (no
# SSH); apply-talos tolerates installed nodes and an already-bootstrapped
# etcd — so this stage is a fast no-op on a healthy fleet.
talos:
	$(MAKE) -C ansible apply-pi-cutover
	$(MAKE) -C ansible apply-talos

kubernetes:
	@if [ -f kubernetes/Makefile ]; then \
		$(MAKE) -C kubernetes; \
	else \
		echo ">> kubernetes/ Makefile not present; skipping."; \
	fi

check-env:
	@missing=0; \
	if [ -z "$$NETBOX_API" ]; then \
		echo "error: NETBOX_API is not set." >&2; \
		echo "       Run 'make bootstrap-secrets' (as the operator, not root) to land" >&2; \
		echo "       $(NETBOX_ENV), then source it from your shell rc." >&2; \
		missing=1; \
	fi; \
	if [ -z "$$NETBOX_TOKEN" ]; then \
		echo "error: NETBOX_TOKEN is not set (see NETBOX_API hint above)." >&2; \
		missing=1; \
	fi; \
	if [ ! -f "$$SOPS_AGE_KEY_FILE" ]; then \
		echo "error: SOPS_AGE_KEY_FILE ($$SOPS_AGE_KEY_FILE) does not exist." >&2; \
		echo "       Run 'make bootstrap-secrets' to generate or paste an age key." >&2; \
		missing=1; \
	fi; \
	exit $$missing

build:
	$(MAKE) -C ansible build

dev:
	$(MAKE) -C ansible dev

# opentofu's own `lint` depends on `dev`, which runs `tofu init` and so needs
# SOPS keys, NetBox credentials and the network. Call its `fmt` instead to
# keep this target cheap and offline; `make check` covers validate.
lint: lint-sops
	$(MAKE) -C ansible lint
	$(MAKE) -C kubernetes lint
	$(MAKE) -C opentofu fmt

# The venv leads PATH so a script the tests start through its python3 shebang
# runs under the patched interpreter and is measured too.
test:
	@export PATH="$(CURDIR)/ansible/.venv/bin:$$PATH" COVERAGE_RCFILE="$(CURDIR)/.coveragerc" \
		COVERAGE_FILE="$(CURDIR)/.coverage"; \
	rm -f .coverage .coverage.*; \
	for d in $$(git ls-files '*test_*.py' | xargs -n1 dirname | sort -u); do \
		coverage run -m unittest discover -s "$$d" -t "$$d" || exit 1; \
	done; \
	coverage combine -q && coverage report

# A ratchet, like the coverage floor: raise it as tests improve, never lower it.
MUTATION_FLOOR := 50

mutation:
	ansible/.venv/bin/pip install -q -r ansible/requirements-mutation.txt
	scripts/mutation-test $(MUTATION_FLOOR)

# Files come from .sops.yaml's path_regex rules, untracked ones included.
SOPS_FILES = git ls-files --cached --others --exclude-standard \
	| grep -E "$$(sed -n 's/^ *- path_regex: //p' .sops.yaml | paste -sd'|' -)"

# The ENC[ must sit outside the metadata, whose own `mac: ENC[` would pass a
# file of plaintext values.
lint-sops:
	@files=$$($(SOPS_FILES)); \
	[ -n "$$files" ] || { echo "no file matches a .sops.yaml path_regex." >&2; exit 1; }; \
	plaintext=; for f in $$files; do \
		grep -Eq '^sops:$$|^sops_mac=' $$f \
			&& grep -v '^sops_' $$f | sed '/^sops:/,$$d' | grep -q 'ENC\[' \
			|| plaintext="$$plaintext $$f"; \
	done; \
	[ -z "$$plaintext" ] || { \
		echo "not SOPS-encrypted:$$plaintext" >&2; \
		echo "run 'sops encrypt -i <file>' on each before committing; this repo is public and its history cannot be revoked." >&2; \
		exit 1; }; \
	echo ">> $$(echo $$files | wc -w | tr -d ' ') files under a .sops.yaml rule are encrypted"
	@scripts/sops-recipients

# Re-encrypt every file to its rule's recipients; adding a key needs only this.
# Retiring one also needs sops-rotate: docs/design/sops-recipients.md.
sops-updatekeys:
	@for f in $$($(SOPS_FILES)); do sops updatekeys -y "$$f" || exit 1; done
	@scripts/sops-recipients

# A new data key for every file, so a retired key cannot read later values.
sops-rotate:
	@for f in $$($(SOPS_FILES)); do sops rotate -i "$$f" || exit 1; done
	@echo ">> rotated every file under a .sops.yaml rule"

# A Grafana annotation for a change no tool records (talosctl, kubectl, a UI);
# docs/design/observability.md, "Change annotations".
SOURCE ?= manual
annotate:
	@[ -n "$(MSG)" ] || { echo 'usage: make annotate MSG="what changed" [SOURCE=manual]' >&2; exit 1; }
	@scripts/annotate "$(SOURCE)" "$(MSG)"

# Merge the Talos cluster's kube context into this machine's ~/.kube/config.
kubeconfig:
	$(MAKE) -C ansible kubeconfig

check: check-env
	$(MAKE) -C ansible check-pxe
	$(MAKE) -C ansible check
	$(MAKE) -C opentofu check
	$(MAKE) -C ansible check-dns
	$(MAKE) -C opentofu check LIMIT=pihole-config
	$(MAKE) -C ansible check-pi-cutover
	$(MAKE) -C ansible check-talos
	$(MAKE) -C kubernetes check

clean:
	$(MAKE) -C ansible clean
