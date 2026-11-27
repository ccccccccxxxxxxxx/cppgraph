from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Iterable

_DEFINE_RE = re.compile(r"^(?:-D|/D)?\s*([A-Za-z_]\w*)(?:=(.*))?$")
_FUNC_DEFINE_RE = re.compile(r"^([A-Za-z_]\w*)\s*\(")


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def normalize_define(value: str) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    match = _DEFINE_RE.match(text)
    if not match:
        return None
    name, val = match.group(1), match.group(2)
    return name if val is None or val == "" else f"{name}={val}"


def parse_macro_file(path: str | os.PathLike[str]) -> tuple[list[str], list[str], list[str]]:
    """Parse a simple macro file.

    Returns (defines NAME[=VALUE], undefines NAME, warnings).
    Supports JSON objects, key=value text, and simple #define/#undef headers.
    Complex includes/conditionals/function-like macros are not executed.
    """
    p = Path(path)
    defines: list[str] = []
    undefines: list[str] = []
    warnings: list[str] = []
    try:
        text = _read_text(p)
    except OSError as exc:
        return [], [], [f"cannot read macro file {p}: {exc}"]
    stripped = text.lstrip()
    if stripped.startswith("{"):
        try:
            data = json.loads(text)
        except Exception as exc:
            return [], [], [f"invalid JSON macro file {p}: {exc}"]
        if not isinstance(data, dict):
            return [], [], [f"JSON macro file {p} must contain an object"]
        for key, value in data.items():
            name = str(key).strip()
            if not re.match(r"^[A-Za-z_]\w*$", name):
                warnings.append(f"ignored invalid macro name {name!r} in {p}")
                continue
            if value is None or value == "":
                defines.append(name)
            else:
                defines.append(f"{name}={value}")
        return defines, undefines, warnings

    for lineno, line in enumerate(text.splitlines(), 1):
        raw = line.strip()
        if not raw or raw.startswith("//") or raw.startswith(";"):
            continue
        if raw.startswith("#"):
            body = raw[1:].strip()
            if body.startswith("define"):
                rest = body[len("define") :].strip()
                func = _FUNC_DEFINE_RE.match(rest)
                if func:
                    warnings.append(
                        f"ignored function-like macro at {p}:{lineno}: {raw[:80]}"
                    )
                    continue
                norm = normalize_define(rest)
                if norm:
                    defines.append(norm)
                else:
                    warnings.append(f"ignored #define at {p}:{lineno}: {raw[:80]}")
            elif body.startswith("undef"):
                name = body[len("undef") :].strip()
                if re.match(r"^[A-Za-z_]\w*$", name):
                    undefines.append(name)
                else:
                    warnings.append(f"ignored #undef at {p}:{lineno}: {raw[:80]}")
            else:
                # Includes/conditionals are deliberately not executed.
                continue
            continue
        norm = normalize_define(raw)
        if norm:
            defines.append(norm)
        else:
            warnings.append(f"ignored macro line at {p}:{lineno}: {raw[:80]}")
    return defines, undefines, warnings


def _resolve_file(project: str, value: str) -> str:
    p = value
    if not os.path.isabs(p):
        p = os.path.join(project, p)
    return os.path.abspath(os.path.normpath(p))


def macro_args(
    project: str,
    defines: Iterable[str] | None = None,
    define_files: Iterable[str] | None = None,
    undefines: Iterable[str] | None = None,
    preinclude: Iterable[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Build -D/-U/-include args from inline values and macro files."""
    out: list[str] = []
    warnings: list[str] = []
    for value in defines or []:
        norm = normalize_define(str(value))
        if norm:
            out.append("-D" + norm)
        else:
            warnings.append(f"invalid define: {value!r}")
    for f in define_files or []:
        path = _resolve_file(project, str(f))
        if not os.path.isfile(path):
            warnings.append(f"macro file not found: {path}")
            continue
        d, u, w = parse_macro_file(path)
        out.extend("-D" + x for x in d)
        out.extend("-U" + x for x in u)
        warnings.extend(w)
    for value in undefines or []:
        name = str(value).strip()
        if re.match(r"^[A-Za-z_]\w*$", name):
            out.append("-U" + name)
        else:
            warnings.append(f"invalid undefine: {value!r}")
    for f in preinclude or []:
        path = _resolve_file(project, str(f))
        if os.path.isfile(path):
            out.extend(["-include", path])
        else:
            warnings.append(f"preinclude not found: {path}")
    return out, list(dict.fromkeys(warnings))
