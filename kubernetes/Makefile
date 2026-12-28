# GNU make required.
.PHONY: default help build lint lint-offline check apply components secret sync generate generate-secrets probe status
.NOTPARALLEL:

# One Flux installation per cluster, each reconciling its own clusters/<name>
# tree (docs/design/skylab-flux.md). apply, check and status act on CLUSTER;
# lint and generate cover every tree.
CLUSTER ?= homelab
TREE    := clusters/$(CLUSTER)
TREES   := $(sort $(shell find clusters -mindepth 1 -maxdepth 1 -type d))

# The context is named after the cluster. The operator's ~/.kube/config may
# hold unrelated contexts, so never rely on current-context.
KUBE_CONTEXT ?= $(CLUSTER)
KUBECTL      := kubectl --context $(KUBE_CONTEXT)

# The device key decrypts for lint; default matches the root Makefile.
SOPS_AGE_KEY_FILE ?= $(HOME)/.config/sops/age/keys.txt

# Each cluster's own key, which only its sops-age Secret and Bitwarden hold,
# so a lost device or compromised cluster exposes no other tree
# (docs/design/sops-recipients.md).
ifeq ($(CLUSTER),homelab)
AGE_KEY_ITEM := homelab sops cluster
else ifeq ($(CLUSTER),skylab)
AGE_KEY_ITEM := skylab sops cluster
else
$(error CLUSTER must be homelab or skylab, not '$(CLUSTER)')
endif
# A key file appended to the Secret while a cluster switches keys.
AGE_KEY_EXTRA_FILE ?=

# Single source of truth for the Flux and Cilium versions (shared with
# install.sh and the talos role respectively).
VERSIONS_ENV   := $(abspath ../versions.env)
FLUX_VERSION   := $(shell . $(VERSIONS_ENV) && echo $$FLUX_VERSION)
CILIUM_VERSION := $(shell . $(VERSIONS_ENV) && echo $$CILIUM_VERSION)
COMPONENTS     := flux-system/gotk-components.yaml
# The offline guards need PyYAML, which the Ansible venv holds. Not named
# PYTHON: ansible/Makefile gives that name to the interpreter a venv is built from.
LINT_PYTHON    ?= ../ansible/.venv/bin/python3
# Home-only checks name the home tree, whatever CLUSTER is.
HOME_TREE      := clusters/homelab
# The Pi-hole web password's source, and the copies Flux needs, one per layer.
DNS_VARS_FILE      := ../ansible/inventory/group_vars/dns.sops.yaml
PIHOLE_PASSWORD_COPIES := $(HOME_TREE)/nebula-sync/app/secret.sops.yaml \
                          $(HOME_TREE)/host-monitoring/app/secret-pihole-exporter.sops.yaml
# Skylab holds its own copy of both passwords, one repository between them.
RESTIC_SECRETS     := $(HOME_TREE)/restic-server/app/secret.sops.yaml clusters/skylab/backup/app/secret.sops.yaml
CLUSTER_SECRETS    := $(HOME_TREE)/cluster-secrets/app/secrets.sops.yaml
# The CrowdSec bouncer key: Traefik's copy and LAPI's, one value.
BOUNCER_KEYS       := clusters/skylab/traefik/app/bouncer-key.sops.yaml clusters/skylab/crowdsec/app/bouncer-key.sops.yaml
# Which NetBox object each address key of cluster-secrets copies.
NETBOX_MAPPING     := $(HOME_TREE)/cluster-secrets/netbox.json
TS_ROUTES_FILE     := $(HOME_TREE)/tailscale/app/deployment.yaml
# Skylab's probes (docs/design/skylab-security.md).
PROBE_NS             := skylab-probe
PROBE_CURL_IMAGE     := curlimages/curl:8.24.0
PROBE_HTTPD_IMAGE    := busybox:1.38.0

default: apply

help:
	@echo "Flux CD bootstrap, one cluster per run (CLUSTER=homelab|skylab)."
	@echo
	@echo "Targets:"
	@echo "  build     - Verify kubectl, the kube context, the age key and the versions.env pins."
	@echo "  lint      - Every clusters/* tree: gotk-components.yaml matches FLUX_VERSION, the Cilium"
	@echo "              OCIRepository matches CILIUM_VERSION, kubectl kustomize builds each root and"
	@echo "              every */app, every Flux path stays in its own tree, kubernetes/ holds no"
	@echo "              manifest, the root lint-sops passes, every *.json parses, and every"
	@echo "              PIHOLE_PASSWORD copy matches its source, the two CrowdSec bouncer keys match, and the address keys of cluster-secrets"
	@echo "              match NetBox (need the age key, NETBOX_API and NETBOX_TOKEN), only the write routes on the ingest entry point, and skylab's NodePort bind, metadata deny, app egress policies and"
	@echo "              no NodePort/LB Service."
	@echo "  lint-offline - lint without the age-key and NetBox comparisons: scripts/lint-kubernetes under"
	@echo "              LINT_PYTHON (the Ansible venv's python3, for PyYAML), then lint-sops. CI runs it."
	@echo "  generate-secrets - Write the cluster-secrets address keys that differ from NetBox."
	@echo "  check     - Server-side dry run of CLUSTER's flux-system/ (client-side before the first install)."
	@echo "  apply     - components -> sops-age secret -> sync, on CLUSTER. Idempotent. Default."
	@echo "  generate  - Regenerate every tree's gotk-components.yaml from FLUX_VERSION (needs the flux CLI)."
	@echo "  probe     - CLUSTER=skylab: NodePort and metadata-service probes against the live cluster."
	@echo "  status    - flux get all -A + pods, on CLUSTER."
	@echo
	@echo "CLUSTER=$(CLUSTER)  KUBE_CONTEXT=$(KUBE_CONTEXT)  AGE_KEY_ITEM='$(AGE_KEY_ITEM)'  FLUX_VERSION=$(FLUX_VERSION)  CILIUM_VERSION=$(CILIUM_VERSION)"

build:
	@command -v kubectl >/dev/null 2>&1 || { echo "kubectl not installed; run install.sh." >&2; exit 1; }
	@[ -n "$(FLUX_VERSION)" ] || { echo "FLUX_VERSION missing from $(VERSIONS_ENV)." >&2; exit 1; }
	@[ -n "$(CILIUM_VERSION)" ] || { echo "CILIUM_VERSION missing from $(VERSIONS_ENV)." >&2; exit 1; }
	@[ -d "$(TREE)" ] || { echo "$(TREE) does not exist." >&2; exit 1; }
	@kubectl config get-contexts $(KUBE_CONTEXT) >/dev/null 2>&1 || { \
		echo "kube context '$(KUBE_CONTEXT)' not found; run 'make -C ../ansible kubeconfig'." >&2; \
		exit 1; }

# lint-offline is every check that needs no age key, so CI can run it. The
# guards are scripts/lint-kubernetes, one tested function each; every one runs
# and every failure is printed.
#
# The SOPS guard, the root Makefile's lint-sops, is the only thing standing
# between a missed `sops` pass and a permanent leak. Nothing downstream catches one: kustomize-controller's
# decryptor skips any resource carrying no SOPS metadata, so a plaintext
# Secret applies cleanly and the layer goes green — while its real values sit
# in this public repo's history, which no later commit can revoke.
lint-offline:
	@command -v $(LINT_PYTHON) >/dev/null 2>&1 || { \
		echo "$(LINT_PYTHON) not found; run 'make -C ../ansible venv', or pass LINT_PYTHON=<a python3 with PyYAML>." >&2; \
		exit 1; }
	@$(LINT_PYTHON) ../scripts/lint-kubernetes
	@$(MAKE) -C .. lint-sops

lint: lint-offline
	@b=$$(sops -d --extract '["dns_pihole_web_password"]' $(DNS_VARS_FILE)) || exit 1; \
	[ -n "$$b" ] || { echo "dns_pihole_web_password is empty in $(DNS_VARS_FILE)." >&2; exit 1; }; \
	for f in $(PIHOLE_PASSWORD_COPIES); do \
		a=$$(sops -d --extract '["stringData"]["PIHOLE_PASSWORD"]' $$f) || exit 1; \
		[ "$$a" = "$$b" ] || { \
			echo "$$f PIHOLE_PASSWORD differs from dns_pihole_web_password; Flux can only decrypt each layer's own copy, so change them all." >&2; \
			exit 1; }; \
	done
	@echo ">> every PIHOLE_PASSWORD copy matches dns_pihole_web_password"
	@for k in rest-password repository-password; do \
		a=; for f in $(RESTIC_SECRETS); do \
			b=$$(sops -d --extract "[\"stringData\"][\"$$k\"]" $$f) || exit 1; \
			[ -n "$$b" ] && [ "$${a:-$$b}" = "$$b" ] || { \
				echo "$$k is empty or differs between: $(RESTIC_SECRETS)" >&2; exit 1; }; \
			a=$$b; \
		done; \
	done
	@echo ">> skylab's restic passwords match the home server's"
	@a=; for f in $(BOUNCER_KEYS); do \
		b=$$(sops -d --extract '["stringData"]["key"]' $$f) || exit 1; \
		[ -n "$$b" ] && [ "$${a:-$$b}" = "$$b" ] || { \
			echo "the CrowdSec bouncer key is empty or differs between: $(BOUNCER_KEYS); with two values Traefik gets no bans." >&2; exit 1; }; \
		a=$$b; \
	done
	@echo ">> skylab's CrowdSec bouncer key copies match"
	@sops -d --extract '["stringData"]["TALOS_NODE_SOURCE_RANGES"]' $(CLUSTER_SECRETS) | python3 -c 'import ipaddress, json, sys; r = json.load(sys.stdin); sys.exit(not (r and all(ipaddress.ip_network(c).prefixlen == 32 for c in r)))' || { \
		echo "TALOS_NODE_SOURCE_RANGES in $(CLUSTER_SECRETS) must be a non-empty JSON list of /32s." >&2; \
		exit 1; }
	@echo ">> TALOS_NODE_SOURCE_RANGES is a list of node /32s"
	@../scripts/cluster-secrets --check $(NETBOX_MAPPING) $(CLUSTER_SECRETS)
	@a=$$(awk '/name: TS_ROUTES/ { getline; print $$2 }' $(TS_ROUTES_FILE)); \
	b=$$(sops -d --extract '["stringData"]["LAN_PREFIX"]' $(CLUSTER_SECRETS)) || exit 1; \
	[ -n "$$a" ] && [ "$$a" = "$$b" ] || { \
		echo "TS_ROUTES in $(TS_ROUTES_FILE) is empty or differs from LAN_PREFIX, the NetBox prefix tagged lan." >&2; \
		exit 1; }
	@echo ">> TS_ROUTES matches LAN_PREFIX"

# Flux cannot query NetBox, so the address keys of cluster-secrets are a copy:
# this writes the keys that differ from NetBox, and lint fails while any does.
generate-secrets:
	@../scripts/cluster-secrets $(NETBOX_MAPPING) $(CLUSTER_SECRETS)

# Only flux-system/ is dry-run: SOPS-encrypted Secrets elsewhere fail a
# server dry run (top-level `sops:` field, non-base64 values). Before the
# first install a server dry run also fails — it cannot place namespaced
# objects in a Namespace that only exists in the same batch — so fall back
# to client-side validation until the CRDs are there.
check: build lint
	@if $(KUBECTL) get crd kustomizations.kustomize.toolkit.fluxcd.io >/dev/null 2>&1; then \
		$(KUBECTL) apply --server-side --force-conflicts --dry-run=server -k $(TREE)/flux-system; \
	else \
		echo ">> Flux not installed yet; validating $(TREE)/$(COMPONENTS) client-side only."; \
		$(KUBECTL) apply --dry-run=client -f $(TREE)/$(COMPONENTS) >/dev/null && echo ">> components valid"; \
	fi

apply: build lint components secret sync
	@../scripts/annotate flux-bootstrap "flux: install and sync applied to $(CLUSTER)" "cluster:$(CLUSTER)"

# Server-side apply throughout: kustomize-controller drops the kubectl field
# manager when it takes these objects over, so a later re-run with changed
# content would conflict without --force-conflicts. Flux re-asserts git on
# its next reconcile either way.
#
# Two phases (components, then sync) because the CRs in gotk-sync.yaml
# cannot be applied until their CRDs are established.
components:
	$(KUBECTL) apply --server-side --force-conflicts -f $(TREE)/$(COMPONENTS)
	$(KUBECTL) wait --for=condition=Established --timeout=60s crd -l app.kubernetes.io/part-of=flux
	$(KUBECTL) -n flux-system wait --for=condition=Available --timeout=5m deploy --all

# kustomize-controller reads the key from a Secret in the Kustomization's
# namespace at the start of every reconcile; key names must end in .agekey.
# The key travels on stdin only, and an empty or partial read stops before
# the apply: an empty Secret would stop Flux decrypting anything.
secret:
	@command -v bw >/dev/null 2>&1 || { echo "bw (Bitwarden CLI) not installed." >&2; exit 1; }
	@bw status | grep -q '"status":"unlocked"' || { \
		echo "Bitwarden is locked; run: export BW_SESSION=\$$(bw unlock --raw)" >&2; exit 1; }
	@want=$(if $(AGE_KEY_EXTRA_FILE),2,1); \
	key=$$(bw get notes "$(AGE_KEY_ITEM)" && echo \
		$(if $(AGE_KEY_EXTRA_FILE),&& cat "$(AGE_KEY_EXTRA_FILE)")) || exit 1; \
	have=$$(printf '%s\n' "$$key" | grep -c '^AGE-SECRET-KEY-1'); \
	[ "$$have" -eq "$$want" ] || { \
		echo "expected $$want age keys, read $$have; sops-age left unchanged." >&2; exit 1; }; \
	printf '%s\n' "$$key" \
		| $(KUBECTL) -n flux-system create secret generic sops-age \
			--from-file=age.agekey=/dev/stdin --dry-run=client -o yaml \
		| $(KUBECTL) apply --server-side --force-conflicts -f -

sync:
	$(KUBECTL) apply --server-side --force-conflicts -k $(TREE)/flux-system
	$(KUBECTL) -n flux-system wait --for=condition=Ready --timeout=5m gitrepository/flux-system
	$(KUBECTL) -n flux-system wait --for=condition=Ready --timeout=5m kustomization/flux-system

# Upgrade flow: bump versions.env -> sudo ./install.sh -> make generate ->
# PR. Flux upgrades every cluster itself when the merge lands on main.
generate:
	@command -v flux >/dev/null 2>&1 || { echo "flux not installed; run install.sh." >&2; exit 1; }
	@for t in $(TREES); do \
		flux install --export --version=$(FLUX_VERSION) > $$t/$(COMPONENTS) || exit 1; \
		echo ">> $$t/$(COMPONENTS) at $(FLUX_VERSION)"; \
	done

# The runbook probes of docs/design/skylab-security.md, each with a positive
# control so a dead backend or a pod with no network cannot fake a pass. The
# throwaway namespace has no egress policy, so the metadata probe tests the
# cluster-wide deny alone.
probe:
	@[ "$(CLUSTER)" = skylab ] || { echo "probe is for a public cluster: CLUSTER=skylab." >&2; exit 1; }
	@kubectl config get-contexts $(KUBE_CONTEXT) >/dev/null 2>&1 || { \
		echo "kube context '$(KUBE_CONTEXT)' not found; run 'make -C ../ansible kubeconfig'." >&2; exit 1; }
	@set -e; \
	k="$(KUBECTL) -n $(PROBE_NS)"; \
	$(KUBECTL) create namespace $(PROBE_NS) >/dev/null; \
	trap '$(KUBECTL) delete namespace $(PROBE_NS) --wait=false >/dev/null' EXIT; \
	$$k run backend --image=$(PROBE_HTTPD_IMAGE) --port=8080 --command -- \
		sh -c 'echo ok > /tmp/index.html && exec httpd -f -p 8080 -h /tmp' >/dev/null; \
	$$k run client --image=$(PROBE_CURL_IMAGE) --command -- sleep 600 >/dev/null; \
	$$k wait --for=condition=Ready --timeout=2m pod/backend pod/client >/dev/null; \
	$$k expose pod backend --type=NodePort --port=80 --target-port=8080 >/dev/null; \
	port=$$($$k get service backend -o jsonpath='{.spec.ports[0].nodePort}'); \
	ip=$$($(KUBECTL) get nodes -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}'); \
	$$k exec client -- curl -sf -m5 -o /dev/null http://backend.$(PROBE_NS).svc.cluster.local/ \
		|| { echo "FAIL: the NodePort's backend does not answer in-cluster; the probe proves nothing." >&2; exit 1; }; \
	if curl -s -m5 -o /dev/null http://$$ip:$$port/; then \
		echo "FAIL: NodePort $$port answers on the public address $$ip." >&2; exit 1; fi; \
	echo ">> NodePort $$port: answers in-cluster, not on the public address"; \
	$(KUBECTL) -n kube-system exec ds/cilium -c cilium-agent -- cilium-dbg statedb \
		| python3 -c 'import ipaddress, json, sys; bad = [r["DeviceName"] for r in json.load(sys.stdin)["node-addresses"] if r["NodePort"] and not ipaddress.ip_address(r["Addr"]).is_loopback]; print(*bad); sys.exit(1 if bad else 0)' \
		|| { echo "FAIL: Cilium serves NodePorts on a non-loopback address (devices above)." >&2; exit 1; }; \
	echo ">> NodePort addresses: loopback only in Cilium's node-address table"; \
	$$k exec client -- curl -s -m5 -o /dev/null https://www.cloudflare.com/ \
		|| { echo "FAIL: the probe pod cannot reach the internet; the metadata probe proves nothing." >&2; exit 1; }; \
	if $$k exec client -- curl -s -m5 -o /dev/null http://169.254.169.254/hetzner/v1/userdata; then \
		echo "FAIL: a pod reaches the metadata service, which serves the machine config." >&2; exit 1; fi; \
	echo ">> metadata service: unreachable from a pod with internet access"

status:
	flux --context $(KUBE_CONTEXT) get all -A
	$(KUBECTL) -n flux-system get pods -o wide
