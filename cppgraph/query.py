from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable

from . import __version__
from .config import is_header, is_under, rel_to
from .store import Store

_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "gbk", "latin-1")


def _short(text: str, limit: int) -> str:
    text = (text or "").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Query:
    def __init__(self, db_path: str | os.PathLike[str], project: str | None = None):
        self.store = Store(db_path, create=False)
        self.project = os.path.abspath(project) if project else (self.store.meta_get("project") or "")
        self.db_path = os.path.abspath(os.fspath(db_path))
        self.source_encoding = ""
        self._synthetic_cache: set[str] | None = None
        if self.project:
            try:
                from .project import load_config

                self.source_encoding = str(
                    load_config(self.project).get("source_encoding") or ""
                ).strip().lower()
            except Exception:
                pass

    def close(self) -> None:
        self.store.close()

    # ------------------------------------------------------------------ format
    def _rel(self, path: str) -> str:
        if path and self.project and is_under(path, self.project):
            return rel_to(path, self.project)
        return path or "?"

    def _synthetic_paths(self) -> set[str]:
        if self._synthetic_cache is None:
            self._synthetic_cache = self.store.synthetic_paths()
        return self._synthetic_cache

    def _where(self, node: dict[str, Any]) -> str:
        path = node.get("file", "")
        suffix = ""
        if path and os.path.normcase(os.path.normpath(path)) in self._synthetic_paths():
            suffix = " [extra]"
        return f"{self._rel(path)}:{node.get('line', 0)}{suffix}"

    def _label(self, node: dict[str, Any] | None) -> str:
        if node is None:
            return "<missing>"
        name = node.get("qualified") or node.get("name") or "<anonymous>"
        return f"{name} [{node.get('kind', 'symbol')}]"

    def _one_line(self, node: dict[str, Any], sig: bool = False) -> str:
        s = f"{self._label(node)}  {self._where(node)}"
        if not node.get("is_def"):
            s += "  [decl]"
        if sig and node.get("sig"):
            s += f"  {_short(node['sig'], 120)}"
        return s

    @staticmethod
    def _declaration_note(nodes: list[dict[str, Any]]) -> str:
        if nodes and all(not n.get("is_def") for n in nodes):
            return (
                "note: only a declaration was indexed; no definition belongs to "
                "this compile DB. Check that its .c/.cpp is in compile_commands.json "
                "and not excluded."
            )
        return ""

    def _resolve(self, symbol: str) -> tuple[list[dict[str, Any]], str | None]:
        nodes = self.store.resolve(symbol)
        if not nodes:
            hint = self.store.search(symbol, 5)
            if hint:
                names = ", ".join(
                    (n.get("qualified") or n.get("name") or "?") for n in hint
                )
                return [], f"No exact match for {symbol!r}. Closest symbols: {names}"
            return [], f"No symbol found for {symbol!r}."
        return nodes, None

    # ------------------------------------------------------------------ tools
    def search(self, query: str, limit: int = 15) -> str:
        rows = self.store.search(query, limit)
        if not rows:
            return f'No symbols matching "{query}".'
        lines = [f'Symbols matching "{query}" ({len(rows)}):']
        for r in rows:
            lines.append(f"- {self._one_line(r, sig=True)}")
        return "\n".join(lines)

    def node(self, symbol: str) -> str:
        nodes, err = self._resolve(symbol)
        if err:
            return err
        if len(nodes) > 1:
            lines = [f'"{symbol}" matches {len(nodes)} symbols:']
            for n in nodes:
                lines.append(f"- {self._one_line(n, sig=True)}")
            lines.append("Use a more qualified name (e.g. Namespace::Class::method).")
            return "\n".join(lines)
        n = nodes[0]
        callers = self.store.neighbors([n["id"]], "reverse", ("calls", "registers"))
        callees = self.store.neighbors([n["id"]], "forward", ("calls",))
        lines = [
            self._label(n),
            f"  location: {self._where(n)}",
        ]
        if n.get("sig"):
            lines.append(f"  signature: {_short(n['sig'], 300)}")
        if not n.get("is_def"):
            lines.append("  [declaration only] no definition in the indexed compile units")
        lines.append(f"  callers: {self._count_nodes(callers)}")
        lines.append(f"  callees: {self._count_nodes(callees)}")
        for item in callers[:6]:
            tag = " [registered]" if item.get("edge_kind") == "registers" else ""
            lines.append(
                f"    <- {self._label(item['node'])}{tag} at "
                f"{self._rel(item['site_file'])}:{item['site_line']}"
            )
        for item in callees[:6]:
            tag = " [inferred]" if float(item.get("confidence", 1.0)) < 1.0 else ""
            lines.append(
                f"    -> {self._label(item['node'])}{tag} at "
                f"{self._rel(item['site_file'])}:{item['site_line']}"
            )
        note = self._declaration_note(nodes)
        if note:
            lines.append(note)
        return "\n".join(lines)

    @staticmethod
    def _count_nodes(items: Iterable[dict[str, Any]]) -> int:
        return len({i["node"]["id"] for i in items})

    def _render_levels(
        self, title: str, root: list[dict[str, Any]], levels: list[list[dict[str, Any]]], limit: int
    ) -> str:
        lines = [title]
        if not levels or not any(levels):
            lines.append("  (none)")
            return "\n".join(lines)
        for depth, rows in enumerate(levels, start=1):
            if not rows:
                continue
            shown = rows[:limit]
            lines.append(f"  [depth {depth}] {len(rows)} symbol(s)")
            for item in shown:
                node = item["node"]
                tag = ""
                if item.get("edge_kind") == "overrides":
                    tag = " [override]"
                elif item.get("edge_kind") == "registers":
                    tag = " [registered]"
                elif float(item.get("confidence", 1.0)) < 1.0:
                    tag = " [inferred]"
                lines.append(
                    f"  - {self._label(node)}{tag}  {self._where(node)}"
                    f"  (via call at {self._rel(item['site_file'])}:{item['site_line']})"
                )
            if len(rows) > len(shown):
                lines.append(f"  ... {len(rows) - len(shown)} more")
        return "\n".join(lines)

    def callers(self, symbol: str, depth: int = 1, limit: int = 25) -> str:
        nodes, err = self._resolve(symbol)
        if err:
            return err
        ids = self.store.family([n["id"] for n in nodes])
        levels = self.store.bfs(
            ids, depth=depth, direction="reverse", kinds=("calls", "registers")
        )
        title = f"Callers of {self._label(nodes[0])} (upstream, depth {depth}):"
        text = self._render_levels(title, nodes, levels, limit)
        note = self._declaration_note(nodes)
        return text + (chr(10) + note if note else "")

    def callees(self, symbol: str, depth: int = 1, limit: int = 25) -> str:
        nodes, err = self._resolve(symbol)
        if err:
            return err
        # Do NOT start from the virtual family here: family members include the
        # base method that a derived override calls directly, and seeding the
        # BFS with it would suppress that edge as "already visited".
        ids = [n["id"] for n in nodes]
        levels = self.store.bfs(ids, depth=depth, direction="forward", kinds=("calls",))
        title = f"Callees of {self._label(nodes[0])} (downstream, depth {depth}):"
        text = self._render_levels(title, nodes, levels, limit)
        note = self._declaration_note(nodes)
        return text + (chr(10) + note if note else "")

    def call_tree(
        self,
        symbol: str,
        direction: str = "callees",
        depth: int = 3,
        max_nodes: int = 120,
        max_children: int = 25,
    ) -> str:
        nodes, err = self._resolve(symbol)
        if err:
            return err
        if direction not in {"callees", "callers"}:
            return "direction must be 'callees' or 'callers'"
        forward = direction == "callees"
        root = nodes[0]
        lines = [self._one_line(root, sig=True)]
        shown = {"n": 1}
        stack: set[str] = set()
        hidden_children = {"n": 0}
        budget_hit = {"v": False}
        kinds = ("calls",) if forward else ("calls", "registers")

        def walk(nid: str, prefix: str, remaining: int) -> None:
            if remaining <= 0 or shown["n"] >= max_nodes:
                return
            if nid in stack:
                return
            stack.add(nid)
            items = self.store.neighbors(
                [nid], "forward" if forward else "reverse", kinds
            )
            # De-duplicate by node, keeping the first call site.
            seen: set[str] = set()
            uniq: list[dict[str, Any]] = []
            for item in items:
                oid = item["node"]["id"]
                if oid in seen:
                    continue
                seen.add(oid)
                uniq.append(item)
            selected = uniq[:max_children]
            hidden = max(0, len(uniq) - len(selected))
            for idx, item in enumerate(selected):
                if shown["n"] >= max_nodes:
                    budget_hit["v"] = True
                    lines.append(
                        prefix + "  ... (max_nodes budget reached; remaining children omitted)"
                    )
                    break
                shown["n"] += 1
                last = idx == len(selected) - 1 and hidden == 0
                connector = "└─ " if last else "├─ "
                child_prefix = "   " if last else "│  "
                node = item["node"]
                if item.get("edge_kind") == "registers":
                    tag = " [registered]"
                elif float(item.get("confidence", 1.0)) < 1.0:
                    tag = " [inferred]"
                else:
                    tag = ""
                lines.append(
                    prefix
                    + connector
                    + self._label(node)
                    + tag
                    + f"  {self._where(node)}"
                )
                walk(node["id"], prefix + child_prefix, remaining - 1)
            if hidden:
                hidden_children["n"] += hidden
                lines.append(
                    prefix
                    + f"  ... {hidden} more (child limit {max_children}; "
                    "increase max_children or use cppgraph_callees --depth N)"
                )
            stack.discard(nid)

        walk(root["id"], "", depth)
        if budget_hit["v"]:
            lines.append(
                f"note: node budget {max_nodes} reached; the tree is truncated. "
                "Increase max_nodes or use cppgraph_callees --depth N for a flat list."
            )
        if hidden_children["n"]:
            lines.append(
                f"note: {hidden_children['n']} child call(s) omitted by the "
                f"per-node limit {max_children}; the tree is not exhaustive. "
                "Use max_children N or cppgraph_callees --depth N."
            )
        note = self._declaration_note(nodes)
        if note:
            lines.append(note)
        return "\n".join(lines)

    def path(self, src: str, dst: str, max_paths: int = 3, max_depth: int = 8) -> str:
        src_nodes, err1 = self._resolve(src)
        if err1:
            return err1
        dst_nodes, err2 = self._resolve(dst)
        if err2:
            return err2
        src_ids = [n["id"] for n in src_nodes]
        dst_ids = [n["id"] for n in dst_nodes]
        if set(src_ids) & set(dst_ids):
            return f"{src!r} and {dst!r} resolve to the same symbol."
        paths = self.store.shortest_paths(
            src_ids,
            dst_ids,
            max_depth=max_depth,
            max_paths=max_paths,
            kinds=("calls", "registers"),
        )
        if not paths:
            return (
                f"No call path found from {src!r} to {dst!r} within depth {max_depth}.\n"
                "Callback/task registration edges are included. Try a larger max_depth, "
                "or verify the direction (call path is from caller to callee)."
            )
        lines = [f"Call paths from {src!r} to {dst!r} ({len(paths)}):"]
        for idx, steps in enumerate(paths, start=1):
            lines.append(f"Path {idx} ({len(steps)} hop(s)):")
            first = steps[0]
            lines.append(f"  {self._label(first['node'])}  {self._where(first['node'])}")
            for step in steps:
                target = self.store.get_node(step["to"])
                if target is None:
                    continue
                if step.get("edge_kind") == "registers":
                    tag = " [registered]"
                    via = "registered"
                else:
                    tag = " [inferred]" if float(step.get("confidence", 1.0)) < 1.0 else ""
                    via = "call"
                lines.append(
                    f"    -> {self._label(target)}{tag}  {self._where(target)}"
                    f"   [{via} at {self._rel(step['site_file'])}:{step['site_line']}]"
                )
        return "\n".join(lines)

    def impact(self, symbol: str, depth: int = 2, limit: int = 30) -> str:
        nodes, err = self._resolve(symbol)
        if err:
            return err
        family = self.store.family([n["id"] for n in nodes])
        levels = self.store.bfs(
            family,
            depth=depth,
            direction="reverse",
            kinds=("calls", "registers", "overrides"),
        )
        title = f"Impact of {self._label(nodes[0])} (what can break, depth {depth}):"
        lines = [title]
        affected: set[str] = set(family)
        if not any(levels):
            lines.append("  (no callers or overrides found)")
        for d, rows in enumerate(levels, start=1):
            if not rows:
                continue
            lines.append(f"  [depth {d}] {len(rows)} symbol(s)")
            for item in rows[:limit]:
                affected.add(item["node"]["id"])
                if item.get("edge_kind") == "overrides":
                    tag = " [override]"
                elif item.get("edge_kind") == "registers":
                    tag = " [registered]"
                else:
                    tag = ""
                lines.append(
                    f"  - {self._label(item['node'])}{tag}  {self._where(item['node'])}"
                    f"  (via {self._rel(item['site_file'])}:{item['site_line']})"
                )
            if len(rows) > limit:
                lines.append(f"  ... {len(rows) - limit} more")

        # Changing a header recompiles every TU that (transitively) includes it.
        headers: dict[str, list[str]] = {}
        for nid in affected:
            n = self.store.get_node(nid)
            if n and is_header(n.get("file", "")):
                tus = self.store.header_dependents(n["file"])
                if tus:
                    headers.setdefault(n["file"], tus)
        if headers:
            lines.append("  header compile impact:")
            for header, tus in list(headers.items())[:8]:
                sample = ", ".join(self._rel(t) for t in tus[:5])
                lines.append(
                    f"  - {self._rel(header)} -> {len(tus)} TU(s): {sample}"
                    + (" ..." if len(tus) > 5 else "")
                )
        return "\n".join(lines)

    def implementations(self, symbol: str) -> str:
        nodes, err = self._resolve(symbol)
        if err:
            return err
        lines: list[str] = []
        for n in nodes[:5]:
            kind = n.get("kind")
            if kind in {"class", "struct", "union", "class_template"}:
                seen = {n["id"]}
                frontier = [n["id"]]
                found: list[tuple[int, dict[str, Any]]] = []
                for depth in range(1, 9):
                    nxt: list[str] = []
                    for nid in frontier:
                        for item in self.store.neighbors([nid], "reverse", ("inherits",)):
                            oid = item["node"]["id"]
                            if oid not in seen:
                                seen.add(oid)
                                found.append((depth, item["node"]))
                                nxt.append(oid)
                    frontier = nxt
                    if not frontier:
                        break
                lines.append(f"Derived/implementing types of {self._label(n)} ({len(found)}):")
                if not found:
                    lines.append("  (none)")
                for depth, node in found:
                    lines.append("  " * depth + "- " + self._label(node) + "  " + self._where(node))
            elif kind in {"method", "destructor"}:
                family = self.store.family([n["id"]])
                others = [self.store.get_node(i) for i in family if i != n["id"]]
                others = [o for o in others if o is not None]
                lines.append(f"Overrides/implementations of {self._label(n)} ({len(others)}):")
                if not others:
                    lines.append("  (none)")
                for o in others:
                    tag = " [virtual]" if o.get("is_virtual") else ""
                    lines.append(f"  - {self._label(o)}{tag}  {self._where(o)}")
            else:
                lines.append(f"{self._label(n)} is not a class or method; no implementations.")
        return chr(10).join(lines)

    def affected(self, files: list[str] | None = None, tests_only: bool = False) -> str:
        if not files:
            changed: list[str] = []
            for row in self.store.files():
                try:
                    st = os.stat(row["path"])
                except OSError:
                    changed.append(row["path"])
                    continue
                if (
                    int(row["size"]) != int(st.st_size)
                    or abs(float(row["mtime"]) - float(st.st_mtime)) > 1e-6
                ):
                    changed.append(row["path"])
            if not changed:
                return "No changed files detected since the index. Pass file paths explicitly."
        else:
            changed = []
            for f in files:
                p = f if os.path.isabs(f) else os.path.join(self.project, f)
                changed.append(os.path.normpath(p))
        info = self.store.affected_files(changed)
        lines = [f"Changed file(s): {len(changed)}"]
        for c in changed[:30]:
            lines.append("  - " + self._rel(c))
        tests = info["tests"]
        if tests:
            lines.append(f"Affected tests ({len(tests)}):")
            for t in tests[:50]:
                lines.append("  - " + self._rel(t))
        else:
            lines.append("Affected tests: (none detected)")
        if not tests_only:
            dep = [f for f in info["files"] if f not in set(tests)]
            if dep:
                lines.append(f"Affected dependents ({len(dep)}):")
                for f in dep[:50]:
                    lines.append("  - " + self._rel(f))
            else:
                lines.append("Affected dependents: (none)")
            tus = info["tus"]
            if tus:
                lines.append(f"Affected TUs (compile) ({len(tus)}):")
                for t in tus[:50]:
                    lines.append("  - " + self._rel(t))
            else:
                lines.append("Affected TUs: (none)")
        return chr(10).join(lines)

    def file_view(
        self, path: str, start: int | None = None, end: int | None = None, max_lines: int = 400
    ) -> str:
        if not path:
            return "node --file needs a path."
        p = path if os.path.isabs(path) else os.path.join(self.project, path)
        p = os.path.normpath(p)
        if self.project and not is_under(p, self.project):
            return f"Refusing to read outside the project: {p}"
        if not os.path.isfile(p):
            return f"File not found: {p}"
        try:
            data = Path(p).read_bytes()
        except OSError as exc:
            return f"Cannot read {p}: {exc}"
        text, decode_err = self._decode_source(data)
        if decode_err:
            return f"{self._rel(p)}: {decode_err}"
        total = len(text.splitlines())
        if total == 0:
            return f"File: {self._rel(p)} (0 lines); file is empty."
        s = max(1, int(start or 1))
        if s > total:
            return (
                f"File: {self._rel(p)} ({total} lines); "
                f"requested start {s} is past EOF."
            )
        requested_end = int(end) if end else None
        e = requested_end if requested_end else min(total, s + max_lines - 1)
        e = min(total, max(s, e))
        body, err = self._read_snippet(p, s, e, max_lines=max_lines)
        if err:
            return f"{self._rel(p)}: {err}"
        includers = [
            r[0]
            for r in self.store._rows(
                "SELECT DISTINCT src_file FROM includes WHERE dst_file=?", (p,)
            )
        ]
        tus = self.store.tus_including(p)
        lines = [f"File: {self._rel(p)} ({total} lines)"]
        if includers:
            lines.append(f"Included by ({len(includers)}):")
            lines.extend("  - " + self._rel(x) for x in includers[:20])
        if tus:
            lines.append("Indexed in TU(s): " + ", ".join(self._rel(x) for x in tus[:10]))
        lines.append("```cpp")
        lines.append(body)
        lines.append("```")
        if requested_end and requested_end > total:
            lines.append(
                f"(requested end {requested_end} clamped to {e}; file has {total} lines)"
            )
        elif e < total:
            lines.append(f"(showing lines {s}-{e} of {total}; use --start/--end for more)")
        return chr(10).join(lines)

    def render_cycles(self, cycles: list[list[str]]) -> str:
        if not cycles:
            return "No include cycles."
        lines = [f"Include cycles ({len(cycles)}):"]
        for i, path in enumerate(cycles, 1):
            lines.append(f"{i}. " + " -> ".join(self._rel(x) for x in path))
        return chr(10).join(lines)

    def cycles(self, limit: int = 50) -> str:
        return self.render_cycles(self.store.include_cycles(limit))

    # ------------------------------------------------------------------ snippets
    def _decode_source(self, data: bytes) -> tuple[str | None, str | None]:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            try:
                return data.decode("utf-16"), None
            except UnicodeDecodeError:
                return None, "cannot decode UTF-16 source"
        if b"\x00" in data[:65536]:
            return None, "file contains NUL bytes (looks encrypted or binary)"
        try:
            return data.decode("utf-8-sig"), None
        except UnicodeDecodeError:
            pass
        if self.source_encoding and self.source_encoding not in {
            "utf-8", "utf8", "utf_8", "ascii", "us-ascii", "utf-8-sig", "utf8-sig"
        }:
            try:
                return data.decode(self.source_encoding), None
            except (LookupError, UnicodeDecodeError):
                pass
        for enc in _ENCODINGS:
            try:
                return data.decode(enc), None
            except UnicodeDecodeError:
                continue
        return data.decode("latin-1", errors="replace"), None

    def _read_snippet(
        self, path: str, start: int, end: int, max_lines: int = 80
    ) -> tuple[str, str | None]:
        if self.project and not is_under(path, self.project):
            return "", "path is outside the project"
        try:
            size = os.path.getsize(path)
        except OSError as exc:
            return "", f"cannot stat file: {exc}"
        if size > 20 * 1024 * 1024:
            return "", f"file too large to snippet ({size} bytes)"
        try:
            data = Path(path).read_bytes()
        except OSError as exc:
            return "", f"cannot read file: {exc}"
        text, decode_err = self._decode_source(data)
        if decode_err:
            return "", decode_err
        lines = text.splitlines()
        if not lines:
            return "", "file is empty"
        start = max(1, int(start))
        if start > len(lines):
            return "", f"start line {start} is past EOF (file has {len(lines)} lines)"
        end = min(len(lines), int(end) if end else start)
        if end < start:
            end = start
        end = min(end, start + max_lines - 1)
        body = "\n".join(f"{i:6d}  {lines[i - 1]}" for i in range(start, end + 1))
        return body, None

    def context(
        self,
        query: str,
        max_files: int = 6,
        max_tokens: int = 12000,
        max_lines_per_symbol: int = 80,
    ) -> str:
        seeds = self.store.search(query, 10)
        if not seeds:
            return f'No symbols matching "{query}".'
        picked: list[dict[str, Any]] = []
        seen: set[str] = set()

        def add(n: dict[str, Any] | None) -> None:
            if n and n["id"] not in seen:
                seen.add(n["id"])
                picked.append(n)

        for n in seeds[:6]:
            add(n)
            for item in self.store.neighbors([n["id"]], "forward", ("calls",))[:4]:
                add(item["node"])
            for item in self.store.neighbors([n["id"]], "reverse", ("calls", "registers"))[:3]:
                add(item["node"])

        by_file: dict[str, list[dict[str, Any]]] = {}
        for n in picked:
            by_file.setdefault(n["file"], []).append(n)

        budget = max(2000, int(max_tokens) * 4)
        lines: list[str] = [
            f'# Code context for "{query}"',
            "",
            f"_Indexed symbols: {len(picked)} across {len(by_file)} file(s)._",
            "",
        ]
        used = 0
        files_done = 0
        for file, nodes in sorted(by_file.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            if files_done >= max_files:
                lines.append(f"_... {len(by_file) - files_done} more file(s) omitted._")
                break
            files_done += 1
            lines.append(f"## {self._rel(file)}")
            for n in nodes[:8]:
                header = f"### {self._label(n)}  ({self._where(n)})"
                if n.get("sig"):
                    header += f"\n`{_short(n['sig'], 300)}`"
                lines.append(header)
                body, err = self._read_snippet(
                    file,
                    max(1, int(n.get("line", 1)) - 3),
                    n.get("end_line", n.get("line", 1)),
                    max_lines_per_symbol,
                )
                if err:
                    lines.append(f"_({err})_")
                else:
                    block = "```cpp\n" + body + "\n```"
                    if used + len(block) > budget:
                        lines.append("_... snippet omitted (token budget)._")
                    else:
                        used += len(block)
                        lines.append(block)
                callers = self.store.neighbors([n["id"]], "reverse", ("calls", "registers"))
                callees = self.store.neighbors([n["id"]], "forward", ("calls",))
                if callers:
                    sample = ", ".join(
                        self._label(i["node"]) for i in callers[:4]
                    )
                    lines.append(f"Called by: {sample}")
                if callees:
                    sample = ", ".join(
                        self._label(i["node"]) for i in callees[:5]
                    )
                    lines.append(f"Calls: {sample}")
                lines.append("")
            if used > budget:
                lines.append("_(context budget reached; remaining files omitted)_")
                break

        # Short call paths among the first few seeds are often the answer.
        seed_ids = [n["id"] for n in seeds[:4]]
        for i in range(len(seed_ids)):
            for j in range(len(seed_ids)):
                if i == j:
                    continue
                paths = self.store.shortest_paths(
                    [seed_ids[i]], [seed_ids[j]], max_depth=5, max_paths=1
                )
                if paths:
                    steps = paths[0]
                    if steps:
                        chain = [self._label(steps[0]["node"])]
                        for st in steps:
                            t = self.store.get_node(st["to"])
                            if t:
                                chain.append(self._label(t))
                        lines.append("Call path: " + " -> ".join(chain))
                    break
            if len(lines) > 400:
                break
        text = "\n".join(lines).strip() + "\n"
        if len(text) > budget:
            text = text[:budget] + "\n...(truncated)\n"
        return text

    def files(self, limit: int = 200) -> str:
        rows = self.store.files()
        if not rows:
            return "No indexed files."
        rels = sorted(self._rel(r["path"]) for r in rows)
        extra = 0
        marked: list[str] = []
        for row in sorted(rows, key=lambda x: self._rel(x["path"])):
            rel = self._rel(row["path"])
            if int(row.get("synthetic", 0) or 0) or row.get("source_set"):
                extra += 1
                tag = row.get("source_set") or "extra"
                marked.append(f"{rel} [extra:{tag}]")
            else:
                marked.append(rel)
        from collections import Counter

        tops = Counter(r.split("/", 1)[0] if "/" in r else "(root)" for r in rels)
        lines = [f"{len(rels)} indexed file(s)" + (f" ({extra} extra)" if extra else "") + ":"]
        rels = marked
        lines.append(
            "by top-level: "
            + ", ".join(f"{name} ({count})" for name, count in tops.most_common(12))
        )
        shown = rels if limit <= 0 else rels[:limit]
        lines.extend("- " + r for r in shown)
        if len(shown) < len(rels):
            lines.append(f"... {len(rels) - len(shown)} more (use --limit 0 for all)")
        return "\n".join(lines)

    @staticmethod
    def _path_filter_match(value: str | None, actual: str | None) -> bool:
        if not value:
            return True
        if not actual:
            return False
        if os.path.isabs(value):
            return os.path.normcase(os.path.normpath(value)) == os.path.normcase(
                os.path.normpath(actual)
            )
        v = value.replace("\\", "/").strip().lstrip("./").casefold()
        a = actual.replace("\\", "/").casefold()
        return a == v or a.endswith("/" + v) or a.rsplit("/", 1)[-1] == v

    def unresolved(
        self, limit: int = 100, tu: str | None = None, file: str | None = None
    ) -> str:
        all_rows = self.store.unresolved(0, None, None)
        total_all = len(all_rows)
        matched = [
            row
            for row in all_rows
            if self._path_filter_match(file, row.get("file"))
            and self._path_filter_match(tu, row.get("tu"))
        ]
        total = len(matched)
        rows = matched[:limit] if limit and limit > 0 else matched
        if not rows:
            if total_all:
                return f"No unresolved calls match the filter ({total_all} total in the index)."
            return "No unresolved calls."
        if total != total_all:
            header = (
                f"Unresolved calls ({len(rows)} shown / {total} matching, "
                f"{total_all} in index):"
            )
        else:
            header = f"Unresolved calls ({len(rows)} shown / {total} total):"
        lines = [header]
        for row in rows:
            src = self.store.get_node(row["src"])
            label = self._label(src) if src else (row["src"] or "?")
            loc = (
                f"{self._rel(row['file'])}:{row['line']}"
                if row.get("file")
                else "?"
            )
            tu_note = f"  [TU {self._rel(row['tu'])}]" if row.get("tu") else ""
            lines.append(f"- {label} -> {row['ref_name']} at {loc}{tu_note}")
        lines.append("")
        lines.append(
            "These call sites have no resolved target: function pointers, "
            "undeclared externs, or source files not in the compile DB. "
            "Resolved edges are in cppgraph_node / cppgraph_callees."
        )
        return chr(10).join(lines)

    def dataflow(
        self,
        variable: str,
        function: str | None = None,
        depth: int = 1,
        limit: int = 50,
    ) -> str:
        if not self.store._has_table("variable_events"):
            return (
                "This index has no variable dataflow data. "
                "Run `cppgraph index` (full reindex) to populate it."
            )
        candidates = self.store.resolve_variable(variable, function, limit=20)
        if not candidates:
            hint = ""
            if function:
                hint = f" for function {function!r}"
            return (
                f"No variable found for {variable!r}{hint} in the dataflow index.\n"
                "Dataflow tracks variables (locals, parameters, globals, fields), not functions."
            )
        if len(candidates) > 1 and not function:
            lines = [f"{variable!r} matches {len(candidates)} variables:"]
            for c in candidates:
                owner = self._func_label(c.get("func", ""))
                lines.append(
                    f"- {c.get('qualified') or c.get('name')} [{c.get('scope')}]"
                    f"  {self._rel(c.get('file', ''))}:{c.get('line', 0)}"
                    + (f"  in {owner}" if owner else "")
                    + f"  ({c.get('events', 0)} events)"
                )
            lines.append(
                "Use --function FUNC or a qualified name to disambiguate."
            )
            return "\n".join(lines)

        c = candidates[0]
        var = c["var"]
        events = self.store.variable_events_for(var, limit=0 if limit <= 0 else max(1000, limit))
        if not events:
            return f"No dataflow events found for {c.get('qualified') or variable!r}."
        flows = self.store.variable_flows_for(var, "both", limit=500)
        root_name = c.get("qualified") or c.get("name") or var
        lines = [
            f"Dataflow for {root_name} [{c.get('scope') or 'variable'}]  "
            f"{self._rel(c.get('file', ''))}:{c.get('line', 0)}",
        ]
        if c.get("is_def"):
            lines.append("  definition: indexed definition")
        else:
            lines.append("  definition: declaration/indexed reference only")

        lines.append("")
        lines.append(f"Timeline (static source order; {len(events)} event(s)):")
        shown_events = events if limit <= 0 else events[:limit]
        for e in shown_events:
            tag = {
                "declare": "[def]" if e.get("is_def") else "[decl]",
                "init": "[init]",
                "write": "[write]",
                "read": "[read]",
                "readwrite": "[read/write]",
                "address": "[address]",
                "deref": "[deref]",
                "arg": "[arg]",
                "return": "[return]",
                "unresolved": "[unresolved pointee]",
            }.get(e.get("kind", ""), f"[{e.get('kind', '?')}]")
            owner = self._func_label(e.get("func", ""))
            where = f"{self._rel(e.get('file', ''))}:{e.get('line', 0)}:{e.get('col', 0)}"
            expr = f"  {_short(e.get('expr', ''), 100)}" if e.get("expr") else ""
            extra = " [extra]" if os.path.normcase(os.path.normpath(e.get("file", ""))) in self._synthetic_paths() else ""
            prefix = f"[{owner}] " if owner else ""
            lines.append(f"  {tag:<20} {prefix}{where}{extra}{expr}")
        if limit > 0 and len(events) > limit:
            lines.append(f"  ... {len(events) - limit} more event(s) (use --limit 0)")

        incoming = [f for f in flows if f.get("dst") == var]
        outgoing = [f for f in flows if f.get("src") == var]
        if incoming or outgoing:
            lines.append("")
        if incoming:
            lines.append("Sources (static):")
            for f in incoming[: max(1, limit)]:
                kind = f.get("kind", "")
                tag = " [inferred]" if float(f.get("confidence", 1.0)) < 1.0 else ""
                lines.append(
                    f"  {self._flow_src_label(f)} -> {root_name} [{kind}]{tag}"
                    f"  {self._rel(f.get('file', ''))}:{f.get('line', 0)}"
                )
            if limit > 0 and len(incoming) > limit:
                lines.append(f"  ... {len(incoming) - limit} more")
        if outgoing:
            lines.append("Outgoing (static):")
            for f in outgoing[: max(1, limit)]:
                kind = f.get("kind", "")
                tag = " [inferred]" if float(f.get("confidence", 1.0)) < 1.0 else ""
                lines.append(
                    f"  {root_name} -> {self._flow_dst_label(f)} [{kind}]{tag}"
                    f"  {self._rel(f.get('file', ''))}:{f.get('line', 0)}"
                )
            if limit > 0 and len(outgoing) > limit:
                lines.append(f"  ... {len(outgoing) - limit} more")

        if depth > 0:
            for direction, title in (("up", "Upstream"), ("down", "Downstream")):
                levels = self._dataflow_levels(var, direction, depth, limit)
                if any(levels):
                    lines.append("")
                    lines.append(f"{title} (depth {depth}):")
                    for level, rows in enumerate(levels, 1):
                        if not rows:
                            continue
                        lines.append(f"  [depth {level}] {len(rows)} hop(s)")
                        for src, flow, other in rows[: max(1, limit)]:
                            if direction == "up":
                                a, b = self._flow_src_label(flow), self._flow_dst_label(flow)
                            else:
                                a, b = self._flow_src_label(flow), self._flow_dst_label(flow)
                            tag = " [inferred]" if float(flow.get("confidence", 1.0)) < 1.0 else ""
                            lines.append(
                                f"    {a} -> {b} [{flow.get('kind', '')}]{tag}"
                                f"  {self._rel(flow.get('file', ''))}:{flow.get('line', 0)}"
                            )
                        if limit > 0 and len(rows) > limit:
                            lines.append(f"    ... {len(rows) - limit} more")

        lines.append("")
        lines.append(
            "note: static source-order references, not execution order; "
            "no CFG/reaching-definition analysis."
        )
        lines.append(
            "note: pointer/alias analysis is not performed; *p and indirect pointees "
            "are marked unresolved."
        )
        lines.append(
            "note: cross-function flows are limited to direct calls; virtual/function-pointer "
            "dispatch is not expanded."
        )
        return "\n".join(lines)

    def _func_label(self, func_id: str) -> str:
        if not func_id:
            return ""
        node = self.store.get_node(func_id)
        return (node.get("qualified") or node.get("name")) if node else func_id

    def _flow_src_label(self, flow: dict[str, Any]) -> str:
        src = flow.get("src", "")
        if src.startswith("expr:"):
            return flow.get("src_name") or "literal/expression"
        if src.startswith("r:"):
            return flow.get("src_name") or ("return of " + self._func_label(src[2:]))
        return flow.get("src_name") or src

    def _flow_dst_label(self, flow: dict[str, Any]) -> str:
        dst = flow.get("dst", "")
        if dst.startswith("expr:"):
            return flow.get("dst_name") or "literal/expression"
        if dst.startswith("r:"):
            return flow.get("dst_name") or ("return of " + self._func_label(dst[2:]))
        return flow.get("dst_name") or dst

    def _dataflow_levels(
        self, root: str, direction: str, depth: int, limit: int
    ) -> list[list[tuple[str, dict[str, Any], str]]]:
        visited = {root}
        frontier = [root]
        levels: list[list[tuple[str, dict[str, Any], str]]] = []
        for _ in range(max(1, depth)):
            rows: list[tuple[str, dict[str, Any], str]] = []
            next_frontier: list[str] = []
            for nid in frontier:
                for flow in self.store.variable_flows_for(
                    nid, "up" if direction == "up" else "down", limit=500
                ):
                    other = flow.get("src") if direction == "up" else flow.get("dst")
                    if not other or other in visited:
                        continue
                    visited.add(other)
                    next_frontier.append(other)
                    rows.append((nid, flow, other))
            levels.append(rows)
            frontier = next_frontier
            if not frontier:
                break
        return levels

    def status(self) -> str:
        stats = self.store.stats()
        stale: list[str] = []
        missing: list[str] = []
        for row in self.store.files():
            try:
                st = os.stat(row["path"])
            except OSError:
                missing.append(row["path"])
                continue
            if (
                int(row["size"]) != int(st.st_size)
                or abs(float(row["mtime"]) - float(st.st_mtime)) > 1e-6
            ):
                stale.append(row["path"])
        indexed_at: Any = stats.get("indexed_at", "?")
        try:
            import datetime

            indexed_at = datetime.datetime.fromtimestamp(float(indexed_at)).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
        except Exception:
            pass
        lines = [
            "cppgraph index",
            f"  db: {self.db_path}",
            f"  project: {self.project or '(unknown)'}",
            f"  indexed at: {indexed_at}",
            f"  cppgraph: {__version__}",
            f"  source encoding: {stats.get('source_encoding') or 'default/auto'}",
            f"  libclang: {stats.get('libclang', '?')}",
            f"  nodes: {stats.get('nodes', 0)}",
            f"  edges: {stats.get('edges', 0)}  {stats.get('edge_kinds', {})}",
            f"  files: {stats.get('files', 0)}",
            (
                f"  unresolved calls: {stats.get('unresolved', 0)}"
                + (
                    "  (run `cppgraph unresolved` / `cppgraph_unresolved`)"
                    if stats.get('unresolved')
                    else ""
                )
            ),
            f"  stale files: {len(stale)}",
        ]
        if stats.get("variables"):
            lines.append(
                f"  variable dataflow: {stats.get('variables')} variable(s), "
                f"{stats.get('variable_events', 0)} events, "
                f"{stats.get('variable_flows', 0)} flows"
                + (
                    f" ({stats.get('variable_unresolved')} unresolved)"
                    if stats.get("variable_unresolved")
                    else ""
                )
            )
        if "partial" in stats:
            lines.append(
                f"  translation units: {stats['success']} successful, "
                f"{stats['partial']} partial, {stats['failed']} failed"
            )
            lines.extend(f"  warning: {error}" for error in stats["errors"])
        if stats.get("source_sets"):
            lines.append("  source sets: " + ", ".join(stats.get("source_sets", [])))
        if stats.get("synthetic_tus"):
            lines.append(
                f"  extra TUs: {stats.get('synthetic_tus')} (approximate flags)"
            )
        if stale:
            lines.append("  pending sync:")
            for p in stale[:8]:
                lines.append(f"    - {self._rel(p)}")
        if missing:
            lines.append(f"  missing files: {len(missing)}")
        return "\n".join(lines)
