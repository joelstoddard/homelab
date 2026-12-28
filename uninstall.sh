#!/bin/bash
# Reverse of install.sh. It undoes what install.sh recorded under
# /var/lib/homelab-operator: the files it wrote, the apt packages the host did
# not already have, and the docker group memberships it granted. apt then
# autoremoves their dependencies, so a package the host had before stays.
#
# A host set up before install.sh kept a record has none. Run install.sh there
# once: it records its files, but its packages stay, because nothing says
# which of them the host already had.
#
# Operator-private state (ansible/.venv, ~/.config/sops/, ~/.config/netbox/)
# is NOT touched: that belongs to the operator, not to install.sh.
#
# Usage: sudo ./uninstall.sh

set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "Please run as root (e.g. sudo ./uninstall.sh)" >&2
    exit 1
fi

STATE_DIR=/var/lib/homelab-operator
if [[ ! -d "$STATE_DIR" ]]; then
    echo "No install record at ${STATE_DIR}; nothing to undo." >&2
    exit 1
fi

# recorded <list>: its entries, or nothing when install.sh never wrote it.
recorded() {
    [[ ! -f "$STATE_DIR/$1" ]] || cat "$STATE_DIR/$1"
}

# Before the packages go, while the group still exists.
while read -r user; do
    echo ">> Removing ${user} from the docker group"
    gpasswd -d "$user" docker || true
done < <(recorded docker-users)

# Before the packages too: dpkg keeps a directory that still holds a file.
while read -r file; do
    echo ">> Removing ${file}"
    rm -f "$file"
done < <(recorded files)

mapfile -t packages < <(recorded packages)
if [[ ${#packages[@]} -gt 0 ]]; then
    echo ">> Purging the ${#packages[@]} apt packages install.sh added"
    apt-get purge -y "${packages[@]}"
    apt-get autoremove --purge -y
fi

# Not something install.sh wrote, so it is asked for: the images, containers
# and volumes Docker made afterwards.
if [[ -d /var/lib/docker ]]; then
    read -rp "Remove /var/lib/docker (deletes all Docker images, containers, volumes)? [y/N] " -n 1 reply
    echo
    if [[ "$reply" =~ ^[Yy]$ ]]; then
        rm -rf /var/lib/docker
    fi
fi

rm -rf "$STATE_DIR"

echo
echo "Done. Operator state was left alone:"
echo "  - ~/.config/sops/age/keys.txt and ~/.config/netbox/env"
echo "  - ansible/.venv ('rm -rf ansible/.venv')"
