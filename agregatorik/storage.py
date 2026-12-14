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


@dataclass(frozen=True)
class Address:
    id: int
    label: str
    value: str
    primary: bool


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
            db.execute(
                """CREATE TABLE IF NOT EXISTS addresses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER NOT NULL,
                    label TEXT NOT NULL, label_key TEXT NOT NULL,
                    value TEXT NOT NULL, value_key TEXT NOT NULL, primary_address INTEGER NOT NULL,
                    UNIQUE(owner, label_key), UNIQUE(owner, value_key)
                )"""
            )
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS addresses_primary ON addresses(owner) WHERE primary_address=1")
            db.execute(
                "CREATE TABLE IF NOT EXISTS miniapp_logins (digest TEXT PRIMARY KEY, expires INTEGER NOT NULL)"
            )

    def claim_miniapp_login(self, digest, expires, now):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM miniapp_logins WHERE expires<?", (now,))
            return bool(db.execute(
                "INSERT OR IGNORE INTO miniapp_logins(digest,expires) VALUES (?,?)", (digest, expires)
            ).rowcount)

    def addresses(self, owner, offset=0):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                "SELECT id,label,value,primary_address FROM addresses WHERE owner=? "
                "ORDER BY primary_address DESC,id LIMIT 6 OFFSET ?", (owner, offset),
            ).fetchall()
        return [Address(*row) for row in rows]

    def address(self, owner, key):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT id,label,value,primary_address FROM addresses WHERE owner=? AND id=?", (owner, key)
            ).fetchone()
        if row is None:
            raise ValueError("Такого адреса нет в вашей книге.")
        return Address(*row)

    def add_address(self, owner, label, value):
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                row = db.execute(
                    "INSERT INTO addresses(owner,label,label_key,value,value_key,primary_address) "
                    "VALUES (?,?,?,?,?,NOT EXISTS(SELECT 1 FROM addresses WHERE owner=?)) "
                    "RETURNING id,label,value,primary_address",
                    (owner, label, label.casefold(), value, value.casefold(), owner),
                ).fetchone()
                return Address(*row)
        except sqlite3.IntegrityError:
            raise ValueError("Такое название или адрес уже есть в вашей книге.") from None

    def rename_address(self, owner, key, label):
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                if not db.execute(
                    "UPDATE addresses SET label=?,label_key=? WHERE owner=? AND id=?",
                    (label, label.casefold(), owner, key),
                ).rowcount:
                    raise ValueError("Такого адреса нет в вашей книге.")
        except sqlite3.IntegrityError:
            raise ValueError("Такое название уже есть в вашей книге.") from None

    def set_primary_address(self, owner, key):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE addresses SET primary_address=0 WHERE owner=? AND primary_address=1", (owner,))
            if not db.execute(
                "UPDATE addresses SET primary_address=1 WHERE owner=? AND id=?", (owner, key)
            ).rowcount:
                raise ValueError("Такого адреса нет в вашей книге.")

    def delete_address(self, owner, key):
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute(
                "DELETE FROM addresses WHERE owner=? AND id=? RETURNING value", (owner, key)
            ).fetchone()
            if row is None:
                raise ValueError("Такого адреса нет в вашей книге.")
            db.create_function("casefold", 1, str.casefold)
            db.execute(
                "UPDATE drafts SET address='',revision=revision+1,"
                "state=json_remove(state,'$.address_id','$.fees') "
                "WHERE owner=? AND (casefold(address)=? OR json_extract(state,'$.address_id')=?)",
                (owner, row[0].casefold(), key),
            )
        return row[0]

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
            if (address_id := state.get("address_id")) is not None:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute(
                    "SELECT 1 FROM addresses WHERE owner=? AND id=? AND value=?", (owner, address_id, address)
                ).fetchone():
                    raise DraftChanged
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
