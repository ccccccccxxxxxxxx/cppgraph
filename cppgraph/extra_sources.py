from __future__ import annotations

import fnmatch
import glob as globmod
import os
import re
from pathlib import Path
from typing import Any, Iterable

from .compdb import CompileEntry, is_excluded_for_extra, load_compile_db
from .config import is_cxx_source, is_under
from .macros import macro_args

_LANG_BY_SUFFIX = {
    ".c": "c",
    ".cc": "c++",
    ".cpp": "c++",
    ".cxx": "c++",
    ".c++": "c++",
    ".m": "objective-c",
    ".mm": "objective-c++",
    ".cu": "cuda",
    ".cppm": "c++",
    ".ixx": "c++",
}


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (str, os.PathLike)):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def _normkey(value: str) -> str:
    return os.path.normcase(os.path.normpath(value))


def _resolve(project: str, value: str, allow_external: bool) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    p = raw if os.path.isabs(raw) else os.path.join(project, raw)
    p = os.path.abspath(os.path.normpath(p))
    if not allow_external and not is_under(p, project):
        return None
    return p


def normalize_source_set(item: Any, index: int, project: str) -> dict[str, Any]:
    if isinstance(item, str):
        item = {"roots": [item]}
    if not isinstance(item, dict):
        raise ValueError("source set must be a string or an object")
    allow_external = bool(item.get("allow_external"))
    roots_raw = []
    for key in ("roots", "sources", "source_dirs", "source_dir", "glob", "globs"):
        roots_raw.extend(_as_list(item.get(key)))
    roots = [p for p in (_resolve(project, r, allow_external) for r in roots_raw) if p]
    include_raw = []
    for key in ("include_dirs", "include", "includes"):
        include_raw.extend(_as_list(item.get(key)))
    includes = [p for p in (_resolve(project, r, allow_external) for r in include_raw) if p]
    compile_db = item.get("compile_db")
    compile_db_value: str | None = None
    if compile_db:
        compile_db_value = _resolve(project, str(compile_db), allow_external)
    name = str(item.get("name") or f"source-set-{index}")
    return {
        "name": name,
        "roots": roots,
        "include_dirs": list(dict.fromkeys(includes)),
        "compile_db": compile_db_value,
        "fallback_to_synthetic": bool(item.get("fallback_to_synthetic")),
        "defines": [str(x) for x in _as_list(item.get("defines") or item.get("define"))],
        "define_files": [str(x) for x in _as_list(item.get("define_files") or item.get("define_file"))],
        "undefines": [str(x) for x in _as_list(item.get("undefines") or item.get("undefine"))],
        "preinclude": [str(x) for x in _as_list(item.get("preinclude"))],
        "excludes": [str(x) for x in _as_list(item.get("excludes") or item.get("exclude"))],
        "compiler": str(item.get("compiler") or ""),
        "target": str(item.get("target") or ""),
        "std": str(item.get("std") or ""),
        "flags": [str(x) for x in _as_list(item.get("flags"))],
        "template": str(item.get("template") or ""),
        "allow_external": allow_external,
    }


def normalize_source_sets(value: Any, project: str) -> list[dict[str, Any]]:
    raw = _as_list(value)
    out: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for i, item in enumerate(raw, 1):
        spec = normalize_source_set(item, i, project)
        name = spec["name"]
        if name in seen_names:
            n = 2
            while f"{name}-{n}" in seen_names:
                n += 1
            spec["name"] = f"{name}-{n}"
        seen_names.add(spec["name"])
        out.append(spec)
    return out


def serialize_source_sets(specs: list[dict[str, Any]], project: str) -> list[Any]:
    out: list[Any] = []
    for spec in specs:
        roots = [os.path.relpath(p, project) if is_under(p, project) else p for p in spec["roots"]]
        simple = {
            "name": spec["name"],
            "roots": roots,
        }
        for key in (
            "include_dirs", "defines", "define_files", "undefines", "preinclude",
            "excludes", "compiler", "target", "std", "flags", "template",
            "compile_db", "allow_external", "fallback_to_synthetic",
        ):
            value = spec.get(key)
            if value:
                if key in {"include_dirs"}:
                    value = [
                        os.path.relpath(p, project) if is_under(p, project) else p
                        for p in value
                    ]
                simple[key] = value
        out.append(simple)
    return out


def _static_root(pattern: str) -> str:
    parts = re.split(r"[\\/]", pattern)
    keep: list[str] = []
    for part in parts:
        if globmod.has_magic(part):
            break
        keep.append(part)
    value = os.sep.join(keep)
    if not value:
        return os.path.dirname(pattern) or "."
    return value


def _walk_files(root: str, skip_dirs: set[str]) -> Iterable[str]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in skip_dirs]
        for name in filenames:
            yield os.path.join(dirpath, name)


def expand_source_set_files(
    project: str, spec: dict[str, Any], global_excludes: list[str] | None = None
) -> tuple[list[str], list[str]]:
    from .config import EXTRA_SOURCE_SKIP_DIRS

    files: list[str] = []
    warnings: list[str] = []
    patterns = list(global_excludes or []) + list(spec.get("excludes") or [])
    for root in spec["roots"]:
        if not os.path.isabs(root):
            warnings.append(f"source root is not absolute: {root}")
            continue
        if not spec.get("allow_external") and not is_under(root, project):
            warnings.append(f"external source root requires allow_external: {root}")
            continue
        matches: list[str] = []
        if globmod.has_magic(root):
            matches = globmod.glob(root, recursive=True)
        elif os.path.isdir(root):
            matches = list(_walk_files(root, EXTRA_SOURCE_SKIP_DIRS))
        elif os.path.isfile(root):
            matches = [root]
        else:
            warnings.append(f"source root not found: {root}")
            continue
        for path in matches:
            path = os.path.abspath(os.path.normpath(path))
            if not os.path.isfile(path) or not is_cxx_source(path):
                continue
            if not spec.get("allow_external") and not is_under(path, project):
                continue
            if is_excluded_for_extra(path, project, patterns):
                continue
            files.append(path)
    return list(dict.fromkeys(files)), warnings


def source_set_roots(project: str, specs: list[dict[str, Any]]) -> list[str]:
    roots: list[str] = []
    for spec in specs:
        for root in spec["roots"]:
            base = _static_root(root)
            if not os.path.isabs(base):
                base = os.path.join(project, base)
            if os.path.isfile(base):
                base = os.path.dirname(base)
            if os.path.isdir(base):
                roots.append(os.path.abspath(os.path.normpath(base)))
        roots.extend(spec["include_dirs"])
        for key in ("define_files", "preinclude"):
            for value in spec.get(key) or []:
                path = value if os.path.isabs(value) else os.path.join(project, value)
                roots.append(os.path.dirname(os.path.abspath(os.path.normpath(path))))
    unique: list[str] = []
    seen: set[str] = set()
    for root in roots:
        key = _normkey(root)
        if key not in seen and os.path.isdir(root):
            seen.add(key)
            unique.append(root)
    unique.sort(key=lambda p: len(p), reverse=True)
    return unique


def _language(path: str) -> str:
    return _LANG_BY_SUFFIX.get(Path(path).suffix.lower(), "c++")


def _common_prefix(a: str, b: str) -> int:
    aa = os.path.normcase(os.path.normpath(a)).split(os.sep)
    bb = os.path.normcase(os.path.normpath(b)).split(os.sep)
    n = 0
    for x, y in zip(aa, bb):
        if x != y:
            break
        n += 1
    return n


def _pick_template(real: list[CompileEntry], source: str) -> CompileEntry | None:
    if not real:
        return None
    lang = _language(source)
    same = [e for e in real if _language(e.file) == lang]
    pool = same or real
    return max(pool, key=lambda e: (_common_prefix(e.file, source), -len(e.file), e.file))


def _sanitize_template_args(args: list[str], language: str, same_language: bool) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-x":
            i += 2
            continue
        if a.startswith("-x") and len(a) > 2:
            i += 1
            continue
        if not same_language and a.startswith("-std="):
            i += 1
            continue
        if a in {"-include", "-imacros", "-include-pch"}:
            i += 2
            continue
        if a.startswith(("-include=", "-include-pch=", "-imacros=")):
            i += 1
            continue
        out.append(a)
        i += 1
    return out


def _auto_include_dirs(project: str, source: str) -> list[str]:
    dirs: list[str] = []
    seen: set[str] = set()

    def add(path: str) -> None:
        p = os.path.abspath(os.path.normpath(path))
        if os.path.isdir(p) and _normkey(p) not in seen:
            seen.add(_normkey(p))
            dirs.append(p)

    parent = os.path.dirname(source)
    add(parent)
    add(project)
    cur = parent
    while True:
        for name in ("include", "inc", "Include", "Inc"):
            add(os.path.join(cur, name))
        if os.path.basename(cur).lower() in {"src", "source"}:
            parent_dir = os.path.dirname(cur)
            for name in ("include", "inc", "Include", "Inc"):
                add(os.path.join(parent_dir, name))
        if os.path.normcase(cur) == os.path.normcase(project):
            break
        nxt = os.path.dirname(cur)
        if nxt == cur:
            break
        cur = nxt
    return dirs


def _dedup_paths(values: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        p = os.path.abspath(os.path.normpath(value))
        key = _normkey(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _base_args(entry: CompileEntry | None, spec: dict[str, Any]) -> tuple[list[str], str, str | None]:
    if entry is not None:
        args = list(entry.args)
        compiler = entry.compiler
        target = entry.target
    else:
        args = list(spec.get("flags") or [])
        compiler = spec.get("compiler") or "clang"
        target = spec.get("target") or None
    return args, compiler, target


def synthesize_entries(
    project: str,
    real_entries: list[CompileEntry],
    specs: list[dict[str, Any]],
    global_excludes: list[str] | None = None,
    global_macros: dict[str, Any] | None = None,
) -> tuple[list[CompileEntry], list[str]]:
    """Build entries for source sets.

    Exact source-set compile DBs are used where available; missing sources are
    synthesized from an explicit profile or the nearest real template.
    """
    macros_cfg = global_macros or {}
    global_args, global_warnings = macro_args(
        project,
        defines=macros_cfg.get("defines"),
        define_files=macros_cfg.get("define_files"),
        undefines=macros_cfg.get("undefines"),
        preinclude=macros_cfg.get("preinclude"),
    )
    warnings: list[str] = list(global_warnings)
    out: list[CompileEntry] = []
    real_by_key = {_normkey(e.file): e for e in real_entries}

    for spec in specs:
        files, expand_warnings = expand_source_set_files(project, spec, global_excludes)
        warnings.extend(expand_warnings)
        if not files:
            warnings.append(f"source set {spec['name']}: no C/C++ source files matched")
            continue
        exact_by_file: dict[str, CompileEntry] = {}
        db = spec.get("compile_db")
        if db:
            if not os.path.isfile(db):
                warnings.append(f"source set {spec['name']}: compile DB not found: {db}")
                if not spec.get("fallback_to_synthetic"):
                    raise RuntimeError(warnings[-1])
            else:
                try:
                    for e in load_compile_db(db, strict=True):
                        key = _normkey(e.file)
                        if key in {_normkey(f) for f in files}:
                            exact_by_file[key] = e
                except Exception as exc:
                    warnings.append(
                        f"source set {spec['name']}: cannot read compile DB: {exc}"
                    )
                    if not spec.get("fallback_to_synthetic"):
                        raise RuntimeError(warnings[-1]) from exc
        spec_macro_args, spec_warnings = macro_args(
            project,
            defines=spec.get("defines"),
            define_files=spec.get("define_files"),
            undefines=spec.get("undefines"),
            preinclude=spec.get("preinclude"),
        )
        warnings.extend(spec_warnings)
        include_args: list[str] = []
        for inc in spec.get("include_dirs") or []:
            if os.path.isdir(inc):
                include_args.extend(["-I", inc])
            else:
                warnings.append(
                    f"source set {spec['name']}: include dir not found: {inc}"
                )

        for source in files:
            key = _normkey(source)
            if key in real_by_key:
                continue
            exact = exact_by_file.get(key)
            if exact is not None:
                args = list(exact.args) + include_args + global_args + spec_macro_args
                out.append(
                    CompileEntry(
                        directory=exact.directory,
                        file=exact.file,
                        args=args,
                        compiler=exact.compiler,
                        target=exact.target,
                        warnings=exact.warnings + warnings,
                        synthetic=False,
                        source_set=spec["name"],
                    )
                )
                continue

            lang = _language(source)
            template = None
            has_profile = bool(spec.get("compiler") or spec.get("target") or spec.get("flags"))
            if spec.get("template"):
                template = None  # explicit template path is resolved below
                tp = spec["template"]
                if not os.path.isabs(tp):
                    tp = os.path.join(project, tp)
                maybe = real_by_key.get(_normkey(os.path.abspath(tp)))
                if maybe is None:
                    warnings.append(
                        f"source set {spec['name']}: template TU not found: {tp}"
                    )
                elif _language(maybe.file) != lang:
                    warnings.append(
                        f"source set {spec['name']}: template language differs for {source}"
                    )
                else:
                    template = maybe
            elif not has_profile:
                template = _pick_template(real_entries, source)
            if template is None and not has_profile:
                warnings.append(
                    f"source set {spec['name']}: no template or compile profile "
                    f"for {os.path.basename(source)}; skipped"
                )
                continue
            base, compiler, target = _base_args(template, spec)
            same_language = template is not None and _language(template.file) == lang
            args = _sanitize_template_args(base, lang, same_language)
            if not same_language:
                args.extend(["-x", lang])
            if target and not any(
                a.startswith("--target") or a in {"-target"} for a in args
            ):
                args.insert(0, f"--target={target}")
            if spec.get("std"):
                args = [a for a in args if not a.startswith("-std=")]
                args.append("-std=" + str(spec["std"]))
            for inc in _dedup_paths(
                list(spec.get("include_dirs") or [])
                + _auto_include_dirs(project, source)
            ):
                if os.path.isdir(inc):
                    args.extend(["-I", inc])
            args.extend(global_args)
            args.extend(spec_macro_args)
            out.append(
                CompileEntry(
                    directory=os.path.dirname(source),
                    file=source,
                    args=args,
                    compiler=compiler,
                    target=target,
                    warnings=warnings,
                    synthetic=True,
                    source_set=spec["name"],
                )
            )
    return out, warnings


def source_set_config(config: dict[str, Any], project: str) -> list[dict[str, Any]]:
    value = config.get("source_sets")
    if value is None:
        value = config.get("extra_sources")
    return normalize_source_sets(value or [], project)


def global_macro_config(config: dict[str, Any]) -> dict[str, Any]:
    return {
        "defines": config.get("defines") or [],
        "define_files": config.get("define_files") or [],
        "undefines": config.get("undefines") or [],
        "preinclude": config.get("preinclude") or [],
    }
