"""python -m dashboards.explorer: check vpb-result run files.

check PATH... [--data-root DIR] [--metrics FILE]      the format, the fingerprint and the identifier scan;
                                                       --data-root also checks each file's place in a results
                                                       repo, data/<data set>/<run id>.json
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict

from . import cells, idscan, schema


def _read(f: Path) -> Any:
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def cmd_check(a) -> int:
    metrics = cells.load_metrics(a.metrics)
    files = [
        f for p in a.paths for f in (sorted(p.rglob("*.json")) if p.is_dir() else [p])
    ]
    errors, hits, n = [], [], 0
    ids: Dict[str, str] = {}
    for f in files:
        doc = _read(f)
        if doc is None:
            errors.append(f"{f}: not JSON")
            continue
        n += 1
        errors += schema.check_doc(doc, str(f), metrics)
        if a.data_root:
            errors += schema.check_location(doc, f, a.data_root)
        rid = (doc.get("run") or {}).get("id") if isinstance(doc, dict) else None
        if rid in ids:
            errors.append(f"{f}: run id {rid} is also {ids[rid]}")
        ids[rid] = str(f)
        hits += list(idscan.scan(f))
    for line in errors[:50] + hits[:50]:
        print(line)
    print(f"check: {n} files, {len(errors)} errors, {len(hits)} identifier hits")
    return 1 if errors or hits or not n else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m dashboards.explorer",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    metrics_help = "metric definitions (default: the explorer's own metrics.json)"
    c = sub.add_parser("check", help="validate vpb-result run files")
    c.add_argument("paths", nargs="+", type=Path)
    c.add_argument(
        "--data-root",
        type=Path,
        help="results repo data directory: each run sits at data/<data set>/<run id>.json",
    )
    c.add_argument(
        "--metrics", type=Path, default=cells.METRICS_PATH, help=metrics_help
    )
    a = ap.parse_args(argv)
    return {"check": cmd_check}[a.cmd](a)
