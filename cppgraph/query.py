from __future__ import annotations

import os
import json
from collections import deque
from pathlib import Path
from typing import Any, Iterable

from . import __version__
from .config import is_header, is_under, rel_to
from .store import Store
from .reports import DIAGNOSTIC_KIND, Reports, bounded

_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "gbk", "latin-1")


def _short(text: str, limit: int) -> str:
    text = (text or "").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Query(Reports):
    def __init__(self, db_path: str | os.PathLike[str], project: str | None = None):
        self.store = Store(db_path, create=False)
        self.project = os.path.abspath(project) if project else (self.store.meta_get("project") or "")
        self.db_path = os.path.abspath(os.fspath(db_path))
        self.source_encoding = ""
        self._synthetic_cache: set[str] | None = None
        if self.store.meta_get("build_target"):
            self.source_encoding = self.store.meta_get("source_encoding") or ""
        elif self.project:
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

    def _coverage_note(self):
        selected = int(self.store.meta_get("selected_units") or 0)
        incomplete = int(self.store.meta_get("incomplete_units") or 0)
        coverage = ""
        if selected:
            units, failed = self.store.con.execute(
                "SELECT count(*),sum(state='failed') FROM translation_units").fetchone()
            coverage = f" ({incomplete} partial/failed, {max(0, selected-units)} missing TUs)"
            if failed:
                coverage += ". Failed TUs may retain stale evidence"
        return ("Scope: indexed evidence only" + coverage + ". Missing edges do not rule out impact. "
                "Virtual dispatch, function pointers, templates, macros and missing TUs can hide paths. "
                "Registration does not prove invocation.")

    @staticmethod
    def _edge_tag(item):
        if item.get("edge_kind") == "registers":
            return " [registered]"
        if item.get("edge_kind") == "overrides":
            return " [override]"
        if item.get("family_match"):
            return " [inferred virtual family]"
        if item.get("virtual"):
            return " [virtual, runtime target uncertain]"
        if float(item.get("confidence", 1.0)) < 1:
            return " [inferred]"
        return " [direct]"

    def _resolve(self, symbol: str) -> tuple[list[dict[str, Any]], str | None]:
        nodes = self.store.resolve(symbol, limit=51)
        if not nodes:
            hint = self.store.search(symbol, 5)
            if hint:
                names = ", ".join(
                    (n.get("qualified") or n.get("name") or "?") for n in hint
                )
                return [], f"No exact match for {symbol!r}. Closest symbols: {names}. Impact unknown."
            return [], f"No symbol found for {symbol!r}. Impact unknown. Check index coverage."
        # A tag and a typedef can have the very same qualified name.
        kinds = {n["kind"] for n in nodes}
        if "typedef" in kinds and kinds.intersection({"struct", "union", "enum", "class"}):
            lines = [f'"{symbol}" matches {len(nodes)} symbols:']
            for n in nodes:
                selector = f"{n['kind']} {n['qualified'] or n['name']}"
                lines.append(f'- {self._one_line(n)}  use "{selector}"')
            return [], "\n".join(lines)
        if len({n["qualified"] for n in nodes}) < len(nodes):
            count = str(len(nodes)) if len(nodes) <= 50 else "50+"
            lines = [f'"{symbol}" matches {count} symbols. Select by signature or copy id:...']
            for n in nodes[:50]:
                lines.append(f'- {self._one_line(n)}  {n["sig"]}  id:{n["id"]}')
            return [], "\n".join(lines)
        return nodes, None

    # ------------------------------------------------------------------ tools
    def search(self, query: str, limit: int = 15) -> str:
        rows = self.store.search(query, limit)
        if not rows:
            return f'No symbols matching "{query}".'
        lines = [f'Symbols matching "{query}" ({len(rows)}):']
        for r in rows:
            lines.append(f"- {self._one_line(r, sig=True)}  id:{r['id']}")
        return "\n".join(lines)

    def node(self, symbol: str, *, include_diagnostics=True, max_chars=0) -> str:
        nodes, err = self._resolve(symbol)
        if err:
            return bounded(err, max_chars)
        if len(nodes) > 1:
            lines = [f'"{symbol}" matches {len(nodes)} symbols:']
            for n in nodes:
                lines.append(f"- {self._one_line(n, sig=True)}")
            lines.append("Use a more qualified name (e.g. Namespace::Class::method).")
            return bounded("\n".join(lines), max_chars)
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
        lines.append(f"  id:{n['id']}")
        lines.append(f"  callers: {self._count_nodes(callers)}")
        lines.append(f"  callees: {self._count_nodes(callees)}")
        if not callers or not callees:
            lines.append("  Counts cover indexed edges only. Zero does not rule out impact.")
        for item in callers[:6]:
            tag = self._edge_tag(item)
            lines.append(
                f"    <- {self._label(item['node'])}{tag} at "
                f"{self._rel(item['site_file'])}:{item['site_line']}"
            )
        for item in callees[:6]:
            tag = self._edge_tag(item)
            lines.append(
                f"    -> {self._label(item['node'])}{tag} at "
                f"{self._rel(item['site_file'])}:{item['site_line']}"
            )
        if include_diagnostics:
            diagnostic = self.diagnostic_note(nodes)
            if diagnostic:
                lines.insert(1, diagnostic)
        note = self._declaration_note(nodes)
        if note:
            lines.append(note)
        return bounded("\n".join(lines), max_chars)

    @staticmethod
    def _count_nodes(items: Iterable[dict[str, Any]]) -> int:
        return len({i["node"]["id"] for i in items})

    def _render_levels(
        self, title: str, root: list[dict[str, Any]], levels: list[list[dict[str, Any]]], limit: int, detail="normal"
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
                tag = self._edge_tag(item)
                if detail == "full" and node.get("sig"):
                    tag += " " + node["sig"]
                if detail == "summary":
                    lines.append(f"  - {self._label(node)}{tag}")
                    continue
                via = "registration" if item.get("edge_kind") == "registers" else "call"
                lines.append(
                    f"  - {self._label(node)}{tag}  {self._where(node)}"
                    f"  (via {via} at {self._rel(item['site_file'])}:{item['site_line']})"
                )
            if len(rows) > len(shown):
                lines.append(f"  ... {len(rows) - len(shown)} more")
        return "\n".join(lines)

    def callers(self, symbol, depth=1, limit=25, **options):
        return self._relations(symbol, depth, limit, True, **options)

    def callees(self, symbol, depth=1, limit=25, **options):
        return self._relations(symbol, depth, limit, False, **options)

    def _relations(self, symbol, depth, limit, reverse, *, relation="default",
                   include_candidates=False, include_diagnostics=True, detail="normal", max_chars=0):
        nodes, err = self._resolve(symbol)
        if err:
            return bounded(err, max_chars)
        ids = [n["id"] for n in nodes]
        parts = []
        if include_diagnostics:
            parts.append(self.diagnostic_note(nodes))
        if relation not in ("indirect", "candidate"):
            kinds = ("calls",)
            if relation == "registered":
                kinds = ("registers",)
            elif relation == "all" or (reverse and relation == "default"):
                kinds = ("calls", "registers")
            levels = self.store.bfs(ids, depth=depth, direction="reverse" if reverse else "forward",
                                    kinds=kinds, relation=relation)
            title = ("Callers" if reverse else "Callees") + f" of {self._label(nodes[0])} (depth {depth}):"
            parts.append(self._render_levels(title, nodes, levels, limit, detail))
        if relation in ("candidate", "indirect", "all") or include_candidates:
            parts.append(self.indirect_relations(nodes, reverse, include_candidates or relation == "candidate",
                                                 limit, detail))
        parts.append(self._declaration_note(nodes))
        parts.append(self._coverage_note())
        return bounded("\n".join(filter(None, parts)), max_chars)

    def call_tree(
        self,
        symbol: str,
        direction: str = "callees",
        depth: int = 3,
        max_nodes: int = 120,
        max_children: int = 25, *, include_diagnostics=True, max_chars=0,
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
                [nid] if forward else self.store.caller_targets([nid]),
                "forward" if forward else "reverse", kinds
            )
            # De-duplicate by node, keeping the first call site.
            seen: set[str] = set()
            uniq: list[dict[str, Any]] = []
            for item in items:
                item["family_match"] = not forward and item["via"] != nid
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
                tag = self._edge_tag(item)
                lines.append(
                    prefix
                    + connector
                    + self._label(node)
                    + tag
                    + f"  {self._where(node)} via {self._rel(item['site_file'])}:{item['site_line']}"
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
        if shown["n"] == 1:
            lines[0] += "  [no indexed edges shown, impact unknown]"
        else:
            lines.append(self._coverage_note())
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
        if include_diagnostics:
            diagnostic = self.diagnostic_note(nodes)
            if diagnostic:
                lines.insert(1, diagnostic)
        note = self._declaration_note(nodes)
        if note:
            lines.append(note)
        return bounded("\n".join(lines), max_chars)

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
                "or verify the direction (call path is from caller to callee).\n" + self._coverage_note()
            )
        lines = [self._coverage_note(), f"Call paths from {src!r} to {dst!r} ({len(paths)}):"]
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
                    tag = self._edge_tag(dict(step, virtual=target.get("is_virtual")))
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
        lines = [title, self._coverage_note()]
        affected: set[str] = set(family)
        relatives = sorted(affected.difference(n["id"] for n in nodes))
        if relatives:
            lines.append(f"  Virtual overrides and base methods ({len(relatives)}, inferred):")
            for nid in relatives[:limit]:
                related = self.store.get_node(nid)
                if related:
                    lines.append(f"  - {self._one_line(related)} [virtual]")
            if len(relatives) > limit:
                lines.append(f"  ... {len(relatives)-limit} more")
        if not relatives and not any(levels):
            lines.append("  (no callers or overrides found)")
        for d, rows in enumerate(levels, start=1):
            if not rows:
                continue
            lines.append(f"  [depth {d}] {len(rows)} symbol(s)")
            affected.update(item["node"]["id"] for item in rows)
            parents = {n["id"]: n for n in self.store.get_nodes(x["via"] for x in rows[:limit])}
            for item in rows[:limit]:
                if d == 1 and item["via"] in relatives:
                    item["family_match"] = True
                tag = self._edge_tag(item)
                lines.append(
                    f"  - {self._label(item['node'])}{tag}  {self._where(item['node'])}"
                    f" -> {self._label(parents.get(item['via']))}"
                    f"  (via {self._rel(item['site_file'])}:{item['site_line']})"
                )
            if len(rows) > limit:
                lines.append(f"  ... {len(rows) - limit} more")

        # Changing a header recompiles every TU that (transitively) includes it.
        headers = {}
        header_paths = {n["file"] for n in self.store.get_nodes(affected)
                        if is_header(n.get("file", ""))}
        for path in sorted(header_paths):
            tus = self.store.header_dependents(path)
            if tus:
                headers[path] = tus
                if len(headers) == 8:
                    break
        if headers:
            lines.append("  header compile impact:")
            for header, tus in headers.items():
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
                others = self.store.get_nodes(i for i in family if i != n["id"])
                others.sort(key=lambda o: (o["file"], o["line"], o["col"], o["id"]))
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
                changed.append(self.store.indexed_path(p))
        info = self.store.affected_files(changed)
        lines = [f"Changed file(s): {len(changed)}", self._coverage_note()]
        unknown = [p for p in changed if not self.store.file_row(p)]
        if unknown:
            lines.append("No indexed file record for " + ", ".join(self._rel(p) for p in unknown[:5])
                         + ". Compile impact unknown.")

        def evidence(path):
            steps = info["paths"].get(path, [])
            if not steps:
                return "" if path in changed else " [include chain unavailable]"
            return "  via " + " -> ".join([f"{self._rel(src)}:{line}" for src, line, _ in steps]
                                         + [self._rel(steps[-1][2])])
        for c in changed[:30]:
            lines.append("  - " + self._rel(c))
        tests = info["tests"]
        if tests:
            lines.append(f"Affected tests ({len(tests)}):")
            for t in tests[:50]:
                lines.append("  - " + self._rel(t) + evidence(t))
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
                    lines.append("  - " + self._rel(t) + evidence(t))
            else:
                lines.append("Affected TUs: (none)")
        return chr(10).join(lines)

    def file_view(
        self, path: str, start: int | None = None, end: int | None = None, max_lines: int = 400
    ) -> str:
        if not path:
            return "show --file needs a path."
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
        self, path: str, start: int, end: int, max_lines: int = 80, *, cache=None
    ) -> tuple[str, str | None]:
        if self.project and not is_under(path, self.project):
            return "", "path is outside the project"
        if cache is not None and path in cache:
            lines = cache[path]
        else:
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
            if cache is not None:
                cache[path] = lines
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
        *, max_chars=0,
    ) -> str:
        if query.startswith("id:") or ("(" in query and ")" in query):
            seeds, error = self._resolve(query)
            if error:
                return bounded(error, max_chars)
        else:
            seeds = self.store.search(query, 10)
        if not seeds:
            return bounded(f'No symbols matching "{query}".', max_chars)
        picked: list[dict[str, Any]] = []
        seen: set[str] = set()

        def add(n: dict[str, Any] | None) -> None:
            if n and n["id"] not in seen:
                seen.add(n["id"])
                picked.append(n)

        samples = {}

        def neighbor_sample(nid, reverse):
            key = (nid, reverse)
            if key not in samples:
                samples[key] = self.store.neighbors(
                    [nid], "reverse" if reverse else "forward",
                    ("calls", "registers") if reverse else ("calls",), limit=4 if reverse else 5)
            return samples[key]

        for n in seeds[:6]:
            add(n)
            for item in neighbor_sample(n["id"], False)[:4]:
                add(item["node"])
            for item in neighbor_sample(n["id"], True)[:3]:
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
            source = {}
            for n in nodes[:8]:
                header = f"### {self._label(n)}  ({self._where(n)})"
                if n.get("sig"):
                    header += f"\n`{_short(n['sig'], 300)}`"
                lines.append(header)
                body, err = self._read_snippet(
                    file,
                    max(1, int(n.get("line", 1)) - 3),
                    n.get("end_line", n.get("line", 1)),
                    max_lines_per_symbol, cache=source,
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
                if max_chars and sum(len(line) + 1 for line in lines) > max_chars:
                    return bounded("\n".join(lines), max_chars)
                callers = neighbor_sample(n["id"], True)
                callees = neighbor_sample(n["id"], False)
                if callers:
                    sample = ", ".join(
                        self._label(i["node"]) + self._edge_tag(i) for i in callers[:4]
                    )
                    lines.append(f"Called by: {sample}")
                if callees:
                    sample = ", ".join(
                        self._label(i["node"]) + self._edge_tag(i) for i in callees[:5]
                    )
                    lines.append(f"Calls: {sample}")
                lines.append("")
            if used > budget:
                lines.append("_(context budget reached; remaining files omitted)_")
                break

        # Short call paths among the first few seeds are often the answer.
        if max_chars and sum(len(line) + 1 for line in lines) > max_chars:
            return bounded("\n".join(lines), max_chars)
        adjacency = {}
        seed_ids = [n["id"] for n in seeds[:4]]
        for i in range(len(seed_ids)):
            for j in range(len(seed_ids)):
                if i == j:
                    continue
                paths = self.store.shortest_paths(
                    [seed_ids[i]], [seed_ids[j]], max_depth=5, max_paths=1, adjacency=adjacency
                )
                if paths:
                    steps = paths[0]
                    if steps:
                        chain = [self._label(steps[0]["node"])]
                        for st in steps:
                            t = self.store.get_node(st["to"])
                            if t:
                                chain.append(self._label(t) + self._edge_tag(dict(st, virtual=t.get("is_virtual")))
                                             + f" at {self._rel(st['site_file'])}:{st['site_line']}")
                        lines.append("Call path: " + " -> ".join(chain))
                    break
            if len(lines) > 400:
                break
        text = "\n".join(lines).strip() + "\n"
        if len(text) > budget:
            text = text[:budget] + "\n...(truncated)\n"
        return bounded(text, max_chars)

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

    def _pointer_targets(self, row):
        """Follow indexed value flows at query time so other TUs can change independently."""
        queue = deque()
        for var, file, line, col in json.loads(row.get("roots", "[]")):
            evidence = [f"{self._rel(file)}:{line}:{col}"] if file else []
            queue.append((var, evidence))
        seen, targets, stops = set(), {}, []
        truncated = False
        while queue and len(seen) < 128:
            var, evidence = queue.popleft()
            if var in seen:
                continue
            seen.add(var)
            if var.startswith("fn:"):
                node = self.store.get_node(var[3:])
                if node:
                    targets[var] = (self._label(node), evidence)
                continue
            if var.startswith("expr:"):
                continue
            flows = self.store.callable_sources(var, 129)
            if not flows and evidence and len(stops) < 3:
                stops.append(" <- ".join(evidence))
            remaining = max(0, 128 - len(seen) - len(queue))
            if len(flows) > remaining:
                truncated = True
            for flow in flows[:remaining]:
                location = f"{self._rel(flow['file'])}:{flow['line']}:{flow['col']}"
                step = f"{flow['src_name']} -> {flow['dst_name']} at {location}"
                queue.append((flow["src"], evidence + [step]))
        return targets, bool(queue) or truncated, stops

    def dataflow(
        self,
        variable: str | None = None,
        function: str | None = None,
        depth: int = 1,
        limit: int = 50, *, access=None, scope=None, shared=False, group_by=None,
        direction="both", cursor=0, max_chars=0, detail="normal", include_diagnostics=True,
    ) -> str:
        if self.store.meta_get("mode", "full") != "full":
            return "Variable dataflow was not indexed. Run `cppgraph index --mode full`."
        if not variable and not (shared or function or scope):
            return "Specify a variable, function, scope or shared access."
        if not self.store._has_table("variable_events"):
            return (
                "This index has no variable dataflow data. "
                "Run `cppgraph index` (full reindex) to populate it."
            )
        if (access or shared or group_by or scope or cursor
                or detail == "summary" or not variable):
            if direction != "both":
                return "Direction applies to a variable trace. Remove event filters to trace flows."
            group_by = group_by or ("variable" if shared or detail == "summary" else "none")
            return self.access_report(variable, function, access or "all", scope, shared, group_by,
                                      detail, limit, cursor, max_chars, include_diagnostics)
        return bounded(self._trace(variable, function, depth, limit, direction, include_diagnostics), max_chars)

    def _trace(self, variable, function, depth, limit, flow_direction, include_diagnostics):
        candidates = self.store.resolve_variable(variable, function, limit=20)
        if not candidates:
            hint = ""
            if function:
                hint = f" for function {function!r}"
            return (
                f"No variable found for {variable!r}{hint} in the dataflow index.\n"
                "Dataflow tracks variables (locals, parameters, globals, fields), not functions."
            )
        if len(candidates) > 1:
            lines = [f"{variable!r} matches {len(candidates)} variables:"]
            for c in candidates:
                owner = self._func_label(c.get("func", ""))
                if not owner and c.get("scope") == "parameter":
                    parent = c.get("qualified", "").rpartition("::")[0]
                    owner = (parent or "?") + " [declaration not indexed]"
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
        flows = self.store.variable_flows_for(var, "both", limit=max(500, limit) if limit > 0 else 0)
        root_name = c.get("qualified") or c.get("name") or var
        lines = [
            f"Dataflow for {root_name} [{c.get('scope') or 'variable'}]  "
            f"{self._rel(c.get('file', ''))}:{c.get('line', 0)}",
        ]
        if include_diagnostics:
            note = self.unit_note("SELECT DISTINCT tu FROM variable_events WHERE var=?", [var])
            if note:
                lines.append(note)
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
            if e["kind"] == "unresolved" and "array" in e["expr"]:
                tag = "[unresolved element]"
            elif e["kind"] != "unresolved" and e["confidence"] < 1:
                tag += " [inferred]"
            owner = self._func_label(e.get("func", ""))
            where = f"{self._rel(e.get('file', ''))}:{e.get('line', 0)}:{e.get('col', 0)}"
            expr = f"  {_short(e.get('expr', ''), 100)}" if e.get("expr") else ""
            extra = " [extra]" if os.path.normcase(os.path.normpath(e.get("file", ""))) in self._synthetic_paths() else ""
            prefix = f"[{owner}] " if owner else ""
            lines.append(f"  {tag:<20} {prefix}{where}{extra}{expr}")
        if limit > 0 and len(events) > limit:
            lines.append(f"  ... {len(events) - limit} more event(s) (increase limit or page access=all with cursor)")

        incoming = [f for f in flows if f.get("dst") == var]
        outgoing = [f for f in flows if f.get("src") == var]
        if flow_direction == "upstream":
            outgoing = []
        elif flow_direction == "downstream":
            incoming = []
        if incoming or outgoing:
            lines.append("")
        if incoming:
            lines.append("Sources (static):")
            for f in incoming[:limit or None]:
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
            for f in outgoing[:limit or None]:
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
                if flow_direction != "both" and flow_direction != direction + "stream":
                    continue
                levels = self._dataflow_levels(var, direction, depth, limit)
                if any(levels):
                    lines.append("")
                    lines.append(f"{title} (depth {depth}):")
                    for level, rows in enumerate(levels, 1):
                        if not rows:
                            continue
                        lines.append(f"  [depth {level}] {len(rows)} hop(s)")
                        for src, flow, other in rows[:limit or None]:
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
            "reaching writes are local estimates for straight-line code and branches; "
            "reads after a loop/switch boundary are marked unknown."
        )
        lines.append(
            "note: simple local address bindings are inferred; other pointees "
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
                    nid, "up" if direction == "up" else "down",
                    limit=max(500, limit) if limit > 0 else 0,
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

    def status(self, *, detail="normal", max_chars=0) -> str:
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
            f"  mode: {stats.get('mode', 'full')}",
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
        if self.store.meta_get("build_target"):
            lines.insert(1, "  Build target: " + self.store.meta_get("build_target"))
            inputs = json.loads(self.store.meta_get("target_inputs"))
            lines.insert(2, f"  Compile DB: {inputs['compile_db']} (output={inputs['output_glob'] or '*'})")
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
        for title, key in (("Call classes", "call_categories"), ("Call evidence", "call_reasons"),
                           ("Unresolved dataflow events", "variable_reasons")):
            if stats.get(key):
                lines.append(f"  {title}: " + ", ".join(f"{k}={v}" for k, v in stats[key].items()))
        if "partial" in stats:
            lines.append(
                f"  translation units: {stats['success']} successful, "
                f"{stats['partial']} partial, {stats['failed']} failed"
            )
            if stats["failed"]:
                lines.append("  Failed TUs may retain stale evidence from the previous index.")
            selected = int(self.store.meta_get("selected_units") or 0)
            indexed = stats["success"] + stats["partial"]
            if selected:
                lines.append(f"  Source coverage (selected TUs): {indexed}/{selected} ({indexed/selected:.1%})")
                lines.append(f"  Clean parse rate: {stats['success']}/{selected} ({stats['success']/selected:.1%})")
            if self.store._has_table("diagnostics"):
                has_origin = self.store._has_column("diagnostics", "origin")
                diagnostic_where = "" if not has_origin else " WHERE origin!='toolchain'"
                counts = self.store.con.execute(
                    "SELECT severity,count(*) FROM diagnostics" + diagnostic_where +
                    " GROUP BY severity"
                )
                label = "Project diagnostics" if has_origin else "Diagnostics"
                lines.append(f"  {label}: " + (", ".join(f"{k}={v}" for k,v in counts) or "none"))
                error_where = "WHERE severity IN ('error','fatal')"
                if has_origin:
                    error_where += " AND origin!='toolchain'"
                causes = self.store.con.execute(
                    f"SELECT {DIAGNOSTIC_KIND},count(*) FROM diagnostics " +
                    error_where + " GROUP BY 1 ORDER BY 1"
                )
                lines.append("  Error classes (heuristic): " + (", ".join(f"{k}={v}" for k,v in causes) or "none"))
                if has_origin:
                    toolchain_count, toolchain_tus = self.store.con.execute(
                        "SELECT count(*),count(distinct tu) FROM diagnostics WHERE origin='toolchain'"
                    ).fetchone()
                    if toolchain_count:
                        lines.append(
                            f"  Toolchain diagnostics: {toolchain_count} in {toolchain_tus} TU(s) "
                            "(warning; not project errors)"
                        )
                        lines.append("    inspect: cppgraph diagnostics --origin toolchain")
            absent = json.loads(self.store.meta_get("missing_sources") or "[]")
            if selected:
                lines.append(f"  Missing selected TUs: {max(0, selected-indexed-stats['failed'])}")
            profile = json.loads(self.store.meta_get("compile_summary") or "{}")
            if profile:
                warnings = profile.pop("warnings")
                lines.append("  Compile inputs: " + ", ".join(f"{k}={v}" for k,v in profile.items()))
                lines.append(f"  Compile warnings: {len(warnings)} (verify target, system headers and macros)")
                if detail != "summary":
                    lines.extend("  warning: " + w for w in warnings[:10])
            else:
                lines.append("  Compile inputs unavailable. Run cppgraph index to refresh metadata.")
            if detail != "summary":
                lines.extend("  missing TU: " + self._rel(p) for p in absent[:10])
            if detail != "summary":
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
        if detail == "summary":
            lines = [line for line in lines if not line.startswith(("  db:", "  project:", "  source encoding:"))]
        return bounded("\n".join(lines), max_chars)
