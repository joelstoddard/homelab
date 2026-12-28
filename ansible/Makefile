# Makefile for Ansible automation

# Variables
LIMIT ?=
TAGS ?=
VERBOSITY ?=
EXTRA_VARS ?=
VENV ?= .venv
# ansible-core 2.22 needs Python >= 3.13. Default to whatever `python3`
# resolves to; override with `PYTHON=python3.13 make build` if you need
# a specific interpreter (e.g. to dodge wheel gaps on bleeding-edge
# 3.14). The `build` target enforces the floor.
PYTHON ?= python3
PYTHON_MIN_VERSION ?= 3.13

default: apply-pxe apply

# Default target
.PHONY: help
help:
	@echo "Playbooks: check-<name> is a dry run, apply-<name> runs it. Each playbook's"
	@echo "header documents its EXTRA_VARS."
	@echo "  pxe         - PXE server and netboot assets; WOL the NUCs (pre-boot)."
	@echo "  main        - Post-install host config. 'check' and 'apply' are short for it."
	@echo "                TAGS=alloy runs Grafana Alloy alone, TAGS=zram the swap device."
	@echo "  dns         - The DNS chain's containers (NetBox tag dns)."
	@echo "  pi-cutover  - Cut Pis over to Talos end to end (EXTRA_VARS pi_cutover_hosts)."
	@echo "  talos       - Bootstrap a Talos cluster (CLUSTER=homelab|skylab)."
	@echo "  upgrade     - Roll config + installer image onto running Talos nodes (EXTRA_VARS upgrade_hosts; CLUSTER)."
	@echo "  reset       - Wipe Talos nodes back to maintenance mode. Destructive (EXTRA_VARS reset_hosts)."
	@echo "  resize      - Power-cycle Talos VMs onto a new Proxmox geometry (EXTRA_VARS resize_hosts)."
	@echo "  operator    - The operator workstation itself, run on the operator."
	@echo
	@echo "Other targets:"
	@echo "  build       - Build the dev environment."
	@echo "  venv        - The venv and its pip packages alone, with no Galaxy collection."
	@echo "  dev         - Install / refresh dependencies."
	@echo "  lint        - ansible-lint on every playbook and role."
	@echo "  kubeconfig  - Merge the cluster context into this machine's ~/.kube/config (OPERATOR_SSH=user@host)."
	@echo "  ping        - Ping hosts."
	@echo "  console     - Open a console."
	@echo "  clean       - Clean temporary files."
	@echo
	@echo "All accept VERBOSITY=vvv and EXTRA_VARS='key=val'; LIMIT= and TAGS= where the playbook honours them."

# Development setup
.PHONY: build
build: venv
	$(VENV)/bin/ansible-galaxy collection install -r collections/requirements.yaml

# The venv and its pip packages, with no Galaxy collection: enough for the
# Python the other directories run, so a Galaxy outage stops only Ansible.
.PHONY: venv
venv:
	@$(PYTHON) -c 'import sys; req = tuple(int(p) for p in "$(PYTHON_MIN_VERSION)".split(".")); \
	  assert sys.version_info[:2] >= req, \
	  f"Python $(PYTHON_MIN_VERSION)+ required, got {sys.version_info.major}.{sys.version_info.minor}"; \
	  print(f"using {sys.executable} ({sys.version.split()[0]})")'
	$(PYTHON) -m venv $(VENV)
	$(VENV)/bin/pip install -r requirements.txt

.PHONY: dev
dev:
	$(VENV)/bin/pip install -r requirements.txt
	$(VENV)/bin/ansible-galaxy collection install -r collections/requirements.yaml

# Lint playbooks
.PHONY: lint
# Explicit paths: auto-discovery from this directory finds one file and
# passes. Exclusions live in .ansible-lint.
lint:
	$(VENV)/bin/ansible-lint playbooks roles pxe.yaml

# One line per playbook: its file, then the flags it honours (CLUSTER passes
# talos_cluster, docs/design/skylab-bootstrap.md). The Talos lifecycle
# playbooks take neither LIMIT nor TAGS, because their localhost and SOPS
# plays need the whole inventory.
PLAYBOOK_pxe        := pxe.yaml LIMIT TAGS
PLAYBOOK_main       := playbooks/main.yaml LIMIT TAGS
PLAYBOOK_dns        := playbooks/dns.yaml LIMIT TAGS
PLAYBOOK_pi-cutover := playbooks/pi-cutover.yaml
PLAYBOOK_talos      := playbooks/talos.yaml LIMIT TAGS CLUSTER
PLAYBOOK_upgrade    := playbooks/upgrade.yaml CLUSTER
PLAYBOOK_reset      := playbooks/reset.yaml
PLAYBOOK_resize     := playbooks/resize.yaml
PLAYBOOK_operator   := playbooks/operator.yaml

PLAYBOOKS := $(patsubst PLAYBOOK_%,%,$(filter PLAYBOOK_%,$(.VARIABLES)))
CLUSTER   ?= homelab

# $(1) is the playbook's name, $(2) the flags for a dry run or none.
define run_playbook
	$(VENV)/bin/ansible-playbook $(firstword $(PLAYBOOK_$(1))) $(2) \
		$(if $(filter CLUSTER,$(PLAYBOOK_$(1))),--extra-vars=talos_cluster=$(CLUSTER)) \
		$(if $(filter LIMIT,$(PLAYBOOK_$(1))),$(if $(LIMIT),--limit=$(LIMIT))) \
		$(if $(filter TAGS,$(PLAYBOOK_$(1))),$(if $(TAGS),--tags=$(TAGS))) \
		$(if $(VERBOSITY),-$(VERBOSITY)) \
		$(if $(EXTRA_VARS),--extra-vars='$(EXTRA_VARS)')
endef

CHECKS  := $(addprefix check-,$(PLAYBOOKS))
APPLIES := $(addprefix apply-,$(PLAYBOOKS))
.PHONY: $(CHECKS) $(APPLIES) check apply

$(CHECKS): check-%:
	$(call run_playbook,$*,--check --diff)

$(APPLIES): apply-%:
	$(call run_playbook,$*,)

check: check-main
apply: apply-main

# Pull the cluster's kube context off the operator (where apply-talos merged
# it) into THIS machine's ~/.kube/config. Non-destructive: existing contexts
# win on any clash and the current context is left alone. Needs only kubectl
# here and SSH to the operator.
#   make kubeconfig OPERATOR_SSH=joel@operator.example.com
OPERATOR_SSH ?=
KUBE_CONTEXT ?= homelab
.PHONY: kubeconfig
kubeconfig:
	@[ -n "$(OPERATOR_SSH)" ] || { echo "OPERATOR_SSH=user@host must be set." >&2; exit 1; }
	@set -e; tmp=$$(mktemp); trap 'rm -f "$$tmp" "$$tmp.merged"' EXIT; \
	ssh $(OPERATOR_SSH) 'kubectl config view --raw --minify --flatten --context $(KUBE_CONTEXT)' > "$$tmp"; \
	mkdir -p "$$HOME/.kube"; \
	if [ -f "$$HOME/.kube/config" ]; then cp -p "$$HOME/.kube/config" "$$HOME/.kube/config.bak.$$(date +%Y%m%d%H%M%S)"; fi; \
	KUBECONFIG="$$HOME/.kube/config:$$tmp" kubectl config view --raw --flatten > "$$tmp.merged"; \
	install -m 600 "$$tmp.merged" "$$HOME/.kube/config"; \
	echo "merged context $(KUBE_CONTEXT) into $$HOME/.kube/config (backup alongside). Try: kubectl --context $(KUBE_CONTEXT) get nodes"

# Ping all hosts
.PHONY: ping
ping:
	$(VENV)/bin/ansible all -m ping \
		$(if $(LIMIT),--limit=$(LIMIT))

# Clean temporary files
.PHONY: clean
clean:
	docker compose --project-directory ./roles/00-pxe/files down
	find . -name "*.retry" -delete
	find . -name "*.pyc" -delete
	find . -name "__pycache__" -type d -exec rm -rf {} +; 2>/dev/null || true

.PHONY: console
console:
	$(VENV)/bin/ansible-console \
		$(if $(LIMIT),--limit=$(LIMIT))
