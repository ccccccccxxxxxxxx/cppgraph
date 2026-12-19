"""Replay JSONL {id, tool, args} against a read-only index. No MCP transport."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", type=Path)
    parser.add_argument("cases", type=Path)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1],
                        help="Trusted checkout containing cppgraph/")
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    sys.path.insert(0, str(args.source.resolve()))
    from cppgraph.mcp_server import _handle
    from cppgraph.query import Query

    cases = [json.loads(line) for line in args.cases.read_text(encoding="utf-8-sig").splitlines()
             if line.strip()]
    failures = 0
    for run in range(args.repeat):
        q = Query(args.db)
        try:
            for case in cases:
                name = "cppgraph_" + case["tool"].removeprefix("cppgraph_")
                params = dict(name=name, arguments=case.get("args", {}))
                start = time.perf_counter()
                result = _handle(q, dict(id=1, method="tools/call", params=params))["result"]
                ms = round(1000 * (time.perf_counter() - start), 2)
                text = result["content"][0]["text"]
                failures += int(result["isError"])
                print(json.dumps(dict(run=run + 1, id=case["id"], tool=name, ms=ms,
                                      error=result["isError"], chars=len(text),
                                      sha256=hashlib.sha256(text.encode()).hexdigest())), flush=True)
        finally:
            q.close()
    return int(failures > 0)


if __name__ == "__main__":
    sys.exit(main())
