from __future__ import annotations

import hashlib
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from typing import Any

from . import extract
from .compdb import CompileEntry, find_compile_db, load_compile_db, select_entries
from .extra_sources import normalize_source_sets, source_set_roots, synthesize_entries
from .config import (
    EXTRACTION_VERSION,
    app_dir,
    default_db_path,
    ensure_app_dir,
    libclang_version,
    setup_libclang,
)
from .store import Store


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def _stat(path: str) -> os.stat_result | None:
    try:
        return os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


def _load_entries(
    project: str,
    compile_db: str | list[str] | None,
    excludes: list[str],
    source_sets: list[dict[str, Any]] | None = None,
    global_macros: dict[str, Any] | None = None,
) -> tuple[list[CompileEntry], list[str], list[str]]:
    dbs: list[str] = []
    if isinstance(compile_db, (list, tuple)):
        dbs = [str(x) for x in compile_db if x]
    elif compile_db:
        dbs = [str(compile_db)]
    if not dbs:
        found = find_compile_db(project)
        if found:
            dbs = [found]
    warnings: list[str] = []
    real: list[CompileEntry] = []
    for db in dbs:
        try:
            entries = load_compile_db(db, strict=True)
            selected = select_entries(entries, project, excludes)
            if not selected:
                warnings.append(f"no translation units selected from {db}")
            real.extend(selected)
        except Exception as exc:
            raise RuntimeError(f"cannot read compile DB {db}: {exc}") from exc
    deduped: list[CompileEntry] = []
    seen: set[str] = set()
    for e in real:
        key = os.path.normcase(os.path.normpath(e.file))
        if key not in seen:
            seen.add(key)
            deduped.append(e)
    real = deduped

    specs = normalize_source_sets(source_sets or [], project)
    extra, extra_warnings = synthesize_entries(
        project,
        real,
        specs,
        excludes,
        global_macros or {},
    )
    warnings.extend(extra_warnings)
    merged = list(real)
    for e in extra:
        key = os.path.normcase(os.path.normpath(e.file))
        if key not in seen:
            seen.add(key)
            merged.append(e)
    extra_roots = source_set_roots(project, specs)
    if not merged and not dbs:
        detail = "\n".join(f"  - {w}" for w in warnings[:5])
        raise RuntimeError(
            "No translation units selected. Pass a compile DB or configure source_sets.\n"
            + detail
        )
    return merged, extra_roots, warnings


def _run_tasks(
    tasks: list[dict[str, Any]],
    project: str,
    excludes: list[str],
    max_file_mb: float,
    jobs: int,
    libclang_path: str,
    extra_roots: list[str] | None = None,
) -> list[dict[str, Any]]:
    if jobs <= 1 or len(tasks) <= 1:
        extract.init_worker(libclang_path, project, excludes, max_file_mb, extra_roots)
        return [extract.parse_and_extract(t) for t in tasks]
    results: list[dict[str, Any]] = []
    with ProcessPoolExecutor(
        max_workers=jobs,
        initializer=extract.init_worker,
        initargs=(libclang_path, project, excludes, max_file_mb, extra_roots),
    ) as ex:
        for res in ex.map(extract.parse_and_extract, tasks, chunksize=1):
            results.append(res)
    return results


def index_project(
    project: str,
    compile_db: str | list[str] | None = None,
    db_path: str | None = None,
    jobs: int | None = None,
    force: bool = False,
    excludes: list[str] | None = None,
    max_file_mb: float = 2.0,
    source_encoding: str | None = None,
    source_sets: list[dict[str, Any]] | None = None,
    global_macros: dict[str, Any] | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    project = os.path.abspath(project)
    if not os.path.isdir(project):
        raise RuntimeError(f"project directory not found: {project}")
    db_path = os.path.abspath(db_path or default_db_path(project))
    excludes = list(excludes or [])
    source_encoding = str(source_encoding or "").strip().lower()
    ensure_app_dir(project)
    libclang_path = setup_libclang()
    libclang_ver = libclang_version()
    started = time.time()

    entries, extra_roots, entry_warnings = _load_entries(
        project, compile_db, excludes, source_sets, global_macros
    )
    if not quiet:
        for warning in entry_warnings[:10]:
            print(f"  warning: {warning}", file=sys.stderr)
    entry_by_file = {os.path.normpath(e.file): e for e in entries}
    jobs = jobs or min(max(1, os.cpu_count() or 4), 8)

    store = Store(db_path, create=True)
    try:
        if not force:
            old_enc = store.meta_get("source_encoding") or ""
            if old_enc != source_encoding:
                force = True
                if not quiet:
                    print(
                        "cppgraph: source encoding changed "
                        f"({old_enc or 'default'} -> {source_encoding or 'default'}); "
                        "full reindex"
                    )
        if not force:
            old_ver = store.meta_get("extraction_version")
            if old_ver is not None and old_ver != str(EXTRACTION_VERSION):
                force = True
                if not quiet:
                    print(
                        "cppgraph: extraction semantics changed "
                        f"({old_ver} -> {EXTRACTION_VERSION}); full reindex"
                    )
        existing = {row["path"]: row for row in store.files()}
        migrate = store.meta_get("unit_ownership") != "1"
        force = force or (migrate and bool(existing))
        previous = dict(store.con.execute("SELECT path,state FROM translation_units"))
        deleted_tus = previous.keys() - entry_by_file.keys()
        dirty: dict[str, CompileEntry] = {}

        for path, entry in entry_by_file.items():
            st = _stat(path)
            if st is None:
                deleted_tus.add(path)
                continue
            row = existing.get(path)
            if (
                force
                or previous.get(path) in (None, "failed")
                or row is None
                or int(row["size"]) != int(st.st_size)
                or abs(float(row["mtime"]) - float(st.st_mtime)) > 1e-6
                or (row["args_digest"] or "") != entry.args_digest
                or int(row.get("synthetic", 0) or 0) != (1 if entry.synthetic else 0)
                or (row.get("source_set", "") or "") != entry.source_set
            ):
                dirty[path] = entry

        # Keep lost include dependencies separate from the live include graph.
        # A restored header must invalidate partial parses even if no TU changed.
        missing: dict[str, set[str]] = {}
        for tu, header in store.con.execute("SELECT tu,path FROM missing_headers"):
            if tu in deleted_tus:
                continue
            if _stat(header) is None:
                missing.setdefault(tu, set()).add(header)
            else:
                dirty[tu] = entry_by_file[tu]

        # Headers are not compilation entries but they drive re-indexing.
        changed_headers: list[str] = []
        deleted_headers: set[str] = set()
        for path, row in existing.items():
            if path in entry_by_file:
                continue
            st = _stat(path)
            if st is None:
                changed_headers.append(path)
                deleted_headers.add(path)
                continue
            if (
                int(row["size"]) != int(st.st_size)
                or abs(float(row["mtime"]) - float(st.st_mtime)) > 1e-6
            ):
                sha = _sha256_file(path)
                if sha and sha != (row["sha"] or ""):
                    changed_headers.append(path)

        for header in changed_headers:
            for tu in store.tus_including(header):
                tu = os.path.normpath(tu)
                if tu in entry_by_file and tu not in deleted_tus:
                    dirty[tu] = entry_by_file[tu]
                    if header in deleted_headers:
                        missing.setdefault(tu, set()).add(header)

        tasks = [
            {
                "tu": e.file,
                "args": e.args,
                "args_digest": e.args_digest,
                "source_encoding": source_encoding,
                "synthetic": e.synthetic,
                "source_set": e.source_set,
            }
            for e in sorted(dirty.values(), key=lambda x: x.file)
        ]
        if not quiet:
            print(
                f"cppgraph: {len(entries)} translation units, "
                f"{len(tasks)} to index, {jobs} worker(s)",
                file=sys.stderr,
            )

        results = _run_tasks(
            tasks, project, excludes, max_file_mb, jobs, libclang_path, extra_roots
        )

        now = time.time()
        failed = [r for r in results if r.get("errors") and not r.get("nodes")]
        partial = [r for r in results if r.get("errors") and r.get("nodes")]
        if migrate and existing and failed:
            raise RuntimeError(
                "Cannot migrate incomplete index; previous graph retained: "
                + str(failed[0]["errors"][0])
            )
        store.begin()
        try:
            if migrate:
                store.reset_legacy_graph()
                store.meta_set("unit_ownership", "1")
            for tu in deleted_tus:
                store.delete_tu(tu)
                store.set_file_synthetic(tu, False, clear_args=True)
            for header in deleted_headers:
                store.delete_file(header)
            for res in results:
                tu = os.path.normpath(res["tu"])
                errors = res.get("errors", [])
                if errors and not res.get("nodes"):
                    store.record_unit(tu, "failed", errors)
                    continue
                store.delete_tu(tu)
                store.record_unit(tu, "partial" if errors else "success", errors)
                if errors and tu in missing:
                    store.con.executemany(
                        "INSERT INTO missing_headers(tu,path) VALUES(?,?)",
                        ((tu, path) for path in missing[tu]),
                    )
                store.add_unit_nodes(tu, res.get("nodes", []))
                for edge in res.get("edges", []):
                    store.insert_edge(edge)
                for inc in res.get("includes", []):
                    store.insert_include(inc)
                for unresolved in res.get("unresolved", []):
                    store.insert_unresolved(unresolved)
                store.insert_variable_events(res.get("variable_events", []))
                store.insert_variable_flows(res.get("variable_flows", []))

                seen = set(res.get("files", []))
                seen.add(tu)
                for f in seen:
                    st = _stat(f)
                    if st is None:
                        continue
                    old = existing.get(f)
                    if (
                        old
                        and int(old["size"]) == int(st.st_size)
                        and abs(float(old["mtime"]) - float(st.st_mtime)) <= 1e-6
                        and old["sha"]
                    ):
                        sha = old["sha"]
                    else:
                        sha = _sha256_file(f)
                    args_digest = entry_by_file[f].args_digest if f in entry_by_file else ""
                    f_entry = entry_by_file.get(os.path.normpath(f))
                    store.upsert_file(
                        f,
                        st.st_mtime,
                        st.st_size,
                        sha,
                        args_digest,
                        now,
                        synthetic=bool(f_entry and f_entry.synthetic),
                        source_set=(f_entry.source_set if f_entry else ""),
                    )
            if migrate or results or deleted_tus:
                store.gc()
                incomplete = store.con.execute(
                    "SELECT COUNT(*) FROM translation_units WHERE state!='success'"
                ).fetchone()[0]
                store.meta_set("incomplete_units", str(incomplete))
            store.meta_set("indexed_at", f"{now:.0f}")
            store.meta_set("libclang", libclang_ver)
            store.meta_set("project", project)
            store.meta_set("source_encoding", source_encoding)
            store.meta_set("source_sets", str(len(source_sets or [])))
            store.meta_set(
                "compile_dbs",
                str(len(compile_db) if isinstance(compile_db, (list, tuple)) else (1 if compile_db else 0)),
            )
            store.meta_set("extraction_version", str(EXTRACTION_VERSION))
            store.commit()
            if force:
                # A forced rebuild is the natural point to compact the database;
                # incremental runs avoid the extra rewrite.
                try:
                    store.con.execute("VACUUM")
                except Exception:
                    pass
        except Exception:
            store.rollback()
            raise

        stats = store.stats()
        elapsed = time.time() - started
        summary = {
            "project": project,
            "db": db_path,
            "entries": len(entries),
            "dirty": len(tasks),
            "failed": len(failed),
            "partial": len(partial),
            "success": len(results) - len(failed) - len(partial),
            "elapsed": round(elapsed, 2),
            "nodes": stats.get("nodes", 0),
            "edges": stats.get("edges", 0),
            "files": stats.get("files", 0),
            "unresolved": stats.get("unresolved", 0),
            "variable_events": stats.get("variable_events", 0),
            "variable_flows": stats.get("variable_flows", 0),
            "variables": stats.get("variables", 0),
            "source_encoding": source_encoding,
            "source_sets": len(source_sets or []),
            "synthetic": sum(1 for e in entries if e.synthetic),
            "extra": sum(1 for e in entries if e.source_set),
            "errors": [
                f"{res['tu']}: {e}" for res in failed + partial for e in res["errors"]
            ][:10],
        }
        if not quiet:
            print(
                f"cppgraph: indexed {summary['dirty']} TU in {summary['elapsed']}s; "
                f"{len(partial)} partial, {len(failed)} failed; "
                f"graph now {summary['nodes']} nodes / {summary['edges']} edges "
                f"({summary['files']} files).",
                file=sys.stderr,
            )
            for err in summary["errors"]:
                print(f"  warning: {err}", file=sys.stderr)
        return summary
    finally:
        store.close()


def status(project: str, db_path: str | None = None) -> dict[str, Any]:
    project = os.path.abspath(project)
    db_path = os.path.abspath(db_path or default_db_path(project))
    store = Store(db_path, create=False)
    try:
        stats = store.stats()
        stale: list[str] = []
        missing: list[str] = []
        for row in store.files():
            st = _stat(row["path"])
            if st is None:
                missing.append(row["path"])
                continue
            if (
                int(row["size"]) != int(st.st_size)
                or abs(float(row["mtime"]) - float(st.st_mtime)) > 1e-6
            ):
                stale.append(row["path"])
        stats["stale"] = len(stale)
        stats["missing"] = len(missing)
        stats["stale_sample"] = stale[:10]
        stats["missing_sample"] = missing[:10]
        return stats
    finally:
        store.close()


def watch(
    project: str,
    compile_db: str | list[str] | None = None,
    db_path: str | None = None,
    jobs: int | None = None,
    excludes: list[str] | None = None,
    max_file_mb: float = 2.0,
    source_encoding: str | None = None,
    source_sets: list[dict[str, Any]] | None = None,
    global_macros: dict[str, Any] | None = None,
    interval: float = 5.0,
) -> None:
    print(f"cppgraph: watching {project} every {interval:.0f}s (Ctrl+C to stop)", file=sys.stderr)
    while True:
        try:
            index_project(
                project,
                compile_db=compile_db,
                db_path=db_path,
                jobs=jobs,
                excludes=excludes,
                max_file_mb=max_file_mb,
                source_encoding=source_encoding,
                source_sets=source_sets,
                global_macros=global_macros,
                quiet=True,
            )
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            print(f"cppgraph: index failed: {exc}", file=sys.stderr)
        time.sleep(max(1.0, interval))
