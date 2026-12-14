from contextlib import closing
import json
import sqlite3
import os

from .core import RoutineError


class RunState:
    def __init__(self, root):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.lock = sqlite3.connect(root / "lock.sqlite",
                                   timeout=120 if os.environ.get("MRA_KEEPER_YIELD") == "1" else 0)
        try:
            self.lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            self.lock.close()
            raise RoutineError("DUPLICATE_RUN") from None
        try:
            self.db = sqlite3.connect(root / "state.sqlite")
            with self.db:
                self.db.execute("""
                    CREATE TABLE IF NOT EXISTS tasks (
                        destination TEXT, task TEXT, status TEXT, details TEXT,
                        PRIMARY KEY (destination, task)
                    )
                """)
        except BaseException:
            self.lock.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        with closing(self.lock):
            self.db.close()

    def get(self, destination, key):
        record = self.db.execute(
            "SELECT status, details FROM tasks WHERE destination=? AND task=?",
            (destination, key),
        ).fetchone()
        return (record[0], json.loads(record[1])) if record else (None, {})

    def save(self, destination, key, status, details):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO tasks VALUES (?, ?, ?, ?)",
                (destination, key, status, json.dumps(details, ensure_ascii=False)),
            )

    def has_other_pending_write(self, destination, key, sheet):
        records = self.db.execute(
            "SELECT details FROM tasks WHERE destination=? AND task<>? AND status='WRITE_PENDING'",
            (destination, key),
        )
        return any(json.loads(details)["target"]["sheet"] == sheet for (details,) in records)

