from __future__ import annotations

import argparse
import codecs
import json
import re
import os
import shutil
import sys
from pathlib import Path

from . import __version__
from .config import default_db_path
from .extra_sources import (
    global_macro_config,
    normalize_source_sets,
    serialize_source_sets,
    source_set_config,
)
from .project import find_project_root, load_config, save_config
from .query import Query


def _find_db(args: argparse.Namespace) -> str:
    db = getattr(args, "db", None)
    if db:
        return os.path.abspath(db)
    project = getattr(args, "project", None)
    root = os.path.abspath(project) if project else find_project_root()
    cfg = load_config(root)
    if cfg.get("db_path"):
        return os.path.abspath(cfg["db_path"])
    for parent in [Path(root), *Path(root).parents]:
        cand = parent / ".cppgraph" / "graph.db"
        if cand.is_file():
            return str(cand)
    raise SystemExit(
        "No index found. Run `cppgraph init` and `cppgraph index` in the project folder."
    )


def _with_query(args: argparse.Namespace, fn) -> int:
    q = Query(_find_db(args), project=getattr(args, "project", None))
    try:
        print(fn(q))
    finally:
        q.close()
    return 0


def _compile_db_value(args: argparse.Namespace, cfg: dict) -> str | list[str] | None:
    project = os.path.abspath(cfg.get("project") or os.getcwd())

    def resolve(value: str) -> str:
        return value if os.path.isabs(value) else os.path.join(project, value)

    explicit = getattr(args, "compile_db", None)
    if explicit:
        return explicit
    dbs = cfg.get("compile_dbs")
    if isinstance(dbs, list) and dbs:
        return [resolve(str(x)) for x in dbs]
    value = cfg.get("compile_db")
    return resolve(str(value)) if value else None


def cmd_index(args: argparse.Namespace) -> int:
    from .indexer import index_project

    project = os.path.abspath(args.project) if args.project else find_project_root()
    cfg = load_config(project)
    compile_db = _compile_db_value(args, cfg)
    db_path = args.db or cfg.get("db_path") or None
    excludes = list(args.exclude or []) or list(cfg.get("excludes") or [])
    if args.max_file_mb is None:
        max_file_mb = float(cfg.get("max_file_mb", 2.0))
    else:
        max_file_mb = float(args.max_file_mb)
    jobs = args.jobs if args.jobs is not None else (int(cfg["jobs"]) if cfg.get("jobs") else None)
    source_encoding = str(
        args.source_encoding
        if args.source_encoding is not None
        else (cfg.get("source_encoding") or "")
    ).strip().lower()
    if source_encoding:
        try:
            codecs.lookup(source_encoding)
        except LookupError:
            print(f"unknown source encoding: {source_encoding}", file=sys.stderr)
            return 2
    raw_sets = (
        args.extra_source
        if getattr(args, "extra_source", None) is not None
        else (cfg.get("source_sets") or cfg.get("extra_sources") or [])
    )
    source_sets = normalize_source_sets(raw_sets or [], project)
    summary = index_project(
        project,
        compile_db=compile_db,
        db_path=db_path,
        jobs=jobs,
        force=args.force,
        excludes=excludes,
        max_file_mb=max_file_mb,
        source_encoding=source_encoding,
        source_sets=source_sets,
        global_macros=global_macro_config(cfg),
        quiet=args.quiet,
    )
    if args.source_encoding is not None and cfg:
        cfg["source_encoding"] = source_encoding
        save_config(project, cfg)
    if args.quiet:
        print(
            f"indexed {summary['dirty']} TU -> {summary['db']} "
            f"({summary['nodes']} nodes, {summary['edges']} edges, "
            f"{summary['partial']} partial, {summary['failed']} failed)"
        )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    return _with_query(args, lambda q: q.status())


def cmd_watch(args: argparse.Namespace) -> int:
    from .indexer import watch

    project = os.path.abspath(args.project) if args.project else os.getcwd()
    cfg = load_config(project)
    source_encoding = (
        args.source_encoding
        if args.source_encoding is not None
        else (cfg.get("source_encoding") or "")
    )
    raw_sets = (
        args.extra_source
        if getattr(args, "extra_source", None) is not None
        else (cfg.get("source_sets") or cfg.get("extra_sources") or [])
    )
    watch(
        project,
        compile_db=_compile_db_value(args, cfg),
        db_path=args.db,
        jobs=args.jobs,
        excludes=args.exclude or [],
        max_file_mb=args.max_file_mb,
        source_encoding=source_encoding,
        source_sets=normalize_source_sets(raw_sets or [], project),
        global_macros=global_macro_config(cfg),
        interval=args.interval,
    )
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from .mcp_server import run_server

    try:
        db = _find_db(args)
    except SystemExit:
        db = None
    run_server(db, project=args.project)
    return 0


def cmd_keil(args: argparse.Namespace) -> int:
    from .keil import generate_keil_compdb

    summary, result = generate_keil_compdb(
        project=args.project,
        uvprojx=args.uvprojx,
        target_name=args.target,
        out=args.out,
        as_json=args.print,
    )
    if args.print:
        print(result)
        print(json.dumps(summary, indent=2, ensure_ascii=False), file=sys.stderr)
    else:
        print(f"Keil project: {summary['uvprojx']}")
        print(f"  target: {summary['target']}")
        print(f"  targets: {', '.join(summary['targets'])}")
        print(f"  sources: {summary['sources']}")
        print(f"  include paths: {summary['include_paths']}")
        print(f"  defines: {', '.join(summary['defines']) or '(none)'}")
        print(f"  toolchain: {summary['toolchain'] or '(not found; using clang builtin headers)'}")
        print(f"  output: {summary.get('out', '(stdout)')}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    from .doctor import run_doctor

    return run_doctor(
        project=args.project,
        sample=args.sample,
        compile_db=args.compile_db,
        python=args.python,
        db=args.db,
    )


def cmd_install(args: argparse.Namespace) -> int:
    from .install_clients import install, print_all

    project = os.path.abspath(args.project) if args.project else find_project_root()
    cfg = load_config(project)
    db = os.path.abspath(args.db or cfg.get("db_path") or default_db_path(project))
    if args.print or args.client == "print":
        print(print_all(project, args.python, db))
        return 0
    print(install(args.client, project, python=args.python, db=db))
    return 0


def _choose_agent_clients() -> list[str] | None:
    print("请选择要配置的 MCP 客户端：")
    print("  1. Claude Code")
    print("  2. Codex")
    print("  3. DeepSeek Harness")
    print("  4. 全部")
    print("  0. 取消")
    names = {"1": "claude", "2": "codex", "3": "dsh"}
    while True:
        try:
            raw = input("输入编号（可多选，如 1,3；0=取消）: ").strip()
        except EOFError:
            return None
        if not raw or raw == "0":
            return None
        if raw.lower() in {"4", "all"}:
            return ["claude", "codex", "dsh"]
        selected: list[str] = []
        invalid = False
        for part in re.split(r"[,，\s]+", raw):
            if not part:
                continue
            key = part.lower()
            name = names.get(part) or (key if key in {"claude", "codex", "dsh"} else None)
            if name is None:
                invalid = True
                break
            if name not in selected:
                selected.append(name)
        if invalid or not selected:
            print("无效选择，请输入 1/2/3/4，或 0 取消。")
            continue
        return selected


def cmd_agent(args: argparse.Namespace) -> int:
    from .install_clients import install_claude, install_codex, install_dsh

    project = os.path.abspath(args.project) if args.project else os.getcwd()
    cfg = load_config(project)
    db = os.path.abspath(args.db or cfg.get("db_path") or default_db_path(project))
    python = args.python or sys.executable
    scope = args.scope or "local"
    use_db = scope == "global"
    if args.client is None:
        if not sys.stdin.isatty():
            print(
                "error: `cppgraph agent` needs --client in a non-interactive shell.",
                file=sys.stderr,
            )
            print("Use --client claude|codex|dsh|all.", file=sys.stderr)
            return 2
        selected = _choose_agent_clients()
        if selected is None:
            print("Cancelled.")
            return 0
        clients = selected
    else:
        clients = (
            ["claude", "codex", "dsh"]
            if args.client == "all"
            else [args.client]
        )
    out: list[str] = []
    for name in clients:
        if name == "claude":
            out.append(
                install_claude(
                    project,
                    python,
                    db,
                    print_only=args.print,
                    scope="user" if scope == "global" else "local",
                    use_db=use_db,
                )
            )
        elif name == "codex":
            out.append(
                install_codex(
                    project, python, db, print_only=args.print, use_db=use_db, replace=True
                )
            )
        elif name == "dsh":
            out.append(
                install_dsh(
                    project, python, db, print_only=args.print, use_db=use_db, replace=True
                )
            )
    print("\n".join(x for x in out if x))
    if not args.print:
        if scope == "local":
            print(
                "\nlocal: Claude uses local scope; Codex/DSH use a global entry "
                "without --db and the server discovers .cppgraph from the client's "
                "cwd. Start those clients in the project directory, or use --global."
            )
        else:
            print(f"\nglobal: a fixed DB is configured: {db}")
    if not os.path.isfile(db):
        print(
            f"warning: index not found: {db}; run `cppgraph init` and "
            "`cppgraph index` before using the MCP tools."
        )
    return 0


def _extra_project(args: argparse.Namespace) -> str:
    return os.path.abspath(args.project) if getattr(args, "project", None) else find_project_root()


def cmd_extra_add(args: argparse.Namespace) -> int:
    project = _extra_project(args)
    cfg = load_config(project)
    if not cfg:
        print("error: run `cppgraph init` before adding source sets.", file=sys.stderr)
        return 2
    roots = list(getattr(args, "source_dir", None) or []) + list(getattr(args, "glob", None) or [])
    if not roots:
        print("error: --source-dir or --glob is required.", file=sys.stderr)
        return 2
    raw = {
        "name": args.name or f"source-set-{len(source_set_config(cfg, project)) + 1}",
        "roots": roots,
        "include_dirs": list(args.include or []),
        "defines": list(args.define or []),
        "define_files": list(args.define_file or []),
        "undefines": list(args.undefine or []),
        "preinclude": list(args.preinclude or []),
        "excludes": list(args.exclude or []),
        "compile_db": args.compile_db,
        "compiler": args.compiler or "",
        "target": args.target or "",
        "std": args.std or "",
        "flags": list(args.flag or []),
        "template": args.template or "",
        "allow_external": bool(args.allow_external),
        "fallback_to_synthetic": bool(args.fallback_to_synthetic),
    }
    try:
        specs = normalize_source_sets([raw], project)
        if not specs[0]["roots"]:
            print(
                "error: no source root resolved; project-external roots need "
                "--allow-external.",
                file=sys.stderr,
            )
            return 2
        existing = source_set_config(cfg, project)
        merged = existing + specs
        cfg["source_sets"] = serialize_source_sets(merged, project)
        cfg.pop("extra_sources", None)
        save_config(project, cfg)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    spec = specs[0]
    print(f"Added source set {spec['name']!r}")
    print(f"  roots: {', '.join(spec['roots'])}")
    if spec.get("include_dirs"):
        print(f"  include: {', '.join(spec['include_dirs'])}")
    print("Run `cppgraph index` to update the graph.")
    return 0


def cmd_extra_list(args: argparse.Namespace) -> int:
    project = _extra_project(args)
    cfg = load_config(project)
    specs = source_set_config(cfg, project)
    if not specs:
        print("No source sets configured.")
        return 0
    for i, spec in enumerate(specs, 1):
        print(f"[{i}] {spec['name']}")
        print(f"    roots: {', '.join(spec['roots'])}")
        if spec.get("compile_db"):
            print(f"    compile_db: {spec['compile_db']}")
        if spec.get("include_dirs"):
            print(f"    include: {', '.join(spec['include_dirs'])}")
        if spec.get("defines"):
            print(f"    defines: {', '.join(spec['defines'])}")
        if spec.get("allow_external"):
            print("    allow_external: true")
    return 0


def cmd_extra_remove(args: argparse.Namespace) -> int:
    project = _extra_project(args)
    cfg = load_config(project)
    specs = source_set_config(cfg, project)
    needle = args.name_or_index
    index = None
    if str(needle).isdigit():
        n = int(needle) - 1
        if 0 <= n < len(specs):
            index = n
    if index is None:
        for i, spec in enumerate(specs):
            if spec["name"] == needle:
                index = i
                break
    if index is None:
        print(f"No source set named/indexed {needle!r}.", file=sys.stderr)
        return 2
    removed = specs.pop(index)
    cfg["source_sets"] = serialize_source_sets(specs, project)
    cfg.pop("extra_sources", None)
    save_config(project, cfg)
    print(f"Removed source set {removed['name']!r}. Run `cppgraph index` to clean its TUs.")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    from .project import (
        choose_auto_candidate,
        discover_auto_candidates,
        initialize,
        load_config,
    )

    project = os.path.abspath(args.project) if args.project else os.getcwd()
    if args.uvprojx and not args.keil:
        print("error: --uvprojx requires --keil", file=sys.stderr)
        return 2
    if args.auto:
        if args.compile_db:
            print("error: --auto cannot be combined with --compile-db", file=sys.stderr)
            return 2
        if args.uvprojx:
            print("error: use --auto or --uvprojx, not both", file=sys.stderr)
            return 2
        existing = load_config(project)
        if args.force or not existing:
            candidates = discover_auto_candidates(project, keil_only=args.keil)
            if not candidates:
                print(
                    f"error: --auto found no compile_commands.json or .uvprojx under {project}",
                    file=sys.stderr,
                )
                return 2
            if len(candidates) == 1:
                choice = candidates[0]
                print(f"auto: {choice['label']}: {choice['path']}")
            else:
                if not sys.stdin.isatty():
                    print(
                        f"error: --auto found {len(candidates)} compile inputs "
                        "but stdin is not interactive:",
                        file=sys.stderr,
                    )
                    for i, item in enumerate(candidates, 1):
                        print(
                            f"  [{i}] {item['label']:<24} {item['path']}",
                            file=sys.stderr,
                        )
                    print(
                        "Re-run with --compile-db <path>, or --keil --uvprojx <path>.",
                        file=sys.stderr,
                    )
                    return 2
                choice = choose_auto_candidate(candidates)
            if choice["kind"] == "compile_db":
                args.compile_db = choice["path"]
                args.keil = False
                args.uvprojx = None
            else:
                args.keil = True
                args.uvprojx = choice["path"]
    summary = initialize(
        project,
        compile_db=args.compile_db,
        keil=args.keil,
        uvprojx=args.uvprojx,
        target=args.target,
        force=args.force,
        excludes=args.exclude or [],
        max_file_mb=args.max_file_mb if args.max_file_mb is not None else 2.0,
        jobs=args.jobs or 0,
        sample=args.sample,
        source_encoding=args.source_encoding,
        source_sets=getattr(args, "extra_source", None),
    )
    cfg = summary["config"]
    if summary["already"]:
        print(f"cppgraph is already initialized in {project}")
        print(f"  config: {summary['config_path']}")
        print(f"  compile DB: {cfg.get('compile_db') or '(not set)'}")
        print(f"  index: {cfg.get('db_path')}")
        print("Use `cppgraph init --force` to rewrite the config.")
    else:
        print(f"Initialized {project}")
        print(f"  config: {summary['config_path']}")
        print(f"  compile DB: {cfg.get('compile_db') or '(not found)'}")
        print(f"  index: {cfg.get('db_path')}")
        print(f"  sources: {summary.get('sources', 0)}")
        print(f"  sample: {cfg.get('sample') or '(none)'}")
        print(f"  source encoding: {cfg.get('source_encoding') or 'default/auto'}")
        for warning in summary.get("warnings", []):
            print(f"  warning: {warning}")
        if not cfg.get("compile_db"):
            print("  (no compile DB: pass --compile-db, use --auto, or --keil for a Keil .uvprojx)")

    if args.index:
        if not cfg.get("compile_db"):
            print("Initial index skipped: no compile DB.")
        else:
            from .indexer import index_project

            print("Building initial index...")
            sys.stdout.flush()
            index_project(
                cfg["project"],
                compile_db=(cfg.get("compile_dbs") or cfg["compile_db"]),
                db_path=cfg["db_path"],
                jobs=cfg.get("jobs") or None,
                excludes=cfg.get("excludes") or [],
                max_file_mb=float(cfg.get("max_file_mb", 2.0)),
                source_encoding=cfg.get("source_encoding") or "",
                source_sets=source_set_config(cfg, cfg["project"]),
                global_macros=global_macro_config(cfg),
            )
    if not summary["already"]:
        print("Next:")
        print("  cppgraph check")
        if not args.index:
            print("  cppgraph index")
        print("  cppgraph agent --local")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    from .doctor import run_doctor

    project = os.path.abspath(args.project) if args.project else find_project_root()
    cfg = load_config(project)
    compile_db = args.compile_db or cfg.get("compile_db") or ""
    sample = args.sample or cfg.get("sample") or ""
    db = os.path.abspath(args.db or cfg.get("db_path") or default_db_path(project))
    code = run_doctor(
        project=project,
        sample=sample or None,
        compile_db=compile_db or None,
        python=args.python,
        db=db,
    )
    if code == 0:
        if os.path.isfile(db):
            try:
                q = Query(db, project=project)
                try:
                    print("\n" + q.status())
                finally:
                    q.close()
            except Exception as exc:
                print(f"\n(check: cannot read index: {exc})")
        else:
            print("\n(no index yet: run `cppgraph index`)")
    return code


def cmd_node(args: argparse.Namespace) -> int:
    if args.file:
        return _with_query(args, lambda q: q.file_view(args.file, args.start, args.end))
    if not args.symbol:
        print("node needs a symbol or --file")
        return 1
    return _with_query(args, lambda q: q.node(args.symbol))


def cmd_dataflow(args: argparse.Namespace) -> int:
    return _with_query(
        args,
        lambda q: q.dataflow(args.variable, args.function, args.depth, args.limit),
    )


def cmd_cycles(args: argparse.Namespace) -> int:
    q = Query(_find_db(args), project=getattr(args, "project", None))
    try:
        cycles = q.store.include_cycles(args.limit)
        print(q.render_cycles(cycles))
        return 1 if cycles else 0
    finally:
        q.close()


def cmd_version(args: argparse.Namespace) -> int:
    print(f"cppgraph {__version__}")
    return 0


def cmd_files(args: argparse.Namespace) -> int:
    return _with_query(args, lambda q: q.files(args.limit))


def cmd_uninit(args: argparse.Namespace) -> int:
    project = os.path.abspath(args.project or args.path or os.getcwd())
    app = os.path.join(project, ".cppgraph")
    if not os.path.isdir(app):
        print(f"Not initialized: {app}")
        return 0
    if not args.yes:
        try:
            answer = input(f"Delete {app} and its index? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("y", "yes"):
            print("Aborted.")
            return 1
    shutil.rmtree(app)
    print(f"Removed {app}")
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    from .install_clients import uninstall

    project = os.path.abspath(args.project) if args.project else find_project_root()
    if not args.yes:
        try:
            answer = input(f"Remove cppgraph from {args.client}? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("y", "yes"):
            print("Aborted.")
            return 1
    print(uninstall(args.client, project, scope=args.scope))
    return 0


COMPILE_DB_HELP = (
    "compile_commands.json or the build directory containing it; supplies "
    "include/define/target flags. It does NOT select which files to index "
    "(use --project / --exclude)."
)
EXTRA_SOURCE_HELP = (
    "Add source files/dirs not present in the main compile DB; repeatable. "
    "For per-set include/define/macro/exact DB use `cppgraph extra add`."
)
PATH_EPILOG = r"""Path options:
  --project      source root; also the index scope
  --compile-db   compile_commands.json or its build dir; per-file compile flags
  --db           cppgraph graph.db (SQLite index), not the compile database

Supplemental sources:
  --extra-source GLOB    add files outside the main compile DB; repeatable
  cppgraph extra add ... per-set include/define/macro/exact DB; see extra -h

Examples:
  cppgraph init --compile-db build --index
  cppgraph init --compile-db D:/proj/build/compile_commands.json
  cppgraph extra add --name foo --source-dir libs/foo/src --include libs/foo/include
"""
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cppgraph",
        usage="cppgraph <subcommand> [options] [positional arguments]",
        description="""Compiler-accurate C++ call graph for AI assistants (libclang, all in-process).

Command format:
  cppgraph <subcommand> [options] [positional arguments]

  <subcommand>           required; see the subcommands list below
  [options]              flags such as --project, --db, --depth
  [positional arguments] symbol/file arguments, e.g. path FROM TO
  -h, --help             show this help
  --version              show the installed version

Key path options (init/index):
  --project              source root; also the index scope
  --compile-db           compile_commands.json or its build dir; per-file
                         include/define/target flags (does NOT select files)
  --db                   cppgraph graph.db; the call-graph index (SQLite)

Supplemental sources:
  cppgraph extra add ...  index files not covered by the main compile DB

""",
        epilog="""Examples:
  cppgraph init --auto --index --jobs 4
  cppgraph status
  cppgraph path main send_data --max-depth 10
  cppgraph callers send_data --depth 2
  cppgraph node --file USER/main.c --start 1 --end 120
  cppgraph unresolved --file rs422.c
  cppgraph dataflow local --function bump --depth 2
  cppgraph extra add --name foo --source-dir libs/foo/src --include libs/foo/include
  cppgraph agent --local

If `cppgraph` is not on PATH, use:
  python -m cppgraph <subcommand> [options] [positional arguments]

Run `cppgraph <subcommand> -h` for subcommand-specific options.""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=f"cppgraph {__version__}")
    sub = p.add_subparsers(
        dest="command",
        required=True,
        title="subcommands",
        metavar="<subcommand>",
    )

    pinit = sub.add_parser(
        "init",
        help="Initialize the project (.cppgraph/config.json)",
        description="Initialize a C/C++ project and write .cppgraph/config.json.",
        epilog=PATH_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pinit.add_argument("--project", default=None, help="Source root; also the index scope (default: cwd)")
    pinit.add_argument("--compile-db", default=None, help=COMPILE_DB_HELP)
    pinit.add_argument("--keil", action="store_true", help="Generate the compile DB from a Keil .uvprojx")
    pinit.add_argument("--uvprojx", default=None, help="Specific Keil .uvprojx (with --keil)")
    pinit.add_argument("--target", default=None, help="Keil target name (with --keil)")
    pinit.add_argument("--auto", action="store_true", help="Auto-discover compile_commands.json / .uvprojx")
    pinit.add_argument("--force", action="store_true", help="Rewrite an existing config")
    pinit.add_argument("--index", action="store_true", help="Build the index after init")
    pinit.add_argument("--sample", default=None, help="Sample source for cppgraph check")
    pinit.add_argument("--exclude", action="append", default=[], help="Default exclude glob (repeatable)")
    pinit.add_argument("--max-file-mb", type=float, default=None)
    pinit.add_argument("--jobs", type=int, default=None)
    pinit.add_argument("--source-encoding", default=None, help="Source encoding, e.g. gbk/gb18030 (default: UTF-8/UTF-16 BOM)")
    pinit.add_argument("--extra-source", action="append", default=None, metavar="GLOB", help=EXTRA_SOURCE_HELP)
    pinit.set_defaults(func=cmd_init)

    pun = sub.add_parser("uninit", help="Remove .cppgraph/ from a project")
    pun.add_argument("path", nargs="?", default=None)
    pun.add_argument("--project", default=None)
    pun.add_argument("--yes", action="store_true")
    pun.set_defaults(func=cmd_uninit)

    pi = sub.add_parser(
        "index",
        help="Build or update the index (reads .cppgraph/config.json)",
        description="Build or update the C/C++ call-graph index.",
        epilog=PATH_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pi.add_argument("--project", default=None, help="Source root; also the index scope (default: cwd / config)")
    pi.add_argument("--compile-db", default=None, help=COMPILE_DB_HELP)
    pi.add_argument("--db", default=None, help="cppgraph graph.db (SQLite index), not the compile database")
    pi.add_argument("--jobs", type=int, default=None, help="Parser workers (default: config / CPU count, capped at 8)")
    pi.add_argument("--force", action="store_true", help="Re-parse every translation unit")
    pi.add_argument("--exclude", action="append", default=[], help="Additional glob to exclude (repeatable)")
    pi.add_argument("--max-file-mb", type=float, default=None, help="Skip files larger than this (default: config / 2.0)")
    pi.add_argument("--source-encoding", default=None, help="Source encoding, e.g. gbk/gb18030 (default: config or UTF-8)")
    pi.add_argument("--extra-source", action="append", default=None, metavar="GLOB", help=EXTRA_SOURCE_HELP)
    pi.add_argument("--quiet", action="store_true")
    pi.set_defaults(func=cmd_index)

    psync = sub.add_parser("sync", help="Sync changes since the last index (alias of incremental index)")
    psync.add_argument("--project", default=None)
    psync.add_argument("--compile-db", default=None, help=COMPILE_DB_HELP)
    psync.add_argument("--db", default=None, help="cppgraph graph.db (SQLite index), not the compile database")
    psync.add_argument("--jobs", type=int, default=None)
    psync.add_argument("--exclude", action="append", default=[])
    psync.add_argument("--max-file-mb", type=float, default=None)
    psync.add_argument("--source-encoding", default=None)
    psync.add_argument("--extra-source", action="append", default=None, metavar="GLOB", help=EXTRA_SOURCE_HELP)
    psync.add_argument("--quiet", action="store_true")
    psync.set_defaults(func=cmd_index, force=False)

    pcheck = sub.add_parser("check", help="Check environment, config, and index status")
    pcheck.add_argument("--project", default=None)
    pcheck.add_argument("--sample", default=None)
    pcheck.add_argument("--compile-db", default=None, help=COMPILE_DB_HELP)
    pcheck.add_argument("--python", default=None)
    pcheck.add_argument("--db", default=None)
    pcheck.set_defaults(func=cmd_check)

    ps = sub.add_parser("status", help="Show index health and pending files")
    ps.add_argument("--project", default=None)
    ps.add_argument("--db", default=None)
    ps.set_defaults(func=cmd_status)

    pfl = sub.add_parser("files", help="List indexed files")
    pfl.add_argument("--limit", type=int, default=200, help="0 = all")
    pfl.add_argument("--project", default=None)
    pfl.add_argument("--db", default=None)
    pfl.set_defaults(func=cmd_files)

    pq = sub.add_parser("search", help="Search symbols by name")
    pq.add_argument("query")
    pq.add_argument("--limit", type=int, default=15)
    pq.add_argument("--project", default=None)
    pq.add_argument("--db", default=None)
    pq.set_defaults(func=lambda a: _with_query(a, lambda q: q.search(a.query, a.limit)))

    pqy = sub.add_parser("query", help="Search for symbols (alias of search)")
    pqy.add_argument("query")
    pqy.add_argument("--limit", type=int, default=15)
    pqy.add_argument("--project", default=None)
    pqy.add_argument("--db", default=None)
    pqy.set_defaults(func=lambda a: _with_query(a, lambda q: q.search(a.query, a.limit)))

    pn = sub.add_parser("node", help="Show a symbol, or a file with line numbers + dependents")
    pn.add_argument("symbol", nargs="?", default=None)
    pn.add_argument("--file", default=None, help="Read a project file instead of a symbol")
    pn.add_argument("--start", type=int, default=None)
    pn.add_argument("--end", type=int, default=None)
    pn.add_argument("--project", default=None)
    pn.add_argument("--db", default=None)
    pn.set_defaults(func=cmd_node)

    pdf = sub.add_parser(
        "dataflow",
        help="Trace a variable's static declare/init/read/write chain",
        description=(
            "Trace a variable's static definition, initialization, writes, reads, "
            "and direct-call argument/return flows.\n\n"
            "Tracks locals, parameters, globals, and fields. Source ordering is static, "
            "not execution order; pointers/aliases, virtual dispatch, macros and templates "
            "are approximate or unresolved."
        ),
        epilog="""Examples:
  cppgraph dataflow local --function bump --depth 2
  cppgraph dataflow A::x --depth 3
  cppgraph dataflow g_total --depth 2
  cppgraph dataflow v --function main --limit 100
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pdf.add_argument("variable")
    pdf.add_argument("--function", default=None, help="Disambiguate a local/parameter by owner function")
    pdf.add_argument("--depth", type=int, default=1, help="Flow hops to follow upstream/downstream (0 = timeline only)")
    pdf.add_argument("--limit", type=int, default=50, help="Max timeline/flow entries (0 = all)")
    pdf.add_argument("--project", default=None)
    pdf.add_argument("--db", default=None)
    pdf.set_defaults(func=cmd_dataflow)

    for name, help_text in (("callers", "Who calls a symbol"), ("callees", "What a symbol calls")):
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("symbol")
        sp.add_argument("--depth", type=int, default=1)
        sp.add_argument("--limit", type=int, default=25)
        sp.add_argument("--project", default=None)
        sp.add_argument("--db", default=None)
        if name == "callers":
            sp.set_defaults(func=lambda a: _with_query(a, lambda q: q.callers(a.symbol, a.depth, a.limit)))
        else:
            sp.set_defaults(func=lambda a: _with_query(a, lambda q: q.callees(a.symbol, a.depth, a.limit)))

    pt = sub.add_parser("tree", help="Compact call tree")
    pt.add_argument("symbol")
    pt.add_argument("--direction", choices=["callees", "callers"], default="callees")
    pt.add_argument("--depth", type=int, default=3)
    pt.add_argument("--max-nodes", type=int, default=120)
    pt.add_argument("--max-children", type=int, default=25)
    pt.add_argument("--project", default=None)
    pt.add_argument("--db", default=None)
    pt.set_defaults(
        func=lambda a: _with_query(
            a,
            lambda q: q.call_tree(
                a.symbol, a.direction, a.depth, a.max_nodes, a.max_children
            ),
        )
    )

    pp = sub.add_parser("path", help="Shortest call paths between two symbols")
    pp.add_argument("from_symbol", metavar="FROM")
    pp.add_argument("to_symbol", metavar="TO")
    pp.add_argument("--max-paths", type=int, default=3)
    pp.add_argument("--max-depth", type=int, default=8)
    pp.add_argument("--project", default=None)
    pp.add_argument("--db", default=None)
    pp.set_defaults(
        func=lambda a: _with_query(
            a, lambda q: q.path(a.from_symbol, a.to_symbol, a.max_paths, a.max_depth)
        )
    )

    pim = sub.add_parser("impact", help="Impact of changing a symbol")
    pim.add_argument("symbol")
    pim.add_argument("--depth", type=int, default=2)
    pim.add_argument("--limit", type=int, default=30)
    pim.add_argument("--project", default=None)
    pim.add_argument("--db", default=None)
    pim.set_defaults(func=lambda a: _with_query(a, lambda q: q.impact(a.symbol, a.depth, a.limit)))

    pimpl = sub.add_parser("implementations", help="List derived/implementing types or method overrides")
    pimpl.add_argument("symbol")
    pimpl.add_argument("--project", default=None)
    pimpl.add_argument("--db", default=None)
    pimpl.set_defaults(func=lambda a: _with_query(a, lambda q: q.implementations(a.symbol)))

    paf = sub.add_parser("affected", help="Find tests/dependents affected by changed files")
    paf.add_argument("files", nargs="*", default=[])
    paf.add_argument("--tests-only", action="store_true")
    paf.add_argument("--project", default=None)
    paf.add_argument("--db", default=None)
    paf.set_defaults(func=lambda a: _with_query(a, lambda q: q.affected(a.files or None, a.tests_only)))

    pcy = sub.add_parser("cycles", help="List circular #include chains (exit 1 if any)")
    pcy.add_argument("--limit", type=int, default=50)
    pcy.add_argument("--project", default=None)
    pcy.add_argument("--db", default=None)
    pcy.set_defaults(func=cmd_cycles)

    pu = sub.add_parser("unresolved", help="List calls whose target could not be resolved")
    pu.add_argument("--limit", type=int, default=100, help="0 = all")
    pu.add_argument("--tu", default=None, help="Filter by translation unit")
    pu.add_argument("--file", default=None, help="Filter by call-site file")
    pu.add_argument("--project", default=None)
    pu.add_argument("--db", default=None)
    pu.set_defaults(
        func=lambda a: _with_query(
            a, lambda q: q.unresolved(a.limit, a.tu, a.file)
        )
    )

    pc = sub.add_parser("context", help="Token-budgeted context for a task")
    pc.add_argument("query")
    pc.add_argument("--max-files", type=int, default=6)
    pc.add_argument("--max-tokens", type=int, default=12000)
    pc.add_argument("--project", default=None)
    pc.add_argument("--db", default=None)
    pc.set_defaults(
        func=lambda a: _with_query(a, lambda q: q.context(a.query, a.max_files, a.max_tokens))
    )

    pex = sub.add_parser("explore", help="Explore an area: source + call paths (alias of context)")
    pex.add_argument("query", nargs="+")
    pex.add_argument("--max-files", type=int, default=6)
    pex.add_argument("--max-tokens", type=int, default=12000)
    pex.add_argument("--project", default=None)
    pex.add_argument("--db", default=None)
    pex.set_defaults(
        func=lambda a: _with_query(
            a, lambda q: q.context(" ".join(a.query), a.max_files, a.max_tokens)
        )
    )

    pm = sub.add_parser("mcp", help="Run the MCP stdio server")
    pm.add_argument("--db", default=None)
    pm.add_argument("--project", default=None)
    pm.set_defaults(func=cmd_mcp)

    pw = sub.add_parser("watch", help="Re-index on a polling interval")
    pw.add_argument("--project", default=".")
    pw.add_argument("--compile-db", default=None, help=COMPILE_DB_HELP)
    pw.add_argument("--db", default=None)
    pw.add_argument("--jobs", type=int, default=None)
    pw.add_argument("--exclude", action="append", default=[])
    pw.add_argument("--max-file-mb", type=float, default=2.0)
    pw.add_argument("--source-encoding", default=None)
    pw.add_argument("--extra-source", action="append", default=None, metavar="GLOB", help=EXTRA_SOURCE_HELP)
    pw.add_argument("--interval", type=float, default=5.0)
    pw.set_defaults(func=cmd_watch)

    pk = sub.add_parser("keil", help="Generate compile_commands.json from a Keil .uvprojx")
    pk.add_argument("--project", default=".")
    pk.add_argument("--uvprojx", default=None)
    pk.add_argument("--target", default=None, help="Keil target name (default: first target with sources)")
    pk.add_argument("--out", default=None, help="Output JSON (default: <project>/.cppgraph/compile_commands.json)")
    pk.add_argument("--print", action="store_true", help="Print JSON instead of writing a file")
    pk.set_defaults(func=cmd_keil)

    pd = sub.add_parser("doctor", help="Check Python/libclang/decryption and print client configs")
    pd.add_argument("--project", default=".")
    pd.add_argument("--sample", default=None, help="A source file to read and parse")
    pd.add_argument("--compile-db", default=None, help=COMPILE_DB_HELP)
    pd.add_argument("--python", default=None, help="Python executable to put in client configs")
    pd.add_argument("--db", default=None, help="Index path used in the printed MCP/client configs")
    pd.set_defaults(func=cmd_doctor)

    pin = sub.add_parser("install", help="Register the MCP server with Claude/Codex/DSH")
    pin.add_argument("--client", choices=["claude", "codex", "dsh", "all", "print"], default="all")
    pin.add_argument("--project", default=None)
    pin.add_argument("--python", default=None)
    pin.add_argument("--db", default=None)
    pin.add_argument("--print", action="store_true", help="Only print the configuration")
    pin.set_defaults(func=cmd_install)

    puni = sub.add_parser("uninstall", help="Remove cppgraph MCP config from Claude/Codex/DSH")
    puni.add_argument("--client", choices=["claude", "codex", "dsh", "all"], default="all")
    puni.add_argument("--scope", choices=["all", "project", "local", "user"], default="all")
    puni.add_argument("--project", default=None)
    puni.add_argument("--yes", action="store_true")
    puni.set_defaults(func=cmd_uninstall)

    pagent = sub.add_parser(
        "agent", help="Configure MCP clients (interactive menu by default)"
    )
    mode = pagent.add_mutually_exclusive_group()
    mode.add_argument("--local", dest="scope", action="store_const", const="local")
    mode.add_argument("--global", dest="scope", action="store_const", const="global")
    pagent.set_defaults(scope="local")
    pagent.add_argument(
        "--client",
        choices=["claude", "codex", "dsh", "all"],
        default=None,
        help="Client to configure; omit for an interactive menu",
    )
    pagent.add_argument("--project", default=None)
    pagent.add_argument("--python", default=None)
    pagent.add_argument("--db", default=None)
    pagent.add_argument("--print", action="store_true", help="Only print the configuration")
    pagent.set_defaults(func=cmd_agent)

    pex = sub.add_parser(
        "extra",
        help="Manage supplemental source sets (files not in the main compile DB)",
        description=(
            "Manage supplemental source sets: files not covered by the main "
            "compile_commands.json.\n\n"
            "Precedence: main compile DB -> source-set compile DB -> profile -> "
            "template -> nearest main TU."
        ),
        epilog="""Examples:
  cppgraph extra add --name foo --source-dir libs/foo/src --include libs/foo/include
  cppgraph extra add --name ext --source-dir D:/ext/src --allow-external --compile-db D:/ext/build/compile_commands.json
  cppgraph extra list
  cppgraph extra remove foo
  cppgraph index
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    exsub = pex.add_subparsers(dest="extra_action", required=True, metavar="<action>")

    pea = exsub.add_parser(
        "add",
        help="Add a supplemental source set",
        description=(
            "Add source roots outside the main compile DB. Header directories "
            "are include paths; headers are parsed through source TUs."
        ),
        epilog="""Examples:
  cppgraph extra add --name foo --source-dir libs/foo/src --include libs/foo/include
  cppgraph extra add --name ext --source-dir D:/ext/src --allow-external --compile-db D:/ext/build/compile_commands.json
  cppgraph extra add --name gen --glob "generated/**/*.c" --compiler arm-none-eabi-gcc --target arm-none-eabi
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pea.add_argument("--name", default=None)
    pea.add_argument("--project", default=None)
    pea.add_argument("--source-dir", action="append", default=[], metavar="DIR",
                     help="Source directory; recursive. Repeatable.")
    pea.add_argument("--glob", action="append", default=[], metavar="GLOB",
                     help="Source glob (recursive ** supported). Repeatable.")
    pea.add_argument("--include", action="append", default=[], metavar="DIR",
                     help="Include directory (-I) for this source set. Repeatable.")
    pea.add_argument("--define", action="append", default=[], metavar="NAME[=VALUE]",
                     help="Macro for this source set. Repeatable.")
    pea.add_argument("--define-file", action="append", default=[], metavar="FILE",
                     help="Macro file (text/JSON/simple #define). Repeatable.")
    pea.add_argument("--undefine", action="append", default=[], metavar="NAME")
    pea.add_argument("--preinclude", action="append", default=[], metavar="FILE",
                     help="Force-include header (-include). Repeatable.")
    pea.add_argument("--exclude", action="append", default=[], metavar="GLOB")
    pea.add_argument("--compile-db", default=None, metavar="FILE",
                     help="Exact external compile_commands.json; not generated from source.")
    pea.add_argument("--compiler", default=None,
                     help="Compiler for profile mode, e.g. arm-none-eabi-gcc")
    pea.add_argument("--target", default=None, help="Target triple for profile mode")
    pea.add_argument("--std", default=None, help="Language standard, e.g. gnu11 or c++17")
    pea.add_argument("--flag", action="append", default=[], metavar="FLAG",
                     help="Additional compiler flag for profile mode. Repeatable.")
    pea.add_argument("--template", default=None, metavar="FILE",
                     help="Use this real TU's flags as the template")
    pea.add_argument("--allow-external", action="store_true",
                     help="Allow roots outside the project directory")
    pea.add_argument("--fallback-to-synthetic", action="store_true",
                     help="Fall back to synthetic flags if the external compile DB is missing")
    pea.set_defaults(func=cmd_extra_add)

    pel = exsub.add_parser("list", help="List supplemental source sets")
    pel.add_argument("--project", default=None)
    pel.set_defaults(func=cmd_extra_list)

    per = exsub.add_parser("remove", help="Remove a supplemental source set")
    per.add_argument("name_or_index")
    per.add_argument("--project", default=None)
    per.set_defaults(func=cmd_extra_remove)

    pver = sub.add_parser("version", help="Print the installed cppgraph version")
    pver.set_defaults(func=cmd_version)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"cppgraph: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
