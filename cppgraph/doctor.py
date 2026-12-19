from __future__ import annotations

import hashlib
import os
import platform
import sys
from pathlib import Path

from . import __version__
from .compdb import compile_profile, load_compile_db
from .config import default_db_path, libclang_version, setup_libclang
from .install_clients import print_all


def _preview(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = data.decode("utf-16")
            return "\n".join(text.splitlines()[:3])[:300]
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8", "gb18030", "gbk", "latin-1"):
        try:
            text = data.decode(enc)
            return "\n".join(text.splitlines()[:3])[:300]
        except UnicodeDecodeError:
            continue
    return "(undecodable)"


def _count_ast(ci, tu) -> tuple[int, int, list[str]]:
    funcs = 0
    calls = 0
    errors: list[str] = []
    try:
        for d in tu.diagnostics:
            if int(getattr(d, "severity", 0) or 0) >= 3:
                loc = getattr(d, "location", None)
                where = ""
                if loc is not None and getattr(loc, "file", None):
                    where = f"{loc.file.name}:{getattr(loc, 'line', 0)}: "
                errors.append(where + (getattr(d, "spelling", "") or "")[:200])
    except Exception:
        pass

    def walk(c) -> None:
        nonlocal funcs, calls
        if c.kind in (ci.CursorKind.FUNCTION_DECL, ci.CursorKind.CXX_METHOD):
            funcs += 1
        elif c.kind == ci.CursorKind.CALL_EXPR:
            calls += 1
        try:
            children = list(c.get_children())
        except Exception:
            children = []
        for ch in children:
            walk(ch)

    walk(tu.cursor)
    return funcs, calls, errors


def run_doctor(
    project: str | None = None,
    sample: str | None = None,
    compile_db: str | None = None,
    python: str | None = None,
    db: str | None = None,
) -> int:
    project = os.path.abspath(project or os.getcwd())
    print(f"cppgraph {__version__}")
    print(f"python: {sys.version.split()[0]}  ({sys.executable})")
    print(f"platform: {platform.platform()}")
    print(f"project: {project}")

    try:
        lib_path = setup_libclang()
    except Exception as exc:
        print(f"libclang: ERROR: {exc}")
        return 1
    print(f"libclang: {libclang_version()}  (configured path: {lib_path or 'auto'})")

    try:
        import clang.cindex as ci

        # setup_libclang() already configured the bindings; calling
        # set_compatibility_check() after a load raises in the PyPI bindings.
        index = ci.Index.create()
        print("libclang load: OK")
    except Exception as exc:
        print(f"libclang load: ERROR: {type(exc).__name__}: {exc}")
        return 1

    # The index lives inside the project (so the DLP protects it at rest).
    # Verify that this Python process may actually create it.
    try:
        from .config import ensure_app_dir

        d = ensure_app_dir(project)
        probe = os.path.join(d, "doctor.tmp")
        with open(probe, "wb") as fh:
            fh.write(b"cppgraph doctor\n")
        with open(probe, "rb") as fh:
            ok = fh.read() == b"cppgraph doctor\n"
        os.remove(probe)
        print(f"index dir write: {'OK' if ok else 'MISMATCH'} ({d})")
    except Exception as exc:
        print(f"index dir write: ERROR: {type(exc).__name__}: {exc}")

    args: list[str] = ["-std=c++17"]
    src_bytes: bytes | None = None
    is_utf16 = False
    label = ""
    if sample:
        sample = os.path.abspath(sample)
        label = sample
        try:
            src_bytes = Path(sample).read_bytes()
        except OSError as exc:
            print(f"sample read: ERROR: {exc}")
            return 1
        print(f"sample: {sample}")
        print(f"  size: {len(src_bytes)} bytes")
        print(f"  sha256: {hashlib.sha256(src_bytes).hexdigest()}")
        is_utf16 = src_bytes.startswith((b"\xff\xfe", b"\xfe\xff"))
        if is_utf16:
            print("  NUL bytes: (UTF-16 source; NULs are expected)")
        else:
            nul = src_bytes.count(b"\x00")
            print(f"  NUL bytes: {nul}{'  (looks encrypted!)' if nul else ''}")
        print(f"  head: {src_bytes[:16].hex()}")
        print(f"  preview: {_preview(src_bytes[:4096])!r}")
        if compile_db:
            try:
                entries = load_compile_db(compile_db)
                match = next(
                    (e for e in entries if os.path.normcase(e.file) == os.path.normcase(sample)),
                    None,
                )
                if match is not None:
                    args = match.args
                    profile = compile_profile(match)
                    print(f"  driver={match.compiler}, standard={profile['standard']}")
                    print(f"  macro flags ({profile['macro_digest']}):", *profile["macros"])
                    for flag, path in profile["paths"]:
                        print(f"  {flag} {path}" + ("" if os.path.exists(path) else " [missing]"))
                    for warning in match.warnings:
                        print("  warning:", warning)
                    print(f"  compile args: {len(args)} flag(s), target={match.target or 'host'}")
                else:
                    print("  compile args: no entry for this sample; using -std=c++17")
            except Exception as exc:
                print(f"  compile args: ERROR: {exc}; using -std=c++17")
        else:
            inc = os.path.join(project, "include")
            if os.path.isdir(inc):
                args.append("-I" + inc)
            args.append("-I" + project)
    else:
        src_bytes = b"""
int add(int a, int b) { return a + b; }
int main() { return add(1, 2); }
"""
        label = "<unsaved doctor.cpp>"
        print("sample: <built-in, unsaved>")

    try:
        if sample and src_bytes is not None:
            unsaved = None
            if is_utf16 and src_bytes is not None:
                try:
                    text = src_bytes.decode("utf-16")
                    unsaved = [(sample, text.encode("utf-8"))]
                except UnicodeDecodeError as exc:
                    print(f"parse: ERROR: cannot decode UTF-16 source: {exc}")
                    return 1
            tu = index.parse(
                sample,
                args=args,
                unsaved_files=unsaved,
                options=ci.TranslationUnit.PARSE_INCOMPLETE,
            )
        else:
            tu = index.parse(
                "doctor.cpp",
                unsaved_files=[("doctor.cpp", src_bytes or b"")],
                args=args,
                options=ci.TranslationUnit.PARSE_INCOMPLETE,
            )
        if sample:
            headers = sorted({inc.include.name for inc in tu.get_includes() if inc.include})
            print(f"  libclang resolved {len(headers)} headers (first 10):")
            for header in headers[:10]:
                print(f"    {header}")
        funcs, calls, errors = _count_ast(ci, tu)
        print(f"parse: OK  ({funcs} function/method decls, {calls} call expressions)")
        if errors:
            print(f"  diagnostics (errors): {len(errors)}")
            for err in errors[:5]:
                print(f"    - {err}")
        else:
            print("  diagnostics (errors): 0")
    except Exception as exc:
        print(f"parse: ERROR: {type(exc).__name__}: {exc}")
        return 1

    db_path = os.path.abspath(db) if db else default_db_path(project)
    print("\nMCP server command:")
    print(f'  "{python or sys.executable}" -m cppgraph.mcp_server --db "{db_path}"')
    print("\nClient configuration:")
    print(print_all(project, python or sys.executable, db_path))
    print(
        "\nNext: index the project, then restart the MCP clients.\n"
        f'  "{python or sys.executable}" -m cppgraph index --project "{project}" '
        f'--compile-db <build dir or compile_commands.json>'
    )
    return 0
