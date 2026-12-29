# NetBox mirror

A NetBox on skylab that restores NetBox Cloud's backup every night. If NetBox
Cloud is unavailable, Ansible and OpenTofu read the mirror. If it goes away for
good, one commit makes the mirror an editable primary.

NetBox Cloud stays the source of truth (`docs/design/netbox-source-of-truth.md`).
The mirror is at `https://netbox-mirror.${DOMAIN}`, for tailnet members only,
because skylab is a public host and the data is the whole LAN's inventory.

## Design

1. **One value, `NETBOX_ROLE`**, in `kubernetes/clusters/skylab/netbox/app/config/netbox.env`.
   `mirror` is read-only through NetBox's maintenance mode, and the nightly job
   imports. `primary` is editable, the nightly job dumps the mirror's own
   database, and a background worker runs, which merges branches. Any other
   value is read-only, and the job refuses it.
2. **Skylab, not the home cluster**, so the mirror can help to rebuild home.
3. **Its own PostgreSQL and Valkey**, the pattern of the home apps.
4. **Four directories on the Volume**, `application-data/netbox/`: `postgres`,
   `dumps`, `media` and `plugins`, mounted by `subPath` from one claim.

### Nightly job

At 00:00 UTC the `nightly` CronJob:

1. **`fetch.py`** requests an on-demand backup from the NetBox Cloud API, waits
   for it and downloads it. NetBox Cloud's published checksum is not of the
   downloaded file, so the length and the dump header are checked here, and the
   content by the next two steps. It refuses a backup from a
   newer NetBox than the image, because a database cannot be migrated backwards.
2. **`restore.sh`** restores it into `netbox_next`, beside the live database.
3. **`prepare.py`** refuses a schema newer than the installed plugins, runs the
   migrations, checks that there is data, and replaces every login: Cloud's
   API tokens, passwords and identity links do not work here.
4. **`swap.py`** renames `netbox` to `netbox_previous` and `netbox_next` to
   `netbox`. NetBox reconnects, and a request during the swap succeeds. Sessions
   end every night.

A failure before the swap leaves yesterday's data in service. restic takes
`dumps/netbox.dump` to Voyager at 01:00 (`docs/design/backups.md`) and leaves
`postgres/` out, because a copy of a live data directory is not a backup.
Grafana alerts when the job has not completed for 50 hours, and Glance shows
whether NetBox answers.

The API key can list, request and retrieve backups. It must not have the
Restore permission, which could overwrite NetBox Cloud.

### Logins

| Who | How |
|---|---|
| The admin | Authelia (OIDC client `netbox`); the account named `ADMIN_USERNAME`. NetBox creates no account for anyone else, so another Authelia user is refused |
| `breakglass` | Password in `secret-import.sops.yaml`, for when Authelia cannot be reached |
| `automation` | A read-only API token, `nbt_<API_TOKEN_KEY>.<API_TOKEN_SECRET>` from the same file. It is the same after every import |

### Plugins

The image is the unmodified community image. An init container installs the two
plugins of the Cloud instance that NetBox Labs publishes, Branching and Diode,
to the Volume. Every package, Diode's build tools included, is pinned by hash,
and a restart with unchanged pins installs nothing, so it needs no PyPI. The
pod's only internet access is PyPI's two names. Diode has no server here: the
plugin is installed so that its tables have their models.

Do not build the plugins into an image. Their NetBox Limited Use License grants
no right to distribute them, so the image would have to be private, and GitHub
warns that forks of a public repository may read a private package that the
repository can use.

**Tables of Cloud's other plugins stay in the database.** Django ignores them,
and their data is usable if a plugin is published. One of them blocks a delete
after a promotion: a user who owns a NetBox Changes request.
`remove_stale_contenttypes --include-stale-apps` would delete their content
types, so never run it.

### Versions

The image and both plugins are never older than NetBox Cloud's, which are at
`/api/status/` on the Cloud instance. Renovate moves them in one PR
(`netbox mirror`). Before merging one:

1. Both plugins support the NetBox version:
   https://github.com/netboxlabs/netbox-branching/blob/main/COMPATIBILITY.md and
   https://github.com/netboxlabs/diode-netbox-plugin#compatibility.
2. The pins still install together, because Renovate moves a dependency without
   knowing its limits:

   ```bash
   cd kubernetes/clusters/skylab/netbox/app
   docker run --rm --platform linux/amd64 --user 999:0 --tmpfs /plugins:mode=1777 \
     -v "$PWD/plugins:/config:ro" --entrypoint sh \
     "$(sed -n 's/.*image: \(.*netboxcommunity.*\)/\1/p' deployment-netbox.yaml | head -1)" \
     /config/install-plugins.sh
   ```

A PostgreSQL major version needs an empty `postgres/` directory. As a `mirror`,
run the nightly job afterwards. As a `primary`, follow "Restore a promoted
mirror".

## Runbooks

`kubectl` is `kubectl --context skylab -n netbox` throughout.

### NetBox Cloud is unavailable

1. Read the token from the repo root, and put it and the mirror's address in
   `~/.config/netbox/env` as `NETBOX_TOKEN` and `NETBOX_API`. The token is
   `nbt_<API_TOKEN_KEY>.<API_TOKEN_SECRET>`:

   ```bash
   sops decrypt --extract '["stringData"]["API_TOKEN_KEY"]' kubernetes/clusters/skylab/netbox/app/secret-import.sops.yaml
   sops decrypt --extract '["stringData"]["API_TOKEN_SECRET"]' kubernetes/clusters/skylab/netbox/app/secret-import.sops.yaml
   ```

2. Run Ansible and OpenTofu as usual. The data is from the last night.
3. Restore the file when NetBox Cloud is back.

Grafana's NetBox panels and the Glance bookmark stay on NetBox Cloud, because
home's pods have no path to skylab's tailnet services.

### Home is down too

The tailnet's resolver and Authelia's browser path are both at home. On the
operator, add `<address> netbox-mirror.<domain>` to `/etc/hosts`, with the
address from `tailscale ip -4 skylab`, and log in as `breakglass`. Remove the
line afterwards.

### Promote the mirror

Promote only when edits cannot wait for NetBox Cloud.

1. Check that no import is running: `kubectl get jobs`.
2. Commit `NETBOX_ROLE=primary`, merge it, and wait until the `netbox`
   Kustomization has applied it and `kubectl rollout status deploy/netbox`
   succeeds.
3. Take a first dump: `kubectl create job dump --from=cronjob/nightly`.
4. Follow "NetBox Cloud is unavailable" for the clients. The token stays
   read-only; create another in the UI if a client must write.

### Return to NetBox Cloud

Nothing loads the mirror's database into NetBox Cloud, as far as its
documentation says. Ask NetBox Labs, or enter the changes again by hand from
the mirror's change log.

1. Copy the current dump out of the way. The next import replaces it:

   ```bash
   kubectl exec deploy/postgres -c postgres -- pg_dump -Fc -U netbox netbox > promoted.dump
   ```

2. Commit `NETBOX_ROLE=mirror`. **The next import discards every edit made on
   the mirror.** They stay in `netbox_previous` for one day only.

### Restore a promoted mirror

For a `primary` whose database is lost or damaged. The nightly job cannot do
it: in this role it only dumps, and it refuses to dump an empty database.

1. Get `/application-data/netbox/dumps/netbox.dump` from restic
   (`docs/design/backups.md`, "Skylab").
2. Stop NetBox, replace the database and start it again:

   ```bash
   flux --context skylab suspend kustomization netbox
   kubectl scale deploy/netbox --replicas=0
   kubectl exec deploy/postgres -c postgres -- psql -U netbox -d postgres \
     -c 'DROP DATABASE IF EXISTS netbox WITH (FORCE)' -c 'CREATE DATABASE netbox'
   kubectl exec -i deploy/postgres -c postgres -- pg_restore -U netbox -d netbox \
     --no-owner --no-acl --exit-on-error --single-transaction < netbox.dump
   kubectl scale deploy/netbox --replicas=1
   flux --context skylab resume kustomization netbox
   ```

### NetBox answers with errors after a stopped import

A node that restarts in the middle of a swap can leave the database closed.
The login page works, and everything else returns HTTP 500:

```bash
kubectl exec deploy/postgres -c postgres -- psql -U netbox -d postgres \
  -c 'ALTER DATABASE netbox ALLOW_CONNECTIONS true'
```

### Undo an import

```bash
kubectl exec deploy/postgres -c postgres -- psql -U netbox -d postgres \
  -c 'ALTER DATABASE netbox ALLOW_CONNECTIONS false' \
  -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'netbox'" \
  -c 'ALTER DATABASE netbox RENAME TO netbox_bad' \
  -c 'ALTER DATABASE netbox_previous RENAME TO netbox' \
  -c 'ALTER DATABASE netbox ALLOW_CONNECTIONS true'
```

Drop `netbox_bad` when it is no longer needed. The next import runs as usual.

### First install, or a rebuilt Volume

The kubelet does not create a `local` volume's directory. Before the first pod,
create it from a privileged pod on the node, as for Authelia
(`docs/design/authelia.md`, "Live traps"):

```bash
cd /var/mnt/application-data && mkdir -p netbox/postgres netbox/dumps netbox/media netbox/plugins
chown 70:70 netbox/postgres && chown 999:0 netbox/dumps netbox/media netbox/plugins
```

No pod in the layer sets `fsGroup`: it would give the whole tree to one group,
and PostgreSQL refuses a data directory that others can read. The database
starts empty. As a `mirror`, run the job once:
`kubectl create job first --from=cronjob/nightly`. As a `primary`, follow
"Restore a promoted mirror".

### Replace the NetBox Cloud API key

Create the key at https://app.netboxlabs.com/settings/api-keys with List Backups,
read, and Request Backups and Retrieve Backups, read and write. Give it nothing
for Restore Backups. A key's permissions cannot be changed later.
Put it in `secret-cloud.sops.yaml` with `sops`. An expired key fails the
nightly job, and its log names the refused call.

## Rejected

1. **Copying objects through the REST API.** It tolerates version differences,
   but loses IDs and the change log, and each new object type needs code.
2. **Keeping only the dump, with NetBox off.** The first real restore would be
   during the outage.
3. **A mirror that is always editable.** Its edits would have to be merged back.
4. **Installing the plugins in our own image.** See "Plugins".
