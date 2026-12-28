#!/bin/sh
# Usage: RESOURCE_DIRS="resources/a resources/b" scripts/run-tofu.sh <command> [tofu args...]
#
# Runs `tofu <command>` in every resource dir, with the shared TF_VARs
# exported once. Called by opentofu/Makefile; see docs/makefile.md.
set -e
cd "$(dirname "$0")/.."

ANSIBLE_TOKEN_FILE=../ansible/inventory/group_vars/proxmox.sops.yaml
# The Pi-hole web password's only source; pihole-config reads it at run time.
DNS_VARS_FILE=../ansible/inventory/group_vars/dns.sops.yaml
VERSIONS_ENV=../versions.env

cmd=$1
shift

if [ -z "$RESOURCE_DIRS" ]; then
	echo "no resource dirs under resources/; nothing to do."
	exit 0
fi

TF_ENCRYPTION="$(./scripts/build-tf-encryption.sh)"
TF_VAR_proxmox_api_token="$(sops -d --extract '["proxmox_api_token"]' "$ANSIBLE_TOKEN_FILE")"
TF_VAR_netbox_url="$NETBOX_API"
TF_VAR_netbox_token="$NETBOX_TOKEN"
TF_VAR_netbox_headers="${NETBOX_HEADERS:-}"
[ -n "$TF_VAR_netbox_headers" ] || TF_VAR_netbox_headers='{}'
# shellcheck source=../versions.env
. "$VERSIONS_ENV"
TF_VAR_talos_version="$TALOS_VERSION"
TF_VAR_talos_schematic_id="$TALOS_SCHEMATIC_ID"
TF_VAR_talos_skylab_schematic_id="$TALOS_SKYLAB_SCHEMATIC_ID"
export TF_ENCRYPTION TF_VAR_proxmox_api_token TF_VAR_netbox_url TF_VAR_netbox_token \
	TF_VAR_netbox_headers TF_VAR_talos_version TF_VAR_talos_schematic_id \
	TF_VAR_talos_skylab_schematic_id

# One dir's tofu run, in a subshell so its secrets cannot reach the next dir.
run_dir() (
	d=$1
	shift
	if [ "$d" = resources/pihole-config ]; then
		TF_VAR_pihole_web_password="$(sops -d --extract '["dns_pihole_web_password"]' "$DNS_VARS_FILE")"
		export TF_VAR_pihole_web_password
	fi
	# `set -a`: an eval'd bare FOO=bar is not exported, and tofu would never see it.
	if [ -f "$d/secrets.env" ]; then
		set -a
		eval "$(sops -d "$d/secrets.env")"
		set +a
	fi
	log=$(mktemp)
	trap 'rm -f "$log" "$log.rc"' EXIT
	start=$(($(date +%s) * 1000))
	{ tofu -chdir="$d" "$cmd" "$@" 2>&1; echo $? > "$log.rc"; } | tee "$log"
	rc=$(cat "$log.rc")
	# The bpg/proxmox provider rejects its own final plan when the Talos ISO
	# does not exist yet; with the ISO in state, a second apply is clean.
	if [ "$rc" -ne 0 ] && [ "$cmd" = apply ] && grep -q "inconsistent final plan" "$log"; then
		echo ">> bpg/proxmox planned VM attributes off a not-yet-created ISO id; re-applying $d once"
		{ tofu -chdir="$d" "$cmd" "$@" 2>&1; echo $? > "$log.rc"; } | tee -a "$log"
		rc=$(cat "$log.rc")
	fi
	if [ "$cmd" = apply ]; then ../scripts/annotate-tofu "$d" "$log" "$start"; fi
	exit "$rc"
)

# `plan -detailed-exitcode` exits 2 for "changes present". Collect it and go
# on, so one dir with drift cannot hide the dirs behind it.
worst=0
for d in $RESOURCE_DIRS; do
	echo ">> tofu $cmd in $d"
	rc=0
	run_dir "$d" "$@" || rc=$?
	if [ "$rc" -eq 2 ] && [ "$cmd" = plan ]; then
		worst=2
	elif [ "$rc" -ne 0 ]; then
		exit "$rc"
	fi
done
exit $worst
