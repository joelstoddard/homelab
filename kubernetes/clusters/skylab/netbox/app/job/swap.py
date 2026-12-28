"""Put the prepared database into service: docs/design/netbox-mirror.md, "Nightly job"."""
import os

LIVE, NEXT, PREVIOUS = "netbox", "netbox_next", "netbox_previous"


def rename_statements(existing):
    if NEXT not in existing:
        raise RuntimeError(f"there is no {NEXT} to put into service")
    promote = f"ALTER DATABASE {NEXT} RENAME TO {LIVE}"
    if LIVE not in existing:  # an earlier swap stopped between its renames
        return [promote]
    drop = [f"DROP DATABASE {PREVIOUS} WITH (FORCE)"] if PREVIOUS in existing else []
    return [*drop, f"ALTER DATABASE {LIVE} RENAME TO {PREVIOUS}", promote]


def swap(connection):
    """Rename under autocommit: DROP DATABASE cannot run in a transaction."""
    existing = {name for name, in connection.execute("SELECT datname FROM pg_database")}
    statements = rename_statements(existing)
    if LIVE in existing:
        # NetBox reconnects at once, and an open session blocks the rename.
        connection.execute(f"ALTER DATABASE {LIVE} ALLOW_CONNECTIONS false")
        connection.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", [LIVE])
    try:
        for statement in statements:
            connection.execute(statement)
    finally:
        remaining = {name for name, in connection.execute("SELECT datname FROM pg_database")}
        if LIVE in remaining:
            connection.execute(f"ALTER DATABASE {LIVE} ALLOW_CONNECTIONS true")


def main(env, connect, flush):
    role = env.get("NETBOX_ROLE")
    if role == "primary":
        print("primary: nothing to swap")
        return
    if role != "mirror":
        raise RuntimeError("NETBOX_ROLE must be mirror or primary")
    with connect(host=env["DB_HOST"], user=env["DB_USER"], password=env["DB_PASSWORD"],
                 dbname="postgres", autocommit=True) as connection:
        swap(connection)
    flush(env["REDIS_HOST"])
    os.replace("/dumps/next.dump", "/dumps/netbox.dump")
    print("the new database is in service")


if __name__ == "__main__":
    import psycopg
    import redis

    main(os.environ, psycopg.connect, lambda host: redis.Redis(host=host).flushall())
