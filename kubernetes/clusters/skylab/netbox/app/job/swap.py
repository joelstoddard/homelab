"""Put the prepared database into service: docs/design/netbox-mirror.md, "Nightly job"."""
import os

LIVE, NEXT, PREVIOUS = "netbox", "netbox_next", "netbox_previous"


def swap(connection):
    """Needs autocommit: DROP DATABASE cannot run in a transaction."""
    existing = {name for name, in connection.execute("SELECT datname FROM pg_database")}
    if NEXT not in existing:
        raise RuntimeError(f"there is no {NEXT} to put into service")
    if PREVIOUS in existing:
        connection.execute(f"DROP DATABASE {PREVIOUS} WITH (FORCE)")
    # NetBox reconnects at once, and an open session blocks the rename.
    connection.execute(f"ALTER DATABASE {LIVE} ALLOW_CONNECTIONS false")
    try:
        connection.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", [LIVE])
        with connection.transaction():
            connection.execute(f"ALTER DATABASE {LIVE} RENAME TO {PREVIOUS}")
            connection.execute(f"ALTER DATABASE {NEXT} RENAME TO {LIVE}")
    except BaseException:
        connection.execute(f"ALTER DATABASE {LIVE} ALLOW_CONNECTIONS true")
        raise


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
