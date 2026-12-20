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
PRAGMA cache_size=-131072;
PRAGMA wal_autocheckpoint=16384;
PRAGMA temp_store=MEMORY;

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

CREATE INDEX IF NOT EXISTS ix_nodes_qualified ON nodes(qualified);
CREATE INDEX IF NOT EXISTS ix_nodes_name ON nodes(name);

CREATE TABLE IF NOT EXISTS text_ids(
  id    INTEGER PRIMARY KEY,
  value TEXT NOT NULL UNIQUE
);

-- Edges are dictionary-normalized: src/dst/kind/file/tu are ids into text_ids.
-- The edges view presents the original text columns to existing query code.
CREATE TABLE IF NOT EXISTS edges_by_id(
  src_id     INTEGER NOT NULL,
  dst_id     INTEGER NOT NULL,
  kind_id    INTEGER NOT NULL,
  file_id    INTEGER NOT NULL,
  line       INTEGER NOT NULL DEFAULT 0,
  col        INTEGER NOT NULL DEFAULT 0,
  confidence REAL NOT NULL DEFAULT 1.0,
  tu_id      INTEGER NOT NULL,
  PRIMARY KEY(src_id, dst_id, kind_id, file_id, line, tu_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_edges_dst ON edges_by_id(dst_id, kind_id);
CREATE INDEX IF NOT EXISTS ix_edges_src ON edges_by_id(src_id, kind_id);
CREATE INDEX IF NOT EXISTS ix_edges_tu ON edges_by_id(tu_id);

CREATE VIEW IF NOT EXISTS edges AS
SELECT s.value AS src, d.value AS dst, k.value AS kind, f.value AS file,
       e.line AS line, e.col AS col, e.confidence AS confidence, u.value AS tu
FROM edges_by_id e
JOIN text_ids s ON s.id=e.src_id
JOIN text_ids d ON d.id=e.dst_id
JOIN text_ids k ON k.id=e.kind_id
JOIN text_ids f ON f.id=e.file_id
JOIN text_ids u ON u.id=e.tu_id;

CREATE TABLE IF NOT EXISTS includes_by_id(
  src_id INTEGER NOT NULL, dst_id INTEGER NOT NULL,
  line INTEGER NOT NULL DEFAULT 0, tu_id INTEGER NOT NULL,
  PRIMARY KEY(src_id, dst_id, line, tu_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_includes_dst ON includes_by_id(dst_id);
CREATE INDEX IF NOT EXISTS ix_includes_tu ON includes_by_id(tu_id);
CREATE VIEW IF NOT EXISTS includes AS
SELECT s.value AS src_file, d.value AS dst_file, i.line AS line, t.value AS tu
FROM includes_by_id i
JOIN text_ids s ON s.id=i.src_id
JOIN text_ids d ON d.id=i.dst_id
JOIN text_ids t ON t.id=i.tu_id;

CREATE TABLE IF NOT EXISTS unresolved_calls_by_id(
  src_id         INTEGER NOT NULL,
  ref_name_id    INTEGER NOT NULL,
  file_id        INTEGER NOT NULL DEFAULT 0,
  line           INTEGER NOT NULL DEFAULT 0,
  tu_id          INTEGER NOT NULL,
  category_id    INTEGER NOT NULL DEFAULT 0,
  declaration_id INTEGER NOT NULL DEFAULT 0,
  col            INTEGER NOT NULL DEFAULT 0,
  roots          TEXT NOT NULL DEFAULT '[]',
  reason         TEXT NOT NULL DEFAULT '',
  details        TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS ix_unresolved_tu ON unresolved_calls_by_id(tu_id);
CREATE INDEX IF NOT EXISTS ix_uc_page ON unresolved_calls_by_id(category_id,file_id,line,col,tu_id);
CREATE INDEX IF NOT EXISTS ix_uc_src ON unresolved_calls_by_id(src_id,category_id);

CREATE VIEW IF NOT EXISTS unresolved_calls AS
SELECT s.value AS src, r.value AS ref_name, f.value AS file,
       u.line AS line, t.value AS tu, c.value AS category,
       d.value AS declaration, u.col AS col, u.roots AS roots,
       u.reason AS reason, u.details AS details, u.rowid AS rowid
FROM unresolved_calls_by_id u
JOIN text_ids s ON s.id=u.src_id
JOIN text_ids r ON r.id=u.ref_name_id
JOIN text_ids f ON f.id=u.file_id
JOIN text_ids t ON t.id=u.tu_id
JOIN text_ids c ON c.id=u.category_id
JOIN text_ids d ON d.id=u.declaration_id;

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


CREATE TABLE IF NOT EXISTS translation_units(
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,
  state TEXT NOT NULL,
  diagnostics TEXT NOT NULL DEFAULT '[]',
  node_bits BLOB NOT NULL DEFAULT X'',
  flow_bits BLOB NOT NULL DEFAULT X''
);

-- Standard mode only needs reverse value evidence. Intern header facts
-- without conflating different source names, locations or confidence.
CREATE TABLE IF NOT EXISTS callable_flows_by_id(
  id INTEGER PRIMARY KEY,
  dst_id INTEGER NOT NULL, src_id INTEGER NOT NULL, kind_id INTEGER NOT NULL,
  file_id INTEGER NOT NULL, line INTEGER NOT NULL, col INTEGER NOT NULL,
  src_name_id INTEGER NOT NULL, dst_name_id INTEGER NOT NULL, confidence REAL NOT NULL,
  owners TEXT NOT NULL DEFAULT '',
  UNIQUE(dst_id,src_id,kind_id,file_id,line,col,src_name_id,dst_name_id,confidence)
);
CREATE INDEX IF NOT EXISTS ix_callable_dst ON callable_flows_by_id(dst_id);
CREATE VIEW IF NOT EXISTS callable_flows AS
SELECT c.id AS id, d.value AS dst, s.value AS src, k.value AS kind, f.value AS file,
       c.line AS line, c.col AS col, sn.value AS src_name, dn.value AS dst_name,
       c.confidence AS confidence
FROM callable_flows_by_id c
JOIN text_ids d ON d.id=c.dst_id
JOIN text_ids s ON s.id=c.src_id
JOIN text_ids k ON k.id=c.kind_id
JOIN text_ids f ON f.id=c.file_id
JOIN text_ids sn ON sn.id=c.src_name_id
JOIN text_ids dn ON dn.id=c.dst_name_id;

-- Find All References: one deduplicated row per reference site. Multiple
-- translation units that see the same header site share one row; owners is a
-- comma-separated list of translation_units.id values (one per TU). The primary
-- key is also the lookup/order index used by references queries.
CREATE TABLE IF NOT EXISTS ref_targets(
  id        INTEGER PRIMARY KEY,
  name      TEXT NOT NULL,
  qualified TEXT NOT NULL DEFAULT '',
  kind      TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS symbol_refs(
  target_id INTEGER NOT NULL,
  file_id   INTEGER NOT NULL,
  line      INTEGER NOT NULL,
  col       INTEGER NOT NULL,
  owners    TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(target_id, file_id, line, col)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS diagnostics(
  tu TEXT NOT NULL REFERENCES translation_units(path) ON DELETE CASCADE,
  severity TEXT NOT NULL,
  file TEXT NOT NULL,
  line INTEGER NOT NULL,
  col INTEGER NOT NULL,
  message TEXT NOT NULL,
  extras TEXT NOT NULL DEFAULT '',
  origin TEXT NOT NULL DEFAULT 'project'
);
CREATE INDEX IF NOT EXISTS ix_diag_tu ON diagnostics(tu);
CREATE INDEX IF NOT EXISTS ix_diag_file ON diagnostics(file,line);

-- Intern identical header records across TUs. Both sides of the many-to-many
-- relation are integers, so long paths and USRs are not repeated per include.
CREATE TABLE IF NOT EXISTS node_variants(
  id INTEGER PRIMARY KEY,
  node_id TEXT NOT NULL,
  payload TEXT NOT NULL,
  owners TEXT NOT NULL DEFAULT '',
  UNIQUE(node_id, payload)
);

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


def summarize_diagnostics(rows: Iterable[tuple[str, list[str]]]) -> list[str]:
    """Count affected translation units, keeping a sample path per diagnostic."""
    groups: dict[str, list[str]] = {}
    for path, errors in rows:
        for error in dict.fromkeys(errors):
            groups.setdefault(error, []).append(path)
    return [
        (f"{paths[0]}: {error}" if len(paths) == 1 else
         f"{error} ({len(paths)} TUs, e.g. {paths[0]})")
        for error, paths in list(groups.items())[:10]
    ]


# Keep distinct evidence even when the source coordinate is identical.
CALL_KEY = "file,line,col,category,reason,src,ref_name,declaration,roots,details"
CALL_FACTS = (f"SELECT {CALL_KEY}, min(tu) tu, count(*) hits, count(distinct tu) units "
              "FROM unresolved_calls")
# A complete GROUP BY needs the wide columns. Scanning ix_uc_page for ordered
# grouping makes SQLite fetch each row from the table in index order; a full
# table scan was measured about 2.5x faster on the 2.5M-call OpenCV copy.
# Keep the indexed plan for partial (changed-file) refreshes.
CALL_FACTS_SCAN = CALL_FACTS.replace("FROM unresolved_calls", "FROM unresolved_calls NOT INDEXED")
CALL_LOCATIONS = ("SELECT file,line,col,count(*) hits,count(distinct tu) units,"
                  "count(distinct ref_name) names,min(ref_name) label,"
                  "group_concat(distinct category) kinds FROM unresolved_calls")


class Store:
    """One SQLite handle.  Created with create=True for indexing, otherwise
    opened read-only.  A re-entrant lock makes it safe for MCP tool threads."""

    def __init__(self, db_path: str | os.PathLike[str], create: bool = False):
        self.db_path = os.path.abspath(os.fspath(db_path))
        self.readonly = not create
        self._lock = threading.RLock()
        self._path_spellings = None
        self._callables = {}
        self._variants: dict[str, tuple[dict[str, Any], int]] = {}
        # References are aggregated across TUs before one INSERT per site.
        self._pending_refs: dict[tuple[str, str, int, int], int] = {}
        self._pending_ref_targets: dict[str, tuple[str, str, str, str]] = {}
        self._pending_removed_ref_units: set[int] = set()
        self._ref_unit_ids: dict[str, int] = {}
        self._text_id_cache: dict[str, int] | None = None
        if create:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
            self.con = sqlite3.connect(self.db_path, timeout=60, check_same_thread=False)
            self.con.row_factory = sqlite3.Row
            # Extraction version 19 replaces the text columns of edges,
            # unresolved_calls and symbol_refs with text_ids integers. Views
            # keep the old text-facing SQL names for read queries. Old rows are
            # disposable because the extraction version bump forces rebuild.
            old_edge = self.con.execute(
                "SELECT type FROM sqlite_master WHERE name='edges'").fetchone()
            if old_edge and old_edge[0] == "table":
                self.con.executescript(
                    "DROP TABLE IF EXISTS edges;"
                    "DROP TABLE IF EXISTS unresolved_calls;"
                    "DROP TABLE IF EXISTS symbol_refs;"
                    "DROP TABLE IF EXISTS ref_targets;"
                    "DROP TABLE IF EXISTS text_ids;"
                )
            # v20 compresses callable_flows into ids and embeds owner sets into
            # node_variants/callable_flows. The v19 tables/views are dropped;
            # the version bump forces a rebuild.
            old_cf = self.con.execute(
                "SELECT type FROM sqlite_master WHERE name='callable_flows'").fetchone()
            if old_cf and old_cf[0] == "table":
                self.con.executescript(
                    "DROP TABLE IF EXISTS callable_owners;"
                    "DROP TABLE IF EXISTS callable_flows;"
                    "DROP TABLE IF EXISTS node_owners;"
                    "DROP TABLE IF EXISTS node_variants;"
                )
            # v21: edges_by_id becomes WITHOUT ROWID; includes becomes id-based
            # with a text view; ref_targets' USR key becomes a text_ids integer.
            edge_sql = self.con.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='edges_by_id'").fetchone()
            if edge_sql and "WITHOUT ROWID" not in str(edge_sql[0]).upper():
                self.con.execute("DROP TABLE edges_by_id")
            inc_type = self.con.execute(
                "SELECT type FROM sqlite_master WHERE name='includes'").fetchone()
            if inc_type and inc_type[0] == "table":
                self.con.execute("DROP TABLE includes")
            rt_cols = [r for r in self.con.execute("PRAGMA table_info(ref_targets)")]
            rt_id = next((r for r in rt_cols if r[1] == "id"), None)
            if rt_id and str(rt_id[2]).upper() == "TEXT":
                self.con.execute("DROP TABLE ref_targets")
            self.con.executescript(SCHEMA)
            self.con.execute("PRAGMA foreign_keys=ON")
            # The variable dataflow feature was removed in favour of references.
            # Drop legacy tables when an old database is reopened for indexing.
            for _legacy_table in ("variable_events", "variable_flows"):
                if self._has_table(_legacy_table):
                    self.con.execute("DROP TABLE " + _legacy_table)
            tu_cols = {r[1] for r in self.con.execute("PRAGMA table_info(translation_units)")}
            if "node_bits" not in tu_cols:
                self.con.execute("ALTER TABLE translation_units ADD COLUMN node_bits BLOB NOT NULL DEFAULT X''")
                self.con.execute("ALTER TABLE translation_units ADD COLUMN flow_bits BLOB NOT NULL DEFAULT X''")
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
            if not self._has_column("diagnostics", "extras"):
                self.con.execute(
                    "ALTER TABLE diagnostics ADD COLUMN extras TEXT NOT NULL DEFAULT ''"
                )
            if not self._has_column("diagnostics", "origin"):
                self.con.execute(
                    "ALTER TABLE diagnostics ADD COLUMN origin TEXT NOT NULL DEFAULT 'project'"
                )
            self.con.execute("CREATE INDEX IF NOT EXISTS ix_diag_origin ON diagnostics(origin,tu)")
            self.con.execute("CREATE TEMP TABLE new_categories(category TEXT PRIMARY KEY)")
            self.con.execute("CREATE TEMP TABLE changed_calls(file TEXT PRIMARY KEY)")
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

    def defer_secondary_indexes(self):
        """Only for an empty graph inside a transaction. Rollback restores DDL."""
        self._require_write()
        indexes = []
        for table in ("edges_by_id", "includes_by_id", "unresolved_calls_by_id", "symbol_refs"):
            for name, sql in self.con.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='index' AND tbl_name=? "
                "AND sql IS NOT NULL", (table,)
            ).fetchall():
                if name.startswith("ix_") and sql.upper().startswith("CREATE INDEX"):
                    indexes.append(sql)
                    self.con.execute('DROP INDEX "' + name.replace('"', '""') + '"')
        return indexes

    def refresh_call_reports(self, *, rebuild=False):
        """Refresh both projections atomically with the raw TU records."""
        self._require_write()
        db = self.con
        ready = self.meta_get("call_reports") == "1"
        catalog = json.loads(self.meta_get("call_catalog") or "{}")
        dirty = db.execute("SELECT 1 FROM changed_calls LIMIT 1").fetchone()
        if ready and catalog and not rebuild and not dirty:
            return
        # The existing (category,file,line,col,tu) index supports a small
        # number of range scans. Avoid duplicating two paths for every raw row.
        db.execute("DROP INDEX IF EXISTS ix_uc_site")
        partial = ready and catalog and not rebuild
        categories = set(catalog.get("counts", {}))
        categories.update(r[0] for r in db.execute("SELECT category FROM new_categories"))
        scope = " WHERE file IN (SELECT file FROM changed_calls)" if partial else ""
        source = scope
        if partial:
            source += " AND category IN (" + ",".join("?" for _ in categories) + ")"
        for table, select, key in [
            ("uc_facts", CALL_FACTS, CALL_KEY),
            ("uc_locations", CALL_LOCATIONS, "file,line,col"),
        ]:
            if table == "uc_facts" and not source:
                select = CALL_FACTS_SCAN
            db.execute(f"CREATE TABLE IF NOT EXISTS {table} AS {select} WHERE 0 GROUP BY {key}")
            if not ready or rebuild or dirty:
                db.execute(f"DELETE FROM {table}" + scope)
                db.execute(f"INSERT INTO {table} {select}{source} GROUP BY {key}",
                           tuple(categories) if partial else ())
        db.execute("CREATE INDEX IF NOT EXISTS ix_facts_site ON uc_facts(file,line,col,tu)")
        db.execute("CREATE INDEX IF NOT EXISTS ix_facts_reason ON uc_facts(reason,category)")
        db.execute("CREATE INDEX IF NOT EXISTS ix_facts_src ON uc_facts(src)")
        db.execute("CREATE INDEX IF NOT EXISTS ix_locations_page ON uc_locations(hits DESC,file,line,col)")
        db.execute("CREATE INDEX IF NOT EXISTS ix_locations_file ON uc_locations(file)")
        counts = dict(db.execute("SELECT category,sum(hits) FROM uc_facts GROUP BY category ORDER BY category"))
        facts = db.execute("SELECT count(*) FROM uc_facts").fetchone()[0]
        locations = db.execute("SELECT count(*) FROM uc_locations").fetchone()[0]
        self.meta_set("call_catalog", json.dumps(dict(counts=counts, facts=facts, locations=locations)))
        # Store only every ~1024th raw offset. Never split a coordinate,
        # so TU ordering within a coordinate stays identical to the raw page.
        db.execute("CREATE TABLE IF NOT EXISTS uc_seek(pos INTEGER PRIMARY KEY,file TEXT,line INT,col INT)")
        db.execute("DELETE FROM uc_seek")
        position = checkpoint = 0
        anchors = []
        for file, line, col, hits in db.execute("SELECT file,line,col,hits FROM uc_locations ORDER BY file,line,col"):
            if position >= checkpoint:
                anchors.append((position, file, line, col))
                checkpoint = position + 1024
            position += hits
        db.executemany("INSERT INTO uc_seek VALUES(?,?,?,?)", anchors)
        db.execute("DELETE FROM new_categories")
        db.execute("DELETE FROM changed_calls")
        self.meta_set("call_reports", "1")

    def begin(self) -> None:
        self.con.execute("BEGIN")

    def commit(self) -> None:
        self.flush_references()
        if self.meta_get("call_reports"):
            self.refresh_call_reports()
        self.con.commit()

    def rollback(self) -> None:
        self._path_spellings = None
        self._callables.clear()
        self._variants.clear()
        self._pending_refs.clear()
        self._pending_ref_targets.clear()
        self._pending_removed_ref_units.clear()
        self._ref_unit_ids.clear()
        self._text_id_cache = None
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

    def _text_id(self, value: Any) -> int:
        """Intern a text value into text_ids (write-side only)."""
        cache = self._text_id_cache
        if cache is None:
            cache = {str(row["value"]): int(row["id"])
                     for row in self.con.execute("SELECT id,value FROM text_ids")}
            self._text_id_cache = cache
        key = "" if value is None else str(value)
        found = cache.get(key)
        if found is not None:
            return found
        cur = self.con.execute("INSERT INTO text_ids(value) VALUES(?)", (key,))
        found = int(cur.lastrowid)
        cache[key] = found
        return found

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
        self.insert_edges([rec])

    def insert_edges(self, records: Iterable[dict[str, Any]]) -> None:
        self._require_write()
        with self._lock:
            rows = [
                (
                    self._text_id(rec["src"]),
                    self._text_id(rec["dst"]),
                    self._text_id(rec["kind"]),
                    self._text_id(rec.get("file", "")),
                    _clamp_int(rec.get("line")),
                    _clamp_int(rec.get("col")),
                    float(rec.get("confidence", 1.0)),
                    self._text_id(rec.get("tu", "")),
                )
                for rec in records
            ]
            self.con.executemany(
                "INSERT OR IGNORE INTO edges_by_id"
                "(src_id,dst_id,kind_id,file_id,line,col,confidence,tu_id) "
                "VALUES(?,?,?,?,?,?,?,?)",
                rows,
            )

    def insert_include(self, rec: dict[str, Any]) -> None:
        self.insert_includes([rec])

    def insert_includes(self, records: Iterable[dict[str, Any]]) -> None:
        self._require_write()
        with self._lock:
            self.con.executemany(
                "INSERT OR IGNORE INTO includes_by_id(src_id,dst_id,line,tu_id) VALUES(?,?,?,?)",
                ((
                    self._text_id(rec["src_file"]),
                    self._text_id(rec["dst_file"]),
                    _clamp_int(rec.get("line")),
                    self._text_id(rec.get("tu", "")),
                ) for rec in records),
            )

    def insert_unresolved(self, rec: dict[str, Any]) -> None:
        self.insert_unresolved_calls([rec])

    @staticmethod
    def _call_row(rec):
        return (rec["src"], rec.get("ref_name", ""), rec.get("file", ""),
                _clamp_int(rec.get("line")), rec.get("tu", ""), rec.get("category", "unknown"),
                rec.get("declaration", ""), rec.get("col", 0), json.dumps(rec.get("roots") or []),
                rec.get("reason", ""), json.dumps(rec.get("details") or {}, separators=(",", ":")))

    def _call_id_row(self, row):
        return (
            self._text_id(row[0]), self._text_id(row[1]), self._text_id(row[2]),
            _clamp_int(row[3]), self._text_id(row[4]), self._text_id(row[5]),
            self._text_id(row[6]), _clamp_int(row[7]), row[8], row[9], row[10],
        )

    def insert_unresolved_calls(self, records: Iterable[dict[str, Any]], *, replace_tu=None) -> None:
        self._require_write()
        columns = "src,ref_name,file,line,tu,category,declaration,col,roots,reason,details"
        with self._lock:
            rows = (self._call_row(rec) for rec in records)
            if replace_tu is not None:
                # Keep unchanged header evidence in place. Compare full rows
                # with multiplicity, not hashes or just the number of sites.
                from collections import defaultdict
                old, new = defaultdict(list), defaultdict(list)
                for row in self.con.execute(f"SELECT {columns} FROM unresolved_calls WHERE tu=? ORDER BY rowid",
                                            (replace_tu,)):
                    old[row[2]].append(tuple(row))
                for row in rows:
                    new[row[2]].append(row)
                changed = {f for f in old.keys() | new.keys() if old.get(f) != new.get(f)}
                if not changed:
                    return
                self.con.executemany("INSERT OR IGNORE INTO changed_calls VALUES(?)", ((f,) for f in changed))
                self.con.execute("CREATE TEMP TABLE IF NOT EXISTS replace_files(file TEXT PRIMARY KEY)")
                self.con.execute("DELETE FROM replace_files")
                self.con.executemany("INSERT INTO replace_files VALUES(?)", ((f,) for f in changed))
                self.con.execute(
                    "DELETE FROM unresolved_calls_by_id WHERE tu_id=? AND file_id IN "
                    "(SELECT id FROM text_ids WHERE value IN (SELECT file FROM replace_files))",
                    (self._text_id(replace_tu),))
                rows = (row for file, group in new.items() if file in changed for row in group)
            if self.meta_get("call_reports"):
                rows = list(rows)
                self.con.executemany("INSERT OR IGNORE INTO new_categories VALUES(?)", {(r[5],) for r in rows})
                self.con.executemany("INSERT OR IGNORE INTO changed_calls VALUES(?)", {(r[2],) for r in rows})
            self.con.executemany(
                "INSERT INTO unresolved_calls_by_id"
                "(src_id,ref_name_id,file_id,line,tu_id,category_id,declaration_id,col,roots,reason,details) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (self._call_id_row(r) for r in rows),
            )

    def record_unit(self, tu: str, state: str, errors: list[str], diagnostics=()) -> None:
        # A failed parse updates diagnostics only, retaining the previous graph.
        self.con.execute(
            "INSERT INTO translation_units(path,state,diagnostics) VALUES(?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET state=excluded.state, diagnostics=excluded.diagnostics",
            (tu, state, json.dumps(errors)),
        )

        self.con.execute("DELETE FROM diagnostics WHERE tu=?", (tu,))
        records = []
        for raw in diagnostics:
            record = tuple(raw)
            if len(record) < 6:
                record += ("",) * (6 - len(record))
            origin = record[6] if len(record) > 6 and record[6] in ("project", "toolchain") else "project"
            records.append(record[:6] + (origin,))
        if not any(d[0] in ("error", "fatal") and d[6] == "project" for d in records):
            records.extend(("error", tu, 0, 0, message, "", "project") for message in errors)
        self.con.executemany(
            "INSERT INTO diagnostics(tu,severity,file,line,col,message,extras,origin) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ((tu, *record) for record in records),
        )

    @staticmethod
    def _pack_bits(ids: Iterable[int]) -> bytes:
        values = [int(x) for x in ids]
        if not values:
            return b""
        buf = bytearray((max(values) >> 3) + 1)
        for x in values:
            buf[x >> 3] |= 1 << (x & 7)
        return bytes(buf)

    @staticmethod
    def _unpack_bits(blob):
        for i, byte in enumerate(blob or b""):
            while byte:
                low = byte & -byte
                yield (i << 3) + (low.bit_length() - 1)
                byte ^= low

    def add_unit_nodes(self, tu: str, nodes: list[dict[str, Any]]) -> None:
        unit = self.con.execute(
            "SELECT id FROM translation_units WHERE path=?", (tu,)
        ).fetchone()[0]
        owners: list[int] = []
        owner_seen: set[int] = set()
        if len(self._variants) > 50000:
            self._variants.clear()
        for node in nodes:
            nid = node["id"]
            cached = self._variants.get(nid)
            # Header declarations recur across TUs. Macro-dependent variants
            # can share a USR, so compare the complete record before reuse.
            if cached and cached[0] == node:
                variant = cached[1]
            else:
                key = (nid, json.dumps(node, sort_keys=True, separators=(",", ":")))
                cur = self.con.execute(
                    "INSERT OR IGNORE INTO node_variants(node_id,payload) VALUES(?,?)", key
                )
                variant = cur.lastrowid if cur.rowcount else self.con.execute(
                    "SELECT id FROM node_variants WHERE node_id=? AND payload=?", key
                ).fetchone()[0]
                self._variants[nid] = (node, variant)
                self.con.execute("INSERT OR IGNORE INTO changed_nodes VALUES(?)", (nid,))
            if variant not in owner_seen:
                owner_seen.add(variant)
                owners.append(variant)
        if owners:
            us = str(unit)
            self.con.executemany(
                "UPDATE node_variants SET owners = "
                "CASE WHEN owners='' THEN ? ELSE owners || ',' || ? END "
                "WHERE id=? AND instr(','||owners||',', ','||?||',')=0",
                ((us, us, variant, us) for variant in owners),
            )
        self.con.execute(
            "UPDATE translation_units SET node_bits=? WHERE id=?",
            (self._pack_bits(owners), int(unit)),
        )

    def delete_tu(self, tu: str, *, keep_calls=False) -> None:
        self._require_write()
        with self._lock:
            tu_key = self._text_id(tu)
            unit = self.con.execute(
                "SELECT id,node_bits,flow_bits FROM translation_units WHERE path=?", (tu,)).fetchone()
            if unit is not None:
                # Reference ownership uses the dense translation_units.id.
                unit_id = int(unit[0])
                us = str(unit_id)
                self._pending_removed_ref_units.add(unit_id)
                # node_bits/flow_bits are reverse maps packed per TU. Only touch
                # the rows owned by this unit instead of scanning both owner tables.
                vids = list(self._unpack_bits(unit["node_bits"]))
                changed_nodes: set[str] = set()
                for start in range(0, len(vids), 400):
                    part = vids[start:start + 400]
                    marks = ",".join("?" for _ in part)
                    rows = self.con.execute(
                        f"SELECT id,node_id,owners FROM node_variants WHERE id IN ({marks})",
                        part).fetchall()
                    updates = []
                    for row in rows:
                        changed_nodes.add(row["node_id"])
                        kept = [x for x in str(row["owners"] or "").split(",") if x and x != us]
                        updates.append((",".join(kept), int(row["id"])))
                    if updates:
                        self.con.executemany(
                            "UPDATE node_variants SET owners=? WHERE id=?", updates)
                if changed_nodes:
                    self.con.executemany(
                        "INSERT OR IGNORE INTO changed_nodes VALUES(?)",
                        ((node_id,) for node_id in changed_nodes))
                fids = list(self._unpack_bits(unit["flow_bits"]))
                for start in range(0, len(fids), 400):
                    part = fids[start:start + 400]
                    marks = ",".join("?" for _ in part)
                    rows = self.con.execute(
                        f"SELECT id,owners FROM callable_flows_by_id WHERE id IN ({marks})",
                        part).fetchall()
                    updates = []
                    for row in rows:
                        kept = [x for x in str(row["owners"] or "").split(",") if x and x != us]
                        updates.append((",".join(kept), int(row["id"])))
                    if updates:
                        self.con.executemany(
                            "UPDATE callable_flows_by_id SET owners=? WHERE id=?", updates)
            self._ref_unit_ids.pop(tu, None)
            self.con.execute("DELETE FROM edges_by_id WHERE tu_id=?", (tu_key,))
            self.con.execute("DELETE FROM includes_by_id WHERE tu_id=?", (tu_key,))
            if not keep_calls:
                if self.meta_get("call_reports"):
                    self.con.execute("INSERT OR IGNORE INTO changed_calls SELECT file FROM unresolved_calls WHERE tu=?", (tu,))
                self.con.execute("DELETE FROM unresolved_calls_by_id WHERE tu_id=?", (tu_key,))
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
        self._path_spellings = None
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

    def add_callables(self, tu, flows):
        if not flows:
            return
        unit = self.con.execute(
            "SELECT id FROM translation_units WHERE path=?", (tu,)).fetchone()[0]
        us = str(unit)
        fids: list[int] = []
        seen_fids: set[int] = set()
        for flow in flows:
            key = (
                self._text_id(flow["dst"]), self._text_id(flow["src"]),
                self._text_id(flow["kind"]), self._text_id(flow["file"]),
                int(flow["line"]), int(flow["col"]),
                self._text_id(flow["src_name"]), self._text_id(flow["dst_name"]),
                float(flow["confidence"]),
            )
            fid = self._callables.get(key)
            if fid is None:
                cur = self.con.execute(
                    "INSERT OR IGNORE INTO callable_flows_by_id"
                    "(dst_id,src_id,kind_id,file_id,line,col,src_name_id,dst_name_id,confidence) "
                    "VALUES(?,?,?,?,?,?,?,?,?)", key)
                fid = cur.lastrowid if cur.rowcount else self.con.execute(
                    "SELECT id FROM callable_flows_by_id WHERE "
                    "(dst_id,src_id,kind_id,file_id,line,col,src_name_id,dst_name_id,confidence)"
                    "=(?,?,?,?,?,?,?,?,?)", key
                ).fetchone()[0]
                if len(self._callables) >= 65536:
                    self._callables.clear()
                self._callables[key] = fid
            if fid not in seen_fids:
                seen_fids.add(fid)
                fids.append(fid)
        if fids:
            self.con.executemany(
                "UPDATE callable_flows_by_id SET owners = "
                "CASE WHEN owners='' THEN ? ELSE owners || ',' || ? END "
                "WHERE id=? AND instr(','||owners||',', ','||?||',')=0",
                ((us, us, fid, us) for fid in fids),
            )
        self.con.execute(
            "UPDATE translation_units SET flow_bits=? WHERE id=?",
            (self._pack_bits(fids), int(unit)),
        )

    def callable_sources(self, var, limit):
        if not self._has_table("callable_flows_by_id"):
            return []
        return [dict(r) for r in self._rows(
            "SELECT * FROM callable_flows WHERE dst=? GROUP BY src,kind,file,line,col "
            "ORDER BY file,line,col,kind,src LIMIT ?", (var, limit))]

    def _has_table(self, table: str) -> bool:
        row = self.con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        return row is not None

    def insert_references(self, ref_targets, refs) -> None:
        """Aggregate reference sites; one physical row per site, not per TU."""
        self._require_write()
        for t, v in (ref_targets or {}).items():
            key = str(t)
            if key not in self._pending_ref_targets:
                self._pending_ref_targets[key] = (
                    key, v.get("name", ""), v.get("qualified", ""), v.get("kind", ""))
        if not refs:
            return
        pending = self._pending_refs
        for r in refs:
            target = r.get("target")
            if not target:
                continue
            tu = r.get("tu") or ""
            # Keep the dense small translation_units.id as the bit position;
            # text_ids ids go up to hundreds of thousands and a 1<<id mask
            # per site would cost gigabytes.
            uid = self._ref_unit_ids.get(tu)
            if uid is None:
                row = self.con.execute(
                    "SELECT id FROM translation_units WHERE path=?", (tu,)).fetchone()
                if row is None:
                    continue
                uid = int(row[0])
                self._ref_unit_ids[tu] = uid
            site = (str(target), str(r.get("file") or ""),
                    _clamp_int(r.get("line")), _clamp_int(r.get("col")))
            pending[site] = pending.get(site, 0) | (1 << uid)

    @staticmethod
    def _owners_from_mask(mask: int) -> str:
        out = []
        while mask:
            bit = mask & -mask
            out.append(str(bit.bit_length() - 1))
            mask ^= bit
        return ",".join(out)

    def flush_references(self) -> None:
        """Write aggregated sites and remove old TU owners in one batch.

        Called after the per-TU write loop and before gc/stats/commit. Pending
        data stays in memory only for this index transaction.
        """
        self._require_write()
        if not (self._pending_refs or self._pending_ref_targets
                or self._pending_removed_ref_units):
            return
        with self._lock:
            removed = self._pending_removed_ref_units
            if removed:
                updates = []
                deletes = []
                for row in self.con.execute(
                        "SELECT target_id,file_id,line,col,owners FROM symbol_refs").fetchall():
                    owners = row[4]
                    if not owners:
                        continue
                    ids = [int(x) for x in owners.split(",") if x]
                    kept = [str(x) for x in ids if x not in removed]
                    if len(kept) == len(ids):
                        continue
                    key = (row[0], row[1], row[2], row[3])
                    if kept:
                        updates.append((",".join(kept), *key))
                    else:
                        deletes.append(key)
                if updates:
                    self.con.executemany(
                        "UPDATE symbol_refs SET owners=? WHERE target_id=? AND file_id=? AND line=? AND col=?",
                        updates)
                if deletes:
                    self.con.executemany(
                        "DELETE FROM symbol_refs WHERE target_id=? AND file_id=? AND line=? AND col=?",
                        deletes)
            if self._pending_ref_targets:
                self.con.executemany(
                    "INSERT OR IGNORE INTO ref_targets(id,name,qualified,kind) VALUES(?,?,?,?)",
                    ((self._text_id(t[0]), t[1], t[2], t[3])
                     for t in self._pending_ref_targets.values()))
            if self._pending_refs:
                records = []
                for (target, file, line, col), mask in self._pending_refs.items():
                    records.append((self._text_id(target), self._text_id(file),
                                    line, col, self._owners_from_mask(mask)))
                # Pending TUs had their old owner ids removed above. Appending
                # their new owner list keeps references from other TUs intact.
                self.con.executemany(
                    "INSERT INTO symbol_refs(target_id,file_id,line,col,owners) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(target_id,file_id,line,col) DO UPDATE SET owners = "
                    "CASE WHEN symbol_refs.owners = '' THEN excluded.owners "
                    "ELSE symbol_refs.owners || ',' || excluded.owners END",
                    records)
            self._pending_refs.clear()
            self._pending_ref_targets.clear()
            self._pending_removed_ref_units.clear()
            self._ref_unit_ids.clear()

    def find_ref_targets(self, text: str, limit: int = 20) -> list[dict[str, Any]]:
        """Find indexed reference targets (including locals) by name or qualified name."""
        raw = (text or "").strip().strip('"').strip("'")
        if not raw:
            return []
        if raw.startswith("id:"):
            raw = raw[3:]
            hit = self.con.execute("SELECT id FROM text_ids WHERE value=?", (raw,)).fetchone()
            if hit is None:
                return []
            return [dict(r) for r in self._rows(
                "SELECT k.value AS id, t.name, t.qualified, t.kind, "
                "(SELECT count(*) FROM symbol_refs r WHERE r.target_id=t.id) AS refs, "
                "t.id AS target_id FROM ref_targets t JOIN text_ids k ON k.id=t.id "
                "WHERE t.id=?", (int(hit[0]),))]
        name = raw.split("::")[-1]
        return [dict(r) for r in self._rows(
            "SELECT k.value AS id, t.name, t.qualified, t.kind, "
            "(SELECT count(*) FROM symbol_refs r WHERE r.target_id=t.id) AS refs, "
            "t.id AS target_id FROM ref_targets t JOIN text_ids k ON k.id=t.id "
            "WHERE t.name=? OR t.qualified=? OR t.qualified LIKE ? "
            "ORDER BY (t.qualified=?) DESC, refs DESC, t.qualified, k.value LIMIT ?",
            (name, raw, "%::" + raw, raw, int(limit)))]

    def symbol_refs_count(self, targets) -> int:
        ids = list(dict.fromkeys(str(t) for t in targets if t))
        if not ids:
            return 0
        ph = ",".join("?" for _ in ids)
        row = self.con.execute(
            f"SELECT count(*) FROM symbol_refs r JOIN text_ids k ON k.id=r.target_id "
            f"WHERE k.value IN ({ph})", ids).fetchone()
        return int(row[0] if row else 0)

    def symbol_refs_for(self, targets, limit: int = 50, cursor: int = 0) -> list[dict[str, Any]]:
        """Return deduplicated reference sites (owners lists are TU id numbers)."""
        ids = list(dict.fromkeys(str(t) for t in targets if t))
        if not ids:
            return []
        ph = ",".join("?" for _ in ids)
        sql = (f"SELECT k.value AS target,f.value AS file,r.line,r.col,r.owners "
               "FROM symbol_refs r JOIN text_ids k ON k.id=r.target_id "
               "JOIN text_ids f ON f.id=r.file_id "
               f"WHERE k.value IN ({ph}) ORDER BY k.value,f.value,r.line,r.col "
               "LIMIT ? OFFSET ?")
        return [dict(r) for r in self._rows(sql, [*ids, int(limit), int(cursor)])]

    def delete_file(self, path: str) -> None:
        self._path_spellings = None
        self._require_write()
        with self._lock:
            self.con.execute("DELETE FROM files WHERE path=?", (os.path.normpath(path),))

    def reset_legacy_graph(self) -> None:
        self._path_spellings = None
        # Legacy node_tu omitted shared declarations and cannot be backfilled.
        for table in ("edges_by_id", "includes_by_id", "callable_flows_by_id", "unresolved_calls_by_id",
                      "symbol_refs", "ref_targets", "translation_units", "node_variants",
                      "nodes", "files", "text_ids"):
            self.con.execute(f"DELETE FROM {table}")
        self._text_id_cache = None
        self.con.execute("DROP TABLE IF EXISTS node_tu")

    def gc(self) -> None:
        self._require_write()
        self.flush_references()
        self._callables.clear()
        self._variants.clear()
        with self._lock:
            self.con.execute("DELETE FROM callable_flows_by_id WHERE owners=''")
            self.con.execute(
                "DELETE FROM ref_targets WHERE NOT EXISTS "
                "(SELECT 1 FROM symbol_refs r WHERE r.target_id=ref_targets.id)"
            )
            # Recompute affected USRs from their surviving declarations and
            # definitions in the same order as a fresh, path-sorted index.
            self.con.execute(
                "DELETE FROM node_variants WHERE node_id IN (SELECT id FROM changed_nodes) "
                "AND owners=''"
            )
            self.con.execute("DELETE FROM nodes WHERE id IN (SELECT id FROM changed_nodes)")
            # Only competing variants of the same symbol need TU ordering.
            # Most header records have one variant with hundreds of owners.
            changed_variants = self.con.execute(
                "SELECT id,node_id,payload,owners FROM node_variants "
                "WHERE node_id IN (SELECT id FROM changed_nodes)").fetchall()
            if changed_variants:
                unit_paths = {int(pr[0]): pr[1] for pr in self.con.execute(
                    "SELECT id,path FROM translation_units")}
                grouped: dict[str, list[sqlite3.Row]] = {}
                for row in changed_variants:
                    grouped.setdefault(row["node_id"], []).append(row)
                for node_id in sorted(grouped):
                    group = grouped[node_id]
                    if len(group) > 1:
                        def owner_key(row):
                            owners = [x for x in str(row["owners"] or "").split(",") if x]
                            max_path = max((unit_paths.get(int(x), "") for x in owners),
                                           default="")
                            return (max_path, int(row["id"]))
                        group.sort(key=owner_key)
                    for row in group:
                        self.upsert_node(json.loads(row["payload"]))
            self.con.execute("DELETE FROM changed_nodes")
            stale_ids = "SELECT text_ids.id FROM nodes JOIN text_ids ON text_ids.value=nodes.id"
            self.con.execute(
                "DELETE FROM edges_by_id WHERE src_id NOT IN (" + stale_ids + ") "
                "OR dst_id NOT IN (" + stale_ids + ")"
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

    def node_variants(self, node_id: str) -> list[dict[str, Any]]:
        """All declaration/definition records merged into one node, de-duplicated."""
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, int, int, int]] = set()
        for row in self._rows("SELECT payload FROM node_variants WHERE node_id=?", (node_id,)):
            try:
                rec = json.loads(row["payload"])
            except Exception:
                continue
            if not isinstance(rec, dict):
                continue
            key = (str(rec.get("file") or ""), int(rec.get("line") or 0),
                   int(rec.get("col") or 0), int(rec.get("is_def") or 0))
            if key in seen:
                continue
            seen.add(key)
            out.append(rec)
        out.sort(key=lambda rec: (not rec.get("is_def"), str(rec.get("file") or ""),
                                  int(rec.get("line") or 0), int(rec.get("col") or 0)))
        return out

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
        # C tag names and typedefs occupy separate namespaces.
        selector = re.fullmatch(r"(struct|union|enum|class|typedef)\s+(.+)", raw)
        if selector:
            kind, qualified = selector.groups()
            qualified = qualified.strip().lstrip(":")
            return [dict(row) for row in self._rows(
                "SELECT * FROM nodes WHERE kind=? AND (qualified=? OR name=?) "
                "ORDER BY (qualified=?) DESC,is_def DESC,file,line,id LIMIT ?",
                (kind, qualified, qualified, qualified, limit),
            )]
        if raw.startswith("id:"):
            node = self.get_node(raw[3:])
            return [node] if node else []
        raw = raw.lstrip(":")
        # Search exact names before FTS. A supplied signature is a constraint,
        # never a hint to discard when there is no matching overload.
        opening = raw.find("(", raw.find("operator()") + len("operator()") if "operator()" in raw else 0)
        key = raw[:opening].strip() if opening >= 0 else raw
        field = "qualified" if "::" in key else "name"
        exact = self._rows(f"SELECT * FROM nodes WHERE {field}=? ORDER BY is_def DESC,file,line,id", (key,))
        if opening >= 0:
            wanted = re.sub(r"\s+", "", raw[opening:])
            return [dict(r) for r in exact if (r["sig"] or "").startswith(r["name"])
                    and re.sub(r"\s+", "", r["sig"][len(r["name"]):]) == wanted][:limit]
        if exact:
            return [dict(r) for r in exact[:limit]]
        parts = raw.split("::")
        name = parts[-1] or raw
        candidates: list[dict[str, Any]] = []
        seen: set[str] = set()
        hits = self.search(name, max(50, limit * 5))
        if raw != name:
            hits.extend(self.search(raw, max(30, limit * 3)))
        for row in hits:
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
        relation: str = "default",
        limit: int = 0,
    ) -> list[dict[str, Any]]:
        ids = list(dict.fromkeys(ids))
        if not ids:
            return []
        ph = ",".join("?" for _ in ids)
        kh = ",".join("?" for _ in kinds)
        id_rows = self._rows(
            f"SELECT value,id FROM text_ids WHERE value IN ({ph})", ids)
        id_by_value = {r[0]: int(r[1]) for r in id_rows}
        numeric_ids = [id_by_value[i] for i in ids if i in id_by_value]
        kind_rows = self._rows(
            f"SELECT value,id FROM text_ids WHERE value IN ({kh})", kinds)
        kind_by_value = {r[0]: int(r[1]) for r in kind_rows}
        numeric_kinds = [kind_by_value[k] for k in kinds if k in kind_by_value]
        if not numeric_ids or not numeric_kinds:
            return []
        iph = ",".join("?" for _ in numeric_ids)
        kph = ",".join("?" for _ in numeric_kinds)
        other, via = (("src_id", "dst_id") if direction == "reverse"
                      else ("dst_id", "src_id"))
        where = f"e.{via} IN ({iph}) AND e.kind_id IN ({kph})"
        params: list[Any] = [*numeric_ids, *numeric_kinds]
        if relation in ("virtual", "direct"):
            where += (" AND EXISTS (SELECT 1 FROM nodes t JOIN text_ids td ON td.value=t.id "
                      "WHERE td.id=e.dst_id AND t.is_virtual=?)")
            params.append(int(relation == "virtual"))
        sql = (
            "WITH sites AS ("
            f" SELECT {other} AS neighbor_id,{via} AS via_id,e.file_id,e.line,e.col,"
            " e.kind_id,MAX(e.confidence) AS confidence"
            " FROM edges_by_id e"
            f" WHERE {where}"
            f" GROUP BY e.file_id,e.line,e.col,{other},e.kind_id,{via}"
            ") SELECT n.value AS neighbor,v.value AS via,f.value AS site_file,"
            " s.line AS site_line,s.col AS site_col,s.confidence AS confidence,"
            " k.value AS edge_kind"
            " FROM sites s JOIN text_ids n ON n.id=s.neighbor_id"
            " JOIN text_ids v ON v.id=s.via_id JOIN text_ids f ON f.id=s.file_id"
            " JOIN text_ids k ON k.id=s.kind_id"
            " ORDER BY site_file,site_line,site_col,neighbor,edge_kind,via"
        )
        if limit > 0:
            sql += " LIMIT ?"
            params.append(limit)
        rows = self._rows(sql, params)
        nodes = {n["id"]: n for n in self.get_nodes(
            list(dict.fromkeys(r["neighbor"] for r in rows)))}
        out: list[dict[str, Any]] = []
        targets = {n["id"]: n for n in self.get_nodes(ids)} if direction == "reverse" else {}
        for r in rows:
            node = nodes.get(r["neighbor"])
            if node is None:
                continue
            out.append(
                {
                    "node": node,
                    "via": r["via"],
                    "virtual": bool(targets.get(r["via"], node).get("is_virtual")),
                    "edge_kind": r["edge_kind"],
                    "site_file": r["site_file"],
                    "site_line": int(r["site_line"] or 0),
                    "site_col": int(r["site_col"] or 0),
                    "confidence": float(r["confidence"]),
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
        relation: str = "default",
    ) -> list[list[dict[str, Any]]]:
        start = list(dict.fromkeys(ids))
        visited = set(start)
        frontier = start
        levels: list[list[dict[str, Any]]] = []
        for level in range(1, max(1, depth) + 1):
            if not frontier or len(visited) >= max_nodes:
                break
            original = set(frontier)
            if direction == "reverse" and relation in ("default", "all", "virtual"):
                frontier = self.caller_targets(frontier)
            found = self.neighbors(frontier, direction=direction, kinds=kinds, relation=relation)
            nxt: list[str] = []
            level_rows: list[dict[str, Any]] = []
            relations = set()
            for item in found:
                nid = item["node"]["id"]
                if nid in visited:
                    if relation != "all" or nid not in nxt or (nid, item["edge_kind"]) in relations:
                        continue
                else:
                    visited.add(nid)
                    nxt.append(nid)
                relations.add((nid, item["edge_kind"]))
                item["family_match"] = item["via"] not in original
                item["depth"] = level
                level_rows.append(item)
            levels.append(level_rows)
            frontier = nxt
        return levels

    def _method_family_members(self, node: dict[str, Any]) -> list[str]:
        """Methods reachable through the explicit class hierarchy.

        Legacy indexes before extraction v12 recovered overrides from `inherits` edges plus the method name.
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
            for other in self.get_nodes(related):
                oq = other.get("qualified") or ""
                if not oq:
                    continue
                rows = self._rows(
                    "SELECT id FROM nodes WHERE kind IN ('method','destructor') "
                    "AND is_virtual=1 AND name=? AND (qualified=? OR qualified LIKE ?)",
                    (name, f"{oq}::{name}", f"{oq}<%>::{name}"),
                )
                members.extend(r[0] for r in rows)
        return members

    def caller_targets(self, ids: list[str]) -> list[str]:
        """Expand virtual call targets without family lookups for ordinary functions."""
        marks = ",".join("?" for _ in ids)
        virtual = [r[0] for r in self._rows(
            f"SELECT id FROM nodes WHERE id IN ({marks}) AND is_virtual=1", ids)]
        if not virtual:
            return ids
        return list(dict.fromkeys([*ids, *self.family(virtual)]))

    def family(self, ids: Iterable[str]) -> list[str]:
        """The method itself, its base methods, and all derived overrides."""
        start = list(dict.fromkeys(ids))
        legacy = int(self.meta_get("extraction_version") or 0) < 12
        visited = set(start)
        frontier = start
        while frontier:
            nxt: list[str] = []
            for nid in frontier:
                candidates: list[str] = []
                if legacy:
                    node = self.get_node(nid)
                    if node is not None:
                        candidates.extend(self._method_family_members(node))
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
        return sorted(visited)

    def _outgoing(self, frontier, kinds, cache):
        """Fetch just path evidence, once per frontier batch, preserving seed order."""
        missing = [v for v in frontier if v not in cache]
        for start in range(0, len(missing), 500):
            batch = missing[start:start + 500]
            marks = ",".join("?" for _ in batch)
            kinds_marks = ",".join("?" for _ in kinds)
            id_rows = self._rows(
                f"SELECT value,id FROM text_ids WHERE value IN ({marks})", batch)
            numeric = [int(r[1]) for r in id_rows]
            for key in batch:
                cache[key] = []
            if not numeric:
                continue
            nmarks = ",".join("?" for _ in numeric)
            sql = (
                "SELECT DISTINCT s.value AS src,d.value AS dst,f.value AS file,"
                "e.line,e.confidence,k.value AS kind,e.col "
                "FROM edges_by_id e "
                "JOIN text_ids s ON s.id=e.src_id "
                "JOIN text_ids d ON d.id=e.dst_id "
                "JOIN text_ids f ON f.id=e.file_id "
                "JOIN text_ids k ON k.id=e.kind_id "
                f"WHERE e.src_id IN ({nmarks}) AND e.kind_id IN "
                f"(SELECT id FROM text_ids WHERE value IN ({kinds_marks})) "
                "ORDER BY file,e.line,e.col,dst,kind,e.confidence DESC"
            )
            rows = self._rows(sql, [*numeric, *kinds])
            for src, dst, file, line, confidence, kind, _ in rows:
                cache[src].append((dst, (file, line, confidence, kind)))
        for src in frontier:
            for dst, site in cache[src]:
                yield src, dst, site

    def shortest_paths(
        self,
        src_ids: Iterable[str],
        dst_ids: Iterable[str],
        max_depth: int = 8,
        max_paths: int = 3,
        kinds: tuple[str, ...] = ("calls",),
        *, adjacency=None,
    ) -> list[list[dict[str, Any]]]:
        sources = list(dict.fromkeys(src_ids))
        targets = set(dst_ids)
        if not sources or not targets:
            return []
        dist: dict[str, int] = {s: 0 for s in sources}
        preds: dict[str, dict[str, tuple[str, int, float, str]]] = {}
        frontier = list(sources)
        reached_depth: int | None = None
        for level in range(1, max_depth + 1):
            if not frontier:
                break
            nxt: list[str] = []
            cache = {} if adjacency is None else adjacency
            for nid, other, site in self._outgoing(frontier, kinds, cache):
                if other not in dist:
                    dist[other] = level
                    nxt.append(other)
                if dist[other] == level:
                    # A shortest path is a sequence of symbols. Keep one
                    # representative site per predecessor, preferring calls.
                    parents = preds.setdefault(other, {})
                    if nid not in parents or (parents[nid][-1] == "registers" and site[-1] == "calls"):
                        parents[nid] = site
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
                key = (node, *(step["to"] for step in full))
                if key not in seen_paths:
                    seen_paths.add(key)
                    paths.append(full)
                return
            for prev, (site_file, site_line, confidence, edge_kind) in preds.get(node, {}).items():
                if len(paths) >= max_paths:
                    break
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

        for target in sorted(targets, key=lambda t: (dist.get(t, 10**9), t)):
            if target in dist:
                build(target, [], 0)
            if len(paths) >= max_paths:
                break
        return paths

    def indexed_path(self, path: str) -> str:
        """Use stored spelling for lookups on case-insensitive platforms."""
        path = os.path.normpath(path)
        if os.path.normcase("A") == "A":
            return path
        if self._path_spellings is None:
            self._path_spellings = {
                os.path.normcase(os.path.normpath(r[0])): r[0]
                for r in self.con.execute("SELECT path FROM files")
            }
        return self._path_spellings.get(os.path.normcase(path), path)

    def tus_including(self, header: str) -> list[str]:
        header = self.indexed_path(header)
        # libclang reports nested includes with the original owning TU.
        # Following edges from another TU would mix distinct macro configurations.
        return [r[0] for r in self._rows(
            "SELECT DISTINCT tu FROM includes WHERE dst_file=? ORDER BY tu", (header,)
        )]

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
            "SELECT * FROM unresolved_calls"
            + where
            + " ORDER BY file, line, ref_name"
        )
        if limit and int(limit) > 0:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [dict(r) for r in self._rows(sql, params)]

    def stats(self) -> dict[str, Any]:
        if self.readonly:
            snapshot = self.meta_get("graph_stats")
            if snapshot:
                return json.loads(snapshot)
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
            out["errors"] = summarize_diagnostics(
                (path, json.loads(errors))
                for path, errors in self.con.execute(
                    "SELECT path,diagnostics FROM translation_units WHERE state!='success' "
                    "ORDER BY state,path"
                )
            )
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
        source, weight = ("uc_facts", "sum(hits)") if self.meta_get("call_reports") == "1" else (
            "unresolved_calls", "count(*)")
        out["unresolved"] = self.con.execute(f"SELECT {weight} FROM {source}").fetchone()[0] or 0
        if self._has_column("unresolved_calls", "reason"):
            out["call_reasons"] = dict(self.con.execute(
                f"SELECT reason,{weight} FROM {source} WHERE reason!='' GROUP BY reason"
            ))
        if self._has_column("unresolved_calls", "category"):
            out["call_categories"] = dict(self.con.execute(
                f"SELECT category,{weight} FROM {source} GROUP BY category ORDER BY category"
            ))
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
        if self._has_table("symbol_refs"):
            out["symbol_refs"] = self.con.execute(
                "SELECT COUNT(*) FROM symbol_refs"
            ).fetchone()[0]
        else:
            out["symbol_refs"] = 0
        for key in ("indexed_at", "libclang", "project", "extraction_version", "source_encoding", "mode"):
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

    def affected_files(self, changed: list[str]) -> dict[str, Any]:
        from collections import defaultdict

        changed = {self.indexed_path(os.path.abspath(p)) for p in changed}
        tus = {r[0] for r in self._rows("SELECT path FROM translation_units") if r[0] in changed}
        # A frontier maps each destination to the TUs that reached it.
        frontier = dict.fromkeys(sorted(changed))
        links = {}
        dependents = set()
        while frontier:
            following = defaultdict(set)
            paths = list(frontier)
            for start in range(0, len(paths), 400):
                batch = paths[start:start + 400]
                marks = ",".join("?" for _ in batch)
                for src, dst, line, tu in self._rows(
                    f"SELECT src_file,dst_file,line,tu FROM includes WHERE dst_file IN ({marks}) "
                    "ORDER BY dst_file,src_file,line,tu", batch
                ):
                    if frontier[dst] is not None and tu not in frontier[dst]:
                        continue
                    tus.add(tu)
                    if src in changed or (tu, src) in links:
                        continue
                    links[tu, src] = (dst, line)
                    dependents.add(src)
                    if src != tu:
                        following[src].add(tu)
            frontier = following
        tests = sorted(p for p in dependents | tus if is_test_path(p))
        paths = {}
        for tu in sorted(tus):
            path = []
            src = tu
            while (tu, src) in links:
                dst, line = links[tu, src]
                path.append((src, line, dst))
                src = dst
            paths[tu] = path
        return {"files": sorted(dependents), "tus": sorted(tus), "tests": tests, "paths": paths}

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
