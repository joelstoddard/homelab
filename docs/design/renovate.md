# Renovate: automated dependency updates

`renovate.json5` at the repo root configures the Mend-hosted Renovate app,
which opens a pull request for every pinned version that has a newer
release. Every merge is manual.

## Problem

Versions live in many places: `versions.env`, Ansible role
defaults, Compose files, OpenTofu `versions.tf`, Kubernetes manifests and
HelmReleases. Nothing reports when one falls behind, so bumps happen only
when something breaks.

## Design

- **The hosted app, not a self-hosted runner.** The app needs no workflow,
  token or server here. A self-hosted GitHub Actions runner could run
  commands on a PR branch, but it adds a scheduled workflow, a stored
  credential and a runner image to keep current. An in-cluster CronJob would
  hold a GitHub token in the cluster and stop with the cluster. The cost of
  the hosted app is that the PR notes below carry the commands it cannot run.

- **Nothing automerges.** A merge to `main` is a Flux deploy. The `lint`
  workflow (`.github/workflows/lint.yaml`) runs on every Renovate PR: the
  drift guards in `make -C kubernetes lint-offline`, `make -C ansible build
  lint` and `tofu fmt`. It proves a PR is consistent and installs, not that
  the new version runs on the cluster. The Dependency Dashboard issue lists
  everything pending.

- **Every update opens at once.** There is no schedule, no hourly cap and no
  cap on open PRs (`prHourlyLimit` and `prConcurrentLimit` are 0). Each run
  of the hosted app opens a PR for every update it finds. The cost is review
  load: a backlog lands as one wave of PRs, each running CI.

- **Every cluster tree.** The `flux` and `kubernetes` managers match
  `kubernetes/clusters/*/**`, so a new tree is covered without a config
  change. One bump reaches every cluster on merge
  (`docs/design/skylab-flux.md`).

- **Private images use a token held by the app.** `ghcr.io/joelstoddard/joelst`
  and `ghcr.io/joelstoddard/metachat` are private packages. A `hostRules` entry
  logs in to `ghcr.io` with the secret `GHCR_READ_TOKEN`, a classic GitHub
  token with only the `read:packages` scope, because GitHub's registry accepts
  no fine-grained token. It is a repository secret at developer.mend.io, under
  the repository's Settings, Credentials. The secret must exist before the
  entry is on `main`: a reference to a missing secret stops every Renovate run
  on the repository. An expired token fails only `ghcr.io` lookups, which the
  Dependency Dashboard reports.

- **Paired versions share one PR.** `make -C kubernetes lint` fails when
  `versions.env` and its partner files disagree, so each pair is one group:

  | Group | Files |
  |-------|-------|
  | `cilium` | `CILIUM_VERSION`, each tree's `cilium/app/ocirepository.yaml` tag |
  | `alloy chart` | `ALLOY_CHART_VERSION`, every Alloy HelmRelease, `alloy_version` (apt) |
  | `flux` | `FLUX_VERSION`, each tree's `flux-system/gotk-components.yaml` |

  The `flux` manager regenerates `gotk-components.yaml` whole; the
  `kubernetes` manager is disabled on that file, so its controller images
  never bump one at a time. If a Flux PR arrives without the regenerated
  file, its note says to run `make -C kubernetes generate` on the branch.

  `alloy_version` is the chart's appVersion. The `alloy-apt` custom datasource
  reads the appVersions from the chart repository's index and not from
  Grafana's apt repository, so the hosts are never offered a version ahead of
  the cluster's chart.

  Grafana's `image.tag` and its plugin installer's image are a pair too,
  in one file. A custom manager reads the tag as `docker.io/grafana/grafana`,
  the installer image's depName, so both fall in `config:recommended`'s
  Grafana monorepo group and share the `renovate/grafana-monorepo` branch.
  A Grafana chart PR therefore leaves Grafana's version alone.

- **Talos stays below 1.14.** Talos 1.14 makes `usb-storage` a kernel
  module and stops waiting for USB disks, so the Pis boot into maintenance
  mode ([siderolabs/talos#14260](https://github.com/siderolabs/talos/issues/14260)).
  Kubernetes stays below 1.37, the top of Talos 1.13's support window. Both
  caps are `allowedVersions` rules; lift them with the `versions.env` hold.
  Merging a Talos or Kubernetes PR changes no node: `make -C ansible
  apply-upgrade` rolls it out (`docs/talos-bootstrap.md`).

- **The Pi boot pair is held.** Renovate does not propose `uboot_version` or
  `rpi_firmware_version`. One Pi loops on a pair that the others boot, so no
  CI job and no single test Pi proves a bump
  (`docs/netbooting-pis.md`, "One Pi loops"). Test a new pair on every Pi,
  one at a time, through its serial folder.

- **PostGIS 3.6 is held.** Dawarich's extension is 3.5.4, and PostGIS
  released 3.5.4 after 3.6.1, the newest 3.6 image. That image has no
  `postgis--3.5.4--*.sql` script, so `postgis_extensions_upgrade()` fails
  and the 3.6 library runs under 3.5.4 SQL definitions. Lift the
  `allowedVersions` rule when `SELECT source, target FROM
  pg_extension_update_paths('postgis') WHERE source = '3.5.4' AND path IS NOT
  NULL;` returns a 3.6 target in the new image.

- **PostgreSQL majors are manual.** A new PostgreSQL major refuses the
  previous major's data directory, so the per-app databases (Spliit, Sure,
  and Dawarich's PostGIS) would crash on a merged major bump. Immich's image
  keeps each major's data in its own `PGDATA` (`/var/lib/postgresql/<major>/docker`),
  so a bump there starts silently on an empty database instead. Renovate opens
  minor and digest updates only. A major upgrade is a `pg_dumpall` from the
  old pod, a fresh volume, and a restore into the new one.

- **Tags with a changing suffix have their own versioning.** Renovate's
  default Docker versioning reads the text after the first hyphen as a variant
  that must stay the same. A suffix that changes with each build therefore
  hides every update, and nothing reports it. A `regex` versioning rule covers
  each image of this kind:

  | Image | Tag | Compared |
  |-------|-----|----------|
  | LinuxServer | `5.1.3-ls273`, `4.0.20.3014-ls325`, `5.2.3_v2.0.14-ls476` | version, then build; qBittorrent's libtorrent version is ignored |
  | SearXNG | `2026.9.17-274b63b67` | date; builds of one day are equal |
  | Sure | `0.7.6-hotfix.2` | version, then hotfix; alpha and rc tags never match |
  | PostGIS | `17-3.5-alpine` | PostgreSQL major, then PostGIS version |
  | Immich PostgreSQL | `19-vectorchord1.5.0` | PostgreSQL major, then VectorChord version |
  | Jellyfin | `12.4.20261026-211555` | version, then build date and time |
  | NetBox | `v4.7.8-5.1.2` | NetBox version, then netbox-docker major and minor |

  A new image needs a check of its tag shape: the Dependency Dashboard lists
  such a pin as detected and never shows an update. LinuxServer can restart
  its build counter; updates then resume at the next application version.

- **Jellyfin is pinned to a build.** The tag names one build,
  `<version>.<date>-<time>`, and not the plain version, which upstream can
  point at a new build. The versioning rule matches only that shape: release
  candidates, single-architecture tags and nightly builds are never offered.

- **Workflow actions stay SHA-pinned.** `config:recommended` updates each
  `uses: …@<sha> # vX.Y.Z` pin's digest and version comment together. The
  `setup-python` version stays below 3.14, the operator venv's interpreter:
  3.14 has no `rpds-py` wheel.

- **Galaxy content is pinned exactly.** Renovate skips a collection
  with no version. Every entry in `ansible/collections/requirements.yaml`
  carries the version that runs today. The venv holds `ansible-core` only,
  so `~/.ansible/collections` is the one copy of each collection. CI caches
  that directory under a hash of the file: with every pin installed,
  `ansible-galaxy` makes no request, so only a run that changes a pin needs
  Galaxy to be up.

- **A HelmRepository name used in two namespaces needs `metadata.namespace`.**
  Renovate matches a HelmRelease's `sourceRef` by name and namespace, and
  kustomize adds the namespace only at build time. Without it in the file, both
  `grafana` repositories match each Alloy release. The explicit namespace
  equals the one kustomize sets, so the rendered objects do not change.

- **The Python freeze is one PR.** `ansible/requirements.txt` pins every
  transitive package, so separate PRs would number in the dozens and
  merge into sets that do not install. All its updates share the
  `ansible python deps` group, majors included: a minor in one pin can
  require a major in another (wcmatch 10.2 needs bracex 3), so a split
  PR does not install. `ansible-core` needs Python 3.13 since 2.22, the
  version CI and the operator run. `passlib` stays below
  1.8: PyPI's 1.9.5 comes from the `libpass` fork's repository with no
  announced transfer of the name, and passlib hashes the preseed root
  passwords. Lift the rule once the fork or PyPI confirms the transfer.

- **Annotated pins.** A pin that no built-in manager reads carries a
  `# renovate: datasource=… depName=…` comment on the line above it:
  `versions.env` (the `install.sh` tool versions included), the Pi netboot
  `uboot_version` and `rpi_firmware_version`, the operator's
  `operator_tailscale_version` (Tailscale's apt repository, because a GitHub
  release can have no apt package), and
  CI's `AGE_VERSION` in `.github/workflows/lint.yaml`. One custom manager reads them all; it allows
  indentation before the pinned name, because the workflow's pin is a step
  `env:` key. `make -C kubernetes lint-offline` fails when a `*_VERSION` in
  `versions.env` has no annotation.

- **The NetBox mirror's image and plugins share one PR.** The plugins are in
  requirements files whose hashes Renovate updates too. Each merge has two
  checks: `docs/design/netbox-mirror.md`, "Versions".

- **Pins with their own custom manager.** The digest-pinned
  `dns_lancache_image`, the Grafana NetBox plugin, `alloy_version`, the
  Debian LXC template, the `make -C kubernetes probe` images, Voyager's
  `smartctl_exporter` in its runbook (`docs/design/host-monitoring.md`), and
  the Renovate image below.

- **Two checksums stay manual.** Renovate bumps the version of the Debian LXC
  template and of Voyager's `smartctl_exporter`, and the PR note says to set
  the checksum by hand. The template's SHA-512 must come from Proxmox's
  GPG-signed aplinfo index: download.proxmox.com has no valid HTTPS, so a
  checksum that Renovate fetched would prove nothing. A PR merged with the old
  checksum fails at the download.

- **The Grafana plugin version comes from the Grafana.com catalog.** The
  installer init container downloads from the catalog, and a version that
  exists only as a GitHub release fails there with `plugin.versionNotFound`.
  Grafana's Deployment is `Recreate`, so that failure leaves no Grafana pod
  running. The `grafana-plugins` custom datasource reads
  `https://grafana.com/api/plugins/<plugin id>/versions` and offers only the
  versions the catalog marks `active`.

- **PR notes carry the manual steps.**
  1. Alloy chart: roll the hosts with `make -C ansible apply TAGS=alloy`.
  2. Longhorn: re-run the multi-arch image check in `docs/design/longhorn.md`.
  3. OpenTofu providers: run `tofu init -upgrade` if a lock file is unchanged.

## Not managed

| Pin | Why |
|-----|-----|
| `TALOS_SCHEMATIC_ID`, `TALOS_PI_SCHEMATIC_ID` | Image Factory build IDs, not versions (`docs/design/talos-image-schematics.md`). |
| `debian_version`, `proxmox_repo_distribution` | Debian codenames. A new one is an operating system migration, not a bump. |
| Vendored Grafana dashboards | Copied content; `vendor.py` fetches a newer revision. |

## Validating a config change

Run from the repo root (Renovate needs Node 24, so use its image):

```bash
docker run --rm -v "$PWD:/usr/src/app" -w /usr/src/app \
  --entrypoint renovate-config-validator ghcr.io/renovatebot/renovate:45 --strict
```

A local dry run shows what Renovate extracts and which branch each update
lands on: the same image with `renovate --platform=local --dry-run=lookup`,
`LOG_LEVEL=debug LOG_FORMAT=json` and a GitHub token in `GITHUB_COM_TOKEN`
for the release lookups. The `packageFiles with updates` record lists every
dependency and its `branchName`.

## Setup

The Mend Renovate app is installed on this repository only. With no
`renovate.json5` on `main`, it opens an onboarding PR instead.
