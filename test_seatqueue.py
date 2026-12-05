import concurrent.futures
import pathlib
import sqlite3
import tempfile
import unittest
from contextlib import closing

import seatqueue as s


class BookingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Registered after the directory, so it runs before it: pooled
        # connections hold the file open and Windows will not delete it.
        self.addCleanup(s.close_all)
        self.db=pathlib.Path(self.tmp.name)/"test.db"
        s.initialize(self.db)
        s.create_session(self.db,"class",1)
    def run_cmd(self,i,kind,person):
        return s.apply(self.db,str(i),kind,"class",person)
    def test_fifo_and_rejoin(self):
        self.run_cmd(1,"book","a")
        self.run_cmd(2,"book","b")
        self.run_cmd(3,"book","c")
        self.run_cmd(4,"cancel","b")
        self.run_cmd(5,"book","b")
        self.assertEqual("c",self.run_cmd(6,"cancel","a")["promoted"])
        self.assertEqual("b",self.run_cmd(7,"cancel","c")["promoted"])
    def test_retry_after_state_changes(self):
        first=self.run_cmd(1,"book","a")
        self.run_cmd(2,"cancel","a")
        self.assertEqual(first,self.run_cmd(1,"book","a"))
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(2,db.execute("SELECT count(*) FROM outbox").fetchone()[0])
            self.assertEqual("cancelled",db.execute("SELECT state FROM seats").fetchone()[0])
    def test_conflicting_key(self):
        self.run_cmd(1,"book","a")
        with self.assertRaises(ValueError): self.run_cmd(1,"book","b")
    def test_simultaneous_attempts(self):
        with concurrent.futures.ThreadPoolExecutor(16) as pool:
            states=list(pool.map(lambda i:self.run_cmd(i,"book",f"person{i}")["state"],range(64)))
        self.assertEqual(1,states.count("booked"))
        self.assertEqual(63,states.count("waiting"))
    def test_simultaneous_retries(self):
        with concurrent.futures.ThreadPoolExecutor(16) as pool:
            states=list(pool.map(lambda _:self.run_cmd(1,"book","a")["state"],range(64)))
        self.assertEqual(["booked"]*64,states)
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(1,db.execute("SELECT count(*) FROM outbox").fetchone()[0])
    def test_atomicity(self):
        self.run_cmd(1,"book","a")
        self.run_cmd(2,"book","b")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TRIGGER fail BEFORE INSERT ON outbox WHEN NEW.event_type = 'promoted' BEGIN SELECT RAISE(ABORT,'forced failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.run_cmd(3,"cancel","a")
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual([("a","booked"),("b","waiting")],db.execute("SELECT participant,state FROM seats ORDER BY seq").fetchall())
            self.assertEqual(2,db.execute("SELECT count(*) FROM outbox").fetchone()[0])
            self.assertEqual(2,db.execute("SELECT count(*) FROM commands").fetchone()[0])
            db.execute("DROP TRIGGER fail")
        self.assertEqual("b",self.run_cmd(3,"cancel","a")["promoted"])

