# GNU make required.
.PHONY: default help build dev fmt lint check apply clean check-secrets skylab-image skylab-rebuild skylab-tailnet-free

# LIMIT=<dirname> filters iteration to one resources/<dirname>/.
LIMIT ?=

# The Ansible inventory plugin reads NETBOX_API; this Makefile historically
# read NETBOX_URL. Accept either so one env file serves both toolchains.
export NETBOX_URL ?= $(NETBOX_API)

ANSIBLE_TOKEN_FILE  := ../ansible/inventory/group_vars/proxmox.sops.yaml
# The Pi-hole web password's only source; pihole-config reads it at run time.
DNS_VARS_FILE       := ../ansible/inventory/group_vars/dns.sops.yaml
OPENTOFU_SECRETS    := secrets.sops.yaml
# Single source of truth for the Talos version and schematics (shared with
# ansible + install.sh). Sourced in run_tofu and exported as
# TF_VAR_talos_version / TF_VAR_talos_schematic_id /
# TF_VAR_talos_skylab_schematic_id; skylab-image sources it too.
VERSIONS_ENV        := $(abspath ../versions.env)

# Resource dirs to iterate. resources/ may not exist yet on scaffold
# commit; the wildcard returns empty and targets become no-ops.
#
# pihole-config runs only by name: it needs Pi-hole installed by
# `make -C ../ansible apply-dns`, so the root Makefile's `dns` target calls it
# after that playbook.
ifneq ($(LIMIT),)
RESOURCE_DIRS := resources/$(LIMIT)
else
RESOURCE_DIRS := $(filter-out resources/pihole-config,$(wildcard resources/*))
endif

default: apply

help:
	@echo "OpenTofu orchestration."
	@echo
	@echo "Targets:"
	@echo "  build   - Verify tofu + sops binaries present."
	@echo "  dev     - tofu init in each resources/*/."
	@echo "  fmt     - tofu fmt -check, recursive. No init, no credentials."
	@echo "  lint    - fmt + tofu validate."
	@echo "  check   - tofu plan -detailed-exitcode."
	@echo "  apply   - tofu apply -auto-approve. Default."
	@echo "  clean   - Remove .terraform/ in each dir."
	@echo "  skylab-image - Upload skylab's Talos snapshot unless one exists. Bills a temporary server."
	@echo "  skylab-rebuild - Replace the skylab server from the current snapshot and config. Remove its tailnet device first."
	@echo
	@echo "Filter to one resource dir with LIMIT=<dirname>."
	@echo "resources/pihole-config runs only with LIMIT=pihole-config, after 'make -C ../ansible apply-dns'."

check-secrets:
	@command -v tofu >/dev/null 2>&1 || { echo "tofu not installed; run install.sh." >&2; exit 1; }
	@command -v sops >/dev/null 2>&1 || { echo "sops not installed; run install.sh." >&2; exit 1; }
	@[ -f $(ANSIBLE_TOKEN_FILE) ] || { \
		echo "missing $(ANSIBLE_TOKEN_FILE)." >&2; \
		echo "run 'make -C ../ansible apply' to mint the cluster API token first." >&2; \
		exit 1; }
	@[ -f $(OPENTOFU_SECRETS) ] || { \
		echo "missing $(OPENTOFU_SECRETS)." >&2; \
		echo "run 'make bootstrap-secrets' from repo root." >&2; \
		exit 1; }
	@[ -f $(VERSIONS_ENV) ] || { \
		echo "missing $(VERSIONS_ENV) (the Talos version source of truth)." >&2; \
		exit 1; }
	@[ -n "$$NETBOX_URL" ] && [ -n "$$NETBOX_TOKEN" ] || { \
		echo "NETBOX_API (or NETBOX_URL) and NETBOX_TOKEN must be exported (e.g. 'set -a; . ~/.config/netbox/env; set +a')." >&2; \
		exit 1; }
	@sops -d --extract '["proxmox_api_token"]' $(ANSIBLE_TOKEN_FILE) >/dev/null
	@sops -d --extract '["dns_pihole_web_password"]' $(DNS_VARS_FILE) >/dev/null
	@sops -d --extract '["state_encryption_passphrase"]' $(OPENTOFU_SECRETS) >/dev/null
	@# Per-resource secrets — each resources/<dir>/secrets.env (if present)
	@# is a SOPS-encrypted dotenv with `TF_VAR_*=…` lines scoped to that
	@# single resource. Verify each decrypts cleanly. The Makefile
	@# eval-sources them at apply time (see `define run_tofu`).
	@for d in $(RESOURCE_DIRS); do \
		case $$d in resources/skylab|resources/cloudflare|resources/proxmox-storage) \
			[ -f $$d/secrets.env ] || { \
				echo "missing $$d/secrets.env (provider token); see $$d/README.md." >&2; \
				exit 1; } ;; \
		esac; \
		if [ -f $$d/secrets.env ]; then \
			sops -d $$d/secrets.env >/dev/null || exit $$?; \
		fi; \
	done

build: check-secrets

# Run `tofu $(1) $(2)` in every resource dir with shared env exported once.
#
# Per-resource secrets.env files are eval-sourced under `set -a`: an eval'd
# bare `FOO=bar` sets a shell variable, not an exported one, so tofu — a child
# process — would never see it. Without this, a required TF_VAR errors out and
# a defaulted one silently falls back to its default.
#
# Each dir runs in a subshell so one resource's secrets can't leak into the
# next one's tofu run; the shared TF_VARs above are exported before the loop
# and so are inherited by every subshell.
#
# `plan` carries -detailed-exitcode, where 2 means "changes present" and 1
# means error. Collect a 2 and continue, so one dir with drift cannot hide the
# dirs behind it.
#
# `apply` retries once on the bpg/proxmox provider's "Provider produced
# inconsistent final plan": when the Talos ISO does not exist yet, the VM
# attributes that depend on its id are unknown at plan time and the provider
# rejects its own final plan after creating the ISO. The second apply, with
# the ISO in state, is clean — observed on all four NUCs. Keeps `make
# homelab` hands-off on a fresh node.
define run_tofu
	@set -e; \
	if [ -z "$(strip $(RESOURCE_DIRS))" ]; then \
		echo "no resource dirs under resources/; nothing to do."; \
		exit 0; \
	fi; \
	export TF_ENCRYPTION="$$(./scripts/build-tf-encryption.sh)"; \
	export TF_VAR_proxmox_api_token="$$(sops -d --extract '["proxmox_api_token"]' $(ANSIBLE_TOKEN_FILE))"; \
	export TF_VAR_netbox_url="$$NETBOX_URL"; \
	export TF_VAR_netbox_token="$$NETBOX_TOKEN"; \
	export TF_VAR_netbox_headers="$${NETBOX_HEADERS:-}"; \
	[ -n "$$TF_VAR_netbox_headers" ] || TF_VAR_netbox_headers='{}'; \
	export TF_VAR_talos_version="$$(. $(VERSIONS_ENV) && echo $$TALOS_VERSION)"; \
	export TF_VAR_talos_schematic_id="$$(. $(VERSIONS_ENV) && echo $$TALOS_SCHEMATIC_ID)"; \
	export TF_VAR_talos_skylab_schematic_id="$$(. $(VERSIONS_ENV) && echo $$TALOS_SKYLAB_SCHEMATIC_ID)"; \
	worst=0; \
	for d in $(RESOURCE_DIRS); do \
		echo ">> tofu $(1) in $$d"; \
		rc=0; \
		( \
			if [ "$$d" = resources/pihole-config ]; then \
				TF_VAR_pihole_web_password="$$(sops -d --extract '["dns_pihole_web_password"]' $(DNS_VARS_FILE))"; \
				export TF_VAR_pihole_web_password; \
			fi; \
			if [ -f $$d/secrets.env ]; then \
				set -a; eval "$$(sops -d $$d/secrets.env)"; set +a; \
			fi; \
			log=$$(mktemp); trap 'rm -f "$$log" "$$log.rc"' EXIT; \
			start=$$(($$(date +%s) * 1000)); \
			{ tofu -chdir=$$d $(1) $(2) 2>&1; echo $$? > "$$log.rc"; } | tee "$$log"; \
			rc=$$(cat "$$log.rc"); \
			if [ "$$rc" -ne 0 ] && [ "$(1)" = apply ] && grep -q "inconsistent final plan" "$$log"; then \
				echo ">> bpg/proxmox planned VM attributes off a not-yet-created ISO id; re-applying $$d once"; \
				{ tofu -chdir=$$d $(1) $(2) 2>&1; echo $$? > "$$log.rc"; } | tee -a "$$log"; \
				rc=$$(cat "$$log.rc"); \
			fi; \
			if [ "$(1)" = apply ]; then ../scripts/annotate-tofu $$d "$$log" $$start; fi; \
			exit $$rc \
		) || rc=$$?; \
		if [ "$$rc" -eq 2 ] && [ "$(1)" = plan ]; then \
			worst=2; \
		elif [ "$$rc" -ne 0 ]; then \
			exit $$rc; \
		fi; \
	done; \
	exit $$worst
endef

# init is idempotent and quick once providers are cached, so every real
# target runs it: a fresh operator's `make homelab` must not die on
# "Required plugins are not installed".
dev: check-secrets
	$(call run_tofu,init,)

# Separate from lint so the repo-root `make lint` can call it: no `tofu init`,
# so it needs no credentials and no network. Recursive, so modules/ is covered.
fmt:
	tofu fmt -check -recursive .

lint: fmt dev
	$(call run_tofu,validate,)

check: dev
	$(call run_tofu,plan,-detailed-exitcode)

apply: dev
	$(call run_tofu,apply,-auto-approve)

# Hetzner has no image-upload API: hcloud-upload-image boots a temporary
# server, a billing event, so this never runs as part of apply
# (docs/design/skylab-provisioning.md, "The image is an explicit step").
SKYLAB_SECRETS := resources/skylab/secrets.env

skylab-image:
	@set -e; \
	. $(VERSIONS_ENV); \
	set -a; eval "$$(sops -d $(SKYLAB_SECRETS))"; set +a; \
	labels="talos_version=$$TALOS_VERSION,talos_schematic=$$(printf %s "$$TALOS_SKYLAB_SCHEMATIC_ID" | cut -c1-32)"; \
	found=$$(printf 'Authorization: Bearer %s\n' "$$HCLOUD_TOKEN" \
		| curl -fsSG -H @- https://api.hetzner.cloud/v1/images \
			--data-urlencode type=snapshot --data-urlencode "label_selector=$$labels" \
		| python3 -c 'import json, sys; print(len(json.load(sys.stdin)["images"]))'); \
	if [ "$$found" -gt 0 ]; then \
		echo ">> snapshot $$labels exists; skipping upload"; \
		exit 0; \
	fi; \
	hcloud-upload-image upload \
		--image-url "https://factory.talos.dev/image/$$TALOS_SKYLAB_SCHEMATIC_ID/$$TALOS_VERSION/hcloud-amd64.raw.xz" \
		--compression xz \
		--architecture x86 \
		--description "Talos $$TALOS_VERSION skylab" \
		--labels "$$labels"

# The new node joins the tailnet as a new device, so a device still named
# skylab would make it skylab-1. Checked first, before anything bills.
skylab-tailnet-free:
	@if ! tailscale status --json | python3 -c 'import json, sys; peers = json.load(sys.stdin).get("Peer") or {}; sys.exit(any(p["DNSName"].split(".")[0] == "skylab" for p in peers.values()))'; then \
		echo ">> a tailnet device still holds the name skylab; remove it in the Tailscale admin console first"; \
		exit 1; \
	fi

# Replaces the server from the current snapshot and a fresh config; the
# primary IP and Forgejo's Volume survive (docs/design/skylab-upgrades.md).
skylab-rebuild: RESOURCE_DIRS := resources/skylab
skylab-rebuild: skylab-tailnet-free dev skylab-image
	$(MAKE) -C ../ansible apply-talos CLUSTER=skylab TAGS=config
	@set -e; \
	set -a; eval "$$(sops -d $(SKYLAB_SECRETS))"; set +a; \
	id=$$(printf 'Authorization: Bearer %s\n' "$$HCLOUD_TOKEN" \
		| curl -fsSG -H @- https://api.hetzner.cloud/v1/servers --data-urlencode name=skylab \
		| python3 -c 'import json, sys; print(json.load(sys.stdin)["servers"][0]["id"])'); \
	echo ">> lifting delete and rebuild protection on server $$id"; \
	printf 'Authorization: Bearer %s\n' "$$HCLOUD_TOKEN" \
		| curl -fsS -H @- -H 'Content-Type: application/json' -X POST \
			-d '{"delete": false, "rebuild": false}' \
			https://api.hetzner.cloud/v1/servers/$$id/actions/change_protection > /dev/null
	@# The replacement server takes delete and rebuild protection from main.tf.
	$(call run_tofu,apply,-auto-approve -replace=hcloud_server.skylab[0])
	@echo ">> next: make -C ../ansible apply-talos CLUSTER=skylab"

clean:
	@for d in $(RESOURCE_DIRS); do rm -rf $$d/.terraform; done
