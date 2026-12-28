# Mirror: restore the downloaded dump beside the live database. Primary: dump
# the live database instead. docs/design/netbox-mirror.md, "Nightly job".
set -eu
case "$NETBOX_ROLE" in
  mirror)
    psql -v ON_ERROR_STOP=1 -d postgres \
      -c 'DROP DATABASE IF EXISTS netbox_next WITH (FORCE)' \
      -c 'CREATE DATABASE netbox_next'
    # Never drop the public schema first: --no-owner skips creating it.
    pg_restore --no-owner --no-acl --exit-on-error --single-transaction \
      -d netbox_next /dumps/next.dump
    ;;
  primary)
    pg_dump -Fc -f /dumps/netbox.dump.tmp netbox
    mv /dumps/netbox.dump.tmp /dumps/netbox.dump
    ;;
  *)
    echo "NETBOX_ROLE must be mirror or primary" >&2
    exit 1
    ;;
esac
