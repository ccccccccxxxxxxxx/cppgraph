from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def server_args(db_path: str | None = None) -> list[str]:
    args = ["-m", "cppgraph.mcp_server"]
    if db_path:
        args += ["--db", db_path]
    return args


def _run_cli(args: list[str], cwd: str | None = None) -> tuple[int, str]:
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=60, cwd=cwd)
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except Exception as exc:
        return 1, f"{type(exc).__name__}: {exc}"


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def install_claude(
    project: str,
    python: str,
    db: str | None,
    print_only: bool = False,
    scope: str = "project",
    use_db: bool = True,
) -> str:
    args = server_args(db if use_db else None)
    entry = {"type": "stdio", "command": python, "args": args}

    if scope == "project":
        path = Path(project) / ".mcp.json"
        lines = [f"Claude Code: write {path}"]
        lines.append(json.dumps({"mcpServers": {"cppgraph": entry}}, indent=2, ensure_ascii=False))
        lines.append(
            "Or run: claude mcp add --transport stdio cppgraph -- "
            + " ".join([python] + args)
        )
        if print_only:
            return chr(10).join(lines)
        data: dict[str, Any] = {}
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except Exception:
                return f"{path} exists but is not valid JSON; not modified." + chr(10) + chr(10).join(lines)
        servers = data.setdefault("mcpServers", {})
        if not isinstance(servers, dict):
            return f"{path}: mcpServers is not an object; not modified."
        servers["cppgraph"] = entry
        _write_json(path, data)
        return f"Claude Code: updated {path}"

    add_cmd = ["claude", "mcp", "add", "--scope", scope, "cppgraph", "--", python] + args
    remove_cmd = ["claude", "mcp", "remove", "--scope", scope, "cppgraph"]
    lines = [
        f"Claude Code: {scope} scope",
        "  " + " ".join(remove_cmd),
        "  " + " ".join(add_cmd),
    ]
    if print_only:
        return chr(10).join(lines)
    exe = shutil.which("claude")
    if not exe:
        return "Claude Code CLI not found; run manually:" + chr(10) + chr(10).join(lines[1:])
    cwd = project if scope == "local" else None
    _run_cli([exe] + remove_cmd[1:], cwd=cwd)
    rc, out = _run_cli([exe] + add_cmd[1:], cwd=cwd)
    if rc != 0:
        return f"Claude Code: add failed ({out.strip()}); run manually:" + chr(10) + chr(10).join(lines[1:])
    return f"Claude Code: configured {scope} scope."


def _codex_table(python: str, args: list[str]) -> str:
    return chr(10).join([
        "[mcp_servers.cppgraph]",
        f"command = {json.dumps(python)}",
        f"args = {json.dumps(args)}",
        "",
    ])


def _remove_codex_cppgraph_table(text: str) -> str:
    """Drop our TOML table, leaving surrounding user config intact."""
    out: list[str] = []
    skipping = False
    for line in text.splitlines():
        if re.match(r"^\s*\[mcp_servers\.cppgraph\]\s*(?:#.*)?$", line):
            skipping = True
            continue
        if skipping and re.match(r"^\s*\[", line):
            skipping = False
        if not skipping:
            out.append(line)
    return chr(10).join(out).rstrip() + (chr(10) if out else "")


def install_codex(
    project: str,
    python: str,
    db: str | None,
    print_only: bool = False,
    use_db: bool = True,
    replace: bool = False,
    scope: str = "user",
) -> str:
    args = server_args(db if use_db else None)
    if scope == "local":
        path = Path(project) / ".codex" / "config.toml"
        block = _codex_table(python, args)
        lines = [
            f"Codex: write {path}",
            block,
            "Codex loads this project layer only in a project marked trusted.",
        ]
        if print_only:
            return chr(10).join(lines)
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = path.read_text(encoding="utf-8-sig") if path.exists() else ""
        existing = _remove_codex_cppgraph_table(existing)
        content = (existing.rstrip() + chr(10) + chr(10) if existing.strip() else "") + block
        path.write_text(content, encoding="utf-8")
        return f"Codex: updated {path} (project layer; trust this project in Codex for it to take effect)"

    cmd = ["codex", "mcp", "add", "cppgraph", "--", python] + args
    toml = _codex_table(python, args)
    lines = [
        "Codex: " + " ".join(cmd),
        "Equivalent ~/.codex/config.toml entry:",
        toml,
    ]
    if print_only:
        return chr(10).join(lines)
    exe = shutil.which("codex")
    if not exe:
        return "Codex CLI not found on PATH. Add this manually:" + chr(10) + chr(10).join(lines)
    if replace:
        _run_cli([exe, "mcp", "remove", "cppgraph"])
    else:
        rc, _ = _run_cli([exe, "mcp", "get", "cppgraph"])
        if rc == 0:
            return "Codex: cppgraph is already configured (codex mcp get cppgraph)."
    rc, out = _run_cli([exe, "mcp", "add", "cppgraph", "--", python] + args)
    if rc != 0:
        return f"Codex: 'codex mcp add' failed ({out.strip()}). Add manually:" + chr(10) + chr(10).join(lines)
    return "Codex: updated cppgraph in ~/.codex/config.toml."


_DSH_SERVER_RE = re.compile(r"serverName\s*:\s*[\"']?cppgraph[\"']?\s*([,}#]|$)", re.M)


def _yaml_block(python: str, db: str | None, use_db: bool = True) -> str:
    args = json.dumps(server_args(db if use_db else None), ensure_ascii=False)
    command = json.dumps(python, ensure_ascii=False)
    return chr(10).join([
        "- insert:",
        "    - id: mcp-cppgraph",
        "      name: '@deepseek-ai/dsh-mcp-client'",
        "      config:",
        "        serverName: cppgraph",
        "        transport: stdio",
        f"        command: {command}",
        f"        args: {args}",
    ]) + chr(10)


def install_dsh(
    project: str,
    python: str,
    db: str | None,
    print_only: bool = False,
    use_db: bool = True,
    replace: bool = False,
) -> str:
    home = Path(os.environ.get("DSH_HOME") or (Path.home() / ".dsh"))
    patch = home / "cordis.patch.yml"
    agents = home / "AGENTS.md"
    block = _yaml_block(python, db, use_db)
    lines = [
        f"DeepSeek Harness: append to {patch}",
        block,
        "Requires the plugin: dsh plugin --profile <name> add @deepseek-ai/dsh-mcp-client",
    ]
    if print_only:
        return chr(10).join(lines)
    home.mkdir(parents=True, exist_ok=True)
    existing = patch.read_text(encoding="utf-8-sig") if patch.exists() else ""
    if _DSH_SERVER_RE.search(existing):
        if not replace:
            return f"DeepSeek Harness: cppgraph already present in {patch}"
        updated, removed = _remove_dsh_block(existing)
        if not removed:
            return (
                f"DeepSeek Harness: cppgraph is present in {patch} but not in a "
                "block CodeGraph can edit; update it manually." + chr(10) + block
            )
        existing = updated
    meaningful = [
        ln for ln in existing.splitlines()
        if ln.strip() and not ln.lstrip().startswith(("#", "---"))
    ]
    if meaningful and meaningful[0].lstrip().startswith(("[", "{")):
        return (
            f"DeepSeek Harness: {patch} is not a block-style YAML list; "
            "not modified. Add this manually:" + chr(10) + block
        )
    prefix = "" if not existing else ("" if existing.endswith(chr(10)) else chr(10)) + chr(10)
    patch.write_text(existing + prefix + block, encoding="utf-8")
    note = f"DeepSeek Harness: updated cppgraph in {patch}"
    try:
        note_text = ""
        if agents.exists():
            note_text = agents.read_text(encoding="utf-8-sig")
        if "cppgraph" not in note_text:
            addition = (
                chr(10) + "## cppgraph" + chr(10)
                + "Use the cppgraph_* MCP tools (especially cppgraph_path and "
                + "cppgraph_callers) to trace C++ call chains before reading files." + chr(10)
            )
            agents.write_text(note_text + addition, encoding="utf-8")
    except Exception:
        pass
    return note


def install(
    client: str,
    project: str,
    python: str | None = None,
    db: str | None = None,
    print_only: bool = False,
) -> str:
    project = os.path.abspath(project)
    python = python or sys.executable
    db = os.path.abspath(db or os.path.join(project, ".cppgraph", "graph.db"))
    out: list[str] = []
    wanted = ["claude", "codex", "dsh"] if client == "all" else [client]
    # Project-neutral by default: MCP resolves the workspace root or receives
    # projectPath per call. Explicitly pinned DBs are only an agent-command opt-in.
    for name in wanted:
        if name == "claude":
            out.append(install_claude(project, python, db, print_only, use_db=False))
        elif name == "codex":
            out.append(install_codex(project, python, db, print_only, use_db=False))
        elif name == "dsh":
            out.append(install_dsh(project, python, db, print_only, use_db=False))
        else:
            out.append(f"Unknown client: {name}")
    return "\n\n".join(out)


def print_all(project: str, python: str | None = None, db: str | None = None) -> str:
    return install("all", project, python or sys.executable, db, print_only=True)


def _uninstall_claude_project(project: str, print_only: bool = False) -> str:
    path = Path(project) / ".mcp.json"
    if not path.is_file():
        return "Claude Code: no .mcp.json; nothing to remove."
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return f"Claude Code: {path} is not valid JSON; not modified."
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or "cppgraph" not in servers:
        return "Claude Code: cppgraph is not configured in .mcp.json."
    if print_only:
        return f"Claude Code: remove cppgraph from {path}"
    del servers["cppgraph"]
    if not servers and set(data.keys()) <= {"mcpServers"}:
        path.unlink()
        return f"Claude Code: removed {path}"
    _write_json(path, data)
    return f"Claude Code: removed cppgraph from {path}"


def uninstall_claude(project: str, print_only: bool = False, scope: str = "all") -> str:
    out: list[str] = []
    if scope in ("all", "project"):
        out.append(_uninstall_claude_project(project, print_only))
    scopes = ["local", "user"] if scope == "all" else ([] if scope == "project" else [scope])
    for sc in scopes:
        cmd = ["claude", "mcp", "remove", "--scope", sc, "cppgraph"]
        if print_only:
            out.append("Claude Code: " + " ".join(cmd))
            continue
        exe = shutil.which("claude")
        if not exe:
            out.append("Claude Code CLI not found; run: " + " ".join(cmd))
            continue
        rc, msg = _run_cli([exe] + cmd[1:], cwd=project if sc == "local" else None)
        if rc == 0:
            out.append(f"Claude Code: removed {sc} scope.")
        else:
            out.append(f"Claude Code: no {sc} entry ({msg.strip()[:120]}).")
    return chr(10).join(out)


def uninstall_codex(project: str, print_only: bool = False) -> str:
    out: list[str] = []
    local = Path(project) / ".codex" / "config.toml"
    if local.is_file():
        text = local.read_text(encoding="utf-8-sig")
        if re.search(r"^\s*\[mcp_servers\.cppgraph\]\s*(?:#.*)?$", text, re.M):
            if print_only:
                out.append(f"Codex: remove cppgraph from {local}")
            else:
                new_text = _remove_codex_cppgraph_table(text)
                if new_text.strip():
                    local.write_text(new_text, encoding="utf-8")
                else:
                    local.unlink()
                out.append(f"Codex: removed cppgraph from {local}")
    cmd = ["codex", "mcp", "remove", "cppgraph"]
    if print_only:
        out.append("Codex: " + " ".join(cmd))
        return chr(10).join(out)
    exe = shutil.which("codex")
    if not exe:
        out.append("Codex CLI not found; run: codex mcp remove cppgraph")
        return chr(10).join(out)
    rc, _ = _run_cli([exe, "mcp", "get", "cppgraph"])
    if rc != 0:
        out.append("Codex: cppgraph is not configured.")
    else:
        rc, msg = _run_cli([exe, "mcp", "remove", "cppgraph"])
        if rc != 0:
            out.append(f"Codex: remove failed ({msg.strip()})")
        else:
            out.append("Codex: removed cppgraph.")
    return chr(10).join(out)


def _remove_dsh_block(text: str) -> tuple[str, bool]:
    lines = text.splitlines()
    idx = None
    for i, line in enumerate(lines):
        if re.match(r"^\s*-\s*id:\s*mcp-cppgraph\s*$", line):
            idx = i
            break
    if idx is None:
        return text, False

    indent = len(lines[idx]) - len(lines[idx].lstrip())
    end = idx + 1
    while end < len(lines):
        line = lines[end]
        if line.strip() and (len(line) - len(line.lstrip())) <= indent:
            break
        end += 1

    block_start = idx
    for j in range(idx, -1, -1):
        if lines[j].startswith("- insert:"):
            block_start = j
            break

    block_end = len(lines)
    for j in range(idx + 1, len(lines)):
        if lines[j].startswith("- "):
            block_end = j
            break

    remaining = lines[block_start:idx] + lines[end:block_end]
    if not any(re.match(r"^\s*-\s*id:", line) for line in remaining):
        new_lines = lines[:block_start] + lines[block_end:]
    else:
        new_lines = lines[:idx] + lines[end:]
    return "\n".join(new_lines).rstrip() + "\n", True


def _remove_agents_section(text: str) -> tuple[str, bool]:
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.strip().lower() == "## cppgraph":
            start = i
            break
    if start is None:
        return text, False
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith("## "):
            end = j
            break
    new_lines = lines[:start] + lines[end:]
    return "\n".join(new_lines).rstrip() + "\n", True


def uninstall_dsh(project: str, print_only: bool = False) -> str:
    home = Path(os.environ.get("DSH_HOME") or (Path.home() / ".dsh"))
    patch = home / "cordis.patch.yml"
    agents = home / "AGENTS.md"
    if not patch.is_file():
        return "DeepSeek Harness: no cordis.patch.yml; nothing to remove."
    text = patch.read_text(encoding="utf-8-sig")
    new_text, removed = _remove_dsh_block(text)
    if not removed:
        return "DeepSeek Harness: cppgraph block not found (serverName: cppgraph)."
    if print_only:
        return f"DeepSeek Harness: remove cppgraph from {patch}"
    patch.write_text(new_text, encoding="utf-8")
    if agents.is_file():
        try:
            agent_text = agents.read_text(encoding="utf-8-sig")
            agent_new, agent_removed = _remove_agents_section(agent_text)
            if agent_removed:
                agents.write_text(agent_new, encoding="utf-8")
        except Exception:
            pass
    return f"DeepSeek Harness: removed cppgraph from {patch}"


def uninstall(client: str, project: str, print_only: bool = False, scope: str = "all") -> str:
    project = os.path.abspath(project)
    out: list[str] = []
    wanted = ["claude", "codex", "dsh"] if client == "all" else [client]
    for name in wanted:
        if name == "claude":
            out.append(uninstall_claude(project, print_only, scope))
        elif name == "codex":
            out.append(uninstall_codex(project, print_only))
        elif name == "dsh":
            out.append(uninstall_dsh(project, print_only))
        else:
            out.append(f"Unknown client: {name}")
    return "\n\n".join(out)
