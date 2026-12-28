# Navidrome: the main music library

Navidrome, in `kubernetes/clusters/homelab/media/`, serves the main music
library to Subsonic apps on phone and tablet, which download music and play it
offline. Computers do not use it: foobar2000 reads the same files from
Voyager's `music` share.

## Storage

**One dataset on Voyager.** `Voyager/music`, exported over NFS to the cluster
and over SMB to computers. It holds three folders:

| Folder | Content |
| --- | --- |
| `Music` | a copy of a personal music folder |
| `Soundcloud` | a copy of a personal folder of SoundCloud tracks |
| `Spotify` | reserved for the Spotify import (#784) |

Its own dataset, so that the cluster does not reach the personal share the
copies come from, and so that it has its own quota and snapshots.

**The media export's `Music` folder is not in this library.** It is Lidarr's
root folder and one of Jellyfin's libraries, and holds pop compilations that
must not appear in a shuffle here. Navidrome can take it as a second library,
under Settings > Libraries, with a second mount.

**Read-only twice.** The pod mounts the volume `readOnly`, and the SMB share is
exported read-only, so no player can change or delete a file. The SMB share is
writable only while an import runs.

**State on Longhorn.** `/data` is the 5Gi `navidrome-data` claim: SQLite
corrupts on NFS. It holds users, playlists and play counts, and is in the
nightly backup (`docs/design/backups.md`).

### Creating the dataset (TrueNAS CORE)

Done once, before the first deploy:

1. Accounts > Users > Add: username `music`, a new primary group `music`,
   Samba Authentication on, a password (foobar2000's SMB login).
2. Storage > Pools > Voyager > Add Dataset: name `music`, quota 500 GiB. Edit
   Permissions: user and group `music`. Check that a periodic snapshot task
   covers it.
3. In the TrueNAS shell: `mkdir -p /mnt/Voyager/music/{Music,Soundcloud,Spotify}`,
   copy the files in, then `chown -R music:music /mnt/Voyager/music`.
4. Sharing > Unix (NFS) Shares > Add: path `/mnt/Voyager/music`; Advanced:
   Mapall User and Mapall Group `music`; the same authorized networks as the
   Paperless share.
5. Sharing > Windows (SMB) Shares > Add: path `/mnt/Voyager/music`, name
   `music`; Advanced: Export Read Only and Browsable to Network Clients on,
   guest access off. A share that is not browsable is missing from Finder's
   list, with no error.

## Scanning

An hourly scan (`ND_SCANNER_SCHEDULE`), with the file watcher off:
NFS delivers no inotify events. The web UI's activity menu starts a scan at once.

**An empty or missing share loses nothing.** Navidrome marks the tracks missing
and hides them, playlists included. When the files return, the next scan
restores every entry under the same ID. `ND_SCANNER_PURGEMISSING` stays at its
default, `never`, which this depends on.

**Navidrome sorts by tags, not folders.** Tracks with no album tag, which is
most of `Soundcloud`, share one unknown album. Search, artists and playlists
find them.

**A file or folder whose name starts with exactly one dot is skipped**, with no
log line. Names that start with two or more dots are indexed.

## Access

**Its own login, no Authelia.** Subsonic apps cannot follow a login redirect.
Navidrome also accepts a `Remote-User` header from trusted addresses
(`ND_EXTAUTH_TRUSTEDSOURCES`). That stays unset: Traefik's address is a pod
address that changes, so the trusted range would admit other pods, and any of
them could sign in as any user.

**Public share links and usage reporting are off** (`ND_ENABLESHARING`,
`ND_ENABLEINSIGHTSCOLLECTOR`). Artist pictures and descriptions are on, so
artist and album names from the library reach Deezer and ListenBrainz;
`ND_ENABLEEXTERNALSERVICES=false` stops that.

**The login limit is shared.** Navidrome sees Traefik's address, not the
device's, so web logins allow 5 attempts in 20 seconds for everyone behind one
Traefik pod. The Subsonic API allows 5 failures in 20 seconds per user. Above
that, the correct password also gets "Wrong username or password" until the 20
seconds pass, so one device with an old password can lock out another.
Traefik's access log holds the device's address.

**The route excludes `/metrics`**, which has no password. Alloy scrapes the pod
directly.

### First start

The first visitor to an empty `/data` creates the admin account, so there must
be no `IngressRoute` until that account exists:

1. `kubectl --context homelab -n media port-forward svc/navidrome 4533`
2. Open `http://localhost:4533` and create the admin.
3. Merge the route.

`ND_DEVAUTOCREATEADMINPASSWORD` looks like a shortcut, but it writes the
password to the log.

A rebuild that loses `/data` meets the same risk: remove the route, then
restore the volume from backup or repeat these steps.

## Upgrades

0.66.0 is the minimum version: it fixes nine security advisories. It also
converts the database to a form older versions cannot read, so going back needs
the volume from backup.

## Observability

Navidrome serves Prometheus metrics on its web port, scraped through the pod
annotations and shown on `Services/navidrome.json`: `db_model_totals` (tracks,
albums, artists) and `media_scan_last`. The totals include tracks marked
missing, so neither metric shows an empty share. The slow-response alerts
exclude Navidrome, because streams and downloads are long by design.
