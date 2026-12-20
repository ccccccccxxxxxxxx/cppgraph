from __future__ import annotations

import argparse
import codecs
import json
import os
import re
import shutil
import sys
from pathlib import Path

from . import __version__
from .config import DEFAULT_BUDGET, default_db_path
from .extra_sources import (
    global_macro_config,
    normalize_source_sets,
    serialize_source_sets,
    source_set_config,
)
from .project import find_project_root, load_config, save_config
from .help_topics import GROUPS, GUIDES, MODES, NOTES, help_page
from .query import Query
from .report_options import OPTIONS, options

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

def _target_options(paths):
    paths.add_argument("--output-glob", help="Select compile commands by output or -o path glob")
    paths.add_argument("--gcc-driver", metavar="EXE",
                       help="Probe a trusted absolute GCC executable for target and system includes")

def _report_options(parser, command):
    for key, (kind, help_text) in OPTIONS[command].items():
        if kind is bool:
            kwargs = {"action": argparse.BooleanOptionalAction}
        elif isinstance(kind, list):
            kwargs = {"choices": kind}
        else:
            kwargs = {"type": kind}
        parser.add_argument("--" + key.replace("_", "-"), help=help_text, **kwargs)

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

def _memory_size(value):
    match = re.fullmatch(r"(\d+)([KMG]?)(?:IB|B)?", value.upper())
    if not match or int(match[1]) <= 0:
        raise argparse.ArgumentTypeError("use a positive size, e.g. 4096M or 8G")
    return int(match[1]) << (10 * ["", "K", "M", "G"].index(match[2]))

def _index_options(parser):
    parser.add_argument("--mode", choices=("basic", "standard"),
                        help="Graph only, or callable evidence (default for new indexes)")
    parser.add_argument("--memory-limit", type=_memory_size, default=DEFAULT_BUDGET,
                        help="Soft parser and writer memory budget (default: 8G)")
    parser.add_argument("--timeout", type=float, default=0, metavar="SECONDS",
                        help="Timeout per parser task (default: disabled)")

def _build_inputs(args, cfg):
    target = args.build_target
    db_path = args.db or cfg.get("db_path") or None
    if target:
        from .store import IndexVersionError, Store
        inputs = {}
        if Path(db_path).is_file():
            try:
                with Store(db_path) as previous:
                    inputs = json.loads(previous.meta_get("target_inputs") or "{}")
            except IndexVersionError:
                pass  # Re-supply named target inputs on a version change.
        compile_db = args.compile_db or inputs.get("compile_db")
        if not compile_db:
            raise ValueError("First index of a named target requires --compile-db")
        compile_db = os.path.abspath(compile_db)
        args.output_glob = args.output_glob or inputs.get("output_glob")
        if args.source_encoding is None and inputs.get("source_encoding") is not None:
            args.source_encoding = inputs["source_encoding"]
        if inputs.get("gcc_driver") and not args.gcc_driver:
            raise ValueError("Repeat --gcc-driver with a trusted compiler for this target")
    else:
        compile_db = _compile_db_value(args, cfg)
    return compile_db, db_path

def cmd_index(args: argparse.Namespace) -> int:
    from .indexer import index_project

    project = os.path.abspath(args.project) if args.project else find_project_root()
    cfg = load_config(project)
    target = args.build_target
    compile_db, db_path = _build_inputs(args, cfg)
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
        build_target=target, output_glob=args.output_glob, gcc_driver=args.gcc_driver,
        mode=args.mode, memory_limit=args.memory_limit, timeout=args.timeout,
        excludes=excludes,
        max_file_mb=max_file_mb,
        source_encoding=source_encoding,
        source_sets=source_sets,
        global_macros=global_macro_config(cfg),
        quiet=args.quiet,
        log_path=(os.path.join(project, ".cppgraph", "index.log") if args.log == "" else args.log),
    )
    if args.source_encoding is not None and cfg and not target:
        cfg["source_encoding"] = source_encoding
        save_config(project, cfg)
    if args.quiet:
        print(
            f"indexed {summary['dirty']} TU -> {summary['db']} "
            f"({summary['nodes']} nodes, {summary['edges']} edges, "
            f"{summary['partial']} partial, {summary['failed']} failed, "
            f"{summary['missing_sources']} missing, mode={summary['mode']}, resumed={summary['resumed']})"
        )
        if summary.get("toolchain_diagnostics"):
            print(
                f"warning: {summary['toolchain_diagnostics']} toolchain diagnostics "
                f"in {summary['toolchain_tus']} TU(s); not counted as project errors"
            )
            print("hint: cppgraph diagnostics --origin toolchain")
    return 0

def cmd_status(args: argparse.Namespace) -> int:
    return _with_query(args, lambda q: q.status(**options("status", vars(args))))

def cmd_watch(args: argparse.Namespace) -> int:
    from .indexer import watch

    project = os.path.abspath(args.project) if args.project else os.getcwd()
    cfg = load_config(project)
    compile_db, db_path = _build_inputs(args, cfg)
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
        compile_db=compile_db, db_path=db_path,
        build_target=args.build_target, output_glob=args.output_glob, gcc_driver=args.gcc_driver,
        jobs=args.jobs or cfg.get("jobs"),
        excludes=args.exclude or cfg.get("excludes") or [],
        max_file_mb=args.max_file_mb,
        source_encoding=source_encoding,
        source_sets=normalize_source_sets(raw_sets or [], project),
        global_macros=global_macro_config(cfg),
        interval=args.interval, mode=args.mode, memory_limit=args.memory_limit, timeout=args.timeout,
    )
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

def _mcp_clients(args: argparse.Namespace) -> list[str] | None:
    if args.client is None:
        if not sys.stdin.isatty():
            print(
                "error: cppgraph mcp needs --client in a non-interactive shell.",
                file=sys.stderr,
            )
            print("Use --client claude|codex|dsh|all.", file=sys.stderr)
            return None
        selected = _choose_agent_clients()
        if selected is None:
            print("Cancelled.")
            return []
        return selected
    return ["claude", "codex", "dsh"] if args.client == "all" else [args.client]

def _install_mcp_clients(clients: list[str], python: str, db: str | None,
                          print_only: bool) -> list[str]:
    from .install_clients import install_claude, install_codex, install_dsh

    out: list[str] = []
    use_db = db is not None
    for name in clients:
        if name == "claude":
            out.append(install_claude(os.getcwd(), python, db, print_only=print_only,
                                      scope="user", use_db=use_db))
        elif name == "codex":
            out.append(install_codex(os.getcwd(), python, db, print_only=print_only,
                                     use_db=use_db, replace=True, scope="user"))
        elif name == "dsh":
            out.append(install_dsh(os.getcwd(), python, db, print_only=print_only,
                                   use_db=use_db, replace=True))
    return out

def cmd_mcp_reload(args: argparse.Namespace) -> int:
    clients = _mcp_clients(args)
    if clients is None:
        return 2
    if not clients:
        return 0
    python = args.python or sys.executable
    db = os.path.abspath(args.db) if args.db else None
    out = _install_mcp_clients(clients, python, db, args.print)
    print(chr(10).join(x for x in out if x))
    if not args.print:
        print(chr(10) + "Registered user-level MCP configuration. Projects are resolved through "
              "MCP workspace roots or the optional projectPath argument.")
        if db:
            print(f"Pinned DB (explicit --db): {db}")
            if not os.path.isfile(db):
                print(f"warning: index not found: {db}; run cppgraph init and cppgraph index.")
    return 0

def cmd_mcp_uninstall(args: argparse.Namespace) -> int:
    from .install_clients import uninstall
    from .project import find_project_root

    clients = _mcp_clients(args)
    if clients is None:
        return 2
    if not clients:
        return 0
    if not args.yes:
        if not sys.stdin.isatty():
            print("error: cppgraph mcp uninstall needs --yes in a non-interactive shell.",
                  file=sys.stderr)
            return 2
        try:
            answer = input("Remove cppgraph MCP from " + ", ".join(clients) + "? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("y", "yes"):
            print("Aborted.")
            return 1
    project = find_project_root()
    for name in clients:
        print(uninstall(name, project, scope="all"))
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
                mode=args.mode, memory_limit=args.memory_limit, timeout=args.timeout,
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

    if not getattr(args, "no_mcp", False) and sys.stdin.isatty():
        print()
        selected = _choose_agent_clients()
        if selected:
            out = _install_mcp_clients(selected, sys.executable, None, False)
            print(chr(10).join(x for x in out if x))
            print("Registered user-level MCP config. Projects are resolved through MCP workspace roots or projectPath.")
        else:
            print("MCP registration skipped.")
    return 0

def cmd_change_impact(args: argparse.Namespace) -> int:
    from .change_impact import (
        ChangeImpactError,
        analyze_change_report,
        load_diff_report,
        render_text,
    )

    try:
        report = load_diff_report(args.diff)
        result = analyze_change_report(
            report,
            project=args.project,
            db_path=args.db,
            depth=args.depth,
            limit=args.limit,
            max_symbols=args.max_symbols,
        )
    except ChangeImpactError as exc:
        print(f"cppgraph change-impact: error: {exc}", file=sys.stderr)
        return 2
    text = (json.dumps(result, ensure_ascii=False, indent=2) + chr(10)) if args.format == "json" else render_text(result)
    if args.output:
        try:
            Path(args.output).write_text(text, encoding="utf-8", newline=chr(10))
        except OSError as exc:
            print(f"cppgraph change-impact: error: cannot write {args.output}: {exc}", file=sys.stderr)
            return 2
    else:
        sys.stdout.write(text)
        sys.stdout.flush()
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
        print("show needs a symbol or --file")
        return 1
    return _with_query(args, lambda q: q.node(args.symbol, **options("node", vars(args))))

def cmd_references(args: argparse.Namespace) -> int:
    return _with_query(
        args,
        lambda q: q.references(args.symbol, limit=args.limit, **options("references", vars(args))),
    )

def cmd_ast(args: argparse.Namespace) -> int:
    return _with_query(
        args,
        lambda q: q.ast(
            args.symbol, file=args.file, line=args.line, column=args.column,
            depth=args.depth, limit=args.limit, **options("ast", vars(args)),
        ),
    )

def cmd_declarations(args: argparse.Namespace) -> int:
    return _with_query(
        args,
        lambda q: q.declarations(args.symbol, **options("declarations", vars(args))),
    )

def cmd_type_definition(args: argparse.Namespace) -> int:
    return _with_query(
        args,
        lambda q: q.type_definition(args.symbol, **options("type_definition", vars(args))),
    )

def cmd_type_hierarchy(args: argparse.Namespace) -> int:
    return _with_query(
        args,
        lambda q: q.type_hierarchy(
            args.symbol, depth=args.depth, limit=args.limit,
            **options("type_hierarchy", vars(args)),
        ),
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

COMPILE_DB_HELP = (
    "compile_commands.json or its directory. Provides files and compiler flags. "
    "It does NOT select which files survive --project and --exclude filters."
)
EXTRA_SOURCE_HELP = (
    "Add source files/dirs not present in the main compile DB; repeatable. "
    "For per-set include/define/macro/exact DB use `cppgraph sources add`."
)
PATH_EPILOG = r"""Path options:
  --project      source root; also the index scope
  --compile-db   compile_commands.json or its build dir; per-file compile flags
  --db           cppgraph graph.db (SQLite index), not the compile database

Supplemental sources:
  --extra-source GLOB    add files outside the main compile DB; repeatable
  cppgraph sources add ... per-set include/define/macro/exact DB; see sources -h

Examples:
  cppgraph init --compile-db build --index
  cppgraph init --compile-db D:/proj/build/compile_commands.json
  cppgraph sources add --name foo --source-dir libs/foo/src --include libs/foo/include
"""
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cppgraph",
        usage="cppgraph <subcommand> [options] [positional arguments]",
        description=f"""cppgraph {__version__}  |  C/C++ code navigation

Command format:
  cppgraph init --auto       Configure the current project
  cppgraph index -j 4 --log  Build or refresh the index
  cppgraph status            Check results and diagnostics
  cppgraph help <command>    Show detailed usage, e.g. cppgraph help tree

{MODES}""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=f"cppgraph {__version__}")
    sub = p.add_subparsers(dest="command", required=True, help=argparse.SUPPRESS)
    descriptions = {}
    examples = {
        "search": "search send_data -n 10",
        "show": "show main\n  cppgraph show --file src/main.c --start 10 --end 40",
        "callers": "callers send_data -d 2",
        "callees": "callees main -d 2",
        "tree": "tree main -d 3\n  cppgraph tree send_data --direction callers",
        "path": "path main send_data --max-depth 10",
        "context": "context motor control --max-files 4",
        "impact": "impact send_data -d 2",
        "affected": "affected src/main.c --tests-only",
        "watch": "watch --interval 10 -j 4",
        "keil": "keil --uvprojx USER/Project.uvprojx",
        "mcp": "mcp reload --client all",
    }

    def command(name, *, help, **kwargs):
        descriptions[name] = help
        kwargs.setdefault("description", help)
        if name in NOTES:
            kwargs["description"] += "\n" + NOTES[name]
        kwargs.setdefault("formatter_class", argparse.RawDescriptionHelpFormatter)
        if name in examples:
            kwargs.setdefault("epilog", "Examples:\n  cppgraph " + examples[name])
        return sub.add_parser(name, **kwargs)

    pinit = command(
        "init",
        help="Initialize the project (.cppgraph/config.json)",
        description="Initialize a C/C++ project and write .cppgraph/config.json.",
        epilog=PATH_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pinit.add_argument("-p", "--project", metavar="DIR", default=None, help="Source root; also the index scope (default: cwd)")
    pinit.add_argument("--compile-db", default=None, help=COMPILE_DB_HELP)
    pinit.add_argument("--keil", action="store_true", help="Generate the compile DB from a Keil .uvprojx")
    pinit.add_argument("--uvprojx", default=None, help="Specific Keil .uvprojx (with --keil)")
    pinit.add_argument("--target", default=None, help="Keil target name (with --keil)")
    pinit.add_argument("--auto", action="store_true", help="Auto-discover compile_commands.json / .uvprojx")
    pinit.add_argument("--force", action="store_true", help="Rewrite an existing config")
    pinit.add_argument("--index", action="store_true", help="Build the index after init")
    pinit.add_argument("--sample", default=None, help="Sample source for cppgraph check")
    pinit.add_argument("--exclude", action="append", default=[], help="Default exclude glob (repeatable)")
    pinit.add_argument("--max-file-mb", type=float, default=None, help="Maximum source size in MB")
    _index_options(pinit)
    pinit.add_argument("-j", "--jobs", type=int, default=None, help="Number of parallel parser workers")
    pinit.add_argument("--source-encoding", default=None, help="Source encoding, e.g. gbk/gb18030 (default: UTF-8/UTF-16 BOM)")
    pinit.add_argument("--extra-source", action="append", default=None, metavar="GLOB", help=EXTRA_SOURCE_HELP)
    pinit.add_argument("--no-mcp", action="store_true", help="Skip the interactive MCP client registration prompt")
    pinit.set_defaults(func=cmd_init)

    pun = command("uninit", help="Remove .cppgraph/ from a project")
    pun.add_argument("path", nargs="?", default=None, help="Project directory (default: current directory)")
    pun.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pun.add_argument("--yes", action="store_true", help="Skip the confirmation prompt")
    pun.set_defaults(func=cmd_uninit)

    pi = command(
        "index", usage="cppgraph index [options]",
        help="Build or update the index",
        description=(
            "Index changed C/C++ sources using .cppgraph/config.json.\n"
            "Parse and Write count files separately. Long waits show a status every 10s.\n\n"
            + MODES + "\nSee cppgraph help performance and cppgraph help recovery."
        ),
        epilog="""Examples:
  cppgraph index --log
  cppgraph index --jobs 4 --log logs/build.log
  cppgraph index --mode standard --memory-limit 8G --timeout 600
  cppgraph index --target debug --compile-db build/debug
  cppgraph index --quiet --log
  cppgraph index --compile-db D:/proj/build/compile_commands.json""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    output = pi.add_argument_group("Progress and logs")
    output.add_argument("--log", nargs="?", const="", metavar="FILE",
                        help="Append timestamped UTF-8 logs, file paths and diagnostics "
                             "(default: PROJECT/.cppgraph/index.log). Relative paths use the current directory.")
    output.add_argument("-q", "--quiet", action="store_true",
                        help="Print only the final summary. File logging stays enabled when requested.")
    run = pi.add_argument_group("Indexing")
    run.add_argument("-j", "--jobs", type=int, metavar="N",
                     help="Parallel parsers (default: config or up to 8 CPUs)")
    _index_options(run)
    run.add_argument("--force", action="store_true", help="Re-parse every translation unit")
    run.add_argument("--max-file-mb", type=float, metavar="MB",
                     help="Skip larger source files (default: config or 2 MB)")
    run.add_argument("--source-encoding", metavar="ENC",
                     help="Source encoding, e.g. gbk or gb18030")
    paths = pi.add_argument_group("Project and files")
    paths.add_argument("-p", "--project", metavar="DIR", help="Source root (default: detected project)")
    paths.add_argument("--compile-db", metavar="PATH", help=COMPILE_DB_HELP)
    _target_options(paths)
    paths.add_argument("--db", metavar="FILE",
                       help="SQLite graph index, not the compile database")
    paths.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                       help="Exclude matching files (repeatable, overrides configured patterns)")
    paths.add_argument("--extra-source", action="append", metavar="GLOB", help=EXTRA_SOURCE_HELP)
    pi.set_defaults(func=cmd_index)

    pcheck = command("check", help="Check environment, config, and index status")
    pcheck.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pcheck.add_argument("--sample", default=None, help="Source file to test parsing")
    pcheck.add_argument("--compile-db", default=None, help=COMPILE_DB_HELP)
    pcheck.add_argument("--python", default=None, help="Python executable for client configuration")
    pcheck.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    pcheck.set_defaults(func=cmd_check)

    ps = command("status", help="Show index health and pending files")
    ps.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    ps.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    _report_options(ps, "status")
    ps.set_defaults(func=cmd_status)

    pfl = command("files", help="List indexed files")
    pfl.add_argument("-n", "--limit", metavar="N", type=int, default=200, help="0 = all")
    pfl.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pfl.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    pfl.set_defaults(func=cmd_files)

    pq = command("search", help="Search symbols by name")
    pq.add_argument("query", help="Symbol or search text")
    pq.add_argument("-n", "--limit", metavar="N", type=int, default=15, help="Maximum results (default: %(default)s)")
    pq.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pq.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    pq.set_defaults(func=lambda a: _with_query(a, lambda q: q.search(a.query, a.limit)))

    pn = command("show", help="Show a symbol, or a file with line numbers + dependents")
    pn.add_argument("symbol", nargs="?", default=None, help='Symbol name, e.g. main, "struct Item" or "typedef Item"')
    pn.add_argument("--file", default=None, help="Read a project file instead of a symbol")
    pn.add_argument("--start", type=int, default=None, help="First source line (1-based)")
    pn.add_argument("--end", type=int, default=None, help="Last source line, inclusive")
    pn.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pn.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    _report_options(pn, "node")
    pn.set_defaults(func=cmd_node)

    pr = command("references", help="Find all references to a symbol (like IDE Find All References)")
    pr.add_argument("symbol", help="Symbol name, e.g. A::member or a local variable name")
    pr.add_argument("-n", "--limit", metavar="N", type=int, default=50,
                    help="Max reference sites to show (default: %(default)s)")
    pr.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pr.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    _report_options(pr, "references")
    pr.set_defaults(func=cmd_references)

    pa = command("ast", help="Inspect the Clang AST for a symbol, file, or source line")
    pa.add_argument("symbol", nargs="?", default=None,
                    help="Symbol name from the index (optional if --file is given)")
    pa.add_argument("--file", metavar="PATH", help="Parse this translation unit or indexed header")
    pa.add_argument("--line", type=int, metavar="N", help="Show the AST node at this line (with --file)")
    pa.add_argument("--column", type=int, metavar="N", help="Optional column for --line disambiguation")
    pa.add_argument("-d", "--depth", type=int, default=2, help="Tree depth to show (default: %(default)s)")
    pa.add_argument("-n", "--limit", type=int, default=80, help="Maximum AST nodes to show (default: %(default)s)")
    pa.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pa.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    _report_options(pa, "ast")
    pa.set_defaults(func=cmd_ast)

    pdecl = command("declarations", help="Show declaration/prototype and definition sites for a symbol")
    pdecl.add_argument("symbol", help="Symbol name, e.g. helper or A::member")
    pdecl.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pdecl.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    _report_options(pdecl, "declarations")
    pdecl.set_defaults(func=cmd_declarations)

    ptd = command("type-definition", help="Go to the definition of a symbol's declared type")
    ptd.add_argument("symbol", help="Symbol or variable name, e.g. Holder::ptr")
    ptd.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    ptd.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    _report_options(ptd, "type_definition")
    ptd.set_defaults(func=cmd_type_definition)

    pth = command("type-hierarchy", help="Show base types and derived types for a class or struct")
    pth.add_argument("symbol", help="Class or struct name, e.g. Derived")
    pth.add_argument("-d", "--depth", type=int, default=4, help="Hierarchy depth to show (default: %(default)s)")
    pth.add_argument("-n", "--limit", type=int, default=100, help="Maximum hierarchy nodes to show (default: %(default)s)")
    pth.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pth.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    _report_options(pth, "type_hierarchy")
    pth.set_defaults(func=cmd_type_hierarchy)

    for name, help_text in (("callers", "Who calls a symbol"), ("callees", "What a symbol calls")):
        sp = command(name, help=help_text)
        sp.add_argument("symbol", help="Symbol name, e.g. main or Motor::start")
        sp.add_argument("-d", "--depth", metavar="N", type=int, default=1, help="Number of hops (default: %(default)s)")
        sp.add_argument("-n", "--limit", metavar="N", type=int, default=25, help="Maximum results (default: %(default)s)")
        sp.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
        sp.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
        _report_options(sp, name)
        if name == "callers":
            sp.set_defaults(func=lambda a: _with_query(a, lambda q: q.callers(a.symbol, a.depth, a.limit, **options("callers", vars(a)))))
        else:
            sp.set_defaults(func=lambda a: _with_query(a, lambda q: q.callees(a.symbol, a.depth, a.limit, **options("callees", vars(a)))))

    pt = command("tree", help="Compact call tree")
    pt.add_argument("symbol", help="Symbol name, e.g. main or Motor::start")
    pt.add_argument("--direction", choices=["callees", "callers"], default="callees", help="Follow callers or callees (default: %(default)s)")
    pt.add_argument("-d", "--depth", metavar="N", type=int, default=3, help="Number of hops (default: %(default)s)")
    pt.add_argument("--max-nodes", type=int, default=120, help="Maximum total nodes (default: %(default)s)")
    pt.add_argument("--max-children", type=int, default=25, help="Children per node (default: %(default)s)")
    pt.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pt.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    _report_options(pt, "call_tree")
    pt.set_defaults(
        func=lambda a: _with_query(
            a,
            lambda q: q.call_tree(
                a.symbol, a.direction, a.depth, a.max_nodes, a.max_children, **options("call_tree", vars(a))
            ),
        )
    )

    pp = command("path", help="Shortest call paths between two symbols")
    pp.add_argument("from_symbol", metavar="FROM", help="Starting function (caller)")
    pp.add_argument("to_symbol", metavar="TO", help="Destination function (callee)")
    pp.add_argument("--max-paths", type=int, default=3, help="Maximum paths to return (default: %(default)s)")
    pp.add_argument("--max-depth", type=int, default=8, help="Maximum call depth (default: %(default)s)")
    pp.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pp.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    pp.set_defaults(
        func=lambda a: _with_query(
            a, lambda q: q.path(a.from_symbol, a.to_symbol, a.max_paths, a.max_depth)
        )
    )

    pim = command("impact", help="Impact of changing a symbol")
    pim.add_argument("symbol", help="Symbol name, e.g. main or Motor::start")
    pim.add_argument("-d", "--depth", metavar="N", type=int, default=2, help="Number of hops (default: %(default)s)")
    pim.add_argument("-n", "--limit", metavar="N", type=int, default=30, help="Maximum results (default: %(default)s)")
    pim.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pim.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    pim.set_defaults(func=lambda a: _with_query(a, lambda q: q.impact(a.symbol, a.depth, a.limit)))

    pimpl = command("implementations", help="List derived/implementing types or method overrides")
    pimpl.add_argument("symbol", help="Symbol name, e.g. main or Motor::start")
    pimpl.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pimpl.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    pimpl.set_defaults(func=lambda a: _with_query(a, lambda q: q.implementations(a.symbol)))

    paf = command("affected", help="Find tests/dependents affected by changed files")
    paf.add_argument("files", nargs="*", default=[], help="Changed files (default: detect changes)")
    paf.add_argument("--tests-only", action="store_true", help="Only show affected test files")
    paf.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    paf.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    paf.set_defaults(func=lambda a: _with_query(a, lambda q: q.affected(a.files or None, a.tests_only)))

    pci = command("change-impact", help="Map a CodeDiff JSON report to cppgraph impact candidates")
    pci.add_argument("--diff", required=True, metavar="FILE", help="CodeDiff JSON report path, or - for stdin")
    pci.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory (default: report root_new)")
    pci.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    pci.add_argument("-d", "--depth", metavar="N", type=int, default=2, help="Reverse call-graph hops (default: %(default)s)")
    pci.add_argument("-n", "--limit", metavar="N", type=int, default=30, help="Maximum candidates per level (default: %(default)s)")
    pci.add_argument("--max-symbols", metavar="N", type=int, default=100, help="Maximum changed symbols to inspect (default: %(default)s)")
    pci.add_argument("--format", choices=["text", "json"], default="text", help="Output format (default: %(default)s)")
    pci.add_argument("--output", metavar="FILE", default=None, help="Write the report to FILE instead of stdout")
    pci.set_defaults(func=cmd_change_impact)

    pcy = command("cycles", help="List circular #include chains (exit 1 if any)")
    pcy.add_argument("-n", "--limit", metavar="N", type=int, default=50, help="Maximum results (default: %(default)s)")
    pcy.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pcy.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    pcy.set_defaults(func=cmd_cycles)

    pu = command("unresolved", help="Audit unresolved calls by category and inspect indirect targets")
    pu.add_argument("-n", "--limit", metavar="N", type=int, default=100, help="0 = all")
    pu.add_argument("--tu", default=None, help="Filter by translation unit")
    pu.add_argument("--file", default=None, help="Filter by call-site file")
    pu.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pu.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    _report_options(pu, "unresolved")
    pu.set_defaults(
        func=lambda a: _with_query(
            a, lambda q: q.unresolved(a.limit, a.tu, a.file, **options("unresolved", vars(a)))
        )
    )

    pd = command("diagnostics", help="Inspect compiler diagnostics by file, function or TU")
    _report_options(pd, "diagnostics")
    pd.add_argument("-p", "--project", metavar="DIR", help="Project root directory")
    pd.add_argument("--db", help="SQLite index file")
    pd.add_argument("-n", "--limit", type=int, default=50, help="Maximum records (0 = all)")
    pd.set_defaults(func=lambda a: _with_query(
        a, lambda q: q.diagnostics(limit=a.limit, **options("diagnostics", vars(a)))))

    pc = command("context", help="Token-budgeted context for a task")
    pc.add_argument("query", nargs="+", help="Symbol or search text")
    pc.add_argument("--max-files", type=int, default=6, help="Maximum source files (default: %(default)s)")
    pc.add_argument("--max-tokens", type=int, default=12000, help="Approximate token budget (default: %(default)s)")
    pc.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pc.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    pc.set_defaults(
        func=lambda a: _with_query(a, lambda q: q.context(" ".join(a.query), a.max_files, a.max_tokens))
    )

    pm = command("mcp", help="Manage user-level MCP client registration")
    msub = pm.add_subparsers(dest="mcp_action", required=True, metavar="<action>")

    pmr = msub.add_parser(
        "reload",
        help="Re-register the user-level MCP configuration",
        description="Re-register the cppgraph MCP server in Claude/Codex/DSH user-level config. "
                    "The generated config is project-neutral and does not pin a database.",
        epilog="Examples:\n  cppgraph mcp reload --client all\n  cppgraph mcp reload --client claude --print",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pmr.add_argument("--client", choices=["claude", "codex", "dsh", "all"], default=None,
                     help="MCP client; omit for an interactive menu")
    pmr.add_argument("--python", default=None, help="Python executable for client configuration")
    pmr.add_argument("--db", default=None,
                     help="Optional pinned SQLite index; omit for project-neutral MCP configuration")
    pmr.add_argument("--print", action="store_true", help="Only print the configuration")
    pmr.set_defaults(func=cmd_mcp_reload)

    pmu = msub.add_parser(
        "uninstall",
        help="Remove cppgraph MCP registration",
        description="Remove cppgraph from Claude/Codex/DSH configuration, including legacy "
                    "project-level entries in the current project.",
        epilog="Examples:\n  cppgraph mcp uninstall --client all --yes\n  cppgraph mcp uninstall --client dsh",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pmu.add_argument("--client", choices=["claude", "codex", "dsh", "all"], default=None,
                     help="MCP client; omit for an interactive menu")
    pmu.add_argument("--yes", action="store_true", help="Skip the confirmation prompt")
    pmu.set_defaults(func=cmd_mcp_uninstall)

    pw = command("watch", help="Re-index on a polling interval")
    _index_options(pw)
    _target_options(pw)
    pw.add_argument("-p", "--project", metavar="DIR", default=".", help="Project root directory")
    pw.add_argument("--compile-db", default=None, help=COMPILE_DB_HELP)
    pw.add_argument("--db", default=None, help="SQLite index file (default: project configuration)")
    pw.add_argument("-j", "--jobs", type=int, default=None, help="Number of parallel parser workers")
    pw.add_argument("--exclude", action="append", default=[], help="Exclude files matching this glob (repeatable)")
    pw.add_argument("--max-file-mb", type=float, default=2.0, help="Maximum source size in MB")
    pw.add_argument("--source-encoding", default=None, help="Source encoding, e.g. gb18030")
    pw.add_argument("--extra-source", action="append", default=None, metavar="GLOB", help=EXTRA_SOURCE_HELP)
    pw.add_argument("--interval", type=float, default=5.0, help="Seconds between checks (default: %(default)s)")
    pw.set_defaults(func=cmd_watch)

    pk = command("keil", help="Generate compile_commands.json from a Keil .uvprojx")
    pk.add_argument("-p", "--project", metavar="DIR", default=".", help="Project root directory")
    pk.add_argument("--uvprojx", default=None, help="Path to the Keil project file")
    pk.add_argument("--target", default=None, help="Keil target name (default: first target with sources)")
    pk.add_argument("--out", default=None, help="Output JSON (default: <project>/.cppgraph/compile_commands.json)")
    pk.add_argument("--print", action="store_true", help="Print JSON instead of writing a file")
    pk.set_defaults(func=cmd_keil)

    pd = command("doctor", help="Check Python/libclang/decryption and print client configs")
    pd.add_argument("-p", "--project", metavar="DIR", default=".", help="Project root directory")
    pd.add_argument("--sample", default=None, help="A source file to read and parse")
    pd.add_argument("--compile-db", default=None, help=COMPILE_DB_HELP)
    pd.add_argument("--python", default=None, help="Python executable to put in client configs")
    pd.add_argument("--db", default=None, help="Index path used in the printed MCP/client configs")
    pd.set_defaults(func=cmd_doctor)

    pex = command(
        "sources",
        help="Manage additional source files (add, list, remove)",
        description=(
            "Manage supplemental source sets: files not covered by the main "
            "compile_commands.json.\n\n"
            "Precedence: main compile DB -> source-set compile DB -> profile -> "
            "template -> nearest main TU."
        ),
        epilog="""Examples:
  cppgraph sources add --name foo --source-dir libs/foo/src --include libs/foo/include
  cppgraph sources add --name ext --source-dir D:/ext/src --allow-external --compile-db D:/ext/build/compile_commands.json
  cppgraph sources list
  cppgraph sources remove foo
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
  cppgraph sources add --name foo --source-dir libs/foo/src --include libs/foo/include
  cppgraph sources add --name ext --source-dir D:/ext/src --allow-external --compile-db D:/ext/build/compile_commands.json
  cppgraph sources add --name gen --glob "generated/**/*.c" --compiler arm-none-eabi-gcc --target arm-none-eabi
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pea.add_argument("--name", default=None, help="Source set name")
    pea.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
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
    pea.add_argument("--undefine", action="append", default=[], metavar="NAME", help="Remove a macro definition (repeatable)")
    pea.add_argument("--preinclude", action="append", default=[], metavar="FILE",
                     help="Force-include header (-include). Repeatable.")
    pea.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="Exclude files matching this glob (repeatable)")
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
    pel.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    pel.set_defaults(func=cmd_extra_list)

    per = exsub.add_parser("remove", help="Remove a supplemental source set")
    per.add_argument("name_or_index", help="Source set name or index from cppgraph sources list")
    per.add_argument("-p", "--project", metavar="DIR", default=None, help="Project root directory")
    per.set_defaults(func=cmd_extra_remove)

    pver = command("version", help="Print the installed cppgraph version")
    pver.set_defaults(func=cmd_version)

    for name in ("index search show callers callees tree path impact implementations affected cycles "
                 "context unresolved diagnostics files status references ast watch").split():
        sub.choices[name].add_argument("--target", dest="build_target", metavar="NAME",
                                       help="Use a separate named build index (first index requires --compile-db)")

    lines = ["subcommands:"]
    for title, names in GROUPS.items():
        lines.append(f"\n{title}:")
        lines.extend(f"  {key:17} {descriptions[key]}" for key in names.split())
    lines.extend(["", "Examples:", "  cppgraph path main send_data",
                  "  cppgraph index --mode standard", "  cppgraph references A::member", "  cppgraph ast main",
                  "  cppgraph sources add --name foo --source-dir libs/foo/src"])
    lines.extend(["", "Help topics:", "  cppgraph help modes             Choose an index mode",
                  "  cppgraph help performance       Jobs, memory, timeouts and logging",
                  "  cppgraph help recovery          Incremental updates and checkpoints",
                  "  cppgraph help troubleshooting   Diagnose missing or partial results",
                  "  cppgraph help --cn              中文帮助，例如 cppgraph help index --cn"])
    p.epilog = "\n".join(lines)
    return p

def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        parser.print_help()
        return 0
    if argv[:1] == ["help"]:
        language = "cn" if "--cn" in argv[1:] else "en"
        topic = " ".join(a for a in argv[1:] if a != "--cn") or "overview"
        if language == "cn" or topic in GUIDES or topic == "overview":
            try:
                print(help_page(parser, topic, language))
            except ValueError as exc:
                parser.error(str(exc))
            parser.exit()
        argv = [*argv[1:], "--help"]
    args = parser.parse_args(argv)
    try:
        target = getattr(args, "build_target", None)
        if target is not None:
            if args.db or not re.fullmatch(r"[\w-][\w.-]{0,79}", target):
                raise ValueError("Use --target NAME without --db (letters, numbers, dots, _ or -)")
            root = os.path.abspath(args.project) if args.project else find_project_root()
            args.db = str(Path(root) / ".cppgraph" / "targets" / ("graph-" + target + ".db"))
            if args.command != "index" and not Path(args.db).is_file():
                raise ValueError(f"No index for target {target}. Run cppgraph index --target {target} --compile-db PATH")
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"cppgraph: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
