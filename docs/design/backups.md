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
- **Not backed up:** skylab's data (Authelia, Forgejo), the LANCache dataset,
  and the machines, which are rebuilt from git and NetBox.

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

## Schedule

UTC, apart from the snapshot. The jobs are staggered, and Longhorn backs up
two volumes at a time.

| Time | Job |
| --- | --- |
| 01:30 | Longhorn backup |
| 02:00 | Immich's database dump |
| 04:00, Voyager time | ZFS snapshot |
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
3. A volume in scope has existed for 2 days and has no backup.

One missed night never alerts. 50 hours, not 48, because the next night's run
is still going at 48.

Nothing in the cluster checks that the ZFS snapshots run.
