#!/bin/bash
# Installs the host-level prerequisites for running the homelab Ansible
# automation against this machine as the PXE server. Idempotent.
#
# Usage: sudo ./install.sh [target-user], or as root on bare Debian: ./install.sh <user>
#   target-user defaults to $SUDO_USER; falls back to a clear error.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/fetch-verified.sh
. "${SCRIPT_DIR}/scripts/lib/fetch-verified.sh"
# Every tool version is pinned in versions.env, shared with Ansible, OpenTofu
# and CI. Bump there, not here.
# shellcheck source=versions.env
. "${SCRIPT_DIR}/versions.env"

if [[ $EUID -ne 0 ]]; then
    echo "Please run as root (e.g. sudo ./install.sh)" >&2
    exit 1
fi

TARGET_USER="${1:-${SUDO_USER:-}}"
if [[ -z "$TARGET_USER" ]]; then
    echo "No target user resolved. Pass the operator account as the first arg" >&2
    echo "(it gets added to the docker group). Example: sudo ./install.sh joel" >&2
    exit 1
fi
if ! id "$TARGET_USER" &>/dev/null; then
    echo "User '$TARGET_USER' does not exist." >&2
    exit 1
fi

# /etc/os-release exposes ID (debian, ubuntu, …) and VERSION_CODENAME
# (trixie, jammy, …). Docker ships separate repos for debian and ubuntu;
# pick whichever matches.
. /etc/os-release
case "$ID" in
    debian|ubuntu) DOCKER_REPO_DISTRO="$ID" ;;
    *) echo "Unsupported distro: $ID. Edit install.sh to add a case." >&2; exit 1 ;;
esac
CODENAME="${UBUNTU_CODENAME:-${VERSION_CODENAME:-}}"
if [[ -z "$CODENAME" ]]; then
    echo "Could not determine release codename from /etc/os-release." >&2
    exit 1
fi

ARCH="$(dpkg --print-architecture)"
case "$ARCH" in
    amd64|arm64) ;;
    *) echo "Unsupported architecture: $ARCH" >&2; exit 1 ;;
esac

# What install.sh adds, one entry per line, for uninstall.sh to undo: `files`
# it writes, `packages` it names that the host did not have, and `docker-users` it
# put in the docker group.
STATE_DIR=/var/lib/homelab-operator
mkdir -p "$STATE_DIR"

# record <list> <entry>...
record() {
    local list="$STATE_DIR/$1" entry
    shift
    touch "$list"
    for entry in "$@"; do
        grep -qxF -- "$entry" "$list" || echo "$entry" >> "$list"
    done
}

installed() {
    [[ "$(dpkg-query -W -f='${db:Status-Abbrev}' "$1" 2>/dev/null)" == ii* ]]
}

# apt_install [-f <file.deb>] <package>...
# Records the named packages the host lacks. uninstall.sh purges those and
# lets apt autoremove their dependencies, which keeps the base system whole.
apt_install() {
    local pkg new=() target=("$@")
    if [[ "$1" == -f ]]; then
        target=("$2")
        shift 2
    fi
    for pkg in "$@"; do
        installed "$pkg" || new+=("$pkg")
    done
    apt-get install -y "${target[@]}"
    [[ ${#new[@]} -eq 0 ]] || record packages "${new[@]}"
}

# install_release <version> <url> <sums_url> <tar member> <command> [version argv...]
# Skips the download when the command already reports the pinned version;
# matching the bare number ignores a leading v. The asset's suffix says how it
# installs: a .deb through apt, a .tar.gz by its one member, anything else as
# the binary itself.
install_release() {
    local version="$1" url="$2" sums_url="$3" member="$4" asset="${2##*/}" tmp
    shift 4
    [[ "$asset" == *.deb ]] || record files "/usr/local/bin/$1"
    if command -v "$1" >/dev/null 2>&1 && "$@" 2>&1 | grep -qF -- "${version#v}"; then
        echo ">> $1 ${version} already installed"
        return
    fi
    echo ">> Installing $1 ${version} from its upstream release"
    tmp="$(mktemp -d)"
    chmod 0755 "$tmp"
    fetch_verified "$url" "$sums_url" "$asset" "$tmp/$asset"
    case "$asset" in
        *.deb)
            apt_install -f "$tmp/$asset" "$1"
            ;;
        *.tar.gz)
            tar -xzf "$tmp/$asset" -C "$tmp" "$member"
            install -m 0755 "$tmp/$member" "/usr/local/bin/$1"
            ;;
        *)
            install -m 0755 "$tmp/$asset" "/usr/local/bin/$1"
            ;;
    esac
    rm -rf "$tmp"
}

echo ">> Updating apt cache"
apt-get update

# arp-scan: the talos role finds maintenance-mode nodes by MAC on the LAN.
# age decrypts the SOPS files, with sops below.
echo ">> Installing base tooling from apt"
apt_install \
    ca-certificates curl gnupg \
    python3 python3-pip python3-venv \
    git make rsync arp-scan jq openssl sudo openssh-client age

# The PXE and Talos plays become root on localhost without -K (docs/setup.md).
# The file name has no dot: sudo skips any sudoers.d file whose name has one.
echo ">> Granting ${TARGET_USER} passwordless sudo"
SUDOERS_TMP="$(mktemp)"
echo "${TARGET_USER} ALL=(ALL) NOPASSWD: ALL" > "$SUDOERS_TMP"
visudo -cqf "$SUDOERS_TMP"
install -m 0440 "$SUDOERS_TMP" /etc/sudoers.d/homelab-operator
rm -f "$SUDOERS_TMP"
record files /etc/sudoers.d/homelab-operator

# None of these is packaged for Debian or Ubuntu, so each comes from its
# upstream release, checked against that release's checksum file.

# sops decrypts the *.sops.yaml files at apply time (community.sops.load_vars).
rel="https://github.com/getsops/sops/releases/download/${SOPS_VERSION}"
install_release "$SOPS_VERSION" "${rel}/sops-${SOPS_VERSION}.linux.${ARCH}" \
    "${rel}/sops-${SOPS_VERSION}.checksums.txt" "" sops --version

rel="https://github.com/opentofu/opentofu/releases/download/v${TOFU_VERSION}"
install_release "$TOFU_VERSION" "${rel}/tofu_${TOFU_VERSION}_${ARCH}.deb" \
    "${rel}/tofu_${TOFU_VERSION}_SHA256SUMS" "" tofu --version

# talosctl drives the Talos nodes (ansible/roles/talos); kubectl the cluster.
rel="https://github.com/siderolabs/talos/releases/download/${TALOS_VERSION}"
install_release "$TALOS_VERSION" "${rel}/talosctl-linux-${ARCH}" \
    "${rel}/sha256sum.txt" "" talosctl version --client

url="https://dl.k8s.io/release/${KUBERNETES_VERSION}/bin/linux/${ARCH}/kubectl"
install_release "$KUBERNETES_VERSION" "$url" "${url}.sha256" "" kubectl version --client

# flux regenerates each gotk-components.yaml on a version bump
# (kubernetes/Makefile). The release file names carry no v.
rel="https://github.com/fluxcd/flux2/releases/download/${FLUX_VERSION}"
install_release "$FLUX_VERSION" "${rel}/flux_${FLUX_VERSION#v}_linux_${ARCH}.tar.gz" \
    "${rel}/flux_${FLUX_VERSION#v}_checksums.txt" flux flux --version

# helm seeds Cilium once, right after `talosctl bootstrap`
# (docs/design/cilium-bootstrap.md).
url="https://get.helm.sh/helm-${HELM_VERSION}-linux-${ARCH}.tar.gz"
install_release "$HELM_VERSION" "$url" "${url}.sha256sum" "linux-${ARCH}/helm" helm version

# hcloud-upload-image uploads skylab's Talos snapshot to Hetzner
# (`make -C opentofu skylab-image`, docs/design/skylab-provisioning.md).
rel="https://github.com/apricote/hcloud-upload-image/releases/download/${HCLOUD_UPLOAD_IMAGE_VERSION}"
install_release "$HCLOUD_UPLOAD_IMAGE_VERSION" \
    "${rel}/hcloud-upload-image_Linux_${ARCH/amd64/x86_64}.tar.gz" \
    "${rel}/hcloud-upload-image_${HCLOUD_UPLOAD_IMAGE_VERSION#v}_checksums.txt" \
    hcloud-upload-image hcloud-upload-image --version

echo ">> Installing Docker apt key + repo (${DOCKER_REPO_DISTRO}/${CODENAME})"
install -m 0755 -d /etc/apt/keyrings
curl -fsSL "https://download.docker.com/linux/${DOCKER_REPO_DISTRO}/gpg" \
    -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
cat >/etc/apt/sources.list.d/docker.list <<EOF
deb [arch=${ARCH} signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${DOCKER_REPO_DISTRO} ${CODENAME} stable
EOF
record files /etc/apt/keyrings/docker.asc /etc/apt/sources.list.d/docker.list
apt-get update

echo ">> Installing Docker engine + compose plugin"
apt_install \
    docker-ce docker-ce-cli containerd.io \
    docker-buildx-plugin docker-compose-plugin

echo ">> Enabling docker daemon"
systemctl enable --now docker

if ! id -nG "$TARGET_USER" | tr ' ' '\n' | grep -qx docker; then
    echo ">> Adding ${TARGET_USER} to docker group"
    usermod -aG docker "$TARGET_USER"
    record docker-users "$TARGET_USER"
fi

echo
echo ">> Verifying install"
fail=0
for cmd in docker age python3 git make jq openssl sudo ssh rsync arp-scan \
    sops tofu talosctl kubectl flux helm hcloud-upload-image; do
    command -v "$cmd" >/dev/null 2>&1 || { echo "  MISSING: $cmd" >&2; fail=1; }
done
docker compose version >/dev/null 2>&1 || { echo "  MISSING: docker compose plugin" >&2; fail=1; }

# Python 3.13+ matches ansible/Makefile's PYTHON_MIN_VERSION floor.
if python3 -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3, 13) else 1)' 2>/dev/null; then
    echo "  ok: python3 >= 3.13"
else
    echo "  WARN: python3 is < 3.13; 'make build' in ansible/ will refuse to run."
    echo "        Upgrade the distro or set PYTHON=python3.13 (etc.) on make calls."
fi

if [[ $fail -ne 0 ]]; then
    echo
    echo "Install verification failed. See messages above." >&2
    exit 1
fi

echo
echo "Done."
echo "  - ${TARGET_USER} must start a fresh login session (or run 'newgrp docker')"
echo "    before Docker commands work without sudo."
echo "  - Next: run 'make bootstrap-secrets' (as ${TARGET_USER}, not root) to land"
echo "    the age key and NetBox credentials."
