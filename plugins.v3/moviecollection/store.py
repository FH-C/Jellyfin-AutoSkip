"""Instance data and the durable, shared write journal. No MoviePilot tables."""

from contextlib import closing, contextmanager
import json
import sqlite3
import time


class Refusal(Exception):
    """A user-facing reason, always constructed locally, never a remote exception."""


class Store:
    def __init__(self, path):
        self.path = path
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS records (
                bucket TEXT, key TEXT, data TEXT NOT NULL, stamp REAL NOT NULL,
                PRIMARY KEY (bucket, key))""")
            db.execute("""CREATE TABLE IF NOT EXISTS journal (
                id INTEGER PRIMARY KEY, movie INTEGER, day TEXT, automatic INTEGER,
                state TEXT, sid TEXT, stamp REAL)""")
            db.execute("CREATE INDEX IF NOT EXISTS by_movie ON journal(movie, id)")

    @contextmanager
    def transaction(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    @contextmanager
    def exclusive(self):
        # A separate SQLite transaction acts as an OS lock, including after a crash.
        # No long-running transaction on the data file. Readers can poll progress.
        with closing(sqlite3.connect(str(self.path) + ".lock", timeout=0)) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                raise Refusal("操作正在进行，请稍后再试") from None
            yield

    def busy(self):
        try:
            with self.exclusive():
                return False
        except Refusal:
            return True

    def get(self, bucket, key, default=None, ttl=None):
        with self.transaction() as db:
            row = db.execute(
                "SELECT data, stamp FROM records WHERE bucket=? AND key=?", (bucket, str(key))
            ).fetchone()
        if row and (ttl is None or time.time() - row[1] < ttl):
            return json.loads(row[0])
        return default

    def put(self, bucket, key, data):
        self.put_many([(bucket, key, data)])

    def put_many(self, records):
        with self.transaction(True) as db:
            db.execute("DELETE FROM records WHERE bucket='ticket' AND stamp<?", (time.time() - 600,))
            db.executemany(
                "INSERT OR REPLACE INTO records VALUES(?,?,?,?)",
                [
                    (b, str(k), json.dumps(v, ensure_ascii=False, separators=(",", ":")), time.time())
                    for b, k, v in records
                ],
            )

    def clear_cache(self):
        with self.transaction(True) as db:
            db.execute("DELETE FROM records WHERE bucket IN ('detail','members','ticket')")

    def take(self, bucket, key, ttl):
        with self.transaction(True) as db:
            row = db.execute(
                "SELECT data, stamp FROM records WHERE bucket=? AND key=?", (bucket, str(key))
            ).fetchone()
            db.execute("DELETE FROM records WHERE bucket=? AND key=?", (bucket, str(key)))
        if not row or time.time() - row[1] > ttl:
            raise Refusal("确认已失效，请重新预览")
        return json.loads(row[0])

    def enqueue(self, bucket, mid):
        self.put(bucket, mid, True)

    def has_queue(self, bucket):
        with self.transaction() as db:
            return bool(db.execute("SELECT 1 FROM records WHERE bucket=? LIMIT 1", (bucket,)).fetchone())

    def drain(self, bucket):
        with self.transaction(True) as db:
            ids = {int(k) for (k,) in db.execute("SELECT key FROM records WHERE bucket=?", (bucket,))}
            db.execute("DELETE FROM records WHERE bucket=?", (bucket,))
        return ids

    def holds(self):
        with self.transaction() as db:
            return dict(
                db.execute("""SELECT movie, state FROM journal WHERE
                id IN (SELECT max(id) FROM journal GROUP BY movie)
                AND state NOT IN ('已入库','已解除')""")
            )

    def spent(self, day):
        with self.transaction() as db:
            return db.execute(
                "SELECT count(*) FROM journal WHERE automatic=1 AND day=?", (day,)
            ).fetchone()[0]

    def reserve(self, mid, day, limit=None):
        with self.transaction(True) as db:
            latest = db.execute(
                "SELECT state FROM journal WHERE movie=? ORDER BY id DESC LIMIT 1", (mid,)
            ).fetchone()
            if latest and latest[0] not in ("已入库", "已解除"):
                raise Refusal("已有操作记录，请先核对")
            if limit is not None:
                # Unresolved POSTs also occupy a slot, including after a restart.
                count = db.execute(
                    "SELECT count(*) FROM journal WHERE automatic=1 AND day=?", (day,)
                ).fetchone()[0]
                if count >= limit:
                    raise Refusal("已达今日自动订阅上限")
            return db.execute(
                "INSERT INTO journal VALUES(NULL,?,?,?,?,?,?)",
                (mid, day, int(limit is not None), "提交中", "", time.time()),
            ).lastrowid

    def finish(self, seq, state, sid=""):
        with self.transaction(True) as db:
            db.execute("UPDATE journal SET state=?, sid=? WHERE id=?", (state, str(sid), seq))

    def mark(self, mids, state):
        with self.transaction(True) as db:
            db.executemany(
                "INSERT INTO journal VALUES(NULL,?,'',0,?,'',?)",
                [(mid, state, time.time()) for mid in mids],
            )
