#!/usr/bin/env python3
"""Search over everything Argus has set aside: archived conversation, work items (open and finished), and notes.

The index is SQLite FTS5 (standard library) in data/memory.db. It is derived data, safe to delete: it is rebuilt from the
sources, which stay the record. `search` first brings it up to date (new archive lines, the work items, the notes), so
there is no separate indexing step to forget. Keyword search with ranking (BM25); a semantic search can later sit behind
the same `search` function.

Sources: "archive" (messages compaction dropped), "work" (every item, with its digest, result and log), "notes".
"""
import hashlib
import json
import os
import re
import sqlite3

import work_store

SOURCES = ("archive", "work", "notes")
MAX_BODY = 6000       # characters of one record that are searchable
SNIPPET_WORDS = 24


def _fts_query(text, mode):
    """A safe FTS5 query from free text: every word quoted (so operators and punctuation in it do nothing), joined by
    AND, or by OR for the looser second try."""
    words = re.findall(r"\w+", text or "")[:12]
    return (" AND " if mode == "and" else " OR ").join(f'"{w}"' for w in words)


class Memory:
    def __init__(self, paths):
        self.paths = paths
        self.db_path = os.path.join(paths.data, "memory.db")

    def _connect(self):
        os.makedirs(self.paths.data, exist_ok=True)
        db = sqlite3.connect(self.db_path)
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5(body, source UNINDEXED, ref UNINDEXED, ts UNINDEXED)")
        db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
        return db

    @staticmethod
    def _meta(db, k, default=""):
        row = db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return row[0] if row else default

    @staticmethod
    def _set(db, k, v):
        db.execute("INSERT INTO meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))

    # --- keeping the index current ---------------------------------------------------------------------------------

    def sync(self, db=None):
        own = db is None
        db = db or self._connect()
        try:
            self._sync_archive(db)
            self._sync_work(db)
            self._sync_notes(db)
            db.commit()
        finally:
            if own:
                db.close()

    def _sync_archive(self, db):
        """Archive files only grow, so each is read from where the last sync stopped."""
        adir = self.paths.archive
        for name in sorted(os.listdir(adir)) if os.path.isdir(adir) else []:
            if not name.endswith(".jsonl"):
                continue
            path, key = os.path.join(adir, name), f"offset:{name}"
            done = int(self._meta(db, key, "0"))
            if os.path.getsize(path) < done:   # the file was replaced: start over for it
                db.execute("DELETE FROM docs WHERE source='archive' AND ref LIKE ?", (name[:-6] + "#%",))
                done = 0
            with open(path, "rb") as f:
                f.seek(done)
                chunk = f.read()
            end = chunk.rfind(b"\n") + 1      # only whole lines: a half-written one is picked up next time
            line_no = int(self._meta(db, f"lines:{name}", "0"))
            for raw in chunk[:end].splitlines():
                line_no += 1
                try:
                    rec = json.loads(raw)
                    m = rec["message"]
                except (ValueError, KeyError, TypeError):
                    continue
                body = m.get("content")
                if m.get("role") in ("user", "assistant") and isinstance(body, str) and body.strip():
                    db.execute("INSERT INTO docs (body, source, ref, ts) VALUES (?, 'archive', ?, ?)",
                               (body[:MAX_BODY], f"{name[:-6]}#{line_no}", rec.get("archived", "")))
            self._set(db, key, done + end)
            self._set(db, f"lines:{name}", line_no)

    def _sync_work(self, db):
        """Every item, open or finished, as one record. Small enough to rebuild when it changed."""
        items = work_store.WorkStore(self.paths).all()
        stamp = hashlib.sha1(json.dumps(items, sort_keys=True).encode()).hexdigest()
        if self._meta(db, "work") == stamp:
            return
        db.execute("DELETE FROM docs WHERE source='work'")
        for i in items:
            parts = [i.get("title"), i.get("goal"), i.get("context"), i.get("digest"), i.get("result"), i.get("next_step")]
            parts += [e.get("text") for e in i.get("log") or []]
            db.execute("INSERT INTO docs (body, source, ref, ts) VALUES (?, 'work', ?, ?)",
                       ("\n".join(str(p) for p in parts if p)[:MAX_BODY], f"{i['id']} [{i.get('status')}] {i.get('title')}",
                        i.get("updated", "")))
        self._set(db, "work", stamp)

    def _sync_notes(self, db):
        try:
            text = open(self.paths.notes, encoding="utf-8").read()
        except OSError:
            text = ""
        stamp = hashlib.sha1(text.encode()).hexdigest()
        if self._meta(db, "notes") == stamp:
            return
        db.execute("DELETE FROM docs WHERE source='notes'")
        for n, line in enumerate((ln.strip() for ln in text.splitlines()), 1):
            if line:
                db.execute("INSERT INTO docs (body, source, ref, ts) VALUES (?, 'notes', ?, '')", (line[:MAX_BODY], f"notes.md:{n}"))
        self._set(db, "notes", stamp)

    # --- searching --------------------------------------------------------------------------------------------------

    def search(self, query, source=None, limit=8):
        """Best matches first: [{source, ref, when, text}]. All the words, then any of them if that finds nothing."""
        if source is not None and source not in SOURCES:
            raise ValueError(f"source must be one of {', '.join(SOURCES)}")
        limit = max(1, min(int(limit), 25))
        db = self._connect()
        try:
            self.sync(db)
            for mode in ("and", "or"):
                q = _fts_query(query, mode)
                if not q:
                    return []
                sql = ("SELECT source, ref, ts, snippet(docs, 0, '', '', ' … ', ?) FROM docs WHERE docs MATCH ?"
                       + (" AND source = ?" if source else "") + " ORDER BY bm25(docs) LIMIT ?")
                args = [SNIPPET_WORDS, q] + ([source] if source else []) + [limit]
                rows = db.execute(sql, args).fetchall()
                if rows:
                    return [{"source": s, "ref": r, "when": t, "text": x} for s, r, t, x in rows]
            return []
        finally:
            db.close()
