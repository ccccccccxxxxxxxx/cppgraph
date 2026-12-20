from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP_DIR = ".cppgraph"
DB_NAME = "graph.db"
EXTRACTION_VERSION = 20
DEFAULT_BUDGET = 8 << 30

# Directory names that are tool output, dependencies or caches.  These are
# matched against every path component, so "build/foo.cpp" is skipped too.
DEFAULT_EXCLUDE_DIRS = {
    ".git",
    ".svn",
    ".hg",
    ".idea",
    ".vs",
    ".vscode",
    ".cppgraph",
    ".codegraph",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "build",
    "out",
    "dist",
    "cmake-build-debug",
    "cmake-build-release",
    "cmake-build-relwithdebinfo",
    "third_party",
    "third-party",
    "3rdparty",
    "external",
    "extern",
    "vendor",
    "deps",
    "subprojects",
}

# Explicitly selected source sets may live under vendor/third_party/external.
# Only tool/build/cache directories are always skipped for them.
EXTRA_SOURCE_SKIP_DIRS = {
    ".git",
    ".svn",
    ".hg",
    ".idea",
    ".vs",
    ".vscode",
    ".cppgraph",
    ".codegraph",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "build",
    "out",
    "dist",
    "cmake-build-debug",
    "cmake-build-release",
    "cmake-build-relwithdebinfo",
}


def project_root(path: str | os.PathLike[str]) -> str:
    return os.path.abspath(os.fspath(path))


def app_dir(project: str | os.PathLike[str]) -> str:
    return os.path.join(project_root(project), APP_DIR)


def default_db_path(project: str | os.PathLike[str]) -> str:
    return os.path.join(app_dir(project), DB_NAME)


def ensure_app_dir(project: str | os.PathLike[str]) -> str:
    d = app_dir(project)
    os.makedirs(d, exist_ok=True)
    gi = os.path.join(d, ".gitignore")
    if not os.path.exists(gi):
        # Keep the index out of version control.  The database is a local,
        # machine-specific artifact and may contain symbol metadata.
        with open(gi, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("*\n!.gitignore\n")
    return d


def libclang_candidates() -> list[Path]:
    names = ["libclang.dll", "libclang.so", "libclang.dylib"]
    out: list[Path] = []
    env = os.environ.get("LIBCLANG_PATH")
    if env:
        p = Path(env)
        if p.is_dir():
            out.extend(p / n for n in names)
        else:
            out.append(p)
    try:
        import clang  # type: ignore

        native = Path(clang.__file__).resolve().parent / "native"
        out.extend(native / n for n in names)
    except Exception:
        pass
    out.extend(
        [
            Path(r"C:\Program Files\LLVM\bin\libclang.dll"),
            Path(r"C:\Program Files (x86)\LLVM\bin\libclang.dll"),
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "LLVM" / "bin" / "libclang.dll",
        ]
    )
    # De-duplicate while preserving order.
    seen: set[str] = set()
    result: list[Path] = []
    for p in out:
        key = os.path.normcase(str(p))
        if key in seen:
            continue
        seen.add(key)
        result.append(p)
    return result


def setup_libclang() -> str:
    """Configure clang.cindex to use a concrete libclang shared library.

    Returns the path used (or "" when the bindings are asked to find it
    themselves).  Raises a clear error when the bindings are not installed.
    """
    try:
        import clang.cindex as ci  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "The 'libclang' Python package is not installed. "
            "Run: python -m pip install libclang"
        ) from exc

    # Once libclang is loaded, the bindings refuse to change the compatibility
    # setting or the library path.  A long-lived process (the MCP server, a
    # pytest session, jobs=1) can legitimately call this more than once.
    if getattr(ci.Config, "loaded", False):
        current = str(getattr(ci.Config, "library_path", "") or "")
        p = Path(current)
        if p.is_dir():
            for name in ("libclang.dll", "libclang.so", "libclang.dylib"):
                cand = p / name
                if cand.is_file():
                    return str(cand)
        if p.is_file():
            return current
        for cand in libclang_candidates():
            if cand.is_file():
                return str(cand)
        return current
    ci.Config.set_compatibility_check(False)
    for cand in libclang_candidates():
        try:
            if cand.is_file():
                ci.Config.set_library_file(str(cand))
                return str(cand)
        except Exception:
            continue
    return "" if not getattr(ci.Config, "loaded", False) else str(getattr(ci.Config, "library_path", "") or "")


def libclang_version() -> str:
    # Do not call clang_getClangVersion().spelling: with the 18.1.1 wheel and
    # the PyPI bindings this can crash the interpreter.  The package version is
    # enough for status output.
    try:
        from importlib.metadata import version

        return "libclang " + version("libclang")
    except Exception:
        try:
            import clang

            native = Path(clang.__file__).resolve().parent / "native"
            if any((native / n).is_file() for n in ("libclang.dll", "libclang.so", "libclang.dylib")):
                return "libclang (bundled)"
        except Exception:
            pass
        return "libclang (unknown)"


def find_executable(name: str) -> str | None:
    return shutil.which(name)


def is_under(path: str, root: str) -> bool:
    try:
        p = os.path.normcase(os.path.abspath(path))
        r = os.path.normcase(os.path.abspath(root))
        return p == r or p.startswith(r.rstrip("\\/") + os.sep)
    except Exception:
        return False


def rel_to(path: str, root: str) -> str:
    try:
        return os.path.relpath(path, root).replace("\\", "/")
    except ValueError:
        return path


def is_header(path: str) -> bool:
    return Path(path).suffix.lower() in {".h", ".hh", ".hpp", ".hxx", ".h++", ".inl", ".ipp"}


def is_cxx_source(path: str) -> bool:
    return Path(path).suffix.lower() in {
        ".c",
        ".cc",
        ".cpp",
        ".cxx",
        ".c++",
        ".m",
        ".mm",
        ".cu",
        ".cppm",
        ".ixx",
    }
