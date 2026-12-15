from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS nodes(
  id        TEXT PRIMARY KEY,
  kind      TEXT NOT NULL,
  name      TEXT NOT NULL,
  qualified TEXT NOT NULL DEFAULT '',
  file      TEXT NOT NULL,
  line      INTEGER NOT NULL,
  col       INTEGER NOT NULL DEFAULT 0,
  end_line  INTEGER NOT NULL,
  sig       TEXT NOT NULL DEFAULT '',
  is_def    INTEGER NOT NULL DEFAULT 0,
  is_virtual INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS edges(
  src        TEXT NOT NULL,
  dst        TEXT NOT NULL,
  kind       TEXT NOT NULL,
  file       TEXT NOT NULL DEFAULT '',
  line       INTEGER NOT NULL DEFAULT 0,
  col        INTEGER NOT NULL DEFAULT 0,
  confidence REAL NOT NULL DEFAULT 1.0,
  tu         TEXT NOT NULL DEFAULT '',
  UNIQUE(src, dst, kind, file, line, tu)
);
CREATE INDEX IF NOT EXISTS ix_edges_dst ON edges(dst, kind);
CREATE INDEX IF NOT EXISTS ix_edges_src ON edges(src, kind);
CREATE INDEX IF NOT EXISTS ix_edges_kind ON edges(kind);

CREATE TABLE IF NOT EXISTS includes(
  src_file TEXT NOT NULL,
  dst_file TEXT NOT NULL,
  line     INTEGER NOT NULL DEFAULT 0,
  tu       TEXT NOT NULL,
  UNIQUE(src_file, dst_file, line, tu)
);
CREATE INDEX IF NOT EXISTS ix_includes_src ON includes(src_file);
CREATE INDEX IF NOT EXISTS ix_includes_dst ON includes(dst_file);
CREATE INDEX IF NOT EXISTS ix_includes_tu ON includes(tu);

CREATE TABLE IF NOT EXISTS unresolved_calls(
  src      TEXT NOT NULL,
  ref_name TEXT NOT NULL,
  file     TEXT NOT NULL DEFAULT '',
  line     INTEGER NOT NULL DEFAULT 0,
  tu       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS files(
  path        TEXT PRIMARY KEY,
  mtime       REAL NOT NULL,
  size        INTEGER NOT NULL,
  sha         TEXT NOT NULL DEFAULT '',
  args_digest TEXT NOT NULL DEFAULT '',
  indexed_at  REAL NOT NULL DEFAULT 0,
  synthetic   INTEGER NOT NULL DEFAULT 0,
  source_set  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS variable_events(
  var        TEXT NOT NULL,
  name       TEXT NOT NULL,
  qualified  TEXT NOT NULL DEFAULT '',
  scope      TEXT NOT NULL DEFAULT '',
  kind       TEXT NOT NULL,
  func       TEXT NOT NULL DEFAULT '',
  cls        TEXT NOT NULL DEFAULT '',
  file       TEXT NOT NULL DEFAULT '',
  line       INTEGER NOT NULL DEFAULT 0,
  col        INTEGER NOT NULL DEFAULT 0,
  is_def     INTEGER NOT NULL DEFAULT 0,
  expr       TEXT NOT NULL DEFAULT '',
  confidence REAL NOT NULL DEFAULT 1.0,
  tu         TEXT NOT NULL DEFAULT '',
  UNIQUE(var, kind, file, line, col, tu)
);
CREATE INDEX IF NOT EXISTS ix_ve_var ON variable_events(var, line);
CREATE INDEX IF NOT EXISTS ix_ve_func ON variable_events(func, line);
CREATE INDEX IF NOT EXISTS ix_ve_name ON variable_events(name);
CREATE INDEX IF NOT EXISTS ix_ve_qualified ON variable_events(qualified);
CREATE INDEX IF NOT EXISTS ix_ve_tu ON variable_events(tu);

CREATE TABLE IF NOT EXISTS variable_flows(
  src        TEXT NOT NULL,
  dst        TEXT NOT NULL,
  src_name   TEXT NOT NULL DEFAULT '',
  dst_name   TEXT NOT NULL DEFAULT '',
  kind       TEXT NOT NULL,
  file       TEXT NOT NULL DEFAULT '',
  line       INTEGER NOT NULL DEFAULT 0,
  col        INTEGER NOT NULL DEFAULT 0,
  confidence REAL NOT NULL DEFAULT 1.0,
  tu         TEXT NOT NULL DEFAULT '',
  UNIQUE(src, dst, kind, file, line, col, tu)
);
CREATE INDEX IF NOT EXISTS ix_vf_src ON variable_flows(src, line);
CREATE INDEX IF NOT EXISTS ix_vf_dst ON variable_flows(dst, line);
CREATE INDEX IF NOT EXISTS ix_vf_kind ON variable_flows(kind);
CREATE INDEX IF NOT EXISTS ix_vf_tu ON variable_flows(tu);

CREATE TABLE IF NOT EXISTS translation_units(
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,
  state TEXT NOT NULL,
  diagnostics TEXT NOT NULL DEFAULT '[]'
);

-- Intern identical header records across TUs. Both sides of the many-to-many
-- relation are integers, so long paths and USRs are not repeated per include.
CREATE TABLE IF NOT EXISTS node_variants(
  id INTEGER PRIMARY KEY,
  node_id TEXT NOT NULL,
  payload TEXT NOT NULL,
  UNIQUE(node_id, payload)
);
CREATE TABLE IF NOT EXISTS node_owners(
  unit INTEGER NOT NULL REFERENCES translation_units(id) ON DELETE CASCADE,
  variant INTEGER NOT NULL REFERENCES node_variants(id),
  PRIMARY KEY(unit, variant)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_owner_variant ON node_owners(variant);

-- Clang no longer reports an include edge while its target is missing.
CREATE TABLE IF NOT EXISTS missing_headers(
  tu TEXT NOT NULL REFERENCES translation_units(path) ON DELETE CASCADE,
  path TEXT NOT NULL,
  PRIMARY KEY(tu,path)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS meta(
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(
  id UNINDEXED, name, qualified, sig
);

CREATE TRIGGER IF NOT EXISTS nodes_ai AFTER INSERT ON nodes BEGIN
  INSERT INTO nodes_fts(rowid, id, name, qualified, sig)
  VALUES (new.rowid, new.id, new.name, new.qualified, new.sig);
END;

CREATE TRIGGER IF NOT EXISTS nodes_ad AFTER DELETE ON nodes BEGIN
  DELETE FROM nodes_fts WHERE rowid = old.rowid;
END;

CREATE TRIGGER IF NOT EXISTS nodes_au AFTER UPDATE ON nodes BEGIN
  DELETE FROM nodes_fts WHERE rowid = old.rowid;
  INSERT INTO nodes_fts(rowid, id, name, qualified, sig)
  VALUES (new.rowid, new.id, new.name, new.qualified, new.sig);
END;

PRAGMA user_version = 1;
"""

_TOKEN_RE = re.compile(r"[^\W\d]\w*", re.UNICODE)

_TEST_DIRS = {"test", "tests", "spec", "specs", "__tests__"}


def is_test_path(path: str) -> bool:
    parts = [p.lower() for p in path.replace("\\", "/").split("/") if p]
    if any(p in _TEST_DIRS for p in parts):
        return True
    name = parts[-1] if parts else ""
    base = os.path.splitext(name)[0]
    return (
        base.startswith(("test_", "spec_"))
        or base.endswith(("_test", "_spec", ".test", ".spec"))
    )


def _clamp_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


class Store:
    """One SQLite handle.  Created with create=True for indexing, otherwise
    opened read-only.  A re-entrant lock makes it safe for MCP tool threads."""

    def __init__(self, db_path: str | os.PathLike[str], create: bool = False):
        self.db_path = os.path.abspath(os.fspath(db_path))
        self.readonly = not create
        self._lock = threading.RLock()
        if create:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
            self.con = sqlite3.connect(self.db_path, timeout=60, check_same_thread=False)
            self.con.row_factory = sqlite3.Row
            self.con.executescript(SCHEMA)
            self.con.execute("PRAGMA foreign_keys=ON")
            # Forward-compatible migration for indexes created before the
            # virtual-dispatch column existed.
            cols = {r[1] for r in self.con.execute("PRAGMA table_info(nodes)")}
            if "is_virtual" not in cols:
                self.con.execute(
                    "ALTER TABLE nodes ADD COLUMN is_virtual INTEGER NOT NULL DEFAULT 0"
                )
            file_cols = {r[1] for r in self.con.execute("PRAGMA table_info(files)")}
            if "synthetic" not in file_cols:
                self.con.execute(
                    "ALTER TABLE files ADD COLUMN synthetic INTEGER NOT NULL DEFAULT 0"
                )
            if "source_set" not in file_cols:
                self.con.execute(
                    "ALTER TABLE files ADD COLUMN source_set TEXT NOT NULL DEFAULT ''"
                )
            self.con.execute("CREATE TEMP TABLE changed_nodes(id TEXT PRIMARY KEY)")
        else:
            if not os.path.isfile(self.db_path):
                raise FileNotFoundError(f"index not found: {self.db_path}")
            uri = Path(self.db_path).as_uri() + "?mode=ro"
            self.con = sqlite3.connect(uri, uri=True, timeout=60, check_same_thread=False)
            self.con.row_factory = sqlite3.Row
            self.con.execute("PRAGMA query_only=ON")

    # ------------------------------------------------------------------ basic
    def close(self) -> None:
        try:
            self.con.close()
        except Exception:
            pass

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def begin(self) -> None:
        self.con.execute("BEGIN")

    def commit(self) -> None:
        self.con.commit()

    def rollback(self) -> None:
        self.con.rollback()

    def meta_set(self, key: str, value: str) -> None:
        with self._lock:
            self.con.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def meta_get(self, key: str, default: str | None = None) -> str | None:
        row = self.con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    # ------------------------------------------------------------------ writes
    def _require_write(self) -> None:
        if self.readonly:
            raise RuntimeError("store is read-only")

    def upsert_node(self, rec: dict[str, Any]) -> None:
        self._require_write()
        with self._lock:
            self.con.execute(
                """
                INSERT INTO nodes(id,kind,name,qualified,file,line,col,end_line,sig,is_def,is_virtual)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                  kind=excluded.kind,
                  name=excluded.name,
                  qualified=CASE WHEN excluded.qualified <> '' THEN excluded.qualified ELSE nodes.qualified END,
                  file=CASE WHEN excluded.is_def >= nodes.is_def THEN excluded.file ELSE nodes.file END,
                  line=CASE WHEN excluded.is_def >= nodes.is_def THEN excluded.line ELSE nodes.line END,
                  col=CASE WHEN excluded.is_def >= nodes.is_def THEN excluded.col ELSE nodes.col END,
                  end_line=CASE WHEN excluded.is_def >= nodes.is_def THEN excluded.end_line ELSE nodes.end_line END,
                  sig=CASE WHEN excluded.sig <> '' THEN excluded.sig ELSE nodes.sig END,
                  is_def=MAX(nodes.is_def, excluded.is_def),
                  is_virtual=MAX(nodes.is_virtual, excluded.is_virtual)
                """,
                (
                    rec["id"],
                    rec.get("kind", "symbol"),
                    rec.get("name", ""),
                    rec.get("qualified", ""),
                    rec.get("file", ""),
                    _clamp_int(rec.get("line")),
                    _clamp_int(rec.get("col")),
                    _clamp_int(rec.get("end_line")),
                    rec.get("sig", ""),
                    _clamp_int(rec.get("is_def")),
                    _clamp_int(rec.get("is_virtual")),
                ),
            )

    def insert_edge(self, rec: dict[str, Any]) -> None:
        self._require_write()
        with self._lock:
            self.con.execute(
                "INSERT OR IGNORE INTO edges(src,dst,kind,file,line,col,confidence,tu) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (
                    rec["src"],
                    rec["dst"],
                    rec["kind"],
                    rec.get("file", ""),
                    _clamp_int(rec.get("line")),
                    _clamp_int(rec.get("col")),
                    float(rec.get("confidence", 1.0)),
                    rec.get("tu", ""),
                ),
            )

    def insert_include(self, rec: dict[str, Any]) -> None:
        self._require_write()
        with self._lock:
            self.con.execute(
                "INSERT OR IGNORE INTO includes(src_file,dst_file,line,tu) VALUES(?,?,?,?)",
                (
                    rec["src_file"],
                    rec["dst_file"],
                    _clamp_int(rec.get("line")),
                    rec.get("tu", ""),
                ),
            )

    def insert_unresolved(self, rec: dict[str, Any]) -> None:
        self._require_write()
        with self._lock:
            self.con.execute(
                "INSERT INTO unresolved_calls(src,ref_name,file,line,tu) VALUES(?,?,?,?,?)",
                (
                    rec["src"],
                    rec.get("ref_name", ""),
                    rec.get("file", ""),
                    _clamp_int(rec.get("line")),
                    rec.get("tu", ""),
                ),
            )

    def record_unit(self, tu: str, state: str, errors: list[str]) -> None:
        # A failed parse updates diagnostics only, retaining the previous graph.
        self.con.execute(
            "INSERT INTO translation_units(path,state,diagnostics) VALUES(?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET state=excluded.state, diagnostics=excluded.diagnostics",
            (tu, state, json.dumps(errors)),
        )

    def add_unit_nodes(self, tu: str, nodes: list[dict[str, Any]]) -> None:
        unit = self.con.execute(
            "SELECT id FROM translation_units WHERE path=?", (tu,)
        ).fetchone()[0]
        rows = [(n["id"], json.dumps(n, sort_keys=True, separators=(",", ":"))) for n in nodes]
        self.con.executemany(
            "INSERT OR IGNORE INTO node_variants(node_id,payload) VALUES(?,?)", rows
        )
        self.con.executemany(
            "INSERT INTO node_owners(unit,variant) "
            "SELECT ?,id FROM node_variants WHERE node_id=? AND payload=?",
            ((unit, nid, payload) for nid, payload in rows),
        )
        self.con.executemany(
            "INSERT OR IGNORE INTO changed_nodes VALUES(?)", ((nid,) for nid, _ in rows)
        )

    def delete_tu(self, tu: str) -> None:
        self._require_write()
        with self._lock:
            self.con.execute("DELETE FROM edges WHERE tu=?", (tu,))
            self.con.execute("DELETE FROM includes WHERE tu=?", (tu,))
            self.con.execute("DELETE FROM unresolved_calls WHERE tu=?", (tu,))
            self.con.execute("DELETE FROM variable_events WHERE tu=?", (tu,))
            self.con.execute("DELETE FROM variable_flows WHERE tu=?", (tu,))
            self.con.execute(
                "INSERT OR IGNORE INTO changed_nodes "
                "SELECT v.node_id FROM translation_units t JOIN node_owners o ON o.unit=t.id "
                "JOIN node_variants v ON v.id=o.variant WHERE t.path=?", (tu,)
            )
            self.con.execute("DELETE FROM translation_units WHERE path=?", (tu,))

    def upsert_file(
        self,
        path: str,
        mtime: float,
        size: int,
        sha: str,
        args_digest: str | None = None,
        indexed_at: float = 0.0,
        synthetic: bool = False,
        source_set: str = "",
    ) -> None:
        self._require_write()
        with self._lock:
            self.con.execute(
                """
                INSERT INTO files(path,mtime,size,sha,args_digest,indexed_at,synthetic,source_set)
                VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(path) DO UPDATE SET
                  mtime=excluded.mtime, size=excluded.size, sha=excluded.sha,
                  args_digest=CASE WHEN excluded.args_digest <> '' THEN excluded.args_digest ELSE files.args_digest END,
                  indexed_at=excluded.indexed_at,
                  synthetic=excluded.synthetic,
                  source_set=excluded.source_set
                """,
                (
                    os.path.normpath(path),
                    float(mtime),
                    int(size),
                    sha,
                    args_digest or "",
                    float(indexed_at),
                    1 if synthetic else 0,
                    source_set or "",
                ),
            )

    def _has_column(self, table: str, column: str) -> bool:
        return any(
            r[1] == column
            for r in self.con.execute(f"PRAGMA table_info({table})").fetchall()
        )

    def file_synthetic(self, path: str) -> bool:
        if not self._has_column("files", "synthetic"):
            return False
        rows = self._rows(
            "SELECT synthetic FROM files WHERE path=?", (os.path.normpath(path),)
        )
        return bool(rows and int(rows[0][0] or 0))

    def synthetic_paths(self) -> set[str]:
        if not self._has_column("files", "synthetic"):
            return set()
        return {
            os.path.normcase(os.path.normpath(r[0]))
            for r in self._rows("SELECT path FROM files WHERE synthetic=1")
        }

    def set_file_synthetic(
        self, path: str, synthetic: bool, clear_args: bool = False
    ) -> None:
        self._require_write()
        with self._lock:
            if clear_args:
                self.con.execute(
                    "UPDATE files SET synthetic=?, source_set='', args_digest='' WHERE path=?",
                    (1 if synthetic else 0, os.path.normpath(path)),
                )
            else:
                self.con.execute(
                    "UPDATE files SET synthetic=? WHERE path=?",
                    (1 if synthetic else 0, os.path.normpath(path)),
                )

    def insert_variable_events(self, recs: Iterable[dict[str, Any]]) -> None:
        self._require_write()
        rows = [
            (
                r["var"], r.get("name", ""), r.get("qualified", ""), r.get("scope", ""),
                r.get("kind", ""), r.get("func", ""), r.get("cls", ""),
                r.get("file", ""), _clamp_int(r.get("line")), _clamp_int(r.get("col")),
                _clamp_int(r.get("is_def")), r.get("expr", ""),
                float(r.get("confidence", 1.0)), r.get("tu", ""),
            )
            for r in recs
        ]
        if not rows:
            return
        with self._lock:
            self.con.executemany(
                "INSERT OR IGNORE INTO variable_events"
                "(var,name,qualified,scope,kind,func,cls,file,line,col,is_def,expr,confidence,tu)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                rows,
            )

    def insert_variable_flows(self, recs: Iterable[dict[str, Any]]) -> None:
        self._require_write()
        rows = [
            (
                r["src"], r["dst"], r.get("src_name", ""), r.get("dst_name", ""),
                r.get("kind", ""), r.get("file", ""), _clamp_int(r.get("line")),
                _clamp_int(r.get("col")), float(r.get("confidence", 1.0)),
                r.get("tu", ""),
            )
            for r in recs
        ]
        if not rows:
            return
        with self._lock:
            self.con.executemany(
                "INSERT OR IGNORE INTO variable_flows"
                "(src,dst,src_name,dst_name,kind,file,line,col,confidence,tu)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                rows,
            )

    def _has_table(self, table: str) -> bool:
        row = self.con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        return row is not None

    def variable_events_for(self, var: str, limit: int = 200) -> list[dict[str, Any]]:
        if not self._has_table("variable_events"):
            return []
        sql = (
            "SELECT var,name,qualified,scope,kind,func,cls,file,line,col,is_def,expr,"
            "confidence,tu FROM variable_events WHERE var=? "
            "ORDER BY file,line,col,kind"
        )
        params: list[Any] = [var]
        if limit:
            sql += " LIMIT ?"
            params.append(int(limit))
        seen: set[tuple[Any, ...]] = set()
        out: list[dict[str, Any]] = []
        for r in self._rows(sql, params):
            key = (r["var"], r["kind"], r["file"], r["line"], r["col"])
            if key in seen:
                continue
            seen.add(key)
            out.append(dict(r))
        return out

    def variable_flows_for(
        self, var: str, direction: str = "both", limit: int = 500
    ) -> list[dict[str, Any]]:
        if not self._has_table("variable_flows"):
            return []
        where = {
            "up": "dst=?",
            "down": "src=?",
            "both": "(src=? OR dst=?)",
        }.get(direction, "(src=? OR dst=?)")
        params: list[Any] = [var] if direction in {"up", "down"} else [var, var]
        sql = (
            "SELECT src,dst,src_name,dst_name,kind,file,line,col,confidence,tu "
            f"FROM variable_flows WHERE {where} ORDER BY file,line,col,kind"
        )
        if limit:
            sql += " LIMIT ?"
            params.append(int(limit))
        seen: set[tuple[Any, ...]] = set()
        out: list[dict[str, Any]] = []
        for r in self._rows(sql, params):
            key = (r["src"], r["dst"], r["kind"], r["file"], r["line"], r["col"])
            if key in seen:
                continue
            seen.add(key)
            out.append(dict(r))
        return out

    def resolve_variable(
        self, text: str, function: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        if not self._has_table("variable_events"):
            return []
        raw = (text or "").strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
            raw = raw[1:-1]
        if not raw:
            return []
        name = raw.split("::")[-1]
        func_ids: set[str] = set()
        if function:
            funcs = self.resolve(function, limit=20)
            func_ids = {f["id"] for f in funcs}
            if not func_ids:
                return []
        sql = (
            "SELECT var, MIN(name) name, MIN(qualified) qualified, MIN(scope) scope, "
            "MIN(func) func, MIN(cls) cls, MIN(file) file, MIN(line) line, "
            "MIN(col) col, MAX(is_def) is_def, COUNT(*) events "
            "FROM variable_events WHERE (name=? OR qualified=? OR qualified LIKE ?) "
        )
        params: list[Any] = [name, raw, "%::" + raw]
        if func_ids:
            ph = ",".join("?" for _ in func_ids)
            sql += f" AND func IN ({ph})"
            params.extend(sorted(func_ids))
        sql += " GROUP BY var ORDER BY is_def DESC, events DESC, qualified LIMIT ?"
        params.append(int(limit))
        out = [dict(r) for r in self._rows(sql, params)]
        # Reorder to prefer exact qualified/name.
        out.sort(
            key=lambda r: (
                0 if r.get("qualified") == raw else 1,
                0 if r.get("name") == name else 1,
                0 if r.get("is_def") else 1,
                -int(r.get("events") or 0),
            )
        )
        return out[:limit]

    def variable_label(self, var: str, events: list[dict[str, Any]] | None = None) -> str:
        if var.startswith("r:"):
            return "<return>"
        if var.startswith("expr:"):
            return var
        if events:
            e = events[0]
            return e.get("qualified") or e.get("name") or var
        return var

    def delete_file(self, path: str) -> None:
        self._require_write()
        with self._lock:
            self.con.execute("DELETE FROM files WHERE path=?", (os.path.normpath(path),))

    def reset_legacy_graph(self) -> None:
        # Legacy node_tu omitted shared declarations and cannot be backfilled.
        for table in ("edges", "includes", "unresolved_calls", "variable_events",
                      "variable_flows", "translation_units", "node_variants", "nodes", "files"):
            self.con.execute(f"DELETE FROM {table}")
        self.con.execute("DROP TABLE IF EXISTS node_tu")

    def gc(self) -> None:
        self._require_write()
        with self._lock:
            # Recompute affected USRs from their surviving declarations and
            # definitions in the same order as a fresh, path-sorted index.
            self.con.execute(
                "DELETE FROM node_variants WHERE node_id IN (SELECT id FROM changed_nodes) "
                "AND NOT EXISTS (SELECT 1 FROM node_owners WHERE variant=node_variants.id)"
            )
            self.con.execute("DELETE FROM nodes WHERE id IN (SELECT id FROM changed_nodes)")
            for row in self.con.execute("""
                SELECT v.payload FROM changed_nodes c
                JOIN node_variants v ON v.node_id=c.id
                JOIN node_owners o ON o.variant=v.id
                JOIN translation_units t ON t.id=o.unit
                GROUP BY v.id ORDER BY MAX(t.path)
            """):
                self.upsert_node(json.loads(row[0]))
            self.con.execute("DELETE FROM changed_nodes")
            self.con.execute(
                "DELETE FROM edges WHERE src NOT IN (SELECT id FROM nodes) "
                "OR dst NOT IN (SELECT id FROM nodes)"
            )
            self.con.execute("""
                DELETE FROM files WHERE path NOT IN (
                    SELECT path FROM translation_units UNION SELECT dst_file FROM includes
                    UNION SELECT src_file FROM includes UNION SELECT file FROM nodes
                )
            """)

    # ------------------------------------------------------------------ reads
    def _rows(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self.con.execute(sql, tuple(params)).fetchall())

    def get_node(self, node_id: str) -> dict[str, Any] | None:
        rows = self._rows("SELECT * FROM nodes WHERE id=?", (node_id,))
        return dict(rows[0]) if rows else None

    def get_nodes(self, ids: Iterable[str]) -> list[dict[str, Any]]:
        ids = list(dict.fromkeys(ids))
        if not ids:
            return []
        ph = ",".join("?" for _ in ids)
        return [dict(r) for r in self._rows(f"SELECT * FROM nodes WHERE id IN ({ph})", ids)]

    def search(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        tokens = _TOKEN_RE.findall(query or "")
        if not tokens:
            return []
        # FTS5 operators are avoided entirely: quote each identifier.
        fts = " OR ".join(f'"{t}"' for t in tokens)
        last = tokens[-1]
        try:
            with self._lock:
                rows = self.con.execute(
                    """
                    SELECT n.*, bm25(nodes_fts) AS rank
                    FROM nodes_fts f JOIN nodes n ON n.rowid=f.rowid
                    WHERE nodes_fts MATCH ?
                    ORDER BY (n.name = ?) DESC, rank
                    LIMIT ?
                    """,
                    (fts, last, int(limit)),
                ).fetchall()
        except sqlite3.OperationalError:
            like = "%" + (query or "").replace("%", "\\%") + "%"
            rows = self._rows(
                "SELECT * FROM nodes WHERE name LIKE ? OR qualified LIKE ? "
                "ORDER BY is_def DESC, length(qualified) LIMIT ?",
                (like, like, int(limit)),
            )
        return [dict(r) for r in rows]

    def resolve(self, text: str, limit: int = 10) -> list[dict[str, Any]]:
        raw = (text or "").strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
            raw = raw[1:-1]
        if not raw:
            return []
        raw = re.sub(r"\s*\(.*\)\s*$", "", raw).strip()  # Foo::bar(int)
        raw = raw.lstrip(":")
        parts = raw.split("::")
        name = parts[-1] or raw
        candidates: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in self.search(name, max(50, limit * 5)) + self.search(raw, max(30, limit * 3)):
            if row["id"] not in seen:
                seen.add(row["id"])
                candidates.append(row)

        def matches(row: dict[str, Any]) -> bool:
            q = row.get("qualified") or ""
            n = row.get("name") or ""
            if "::" in raw:
                return q == raw or q.endswith("::" + raw) or q == raw.lstrip(":")
            return n == name or q == raw or q.endswith("::" + raw)

        filtered = [r for r in candidates if matches(r)]
        filtered.sort(
            key=lambda r: (
                0 if (r.get("qualified") or "") == raw else 1,
                0 if r.get("name") == name else 1,
                0 if r.get("is_def") else 1,
                len(r.get("qualified") or ""),
            )
        )
        return filtered[:limit]

    def neighbors(
        self,
        ids: Iterable[str],
        direction: str = "reverse",
        kinds: tuple[str, ...] = ("calls",),
    ) -> list[dict[str, Any]]:
        ids = list(dict.fromkeys(ids))
        if not ids:
            return []
        ph = ",".join("?" for _ in ids)
        kh = ",".join("?" for _ in kinds)
        if direction == "reverse":
            sql = (
                f"SELECT e.src AS other, e.file AS site_file, e.line AS site_line, "
                f"e.col AS site_col, e.confidence, e.kind AS edge_kind, e.dst AS via "
                f"FROM edges e WHERE e.dst IN ({ph}) AND e.kind IN ({kh})"
            )
        else:
            sql = (
                f"SELECT e.dst AS other, e.file AS site_file, e.line AS site_line, "
                f"e.col AS site_col, e.confidence, e.kind AS edge_kind, e.src AS via "
                f"FROM edges e WHERE e.src IN ({ph}) AND e.kind IN ({kh})"
            )
        rows = self._rows(sql, list(ids) + list(kinds))
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, str, int]] = set()
        for r in rows:
            key = (r["other"], r["via"], int(r["site_line"] or 0))
            if key in seen:
                continue
            seen.add(key)
            node = self.get_node(r["other"])
            if node is None:
                continue
            out.append(
                {
                    "node": node,
                    "via": r["via"],
                    "edge_kind": r["edge_kind"],
                    "site_file": r["site_file"],
                    "site_line": int(r["site_line"] or 0),
                    "site_col": int(r["site_col"] or 0),
                    "confidence": float(r["confidence"] or 1.0),
                }
            )
        return out

    def bfs(
        self,
        ids: Iterable[str],
        depth: int = 1,
        direction: str = "reverse",
        kinds: tuple[str, ...] = ("calls",),
        max_nodes: int = 5000,
    ) -> list[list[dict[str, Any]]]:
        start = list(dict.fromkeys(ids))
        visited = set(start)
        frontier = start
        levels: list[list[dict[str, Any]]] = []
        for level in range(1, max(1, depth) + 1):
            if not frontier or len(visited) >= max_nodes:
                break
            found = self.neighbors(frontier, direction=direction, kinds=kinds)
            nxt: list[str] = []
            level_rows: list[dict[str, Any]] = []
            for item in found:
                nid = item["node"]["id"]
                if nid in visited:
                    continue
                visited.add(nid)
                nxt.append(nid)
                item["depth"] = level
                level_rows.append(item)
            levels.append(level_rows)
            frontier = nxt
        return levels

    def _method_family_members(self, node: dict[str, Any]) -> list[str]:
        """Methods reachable through the explicit class hierarchy.

        The PyPI libclang bindings do not expose clang_getOverriddenCursors, so
        overrides are recovered from `inherits` edges plus the method name.
        This is deliberately conservative: only virtual methods expand, and the
        result is labelled inferred in the query layer.
        """
        if not node.get("is_virtual"):
            return []
        q = node.get("qualified") or ""
        name = node.get("name") or ""
        if "::" not in q or not name or name.startswith("<"):
            return []
        cls = q.rsplit("::", 1)[0]
        class_rows = self._rows(
            "SELECT id, qualified FROM nodes WHERE qualified=? "
            "AND kind IN ('class','struct','class_template','union')",
            (cls,),
        )
        if not class_rows:
            stripped = re.sub(r"<.*>", "", cls)
            if stripped != cls:
                class_rows = self._rows(
                    "SELECT id, qualified FROM nodes WHERE qualified=? "
                    "AND kind IN ('class','struct','class_template','union')",
                    (stripped,),
                )
        members: list[str] = []
        for cls_row in class_rows:
            related: list[str] = []
            related += [
                r[0]
                for r in self._rows(
                    "SELECT dst FROM edges WHERE src=? AND kind='inherits'",
                    (cls_row["id"],),
                )
            ]
            related += [
                r[0]
                for r in self._rows(
                    "SELECT src FROM edges WHERE dst=? AND kind='inherits'",
                    (cls_row["id"],),
                )
            ]
            for other_id in related:
                other = self.get_node(other_id)
                if other is None:
                    continue
                oq = other.get("qualified") or ""
                if not oq:
                    continue
                rows = self._rows(
                    "SELECT id FROM nodes WHERE kind IN ('method','destructor') "
                    "AND name=? AND (qualified=? OR qualified LIKE ?)",
                    (name, f"{oq}::{name}", f"{oq}<%>::{name}"),
                )
                members.extend(r[0] for r in rows)
        return members

    def family(self, ids: Iterable[str]) -> list[str]:
        """The method itself, its base methods, and all derived overrides."""
        start = list(dict.fromkeys(ids))
        visited = set(start)
        frontier = start
        while frontier:
            nxt: list[str] = []
            for nid in frontier:
                node = self.get_node(nid)
                candidates: list[str] = []
                if node is not None:
                    candidates.extend(self._method_family_members(node))
                # Explicit override edges are used when a future precise pass
                # (or another indexer) provides them.
                candidates.extend(
                    r[0]
                    for r in self._rows(
                        "SELECT dst FROM edges WHERE src=? AND kind='overrides'",
                        (nid,),
                    )
                )
                candidates.extend(
                    r[0]
                    for r in self._rows(
                        "SELECT src FROM edges WHERE dst=? AND kind='overrides'",
                        (nid,),
                    )
                )
                for other in candidates:
                    if other not in visited:
                        visited.add(other)
                        nxt.append(other)
            frontier = nxt
        return list(visited)

    def shortest_paths(
        self,
        src_ids: Iterable[str],
        dst_ids: Iterable[str],
        max_depth: int = 8,
        max_paths: int = 3,
        kinds: tuple[str, ...] = ("calls",),
    ) -> list[list[dict[str, Any]]]:
        sources = list(dict.fromkeys(src_ids))
        targets = set(dst_ids)
        if not sources or not targets:
            return []
        dist: dict[str, int] = {s: 0 for s in sources}
        preds: dict[str, list[tuple[str, str, int, float, str]]] = {}
        frontier = list(sources)
        reached_depth: int | None = None
        for level in range(1, max_depth + 1):
            if not frontier:
                break
            nxt: list[str] = []
            for nid in frontier:
                for item in self.neighbors([nid], direction="forward", kinds=kinds):
                    other = item["node"]["id"]
                    site = (
                        item["site_file"],
                        item["site_line"],
                        item["confidence"],
                        item.get("edge_kind", "calls"),
                    )
                    if other not in dist:
                        dist[other] = level
                        preds.setdefault(other, []).append((nid, *site))
                        nxt.append(other)
                    elif dist.get(other) == level and len(preds.setdefault(other, [])) < 8:
                        preds[other].append((nid, *site))
            frontier = nxt
            if any(t in dist for t in targets):
                reached_depth = level
                break
        if reached_depth is None:
            return []
        paths: list[list[dict[str, Any]]] = []
        seen_paths: set[tuple[str, ...]] = set()

        def build(node: str, trail: list[dict[str, Any]], guard: int) -> None:
            if len(paths) >= max_paths or guard > max_depth + 2:
                return
            if node in sources:
                full = list(reversed(trail))
                key = tuple(x["node"]["id"] for x in full)
                if key not in seen_paths:
                    seen_paths.add(key)
                    paths.append(full)
                return
            for prev, site_file, site_line, confidence, edge_kind in preds.get(node, []):
                step = {
                    "node": self.get_node(prev),
                    "to": node,
                    "site_file": site_file,
                    "site_line": site_line,
                    "confidence": confidence,
                    "edge_kind": edge_kind,
                }
                if step["node"] is None:
                    continue
                # `dist` strictly decreases along predecessors, so this walk is
                # acyclic.  Do not test the current node against the trail: the
                # trail's last step legitimately names it as `to`.
                build(prev, trail + [step], guard + 1)

        for target in sorted(targets, key=lambda t: dist.get(t, 10**9)):
            if target in dist:
                build(target, [], 0)
            if len(paths) >= max_paths:
                break
        return paths

    def tus_including(self, header: str) -> list[str]:
        header = os.path.normpath(header)
        rows = self._rows(
            """
            WITH RECURSIVE up(file) AS (
              SELECT ?
              UNION
              SELECT i.src_file FROM includes i JOIN up ON i.dst_file = up.file
            )
            SELECT DISTINCT i.tu FROM includes i JOIN up ON i.src_file = up.file
            """,
            (header,),
        )
        return [r[0] for r in rows]

    def header_dependents(self, header: str) -> list[str]:
        return self.tus_including(header)

    def files(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._rows("SELECT * FROM files")]

    def file_row(self, path: str) -> dict[str, Any] | None:
        rows = self._rows("SELECT * FROM files WHERE path=?", (os.path.normpath(path),))
        return dict(rows[0]) if rows else None

    def unresolved(
        self, limit: int = 100, tu: str | None = None, file: str | None = None
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if tu:
            clauses.append("tu=?")
            params.append(os.path.normpath(tu))
        if file:
            clauses.append("file=?")
            params.append(os.path.normpath(file))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            "SELECT src, ref_name, file, line, tu FROM unresolved_calls"
            + where
            + " ORDER BY file, line, ref_name"
        )
        if limit and int(limit) > 0:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [dict(r) for r in self._rows(sql, params)]

    def stats(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        out["nodes"] = self.con.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        out["edges"] = self.con.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        out["files"] = self.con.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        if self.meta_get("unit_ownership") == "1":
            counts = dict(self.con.execute(
                "SELECT state,COUNT(*) FROM translation_units GROUP BY state"
            ))
            out["tus"] = sum(counts.values())
            for state in ("success", "partial", "failed"):
                out[state] = counts.get(state, 0)
            out["errors"] = [
                f"{path}: {error}"
                for path, errors in self.con.execute(
                    "SELECT path,diagnostics FROM translation_units WHERE state!='success' "
                    "ORDER BY state,path LIMIT 10"
                ) for error in json.loads(errors)
            ][:10]
        elif self._has_table("node_tu"):
            out["tus"] = self.con.execute("SELECT COUNT(DISTINCT tu) FROM node_tu").fetchone()[0]
        else:
            out["tus"] = 0
        out["edge_kinds"] = {
            r[0]: r[1]
            for r in self.con.execute(
                "SELECT kind, COUNT(*) FROM edges GROUP BY kind ORDER BY 2 DESC"
            ).fetchall()
        }
        out["node_kinds"] = {
            r[0]: r[1]
            for r in self.con.execute(
                "SELECT kind, COUNT(*) FROM nodes GROUP BY kind ORDER BY 2 DESC"
            ).fetchall()
        }
        out["unresolved"] = self.con.execute(
            "SELECT COUNT(*) FROM unresolved_calls"
        ).fetchone()[0]
        if self._has_column("files", "synthetic"):
            out["synthetic_tus"] = self.con.execute(
                "SELECT COUNT(*) FROM files WHERE synthetic=1"
            ).fetchone()[0]
            out["source_sets"] = [
                r[0]
                for r in self.con.execute(
                    "SELECT DISTINCT source_set FROM files WHERE source_set <> '' "
                    "ORDER BY source_set"
                ).fetchall()
            ]
        else:
            out["synthetic_tus"] = 0
            out["source_sets"] = []
        if self._has_table("variable_events"):
            out["variable_events"] = self.con.execute(
                "SELECT COUNT(*) FROM variable_events"
            ).fetchone()[0]
            out["variables"] = self.con.execute(
                "SELECT COUNT(DISTINCT var) FROM variable_events"
            ).fetchone()[0]
            out["variable_unresolved"] = self.con.execute(
                "SELECT COUNT(*) FROM variable_events WHERE kind='unresolved'"
            ).fetchone()[0]
        else:
            out["variable_events"] = 0
            out["variables"] = 0
            out["variable_unresolved"] = 0
        if self._has_table("variable_flows"):
            out["variable_flows"] = self.con.execute(
                "SELECT COUNT(*) FROM variable_flows"
            ).fetchone()[0]
        else:
            out["variable_flows"] = 0
        for key in ("indexed_at", "libclang", "project", "extraction_version", "source_encoding"):
            val = self.meta_get(key)
            if val is not None:
                out[key] = val
        return out

    def include_edges(self) -> list[tuple[str, str]]:
        rows = self._rows("SELECT DISTINCT src_file, dst_file FROM includes")
        return [(r[0], r[1]) for r in rows]

    def include_cycles(self, limit: int = 50) -> list[list[str]]:
        adj: dict[str, set[str]] = {}
        for src, dst in self.include_edges():
            adj.setdefault(src, set()).add(dst)
            adj.setdefault(dst, set())
        counter = 0
        stack: list[str] = []
        on_stack: set[str] = set()
        indices: dict[str, int] = {}
        low: dict[str, int] = {}
        sccs: list[list[str]] = []

        def strongconnect(v: str) -> None:
            nonlocal counter
            indices[v] = low[v] = counter
            counter += 1
            stack.append(v)
            on_stack.add(v)
            for w in adj.get(v, ()):
                if w not in indices:
                    strongconnect(w)
                    low[v] = min(low[v], low[w])
                elif w in on_stack:
                    low[v] = min(low[v], indices[w])
            if low[v] == indices[v]:
                comp: list[str] = []
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                sccs.append(comp)

        for v in list(adj):
            if v not in indices:
                strongconnect(v)

        cycles: list[list[str]] = []
        for comp in sccs:
            if len(comp) > 1:
                path = self._cycle_path(min(comp), set(comp), adj)
                cycles.append(path or sorted(comp))
            elif comp[0] in adj.get(comp[0], ()):
                cycles.append([comp[0], comp[0]])
        cycles.sort(key=lambda p: (len(p), p))
        return cycles[: max(1, limit)]

    def _cycle_path(
        self, start: str, members: set[str], adj: dict[str, set[str]]
    ) -> list[str] | None:
        from collections import deque

        prev: dict[str, str | None] = {start: None}
        q: deque[str] = deque([start])
        while q:
            v = q.popleft()
            for w in adj.get(v, ()):
                if w not in members:
                    continue
                if w == start:
                    chain: list[str] = []
                    cur: str | None = v
                    while cur is not None:
                        chain.append(cur)
                        cur = prev.get(cur)
                    chain.reverse()
                    return chain + [start]
                if w not in prev:
                    prev[w] = v
                    q.append(w)
        return None

    def affected_files(self, changed: list[str]) -> dict[str, list[str]]:
        from collections import defaultdict

        changed = [os.path.normpath(os.path.abspath(p)) for p in changed]
        rev: dict[str, set[str]] = defaultdict(set)
        for src, dst in self.include_edges():
            rev[os.path.normpath(dst)].add(os.path.normpath(src))
        seen = set(changed)
        frontier = list(changed)
        dependents: set[str] = set()
        while frontier:
            cur = frontier.pop()
            for src in rev.get(cur, ()):
                if src not in seen:
                    seen.add(src)
                    dependents.add(src)
                    frontier.append(src)
        tus: set[str] = set()
        for path in seen:
            tus.update(self.tus_including(path))
        tests = [p for p in (dependents | tus) if is_test_path(p)]
        return {
            "files": sorted(dependents),
            "tus": sorted(tus),
            "tests": sorted(set(tests)),
        }

    def node_counts(self, ids: Iterable[str]) -> dict[str, int]:
        ids = list(dict.fromkeys(ids))
        if not ids:
            return {}
        ph = ",".join("?" for _ in ids)
        result: dict[str, int] = {}
        for row in self._rows(
            f"SELECT dst, COUNT(*) c FROM edges WHERE kind='calls' AND dst IN ({ph}) GROUP BY dst",
            ids,
        ):
            result[row["dst"]] = int(row["c"])
        return result
