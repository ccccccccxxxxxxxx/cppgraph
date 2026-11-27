from __future__ import annotations

import codecs
import json
import os
import time
from pathlib import Path
from typing import Any

from . import __version__
from .compdb import find_compile_db, is_excluded, load_compile_db, select_entries
from .extra_sources import normalize_source_sets, serialize_source_sets
from .config import APP_DIR, default_db_path, ensure_app_dir, is_cxx_source, is_under
from .keil import find_uvprojx, generate_keil_compdb

CONFIG_NAME = "config.json"


def config_path(project: str) -> str:
    return os.path.join(os.path.abspath(project), APP_DIR, CONFIG_NAME)


def load_config(project: str) -> dict[str, Any]:
    path = config_path(project)
    if not os.path.isfile(path):
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_config(project: str, data: dict[str, Any]) -> str:
    ensure_app_dir(project)
    path = config_path(project)
    merged = load_config(project)
    merged.update(data)
    merged["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    merged.setdefault("version", __version__)
    tmp = path + ".tmp"
    Path(tmp).write_text(
        json.dumps(merged, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)
    return path


def find_project_root(start: str | None = None) -> str:
    """Walk up from start until a project marker is found; fall back to start."""
    cur = os.path.abspath(start or os.getcwd())
    for parent in [cur, *Path(cur).parents]:
        p = str(parent)
        if os.path.isfile(os.path.join(p, APP_DIR, CONFIG_NAME)):
            return p
        if os.path.isdir(os.path.join(p, APP_DIR)):
            return p
        if os.path.isfile(os.path.join(p, "compile_commands.json")):
            return p
        if os.path.isfile(os.path.join(p, "CMakeLists.txt")):
            return p
        try:
            if any(Path(p).glob("*.uvprojx")):
                return p
        except OSError:
            pass
    return cur


def _normalize_compile_db(value: str) -> str:
    p = os.path.abspath(value)
    if os.path.isdir(p):
        p = os.path.join(p, "compile_commands.json")
    if not os.path.isfile(p):
        raise FileNotFoundError(f"compile_commands.json not found: {value}")
    return p


def resolve_compile_db(
    project: str,
    compile_db: str | None = None,
    keil: bool = False,
    uvprojx: str | None = None,
    target: str | None = None,
) -> str:
    if compile_db:
        return _normalize_compile_db(compile_db)
    if keil:
        uvp = os.path.abspath(uvprojx) if uvprojx else find_uvprojx(project)
        if not uvp:
            raise RuntimeError("no .uvprojx found; pass --compile-db or put the project root right")
        out = os.path.join(project, APP_DIR, "compile_commands.json")
        generate_keil_compdb(project, uvprojx=uvp, target_name=target, out=out)
        return out
    local = os.path.join(project, APP_DIR, "compile_commands.json")
    if os.path.isfile(local):
        return local
    found = find_compile_db(project)
    if found:
        return found
    return ""


AUTO_SKIP_DIRS = {
    ".git",
    ".svn",
    ".hg",
    ".codegraph",
    ".cppgraph",
    ".idea",
    ".vscode",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
}


def _auto_walk(project: str, filename: str | None = None, suffix: str | None = None):
    root = os.path.abspath(project)
    if not os.path.isdir(root):
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if d.lower() not in AUTO_SKIP_DIRS and not d.startswith(".")
        ]
        for name in filenames:
            if filename is not None and name == filename:
                yield os.path.join(dirpath, name)
            elif suffix is not None and name.lower().endswith(suffix):
                yield os.path.join(dirpath, name)


def discover_auto_candidates(project: str, keil_only: bool = False) -> list[dict[str, str]]:
    """Find compile_commands.json and Keil .uvprojx files under the project."""
    project = os.path.abspath(project)
    found: list[dict[str, str]] = []
    if not keil_only:
        for path in _auto_walk(project, filename="compile_commands.json"):
            found.append(
                {"kind": "compile_db", "path": os.path.abspath(path), "label": "compile_commands.json"}
            )
    for path in _auto_walk(project, suffix=".uvprojx"):
        found.append(
            {"kind": "keil", "path": os.path.abspath(path), "label": "Keil .uvprojx"}
        )
    unique: dict[tuple[str, str], dict[str, str]] = {}
    for item in found:
        unique[(item["kind"], item["path"])] = item
    items = list(unique.values())

    def depth(item: dict[str, str]) -> tuple[int, int, str]:
        rel = os.path.relpath(item["path"], project)
        return (rel.count(os.sep), 0 if item["kind"] == "compile_db" else 1, item["path"].lower())

    items.sort(key=depth)
    return items


def choose_auto_candidate(candidates: list[dict[str, str]], ask=None) -> dict[str, str]:
    if not candidates:
        raise RuntimeError("no auto candidates")
    if len(candidates) == 1:
        return candidates[0]
    ask = ask or input
    print(f"Found {len(candidates)} compile inputs:")
    for i, item in enumerate(candidates, 1):
        print(f"  [{i}] {item['label']:<24} {item['path']}")
    while True:
        try:
            raw = ask(f"Select 1-{len(candidates)} (ENTER=1): ").strip()
        except EOFError:
            raise RuntimeError("selection aborted (EOF)")
        if not raw:
            return candidates[0]
        if raw.isdigit() and 1 <= int(raw) <= len(candidates):
            return candidates[int(raw) - 1]
        print("Invalid selection.")


def first_sample(
    project: str,
    compile_db: str = "",
    entries: list[Any] | None = None,
) -> str:
    if compile_db and os.path.isfile(compile_db):
        try:
            if entries is None:
                entries = select_entries(load_compile_db(compile_db), project, [])
            cxx = [".cpp", ".cc", ".cxx", ".c++"]
            for entry in entries:
                if Path(entry.file).suffix.lower() in cxx:
                    return entry.file
            if entries:
                return entries[0].file
        except Exception:
            pass
    for p in Path(project).rglob("*"):
        if not p.is_file() or p.suffix.lower() not in {".cpp", ".cc", ".cxx", ".c++", ".c"}:
            continue
        if any(part in {".git", ".svn", ".cppgraph", ".codegraph", "build", "out"} for part in p.parts):
            continue
        if is_excluded(str(p), project, []):
            continue
        if is_cxx_source(str(p)):
            return str(p)
    return ""


def initialize(
    project: str,
    compile_db: str | None = None,
    keil: bool = False,
    uvprojx: str | None = None,
    target: str | None = None,
    force: bool = False,
    excludes: list[str] | None = None,
    max_file_mb: float = 2.0,
    jobs: int = 0,
    sample: str | None = None,
    source_encoding: str | None = None,
    source_sets: list[Any] | None = None,
) -> dict[str, Any]:
    project = os.path.abspath(project)
    if not os.path.isdir(project):
        raise RuntimeError(f"project directory not found: {project}")
    ensure_app_dir(project)
    existing = load_config(project)
    if existing and not force:
        return {
            "already": True,
            "project": project,
            "config": existing,
            "config_path": config_path(project),
            "sources": 0,
            "warnings": [],
        }

    warnings: list[str] = []
    source_encoding = str(source_encoding or "").strip().lower()
    if source_encoding:
        try:
            codecs.lookup(source_encoding)
        except LookupError:
            warnings.append(f"unknown source encoding: {source_encoding}")
            source_encoding = ""
    db = ""
    try:
        db = resolve_compile_db(
            project,
            compile_db=compile_db,
            keil=keil,
            uvprojx=uvprojx,
            target=target,
        )
    except Exception as exc:
        warnings.append(str(exc))
        db = ""

    entries: list[Any] = []
    if db:
        try:
            entries = select_entries(load_compile_db(db), project, excludes or [])
            if not entries:
                warnings.append("compile DB has no source files under the project root")
        except Exception as exc:
            warnings.append(f"cannot read compile DB: {exc}")
    else:
        warnings.append("no compile_commands.json found")

    chosen_sample = sample or first_sample(project, db, entries)
    normalized_sets = normalize_source_sets(source_sets or [], project)
    data = {
        "project": project,
        "compile_db": db,
        "db_path": default_db_path(project),
        "excludes": list(excludes or []),
        "max_file_mb": float(max_file_mb),
        "jobs": int(jobs or 0),
        "source_encoding": source_encoding,
        "source_sets": serialize_source_sets(normalized_sets, project),
        "sample": chosen_sample,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "version": __version__,
    }
    path = save_config(project, data)
    return {
        "already": False,
        "project": project,
        "config": data,
        "config_path": path,
        "sources": len(entries),
        "source_sets": len(normalized_sets),
        "warnings": warnings,
    }
