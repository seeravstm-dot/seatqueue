# seatqueue

[![tests](https://github.com/seeravstm-dot/seatqueue/actions/workflows/ci.yml/badge.svg)](https://github.com/seeravstm-dot/seatqueue/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)
![dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)

Booking with a waitlist. A seat, the promotion it causes when someone cancels,
and the events that announce both are written in one transaction or not at
all — and a command that arrives twice does its work once.

Standard library only. SQLite and `http.server`, no dependencies, because a
booking core is exactly the kind of thing that should not need any.

[Русская версия README](README.ru.md)

## Run it

```bash
python -m unittest -v        # 7 tests, about a second
python benchmark_seatqueue.py
python app.py                # local panel on http://127.0.0.1:8090
```

A run of the benchmark, 120 classes of 20 seats each:

```json
{
  "unique_bookings": 30000,
  "cancel_commands": 1200,
  "replays": 4200,
  "promotion_events": 1200,
  "final_states": { "booked": 2400, "cancelled": 1200, "waiting": 26400 },
  "seconds_excluding_init_and_final_integrity": 11.311
}
```

`booked` is 2 400, which is exactly 20 × 120: no class ended up with a seat
more than it has. 1 200 cancellations produced exactly 1 200 promotions, so
every freed seat went to someone. The run asserts both, plus
`PRAGMA integrity_check`, and fails loudly if any of them slips.

## The part worth reading

**[`seatqueue.py`](seatqueue.py), the `apply` function.** One
`BEGIN IMMEDIATE` wraps the seat write, the waitlist promotion and the outbox
rows. There is no window where a seat is freed and nobody has been promoted
into it, or where someone is promoted but the event announcing it was lost.

Retries are the other half. Every command carries an id, and the first thing
the transaction does is look it up: a repeat returns the original answer
without acting again. The same id with a *different* payload is rejected
rather than silently accepted — that is a caller bug, and quietly doing the
new thing under an old id is how a double booking gets explained away.

[`test_seatqueue.py`](test_seatqueue.py) covers the cases that matter: 64
threads booking a single seat (one `booked`, 63 `waiting`), 64 threads
replaying one command (one outbox row), and an atomicity test that installs a
trigger to make the promotion fail halfway and asserts the whole command
rolled back.

## Why it got 17× faster

The first version took **190 s** for the same run. Nothing was wrong with the
queries; the time went on overhead:

- **A new SQLite connection per command.** 35 400 connections, each opening
  the file, attaching the WAL and running its PRAGMAs. Connections are now
  reused per thread, which is most of the win.
- **`synchronous=FULL`,** the default — an fsync on every one of 35 400
  commits. In WAL mode the documented recommendation is `NORMAL`: a committed
  transaction survives an application crash and is at risk only from an OS
  crash or power loss.

That second one is a real trade-off, not a free win, so it is a parameter.
`configure(synchronous="FULL")` puts it back where losing the last few
seconds of confirmations would matter more than the throughput.

Measured on a Windows laptop, Python 3.12, 16 worker threads: **190 s → 9–13 s
across runs.** On Linux with an NVMe disk the same benchmark runs in about
6.5 s. Both numbers are the same code; the spread is the disk and the
filesystem, which is the point of quoting the hardware with a measurement.

## Bugs found on the way, and why CI runs Windows

Three, all of the same family:

1. `with sqlite3.connect(...)` commits but **does not close**. Six places in
   the tests and the benchmark leaked a connection.
2. Reusing connections made that worse before it made it better — a pooled
   connection holds the file open, so `close_all()` exists and teardown calls
   it.
3. `close()` from a thread other than the one that opened the connection
   raises `ProgrammingError` unless `check_same_thread=False`. Caught by a
   bare `except sqlite3.Error`, it failed silently and left the file open.

On Linux all three are invisible: an open file can still be unlinked, so the
temp directory cleans up and nothing complains. On Windows each one is three
failing tests. That is why [the CI matrix](.github/workflows/ci.yml) includes
`windows-latest` — the bugs this project actually had only appear there.

## What this is not

A demo, and the README says so rather than letting anyone find out later. It
is not connected to Telegram, a CRM, or any real data. The `outbox` table
holds events for a dispatcher that **does not exist here**, so there is no
delivery guarantee to anything outside the database. `app.py` has no
authentication and binds to `127.0.0.1` only; it is a panel for looking at the
state on your own machine, not a service to expose.

The benchmark measures this code against a local SQLite file. It is not a
Telegram measurement and not a prediction of production throughput.

MIT licensed.
