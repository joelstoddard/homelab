# Backups

Every day the cluster's application state is copied to Voyager, and ZFS
snapshots on Voyager hold the history. This page covers the tiers, the
Voyager side, what is backed up and what is not, and the alerts.

## Tiers

| Copy | Cadence | Retention |
| --- | --- | --- |
| Everything → Voyager, then a ZFS snapshot | daily | 14 days |
| Voyager → a second NAS (needs hardware) | weekly | 8 weeks |
| Second NAS → off-site (needs the second NAS) | monthly | as long as affordable |

A tier read by a slower copy keeps twice that copy's interval, so a failed
weekly run can be retried before its source expires. A failed daily run needs
no retry: the next night replaces it.

## What is backed up

- **Every Longhorn volume, by default.** Longhorn's `backup` RecurringJob
  (`longhorn-jobs/`) runs on the group `default`, which every volume without
  a job label of its own joins. A new app needs no change here.
- **Not Prometheus and Loki.** They are the largest and fastest-changing
  volumes, and their history expires. Their claims carry
  `recurring-job.longhorn.io/source: enabled` and
  `recurring-job-group.longhorn.io/no-backup: enabled`, which takes them out
  of `default`; the trim job names both groups. Prometheus's labels are chart
  values. Loki's claim comes from an immutable `volumeClaimTemplate`, so its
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
its own directory before 01:00 UTC. The planned NetBox mirror (#148) is the
first.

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
| 01:00 | Skylab's restic backup |
| 01:30 | Longhorn backup |
| 02:00 | Immich's database dump |
| 04:00, Voyager time | ZFS snapshot |
| 05:00 | restic prune |
| Sunday 06:00 | Longhorn trim, which deletes snapshots and so stays clear of a backup |

On summer time (UTC+1) the snapshot is at 03:00 UTC, so the Longhorn run has 90
minutes. If it takes longer, it must start earlier.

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
3. The same for skylab's backup.
4. The same for the `prune` job, whose `check` finds a damaged repository.
5. A volume in scope has existed for 2 days and has no backup.

One missed night never alerts. 50 hours, not 48, because the next night's run
is still going at 48.

Nothing in the cluster checks that the ZFS snapshots run.
