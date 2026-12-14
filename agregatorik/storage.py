"""SQLite storage shared by the shopping clients. Every draft query is owner-scoped."""

import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from time import time_ns


@dataclass(frozen=True)
class Draft:
    id: int
    revision: int
    body: str
    address: str
    state: dict


class DraftChanged(Exception):
    pass


class Lists:
    def __init__(self, path=None):
        path = path if path is not None else os.getenv("AGREGATORIK_DB") or ".local/lists.sqlite"
        self.path = path
        Path(path).parent.mkdir(exist_ok=True, parents=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS lists (id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER, body TEXT, UNIQUE(owner, body))"
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS drafts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER NOT NULL,
                    revision INTEGER NOT NULL, updated INTEGER NOT NULL,
                    body TEXT NOT NULL, address TEXT NOT NULL, state TEXT NOT NULL
                )"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS drafts_owner ON drafts(owner, updated DESC, id DESC)")

    def save(self, owner, body):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR IGNORE INTO lists(owner,body) VALUES (?,?)", (owner, body))

    def saved(self, owner, offset=0):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(
                "SELECT id,body FROM lists WHERE owner=? ORDER BY id DESC LIMIT 6 OFFSET ?",
                (owner, offset),
            ).fetchall()

    def load(self, owner, key, remove=False):
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute("SELECT body FROM lists WHERE owner=? AND id=?", (owner, key)).fetchone()
            if not row:
                raise ValueError("Такого списка уже нет.")
            if remove:
                db.execute("DELETE FROM lists WHERE owner=? AND id=?", (owner, key))
            return row[0]

    def drafts(self, owner, offset=0):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                "SELECT id,revision,body,address,state FROM drafts WHERE owner=? "
                "ORDER BY updated DESC,id DESC LIMIT 6 OFFSET ?",
                (owner, offset),
            ).fetchall()
        return [Draft(*row[:-1], json.loads(row[-1])) for row in rows]

    def draft(self, owner, key):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT id,revision,body,address,state FROM drafts WHERE owner=? AND id=?", (owner, key)
            ).fetchone()
        if row is None:
            raise ValueError("Такого черновика нет.")
        return Draft(*row[:-1], json.loads(row[-1]))

    def save_draft(self, owner, body, address, state, previous=None):
        values = (time_ns(), body, address, json.dumps(state, ensure_ascii=False))
        with closing(sqlite3.connect(self.path)) as db, db:
            if previous is None:
                key = db.execute(
                    "INSERT INTO drafts(owner,revision,updated,body,address,state) VALUES (?,1,?,?,?,?)",
                    (owner, *values),
                ).lastrowid
                return Draft(key, 1, body, address, state)
            changed = db.execute(
                "UPDATE drafts SET revision=revision+1,updated=?,body=?,address=?,state=? "
                "WHERE owner=? AND id=? AND revision=?",
                (*values, owner, previous.id, previous.revision),
            ).rowcount
            if not changed:
                raise DraftChanged
            return Draft(previous.id, previous.revision + 1, body, address, state)

    def delete_draft(self, owner, key, revision):
        with closing(sqlite3.connect(self.path)) as db, db:
            if not db.execute(
                "DELETE FROM drafts WHERE owner=? AND id=? AND revision=?", (owner, key, revision)
            ).rowcount:
                raise DraftChanged
