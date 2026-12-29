# Backups

Every day the cluster's application state is copied to Voyager, and ZFS
snapshots on Voyager hold the history. This page covers the tiers, the
Voyager side, what is backed up and what is not, the alerts, and how to
restore.

## Tiers

| Copy | Cadence | Retention |
| --- | --- | --- |
| Everything → Voyager, then a ZFS snapshot | daily | 14 days |
| Prometheus and Loki → Voyager | weekly | 1 year |
| Voyager → a second NAS (needs hardware) | weekly | 8 weeks |
| Second NAS → off-site (needs the second NAS) | monthly | as long as affordable |

A tier read by a slower copy keeps twice that copy's interval, so a failed
weekly run can be retried before its source expires. A failed daily run needs
no retry: the next night replaces it.

## What is backed up

- **Every Longhorn volume, by default.** Longhorn's `backup` RecurringJob
  (`longhorn-jobs/`) runs on the group `default`, which every volume without
  a job label of its own joins. A new app needs no change here.
- **Prometheus and Loki weekly, not nightly.** They are the largest and
  fastest-changing volumes, and losing a few days of them is acceptable. The
  `archive` RecurringJob keeps a year of them, for reading history older than
  the live stores hold ("Old metrics and logs" below). Their claims carry
  `recurring-job.longhorn.io/source: enabled` and
  `recurring-job-group.longhorn.io/no-backup: enabled`, which takes them out
  of `default` and into `archive`; the trim job names both groups.
  Prometheus's labels are chart values. Loki's claim comes from an immutable `volumeClaimTemplate`, so its
  labels are applied by hand, once per claim:

  ```bash
  kubectl --context homelab -n monitoring label pvc storage-loki-0 \
    recurring-job.longhorn.io/source=enabled \
    recurring-job-group.longhorn.io/no-backup=enabled
  ```

  Without them Loki is backed up as well, which is the safe direction. Label a
  new claim before its first 01:30 run: a backup taken earlier is never pruned
  and has to be deleted by hand.
- **Data already on Voyager** (Immich's library, Paperless's documents, the
  media) is covered by its dataset's snapshots alone.
- **All of skylab's `application-data` Volume**, one directory per app
  ("Skylab" below).
- **Not backed up:** the LANCache dataset, and the machines, which are rebuilt
  from git and NetBox.

## Why volume backups

Volume backups are one job and one restore procedure for every app, where
per-app exports are about twenty, and a new app has none until someone writes
it. The cost is that a backup is crash-consistent: a restored database starts
as it would after a power cut, which PostgreSQL and SQLite recover from.

Longhorn keeps the last 7 backups of each volume, so a recent restore never
touches ZFS. That is 7 days unless runs were retried, because Longhorn restarts
a failed run and backs every volume up again. Longhorn forbids any other retention on its store; ZFS snapshots comply, because they
delete nothing from the live directory.

Longhorn's backups are not encrypted, and they hold credentials, so the share
admits the worker nodes only. The dataset is not encrypted either: the pool
predates ZFS encryption, and enabling the feature cannot be undone. Encryption
here would protect only a replicated copy, since TrueNAS unlocks the dataset at
boot. The off-site tier must therefore encrypt what it copies, as it must for
the photos and documents.

## Skylab

Skylab has no Longhorn: its apps share one Volume, one directory each. The
`backup` CronJob (`kubernetes/clusters/skylab/backup/`) mounts the Volume's
root, so a new app's directory is covered with no change.

1. `snapshot_sqlite.py` finds every SQLite database by its file header and
   copies it with SQLite's online backup. A plain copy of a live database can
   be torn, and loses what is still in its `-wal` file.
2. restic sends the Volume, without those live files, and the copies to the
   server at home, encrypted on skylab.

A database that will not copy, because it is damaged or stays locked for five
minutes, is sent as it is, with everything else. Then the job fails, so it
alerts, and its log names the database. An empty Volume fails at once: it means the mount
is missing.

**An app on PostgreSQL is not covered by this alone.** It must write a dump to
its own directory before 01:00 UTC. The NetBox mirror does
(`docs/design/netbox-mirror.md`), and restic leaves its live PostgreSQL
directory out.

The job is root, because every app's files have their own owner, so its egress
policy allows only cluster DNS and the home ingest device.

## Skylab's backups at home

`restic-server/` is restic's `rest-server` over Voyager's `skylab` dataset, at
`restic.${DOMAIN}` on Traefik's `ingest` entry point alone. Skylab reaches it
over the tailnet and the LAN has no route to it.

- **Append-only.** Skylab can add backups and read its own. `forget` and
  `prune` from it are refused. `--private-repos` keeps each login to its own
  repository. A compromised skylab can still add junk, and after 7 unnoticed
  days the good backups age out here, so the ZFS snapshots are the last resort.
- **Its own login.** restic cannot follow Authelia's redirect, so rest-server
  checks an htpasswd line itself.
- **Pruning runs at home**, in the `prune` CronJob, on the share directly:
  `forget --keep-within 7d --prune`, then `check --read-data`, which reads
  every pack and so finds bit rot as well as a broken index. If it reports a
  damaged index, `restic repair index` rebuilds it from the packs. Never use a count such as
  `--keep-daily 7`: a client that can only add snapshots could add false ones
  that push out the real ones.
- **The repository is initialised by hand, once**, so a wiped repository fails
  the job and alerts instead of starting again empty:

  ```bash
  kubectl --context homelab -n restic-server create job init --from=cronjob/prune \
    --dry-run=client -o json \
    | jq '.spec.template.spec.containers[0].args = ["restic init"]' \
    | kubectl --context homelab apply -f -
  ```

  The Job runs once per name, so give a second attempt another name.

- **The repository password** is `repository-password` in the layer's
  `secret.sops.yaml` and in Bitwarden. Without it the backups cannot be read.

## Schedule

UTC, apart from the snapshot. The jobs are staggered, and Longhorn backs up
two volumes at a time.

| Time | Job |
| --- | --- |
| 00:00 | NetBox mirror's import, or its dump once promoted |
| 01:00 | Skylab's restic backup |
| 01:30 | Longhorn backup |
| 02:00 | Immich's database dump |
| Monday 02:30 | Longhorn archive of Prometheus and Loki |
| 04:00, Voyager time | ZFS snapshot |
| 05:00 | restic prune |
| Sunday 06:00 | Longhorn trim, which deletes snapshots and so stays clear of a backup |

On summer time (UTC+1) the snapshot is at 03:00 UTC, so the Longhorn run has 90
minutes. If it takes longer, it must start earlier. A first, full run of 24
volumes takes 17 minutes and sends 12.9 GB, 10.8 GB of it Jellyfin's; skylab's
takes seconds and sends 25 MiB.

A first archive takes 7 minutes and sends 10.5 GiB: 5.8 GiB for 14 days of
Prometheus and 4.7 GiB for 30 days of Loki, compressed. Later runs send only
changed blocks. At those rates a year is 250 to 300 GiB of the `longhorn`
dataset's quota.

## Voyager (TrueNAS CORE)

Done once:

1. Accounts > Users > Add: `longhorn` and `restic`, each with a new primary
   group, no password, login disabled.
2. Storage > Pools > Voyager > Add Dataset: `backups`, with encryption off. The
   pool answers "Encryption feature not enabled" otherwise.
3. Under `backups` add `longhorn` (500 GiB quota, owned by `longhorn`) and
   `skylab` (100 GiB quota, owned by `restic`).
4. Sharing > Unix (NFS) Shares > Add: one share for each path, never the
   parent. Advanced: Mapall user and group are the dataset's owner. Authorized
   Networks cover the worker nodes only. A worker outside those networks cannot
   back up.
5. Tasks > Periodic Snapshot Tasks: `Voyager`, recursive, excluding
   `Voyager/lancache` (the dataset name, not its `/mnt` path), daily at 04:00,
   lifetime 2 weeks.

## Alerts

In `monitoring/app/alerting/rules-backups.yaml`, sent to ntfy:

1. Longhorn has not reached the backup share for 6 hours.
2. No Longhorn run has fully succeeded for 50 hours, or the job is gone. One
   failing volume fails the run although the others are backed up, so look in
   Longhorn's UI for the volume.
3. The same for skylab's backup, and for the NetBox mirror's nightly job, which
   writes the dump that the backup carries.
4. The same for the `prune` job, whose `check` finds a damaged repository.
5. A volume in scope has existed for 2 days and has no backup. A restored
   archive that is still there after 2 days raises it too: delete it.
6. No archive of Prometheus and Loki has succeeded for 15 days. Each holds the
   30 days before it, so a gap in the history starts only after 30.

One missed night never alerts. 50 hours, not 48, because the next night's run
is still going at 48.

Nothing in the cluster checks that the ZFS snapshots run.

## Restoring

A restore brings back the state of that night, wrong settings included. After
one, compare the app with its own design doc. Every path below is exercised
except where it says so.

The commands act on the current context: `kubectl config use-context homelab`.

### An app's volume at home

About two minutes of downtime for a small volume. If the app still runs, take
a fresh backup of the stopped volume in Longhorn's UI first, so nothing since
01:30 is lost.

1. Keep the old volume until the app is confirmed good, then stop the app.
   Flux must be suspended, or it starts the app again:

   ```bash
   NS=changedetection APP=changedetection CLAIM=changedetection-data
   OLD=$(kubectl -n $NS get pvc $CLAIM -o jsonpath='{.spec.volumeName}')
   kubectl patch pv $OLD -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'
   flux suspend kustomization $NS
   kubectl -n $NS scale deploy $APP --replicas=0
   ```

2. Restore the backup to a new volume. `URL` and `SIZE` come from the backup:
   `kubectl -n longhorn-system get backups.longhorn.io` lists them, with the
   volume in `.status.volumeName`, the address in `.status.url` and the bytes
   in `.status.volumeSize`:

   ```bash
   kubectl create -f - <<EOF
   apiVersion: longhorn.io/v1beta2
   kind: Volume
   metadata: {name: $CLAIM-restored, namespace: longhorn-system}
   spec:
     fromBackup: "$URL"
     size: "$SIZE"
     numberOfReplicas: 3
     staleReplicaTimeout: 30
     frontend: blockdev
     accessMode: rwo
     dataEngine: v1
     dataLocality: best-effort
   EOF
   ```

   Wait until it is `detached` with `.status.restoreRequired` false.

3. Put it under the same claim name, with the claim's size in `GI`. The field
   manager matters: Flux strips fields that plain `kubectl` set, which here
   unsets the volume of a bound claim, so the layer fails with "spec is
   immutable":

   ```bash
   kubectl -n $NS delete pvc $CLAIM
   kubectl apply --server-side --field-manager=restore -f - <<EOF
   apiVersion: v1
   kind: PersistentVolume
   metadata: {name: $CLAIM-restored}
   spec:
     capacity: {storage: $GI}
     accessModes: [ReadWriteOnce]
     persistentVolumeReclaimPolicy: Delete
     storageClassName: longhorn
     claimRef: {namespace: $NS, name: $CLAIM}
     csi:
       driver: driver.longhorn.io
       fsType: ext4
       volumeHandle: $CLAIM-restored
       volumeAttributes: {numberOfReplicas: "3", staleReplicaTimeout: "30"}
   ---
   apiVersion: v1
   kind: PersistentVolumeClaim
   metadata: {name: $CLAIM, namespace: $NS}
   spec:
     accessModes: [ReadWriteOnce]
     storageClassName: longhorn
     volumeName: $CLAIM-restored
     resources: {requests: {storage: $GI}}
   EOF
   flux resume kustomization $NS
   kubectl -n $NS scale deploy $APP --replicas=1
   ```

4. Check the app in its UI and that the Flux layer is Ready. Then delete the
   old PersistentVolume and its Longhorn volume. The new volume joins the
   nightly backup by itself; the old one's backups stay on Voyager until they
   are deleted in Longhorn's UI.

PostgreSQL logs "database system was not properly shut down" and replays its
log on the first start. That is expected of a crash-consistent copy.

### Old metrics and logs

A temporary Prometheus or Loki reads a restored archive beside the live one.
One archive holds the 30 days before it, or what the live store kept at the
time, so pick the first one taken after the days you want. About 7 minutes.

1. List the archives, then set `BACKUP` to a name and `STORE` to `prometheus`
   or `loki`:

   ```bash
   kubectl -n longhorn-system get backups.longhorn.io --sort-by=.status.backupCreatedAt \
     -o custom-columns=NAME:.metadata.name,TAKEN:.status.backupCreatedAt,JOB:.status.labels.RecurringJob,VOLUME:.status.volumeName \
     | grep -w archive
   kubectl -n monitoring get pvc prometheus-server storage-loki-0   # which VOLUME is which
   ```

2. Restore it. One replica is enough for a copy, and the group `none` keeps it
   out of the nightly backup:

   ```bash
   URL=$(kubectl -n longhorn-system get backups.longhorn.io $BACKUP -o jsonpath='{.status.url}')
   SIZE=$(kubectl -n longhorn-system get backups.longhorn.io $BACKUP -o jsonpath='{.status.volumeSize}')
   kubectl create -f - <<EOF
   apiVersion: longhorn.io/v1beta2
   kind: Volume
   metadata: {name: $STORE-archive, namespace: longhorn-system}
   spec:
     fromBackup: "$URL"
     size: "$SIZE"
     numberOfReplicas: 1
     staleReplicaTimeout: 30
     frontend: blockdev
     accessMode: rwo
     dataEngine: v1
     dataLocality: disabled
   ---
   apiVersion: v1
   kind: PersistentVolume
   metadata: {name: $STORE-archive}
   spec:
     capacity: {storage: "$SIZE"}
     accessModes: [ReadWriteOnce]
     persistentVolumeReclaimPolicy: Delete
     storageClassName: longhorn
     claimRef: {namespace: monitoring, name: $STORE-archive}
     csi:
       driver: driver.longhorn.io
       fsType: ext4
       volumeHandle: $STORE-archive
       volumeAttributes: {numberOfReplicas: "1", staleReplicaTimeout: "30"}
   ---
   apiVersion: v1
   kind: PersistentVolumeClaim
   metadata:
     name: $STORE-archive
     namespace: monitoring
     labels:
       recurring-job.longhorn.io/source: enabled
       recurring-job-group.longhorn.io/none: enabled
   spec:
     accessModes: [ReadWriteOnce]
     storageClassName: longhorn
     volumeName: $STORE-archive
     resources: {requests: {storage: "$SIZE"}}
   EOF
   ```

3. Start the reader. Its pod waits for the restore, with "volume requires
   restoration" in its events until then:

   ```bash
   kubectl apply -f kubernetes/clusters/homelab/monitoring/archive/$STORE.yaml
   kubectl -n monitoring wait pod/$STORE-archive --for=condition=Ready --timeout=30m
   ```

4. In Grafana, add a data source of the same type with the URL
   `http://prometheus-archive:9090` or `http://loki-archive:3100`, and query it
   in Explore. The dashboards name the live data sources, so they do not show
   it. This step is not exercised.
5. Delete the data source, then the copy. The archives stay on Voyager:

   ```bash
   kubectl delete -f kubernetes/clusters/homelab/monitoring/archive/$STORE.yaml
   kubectl -n monitoring delete pvc $STORE-archive
   ```

Loki logs a corrupt last WAL segment, and Prometheus replaces a lock file. Both
are expected of a crash-consistent copy.

### A day that Longhorn no longer keeps, or no Longhorn at all

Longhorn's engine image turns a backup into a disk image from the plain
directory, with no cluster state.

1. For an older day, clone the ZFS snapshot of `backups/longhorn` to a new
   dataset in TrueNAS and share it like the original. The clone must be
   writable, because the tool writes a lock file; the read-only
   `.zfs/snapshot` directory fails.
2. Never add the clone to Longhorn as a second backup target. Longhorn looks a
   backup up by its name alone, and the clone holds the live store's names.
3. In a pod or container that mounts the clone at `/clone`, with
   `longhornio/longhorn-engine` at the running version. `VOLUME` is the
   directory under `backupstore/volumes/*/*/`, and `BACKUP` the name in its
   `backups/backup_*.cfg`:

   ```bash
   longhorn backup restore-to-file "vfs:///clone?backup=$BACKUP&volume=$VOLUME" \
     --output-file /out/volume.raw --output-format raw
   ```

4. Read the files out with no mount, using `debugfs` from
   `longhornio/longhorn-instance-manager`:

   ```bash
   debugfs -R 'rdump / /out/files' /out/volume.raw
   ```

5. Delete the share and the clone.

### Skylab

A pod in `restic-server` with the `prune` job's Secret, volume and settings
reads the repository directly:

```bash
restic snapshots
restic restore latest --target /out --include /staging/databases/authelia
```

Databases are under `/staging/databases/<app>/`, everything else under
`/application-data/<app>/`. The live database files are deliberately missing
from the second.

Putting the data back on skylab is not exercised. The same restore works from a
pod in skylab's `backup` namespace, whose login can read. Stop the app first,
replace its database with the copy, remove any `-wal` and `-shm` files beside
it, and keep the owner of the original file.
