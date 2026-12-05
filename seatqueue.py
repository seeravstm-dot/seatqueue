"""Booking and waitlist domain logic backed by a durable SQLite transaction."""
import json
import sqlite3
from contextlib import closing

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, capacity INTEGER NOT NULL CHECK(capacity > 0)
);
CREATE TABLE IF NOT EXISTS seats (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  participant TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('booked','waiting','cancelled')),
  UNIQUE(session_id, participant)
);
CREATE INDEX IF NOT EXISTS seat_state ON seats(session_id,state,seq);
CREATE TABLE IF NOT EXISTS commands (
  id TEXT PRIMARY KEY, payload TEXT NOT NULL, result TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
  event_id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
  participant TEXT NOT NULL, event_type TEXT NOT NULL
);
"""

def initialize(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)

def create_session(path, session_id, capacity):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO sessions VALUES(?,?)", (session_id,capacity))

def apply(path, command_id, kind, session_id, participant):
    if kind not in ('book','cancel') or not all(
        isinstance(x,str) and x.strip() for x in (command_id,session_id,participant)
    ):
        raise ValueError('invalid command')
    payload = json.dumps([kind,session_id,participant],ensure_ascii=False)
    with closing(sqlite3.connect(path, timeout=20, isolation_level=None)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        try:
            previous=db.execute("SELECT payload,result FROM commands WHERE id=?",(command_id,)).fetchone()
            if previous:
                if previous[0]!=payload:
                    raise ValueError('idempotency key reused with a different payload')
                db.commit()
                return json.loads(previous[1])
            session=db.execute("SELECT capacity FROM sessions WHERE id=?",(session_id,)).fetchone()
            if session is None:
                raise KeyError(session_id)
            current=db.execute("SELECT state FROM seats WHERE session_id=? AND participant=?",(session_id,participant)).fetchone()
            old=current[0] if current else None
            promoted=None
            def emit(person,event_type):
                db.execute("INSERT INTO outbox(session_id,participant,event_type) VALUES(?,?,?)",(session_id,person,event_type))
            if kind=='book':
                if old in ('booked','waiting'):
                    state=old
                else:
                    count=db.execute("SELECT count(*) FROM seats WHERE session_id=? AND state='booked'",(session_id,)).fetchone()[0]
                    state='booked' if count<session[0] else 'waiting'
                    if old=='cancelled':
                        db.execute("DELETE FROM seats WHERE session_id=? AND participant=?",(session_id,participant))
                    db.execute("INSERT INTO seats(session_id,participant,state) VALUES(?,?,?)",(session_id,participant,state))
                    emit(participant,state)
            elif old in ('booked','waiting'):
                state='cancelled'
                db.execute("UPDATE seats SET state='cancelled' WHERE session_id=? AND participant=?",(session_id,participant))
                emit(participant,state)
                if old=='booked':
                    waiting=db.execute("SELECT seq,participant FROM seats WHERE session_id=? AND state='waiting' ORDER BY seq LIMIT 1",(session_id,)).fetchone()
                    if waiting:
                        db.execute("UPDATE seats SET state='booked' WHERE seq=?",(waiting[0],))
                        promoted=waiting[1]
                        emit(promoted,'promoted')
            else:
                state='not_booked'
            result={'state':state,'promoted':promoted}
            db.execute("INSERT INTO commands VALUES(?,?,?)",(command_id,payload,json.dumps(result,ensure_ascii=False)))
            db.commit()
            return result
        except BaseException:
            db.rollback()
            raise

