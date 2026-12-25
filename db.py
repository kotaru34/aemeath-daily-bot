def initialize(db):
    with db.transaction():
        db.execute("CREATE TABLE IF NOT EXISTS schema_version(version integer PRIMARY KEY)")
        versions=db.execute("SELECT version FROM schema_version").fetchall()
        if versions and versions != [(1,)]:
            raise RuntimeError("Unsupported database schema")
        db.execute("CREATE TABLE IF NOT EXISTS art(sha text PRIMARY KEY, dh text NOT NULL, key text UNIQUE NOT NULL, slot text UNIQUE NOT NULL, status text NOT NULL CHECK(status IN ('pending','sent')), created double precision NOT NULL, message_id bigint)")
        db.execute("CREATE TABLE IF NOT EXISTS seen(key text PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS queue(key text PRIMARY KEY, created double precision NOT NULL, payload jsonb NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS queue_created ON queue(created DESC)")
        db.execute("INSERT INTO schema_version VALUES (1) ON CONFLICT DO NOTHING")
