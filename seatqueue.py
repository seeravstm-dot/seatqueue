"""Booking and waitlist domain logic backed by a durable SQLite transaction.

Correctness first: every command runs inside one ``BEGIN IMMEDIATE``, so a
seat, the waitlist promotion it causes and the outbox events are written
together or not at all. The idempotency table makes a retried command return
its original answer instead of acting twice.

Two things make it fast, and both are about overhead rather than logic:

**Connections are reused per thread.** Opening a SQLite connection means
opening the file, reading the header, attaching the WAL and running the
PRAGMAs. Doing that 35 400 times - once per command - costs more than all the
queries put together. :func:`close_all` exists because a reused connection
keeps the file open, and on Windows an open file cannot be deleted.

**``synchronous=NORMAL`` instead of the default FULL.** In WAL mode this is
the documented recommendation: committed transactions survive an application
crash, and are at risk only from an OS crash or power loss. FULL fsyncs on
every commit, which on a 35 400-transaction run is where the wall time goes.
It is a real trade-off, so it is a parameter: pass ``synchronous="FULL"`` to
:func:`configure` where losing the last few seconds of confirmations would
matter more than the throughput.
"""
import json
import sqlite3
import threading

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

#: Durability setting applied to every connection. See the module docstring.
_synchronous = "NORMAL"

_local = threading.local()
_registry = []
_registry_lock = threading.Lock()
_generation = 0


def configure(synchronous="NORMAL"):
    """Set the durability level. Takes effect on connections opened after it."""
    global _synchronous
    if synchronous.upper() not in ("OFF", "NORMAL", "FULL", "EXTRA"):
        raise ValueError(f"unknown synchronous level: {synchronous}")
    _synchronous = synchronous.upper()
    close_all()


def connect(path):
    """A connection for this thread and this database, opened once.

    Cached per thread because SQLite connections are not meant to be shared
    across threads, and per path because the tests use a fresh database each.
    """
    key = str(path)
    cache = getattr(_local, "cache", None)
    if cache is None:
        cache = _local.cache = {}

    entry = cache.get(key)
    if entry is not None and entry[0] == _generation:
        return entry[1]

    # check_same_thread=False so that close_all() can close connections that
    # worker threads opened. The default raises ProgrammingError on any
    # cross-thread use, close() included, which silently leaves the file open
    # and breaks temp-directory cleanup on Windows. Safe here because the
    # cache is thread-local: a connection is only ever *used* by the thread
    # that opened it, and close_all() runs at teardown, after the workers.
    db = sqlite3.connect(key, timeout=20, isolation_level=None, check_same_thread=False)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute(f"PRAGMA synchronous={_synchronous}")
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=20000")
    cache[key] = (_generation, db)
    with _registry_lock:
        _registry.append(db)
    return db


def close_all():
    """Close every pooled connection, from any thread.

    Call this in teardown. A pooled connection holds the database file open,
    and on Windows an open file cannot be deleted - which is what made the
    original temp-directory cleanup fail.
    """
    global _generation
    with _registry_lock:
        for db in _registry:
            try:
                db.close()
            except sqlite3.Error:
                pass
        _registry.clear()
        _generation += 1


def initialize(path):
    db = connect(path)
    db.executescript(SCHEMA)


def create_session(path, session_id, capacity):
    connect(path).execute("INSERT INTO sessions VALUES(?,?)", (session_id, capacity))


def apply(path, command_id, kind, session_id, participant):
    if kind not in ('book','cancel') or not all(
        isinstance(x,str) and x.strip() for x in (command_id,session_id,participant)
    ):
        raise ValueError('invalid command')
    payload = json.dumps([kind,session_id,participant],ensure_ascii=False)
    db = connect(path)
    db.execute("BEGIN IMMEDIATE")
    try:
        previous=db.execute("SELECT payload,result FROM commands WHERE id=?",(command_id,)).fetchone()
        if previous:
            if previous[0]!=payload:
                raise ValueError('idempotency key reused with a different payload')
            db.execute("COMMIT")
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
        db.execute("COMMIT")
        return result
    except BaseException:
        db.execute("ROLLBACK")
        raise
