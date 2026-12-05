import json
import sqlite3
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import chain
from pathlib import Path

from seatqueue import apply, create_session, initialize


def run(path, rooms=120, users=250, capacity=20, workers=16):
    initialize(path)
    for i in range(rooms):
        create_session(path, str(i), capacity)
    booking=[(f'b:{r}:{u}', 'book', str(r),str(u)) for u in range(users) for r in range(rooms)]
    start=time.perf_counter()
    def submit(cmd): return apply(path,*cmd)
    with ThreadPoolExecutor(workers) as pool:
        for _ in pool.map(submit, booking): pass
        with closing(sqlite3.connect(path)) as db, db:
            initial=db.execute("SELECT session_id,participant FROM seats WHERE state='booked' ORDER BY seq").fetchall()
        cancels=[(f'c:{r}:{u}', 'cancel',r,u) for r,u in initial[::2]]
        for _ in pool.map(submit,chain(booking[::10],cancels,cancels)): pass
    elapsed=time.perf_counter()-start
    with closing(sqlite3.connect(path)) as db, db:
        stats=dict(db.execute("SELECT state,count(*) FROM seats GROUP BY state"))
        commands=db.execute("SELECT count(*) FROM commands").fetchone()[0]
        promotions=db.execute("SELECT count(*) FROM outbox WHERE event_type='promoted'").fetchone()[0]
        errors=db.execute(
            "SELECT count(*) FROM (SELECT session_id FROM seats WHERE state='booked'"
            " GROUP BY session_id HAVING count(*)!=?)",(capacity,)).fetchone()[0]
        integrity=db.execute("PRAGMA integrity_check").fetchone()[0]
    assert integrity=="ok" and errors==0
    assert stats['booked']==rooms*capacity
    assert promotions==len(cancels)==stats['cancelled']
    assert commands==len(booking)+len(cancels)
    return {
        'rooms':rooms,
        'unique_bookings':len(booking),
        'cancel_commands':len(cancels),
        'replays':len(booking[::10])+len(cancels),
        'promotion_events':promotions,
        'final_states':stats,
        'seconds_excluding_init_and_final_integrity':round(elapsed,3),
        'workers':workers,
    }

if __name__=='__main__':
    import seatqueue
    with tempfile.TemporaryDirectory() as root:
        try:
            print(json.dumps(run(Path(root)/'db.sqlite'),indent=2))
        finally:
            seatqueue.close_all()
