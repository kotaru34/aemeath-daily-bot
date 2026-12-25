def initialize(db):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(184722, 3)")
        db.execute("CREATE TABLE IF NOT EXISTS schema_version(version integer PRIMARY KEY)")
        versions=db.execute("SELECT version FROM schema_version").fetchall()
        if versions and versions not in ([(1,)], [(2,)], [(3,)], [(4,)], [(5,)]):
            raise RuntimeError("Unsupported database schema")
        db.execute("CREATE TABLE IF NOT EXISTS art(sha text PRIMARY KEY, dh text NOT NULL, key text UNIQUE NOT NULL, slot text UNIQUE NOT NULL, status text NOT NULL CHECK(status IN ('pending','sent')), created double precision NOT NULL, message_id bigint)")
        db.execute("CREATE TABLE IF NOT EXISTS seen(key text PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS queue(key text PRIMARY KEY, created double precision NOT NULL, payload jsonb NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS queue_created ON queue(created DESC)")
        db.execute("CREATE TABLE IF NOT EXISTS settings(key text PRIMARY KEY, value jsonb NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS admin_state(key text PRIMARY KEY, value bigint NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS fingerprints(sha text PRIMARY KEY REFERENCES art(sha) ON DELETE CASCADE, hashes text[] NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS source_health(source text PRIMARY KEY, failures integer NOT NULL DEFAULT 0, last_ok double precision, retry_at double precision NOT NULL DEFAULT 0, error text)")
        db.execute("CREATE TABLE IF NOT EXISTS metrics(day date NOT NULL, name text NOT NULL, count bigint NOT NULL, PRIMARY KEY(day,name))")
        db.execute("CREATE TABLE IF NOT EXISTS art_metadata(sha text PRIMARY KEY REFERENCES art(sha) ON DELETE CASCADE, artist text NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS retry_queue(key text PRIMARY KEY, failures integer NOT NULL, retry_at double precision NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS blocked_work(key text PRIMARY KEY, reason text NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS publication_payload(sha text PRIMARY KEY REFERENCES art(sha) ON DELETE CASCADE, payload jsonb NOT NULL)")
        db.execute("INSERT INTO publication_payload SELECT art.sha,queue.payload FROM art JOIN queue USING(key) ON CONFLICT DO NOTHING")
        if not versions or versions[0][0]<4:
            db.execute("INSERT INTO blocked_work VALUES ('pixiv:153695301','Confirmed merchandise catalogue') ON CONFLICT DO NOTHING")
        db.execute("CREATE TABLE IF NOT EXISTS moderation_override(key text PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS moderation_event(key text PRIMARY KEY, reason text NOT NULL, created timestamptz NOT NULL DEFAULT now())")
        db.execute("CREATE TABLE IF NOT EXISTS moderation_rule(term text PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS rejected_post(sha text PRIMARY KEY REFERENCES art(sha), deleted boolean NOT NULL DEFAULT false)")
        db.execute("CREATE TABLE IF NOT EXISTS publication_chat(sha text PRIMARY KEY REFERENCES art(sha) ON DELETE CASCADE, chat_id text NOT NULL)")
        db.execute("DELETE FROM schema_version WHERE version<5")
        db.execute("INSERT INTO schema_version VALUES (5) ON CONFLICT DO NOTHING")

def effective_config(db, base):
    import copy
    c=copy.deepcopy(base)
    for key,value in db.execute("SELECT key,value FROM settings"):
        if isinstance(key, bytes):
            key=key.decode("utf-8")
        if key in ("hours","caption","paused"):
            c[key]=value
        elif key in ("danbooru","gelbooru","pixiv"):
            c.setdefault(key,{})["enabled"]=value
    return c

