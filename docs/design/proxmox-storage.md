# Proxmox storage

Every Proxmox node has two storages:

| Storage | Where | Holds |
|---|---|---|
| `local` | the node's own disk | VM and container disks, and the images OpenTofu manages: the Talos ISO, the Debian container template, the Debian 12 cloud image |
| `voyager` | Voyager's SMB share `proxmox` | every other ISO |

`voyager` is one cluster-wide storage, declared in
`opentofu/resources/proxmox-storage/`. An ISO uploaded through any node is
available on all four.

## Uploading an ISO

Open a node's UI on port 8443 (`docs/design/ingress-tls.md`, "Request
timeouts"), select the storage `voyager`, then ISO Images > Upload. Proxmox has
no default upload storage: an upload goes to the storage that is open.

## Why it is built this way

**Essential images stay on `local`.** The 12 Talos VMs keep their boot ISO
attached, and Proxmox does not start a VM whose attached ISO is missing. On
`voyager` that ISO would make the cluster's start depend on the NAS.

**ISO content only.** Proxmox offers `voyager` for no VM disk or backup, so no
guest runs from the NAS. The share's `images/` folder holds disks of an earlier
host, which Proxmox does not list.

**SMB, not NFS.** The share exists. An NFS export of the same dataset would
need no password but adds a second path to the same files.

**Its own OpenTofu root.** The storage belongs to the Proxmox cluster, not to
one node, and the other roots are one per node.

**Its own TrueNAS user.** Proxmox keeps the password on every node, in
`/etc/pve/priv/storage/`. The user `proxmox` can reach this share only. The
password is in the root's `secrets.env`; its README has the rotation.

## When Voyager is down

`local` and every running VM are unaffected. A VM with a `voyager` ISO attached
does not start until the ISO is detached. Adding the storage fails, because
Proxmox mounts it first; `make -C opentofu check` only reads the
configuration.

## Creating the user (TrueNAS CORE)

Done once, before the first apply:

1. Accounts > Users > Add: username `proxmox`, a new primary group, shell
   `nologin`, Samba Authentication on, the password from `secrets.env`.
2. Storage > Pools > the `proxmox` dataset > Edit ACL: give the user `proxmox`
   Modify, inherited. Proxmox creates `template/iso/` itself.
3. Check that no other SMB share gives this user access.
