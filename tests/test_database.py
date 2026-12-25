import os
import unittest
import uuid
import psycopg
from psycopg.types.json import Jsonb
from db import initialize, effective_config

@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "Requires disposable PostgreSQL test database")
class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.db=psycopg.connect(os.environ["TEST_DATABASE_URL"],autocommit=True)
        self.schema="test_"+uuid.uuid4().hex
        self.db.execute("CREATE SCHEMA "+self.schema)
        self.db.execute("SET search_path TO "+self.schema)
    def tearDown(self):
        self.db.execute("DROP SCHEMA "+self.schema+" CASCADE")
        self.db.close()
    def test_migration_unicode_and_cascade(self):
        self.db.execute("CREATE TABLE schema_version(version integer PRIMARY KEY)")
        self.db.execute("INSERT INTO schema_version VALUES (1)")
        initialize(self.db)
        initialize(self.db)
        self.assertEqual(self.db.execute("SELECT version FROM schema_version").fetchall(),[(3,)])
        self.db.execute("INSERT INTO settings VALUES (%s,%s)",("caption",Jsonb("日本語\n{artist}")))
        self.assertEqual(effective_config(self.db,{"caption":"old"})["caption"],"日本語\n{artist}")
        self.db.execute("INSERT INTO art VALUES ('a','0','key','slot','pending',0,NULL)")
        self.db.execute("INSERT INTO fingerprints VALUES ('a',ARRAY['0'])")
        self.db.execute("DELETE FROM art WHERE sha='a'")
        self.assertEqual(self.db.execute("SELECT count(*) FROM fingerprints").fetchone()[0],0)
    def test_publisher_lock(self):
        with psycopg.connect(os.environ["TEST_DATABASE_URL"],autocommit=True) as other:
            self.assertTrue(self.db.execute("SELECT pg_try_advisory_lock(184722,1)").fetchone()[0])
            self.assertFalse(other.execute("SELECT pg_try_advisory_lock(184722,1)").fetchone()[0])
