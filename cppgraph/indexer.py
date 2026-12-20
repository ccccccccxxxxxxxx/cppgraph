from __future__ import annotations

import fnmatch
import hashlib
import json
import math
import re
import os
import sys
import time
from pathlib import Path
from typing import Any

from .compdb import CompileEntry, compile_profile, find_compile_db, load_compile_db, select_entries
from .extra_sources import normalize_source_sets, source_set_roots, synthesize_entries
from .config import (
    DEFAULT_BUDGET,
    EXTRACTION_VERSION,
    default_db_path,
    ensure_app_dir,
    libclang_version,
    setup_libclang,
)
from .progress import IndexProgress
from .store import Store, summarize_diagnostics
from .stream import memory, stream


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
    *, output_glob=None, gcc_driver=None, strict_target=False,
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
            entries = load_compile_db(db, strict=True, infer_system=not gcc_driver)
            if output_glob:
                entries = [e for e in entries if e.output and
                           fnmatch.fnmatch(e.output, output_glob.replace("\\", "/"))]
            selected = select_entries(entries, project, excludes)
            if not selected:
                warnings.append(f"no translation units selected from {db}")
            warnings.extend(dict.fromkeys(w for entry in selected for w in entry.warnings))
            real.extend(selected)
        except Exception as exc:
            raise RuntimeError(f"cannot read compile DB {db}: {exc}") from exc
    deduped: list[CompileEntry] = []
    seen: set[str] = set()
    configs = {}
    for e in real:
        key = os.path.normcase(os.path.normpath(e.file))
        if key not in seen:
            seen.add(key)
            configs[key] = e.args_digest
            deduped.append(e)
        elif configs[key] != e.args_digest:
            warnings.append(f"multiple compile configurations for {e.file}, using first")
    real = deduped
    if (strict_target or output_glob) and not real:
        raise ValueError("No translation units selected for this target. Check --compile-db and --output-glob.")
    if strict_target and any(w.startswith("multiple compile configurations") for w in warnings):
        raise ValueError("Conflicting compile configurations in target. Use --output-glob or separate databases.")
    if gcc_driver:
        from .toolchain import align_gcc
        align_gcc(real, gcc_driver)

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
    log_path: str | None = None,
    mode: str | None = "standard",
    memory_limit: int = DEFAULT_BUDGET,
    timeout: float = 0,
    build_target: str | None = None,
    output_glob: str | None = None,
    gcc_driver: str | None = None,
) -> dict[str, Any]:
    project = os.path.abspath(project)
    if not os.path.isdir(project):
        raise RuntimeError(f"project directory not found: {project}")
    if build_target is not None:
        if not re.fullmatch(r"[\w-][\w.-]{0,79}", build_target):
            raise ValueError("Invalid build target name")
        db_path = db_path or str(Path(project) / ".cppgraph" / "targets" / ("graph-" + build_target + ".db"))
    db_path = os.path.abspath(db_path or default_db_path(project))
    excludes = list(excludes or [])
    source_encoding = str(source_encoding or "").strip().lower()
    ensure_app_dir(project)
    log = Path(log_path).absolute() if log_path else None
    if log and log.resolve() == Path(db_path).resolve():
        raise ValueError("Log file and index must have different paths")
    with IndexProgress(quiet, log) as progress:
        if log:
            progress.message(f"Log: {log}")
        return _index_project(
            project, compile_db, db_path, jobs, force, excludes, max_file_mb,
            source_encoding, source_sets, global_macros, progress, mode, memory_limit, timeout,
            build_target, output_glob, gcc_driver,
        )


def _index_project(
    project: str,
    compile_db: str | list[str] | None,
    db_path: str,
    jobs: int | None,
    force: bool,
    excludes: list[str],
    max_file_mb: float,
    source_encoding: str,
    source_sets: list[dict[str, Any]] | None,
    global_macros: dict[str, Any] | None,
    progress: IndexProgress,
    mode: str | None,
    memory_limit: int,
    timeout: float,
    build_target, output_glob, gcc_driver,
) -> dict[str, Any]:
    progress.stage(f"Loading libclang for {project}")
    libclang_path = setup_libclang()
    libclang_ver = libclang_version()

    progress.stage("Reading compilation database and source sets")
    entries, extra_roots, entry_warnings = _load_entries(
        project, compile_db, excludes, source_sets, global_macros,
        output_glob=output_glob, gcc_driver=gcc_driver, strict_target=bool(build_target)
    )
    profiles = {e.file: compile_profile(e) for e in entries}
    for flag, path in sorted({pair for profile in profiles.values() for pair in profile["paths"]}):
        if path and not os.path.exists(path):
            entry_warnings.append(f"missing compile path {flag} {path}")
    environment = [libclang_ver, libclang_path, *(os.getenv(name) for name in
                   ("INCLUDE", "CPATH", "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH", "SDKROOT"))]
    fingerprint = hashlib.sha256(json.dumps(environment, default=str).encode()).hexdigest()
    for i, warning in enumerate(entry_warnings):
        progress.message(f"  warning: {warning}", console=i < 10)
    entry_by_file = {os.path.normpath(e.file): e for e in entries}
    jobs = jobs or min(max(1, os.cpu_count() or 4), 8)

    progress.stage(f"Opening SQLite index: {db_path}")
    store = Store(db_path, create=True)
    try:
        store.con.execute("BEGIN IMMEDIATE")
        if store.meta_get("indexed_at") and store.meta_get("build_target", "") != (build_target or ""):
            raise ValueError("Index belongs to a different build target")
        if build_target:
            store.meta_set("build_target", build_target)
            store.meta_set("target_inputs", json.dumps({
                "compile_db": compile_db, "output_glob": output_glob, "gcc_driver": gcc_driver,
                "source_encoding": source_encoding
            }))
        progress.stage("Checking files and dependencies")
        resume = not force
        old_mode = store.meta_get("mode")
        if mode == "full":
            raise ValueError("the full/dataflow mode was removed; use standard")
        if old_mode == "full":
            progress.message("Dataflow mode was removed; rebuilding index in standard mode")
            old_mode = "standard"
            force = True
        mode = mode or old_mode or "standard"
        if (mode not in {"basic", "standard"} or not math.isfinite(timeout)
                or timeout < 0 or memory_limit <= 0 or jobs < 1):
            raise ValueError("invalid mode, jobs, memory limit or timeout")
        if old_mode and mode != old_mode:
            progress.message(f"Index mode changed ({old_mode} -> {mode}), rebuilding")
            force = True
        scope = json.dumps([sorted(excludes), sorted(extra_roots), float(max_file_mb)])
        old_scope = store.meta_get("extraction_scope")
        if old_scope is not None and old_scope != scope:
            progress.message("Source roots or exclusions changed, rebuilding")
            force = True
        if not force:
            old_enc = store.meta_get("source_encoding") or ""
            if old_enc != source_encoding:
                force = True
                progress.message(f"Source encoding changed ({old_enc} -> {source_encoding}), rebuilding")
        if not force:
            old_ver = store.meta_get("extraction_version")
            if old_ver is not None and old_ver != str(EXTRACTION_VERSION):
                force = True
                progress.message(f"Extraction version changed ({old_ver} -> {EXTRACTION_VERSION}), rebuilding")
        if (store.meta_get("parse_environment") not in (None, fingerprint)
                or store.meta_get("libclang") not in (None, libclang_ver)):
            progress.message("libclang or include environment changed, rebuilding")
            force = True
        existing = {row["path"]: row for row in store.files()}
        migrate = store.meta_get("unit_ownership") != "1"
        force = force or (migrate and bool(existing))
        previous = dict(store.con.execute("SELECT path,state FROM translation_units"))
        deleted_tus = previous.keys() - entry_by_file.keys()
        dirty: dict[str, CompileEntry] = {}

        absent = []
        for i, (path, entry) in enumerate(entry_by_file.items()):
            progress.update("Scan", i, len(entry_by_file), path)
            st = _stat(path)
            if st is None:
                deleted_tus.add(path)
                absent.append(path)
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

        if entry_by_file:
            progress.update("Scan", len(entry_by_file), len(entry_by_file), "")
        if absent:
            progress.message(f"  warning: {len(absent)} selected source file(s) missing, "
                             f"e.g. {absent[0]}. Check generated build inputs.")
            for path in absent:
                progress.message(f"Missing source: {path}", console=False)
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

        # A generated header missing on the first parse has no include edge.
        for tu, origin, message in store.con.execute(
            "SELECT tu,file,message FROM diagnostics WHERE message LIKE '%file not found%'"
        ):
            match = re.search(r"""['"]([^'"]+)['"] file not found""", message)
            if not match or tu not in profiles or tu in deleted_tus:
                continue
            dirs = [os.path.dirname(origin), os.path.dirname(tu)]
            dirs.extend(path for flag, path in profiles[tu]["paths"]
                        if flag in ("-I", "-isystem", "-iquote", "-idirafter", "-cxx-isystem"))
            if any(os.path.isfile(os.path.join(d, match[1])) for d in dirs if d):
                dirty[tu] = entry_by_file[tu]

        progress.stage("Checking header dependencies")
        # Headers are not compilation entries but they drive re-indexing.
        changed_headers: list[str] = []
        touched_headers: list[tuple[float, str]] = []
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
                if sha and sha == row["sha"] and st.st_size == row["size"]:
                    touched_headers.append((st.st_mtime, path))
                else:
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
                "tu": e.file, "mode": mode,
                "args": e.args,
                "args_digest": e.args_digest,
                "source_encoding": source_encoding,
                "synthetic": e.synthetic,
                "source_set": e.source_set,
            }
            for e in sorted(dirty.values(), key=lambda x: x.file)
        ]
        progress.stage(
            f"{len(entries)} translation units, {len(tasks)} to index, {jobs} worker(s)"
        )
        metrics = {"resumed": 0, "peak_bytes": memory(os.getpid())}
        paths = []
        settings = [EXTRACTION_VERSION, fingerprint, project, scope]
        results = stream(tasks, (libclang_path, project, excludes, max_file_mb, extra_roots),
                         jobs, db_path, settings, memory_limit, timeout, progress, metrics, paths, resume)
        now = time.time()
        failed, partial = [], []
        progress.stage(f"Streaming {mode} index into SQLite")
        try:
            if migrate:
                store.reset_legacy_graph()
                store.meta_set("unit_ownership", "1")
            store.con.executemany("UPDATE files SET mtime=? WHERE path=?", touched_headers)
            for tu in deleted_tus:
                store.delete_tu(tu)
                store.set_file_synthetic(tu, False, clear_args=True)
            for header in deleted_headers:
                store.delete_file(header)
            indexes = store.defer_secondary_indexes() if not previous and len(tasks) >= 16 else []
            written_files: set[str] = set()
            for i, res in enumerate(results):
                progress.update("Write", i, len(tasks), res["tu"])
                tu = os.path.normpath(res["tu"])
                errors = res.get("errors", [])
                state = ("partial" if res.get("nodes") else "failed") if errors else "success"
                if progress.log:
                    progress.message(f"Parsed {tu} ({state})", console=False)
                    for error in errors:
                        progress.message(f"  warning: {error}", console=False)
                if errors:
                    (failed if state == "failed" else partial).append({"tu": tu, "errors": errors})
                if state == "failed":
                    if (migrate or mode != (old_mode or "full")) and existing:
                        raise RuntimeError("Cannot migrate incomplete index; previous graph retained: " + str(errors[0]))
                    store.record_unit(tu, "failed", errors, res.get("diagnostics", ()))
                    continue
                replacing = tu in previous and not migrate
                if replacing:
                    store.delete_tu(tu, keep_calls=True)
                store.record_unit(tu, "partial" if errors else "success", errors, res.get("diagnostics", ()))
                if errors and tu in missing:
                    store.con.executemany(
                        "INSERT INTO missing_headers(tu,path) VALUES(?,?)",
                        ((tu, path) for path in missing[tu]),
                    )
                store.add_unit_nodes(tu, res.get("node_records") or res.get("nodes", []))
                store.insert_edges(res.get("edges", ()))
                store.insert_includes(res.get("includes", ()))
                store.insert_unresolved_calls(res.get("unresolved", ()), replace_tu=tu if replacing else None)
                store.insert_references(res.get("ref_targets", {}), res.get("symbol_refs", ()))
                if mode == "standard":
                    store.add_callables(tu, res.get("callable_flows", []))

                seen = set(res.get("files", []))
                del res
                seen.add(tu)
                for f in seen:
                    if f in written_files:
                        continue
                    st = _stat(f)
                    if st is None:
                        continue
                    written_files.add(f)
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
            if tasks:
                progress.update("Write", len(tasks), len(tasks), "")
            # References were aggregated in memory per site across all TUs.
            # Flush once before index building, gc, stats and commit.
            store.flush_references()
            if indexes:
                progress.stage("Building SQLite indexes")
                for sql in indexes:
                    store.con.execute(sql)
            if migrate or tasks or deleted_tus:
                progress.stage("Merging symbols and cleaning stale records")
                store.gc()
                incomplete = store.con.execute(
                    "SELECT COUNT(*) FROM translation_units WHERE state!='success'"
                ).fetchone()[0]
                store.meta_set("incomplete_units", str(incomplete))
            if tasks or deleted_tus or migrate or not store.meta_get("call_catalog"):
                progress.stage("Aggregating unresolved call evidence")
                store.refresh_call_reports(rebuild=migrate or not previous)
            store.meta_set("parse_environment", fingerprint)
            store.meta_set("compile_summary", json.dumps({
                "gcc_probe": gcc_driver or "disabled",
                "drivers": sorted({os.path.basename(p["compiler"]) for p in profiles.values()}),
                "targets": sorted({p["target"] for p in profiles.values()}),
                "standards": sorted({p["standard"] for p in profiles.values()}),
                "macro_sets": len({p["macro_digest"] for p in profiles.values()}),
                "system_dirs": len({path for p in profiles.values() for flag, path in p["paths"]
                                    if flag in ("-isystem", "-cxx-isystem", "-idirafter")}),
                "warnings": entry_warnings,
            }))
            store.meta_set("missing_sources", json.dumps(absent))
            store.meta_set("mode", mode)
            store.meta_set("short_variable_names", "1")
            store.meta_set("selected_units", str(len(entry_by_file)))
            store.meta_set("indexed_at", f"{now:.0f}")
            store.meta_set("libclang", libclang_ver)
            store.meta_set("project", project)
            store.meta_set("source_encoding", source_encoding)
            store.meta_set("extraction_scope", scope)
            store.meta_set("source_sets", str(len(source_sets or [])))
            store.meta_set(
                "compile_dbs",
                str(len(compile_db) if isinstance(compile_db, (list, tuple)) else (1 if compile_db else 0)),
            )
            store.meta_set("extraction_version", str(EXTRACTION_VERSION))
            progress.stage("Collecting index statistics")
            cached = store.meta_get("graph_stats") if not (tasks or deleted_tus or migrate) else None
            if cached:
                stats = json.loads(cached)
                for key in ("indexed_at", "libclang", "project", "source_encoding", "mode", "extraction_version"):
                    stats[key] = store.meta_get(key)
            else:
                stats = store.stats()
            toolchain_diagnostics = 0
            toolchain_tus = 0
            if store._has_column("diagnostics", "origin"):
                toolchain_diagnostics, toolchain_tus = store.con.execute(
                    "SELECT count(*),count(distinct tu) FROM diagnostics WHERE origin='toolchain'"
                ).fetchone()
            store.meta_set("graph_stats", json.dumps(stats))
            metrics["peak_bytes"] = max(metrics["peak_bytes"], memory(os.getpid()))
            progress.stage("Committing index")
            store.commit()
            for path in paths:
                try:
                    path.unlink(missing_ok=True)
                    if path.suffix == ".z":
                        path.with_suffix(".tmp").unlink(missing_ok=True)
                except OSError:
                    pass
            if paths:
                try:
                    paths[0].parent.rmdir()
                except OSError:
                    pass
            if force and store.con.execute("PRAGMA freelist_count").fetchone()[0] > 0:
                # A forced rebuild is the natural point to compact the database;
                # incremental runs avoid the extra rewrite.
                progress.stage("Compacting database")
                try:
                    store.con.execute("VACUUM")
                except Exception:
                    pass
        except BaseException:
            store.rollback()
            raise
        finally:
            results.close()

        elapsed = time.monotonic() - progress.started
        summary = {
            "project": project,
            "db": db_path,
            "entries": len(entries),
            "dirty": len(tasks),
            "mode": mode,
            "missing_sources": len(absent),
            **metrics,
            "failed": len(failed),
            "partial": len(partial),
            "success": len(tasks) - len(failed) - len(partial),
            "elapsed": round(elapsed, 2),
            "nodes": stats.get("nodes", 0),
            "edges": stats.get("edges", 0),
            "files": stats.get("files", 0),
            "unresolved": stats.get("unresolved", 0),
            "symbol_refs": stats.get("symbol_refs", 0),
            "source_encoding": source_encoding,
            "source_sets": len(source_sets or []),
            "synthetic": sum(1 for e in entries if e.synthetic),
            "extra": sum(1 for e in entries if e.source_set),
            "errors": summarize_diagnostics(
                (r["tu"], r["errors"]) for r in failed + partial
            ),
            "toolchain_diagnostics": toolchain_diagnostics,
            "toolchain_tus": toolchain_tus,
        }
        progress.message(
            f"cppgraph: indexed {summary['dirty']} TU in {summary['elapsed']}s; "
            f"{len(partial)} partial, {len(failed)} failed; "
            f"graph now {summary['nodes']} nodes / {summary['edges']} edges "
            f"({summary['files']} files)."
        )
        progress.message(f"cppgraph: mode={mode}, resumed={metrics['resumed']}, "
                         f"sampled peak={metrics['peak_bytes'] / 2**20:.0f} MiB")
        if summary["toolchain_diagnostics"]:
            progress.message(
                f"cppgraph: warning: {summary['toolchain_diagnostics']} toolchain diagnostics "
                f"in {summary['toolchain_tus']} TU(s); not counted as project errors"
            )
            progress.message(
                "cppgraph:   inspect details: cppgraph diagnostics --origin toolchain"
            )
        for err in summary["errors"]:
            progress.message(f"  warning: {err}", log=False)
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
    mode: str | None = None,
    memory_limit: int = DEFAULT_BUDGET,
    timeout: float = 0,
    build_target: str | None = None,
    output_glob: str | None = None,
    gcc_driver: str | None = None,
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
                quiet=True, mode=mode, memory_limit=memory_limit, timeout=timeout,
                build_target=build_target, output_glob=output_glob, gcc_driver=gcc_driver,
            )
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            print(f"cppgraph: index failed: {exc}", file=sys.stderr)
        time.sleep(max(1.0, interval))
