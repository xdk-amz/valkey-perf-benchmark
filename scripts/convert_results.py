#!/usr/bin/env python3
"""Convert a results repository from run files to the cell / rundef / result layout (dashboards/explorer/SCHEMA.md).

One pass over `data/**/*.json`: every cell of every run file becomes a reading of one rundef, and the readings
of one rundef become one result, wherever and whenever they were measured. The build and host facts each run
repeated become one `data/binary/<key>.json` and `data/host/<key>.json`, and each scenario config one
`data/config/<key>.json`.

    python scripts/convert_results.py --repo <results checkout> [--out DIR] [--dry-run]

Without `--out` it converts the checkout in place: the old `data/<data set>/` folders and `data/redirects.json`
go, `data/<rundef fingerprint>/` folders and the three blob folders take their place. Nothing is committed and
nothing is pushed.

Every identity field a scenario declares is part of its cells. A field an old run file did not write down is
filled from the run's own scenario config, or from the runner's default, at the VPB commit the run recorded,
or, for a run that recorded no commit, from the config the run named where every state it was in before the
run gives the same value (`derive.py`); `derived` on the result says which field was filled and from where. A
field nothing determines reads `"unrecorded"`, and those reps are a cell of their own; the converter lists the
files.

One thing the old files hold is dropped, and the run says so as it converts:

- the run itself: its id and file name, its session and session id, its start and finish (each rep carries its
  own time), its order, its fingerprint hash, the cells' own ids, families and bases, and the redirect map.
  The rundef fingerprint names the result, and `data_set` on each rep says which published data set it came in.

The conversion fails, and writes nothing, when two readings of one scenario resolve to one cell key and differ
in anything but the scenario's non-identity markers.
"""

import argparse
import collections
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dashboards.explorer import cells, derive, model, reading, store  # noqa: E402

OLD_RESULT_SCHEMA = "vpb-result"
OLD_SERIES_SCHEMA = "vpb-series"
OLD_SERIES_SUFFIX = ".series.json"
REDIRECTS_SCHEMA = "vpb-redirects"


def sources(run: Dict[str, Any], c: Dict[str, Any]) -> Dict[str, Any]:
    """Every source a field may resolve from, for one cell reading of one run file."""
    fp = run["fingerprint"]
    return reading.sources(
        run["scenario"],
        c,
        config=(run["configs"].get(c.get("config")) or {}).get("inline"),
        setup=c.get("setup") or {},
        server_config={
            **(fp.get("server_config") or {}),
            **(c.get("server_config") or {}),
        },
        fingerprint=fp,
    )


def effective_server_config(run: Dict[str, Any], c: Dict[str, Any]) -> Dict[str, Any]:
    """A cell reading's whole server config: its run's settings with the cell's own over them."""
    return {
        **(run["fingerprint"].get("server_config") or {}),
        **(c.get("server_config") or {}),
    }


# a run file's setup facts: io-threads, which is an identity field, and the pinning and cores a rundef's
# inputs hold. A cell carries the ones its run's cells do not all share; the run's fingerprint the rest.
SETUP_FACTS = ("io_threads",) + reading.SETUP_INPUTS


def effective_setup(run: Dict[str, Any], c: Dict[str, Any]) -> Dict[str, Any]:
    """A cell reading's whole setup: its run's facts with the cell's own over them."""
    fp = run["fingerprint"]
    return {
        **{k: fp.get(k) for k in SETUP_FACTS},
        **(c.get("setup") or {}),
    }


def rep_values(rep: Dict[str, Any]) -> Dict[str, Any]:
    """A rep's metric values. `pair` only grouped reps the old format kept together, so it is not one."""
    return {
        k: v
        for k, v in model.rep_metrics(rep).items()
        if k != "pair" and k in cells.METRICS
    }


def read_run(path: Path) -> Optional[Dict[str, Any]]:
    """A run file with its reps' series joined back in from the series file beside it."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != OLD_RESULT_SCHEMA:
        return None
    for c in doc.get("cells") or []:
        if "runs" in c and "reps" not in c:  # the name reps had in the oldest files
            c["reps"] = c.pop("runs")
    name = (doc["run"] or {}).get("series_file")
    if name:
        side = path.parent / name
        try:
            series = json.loads(side.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            series = None
        if isinstance(series, dict) and series.get("schema") == OLD_SERIES_SCHEMA:
            held = series.get("cells") or {}
            for c in doc["cells"]:
                for r in c["reps"]:
                    if r.get("series") is True:
                        s = (held.get(c["id"]) or {}).get(str(r["rep"]))
                        if s is not None:
                            r["series"] = s
        doc["run"].pop("series_file", None)
    return doc


def readings(runs: List[Tuple[Path, Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Every cell reading of every run file, with its resolved sources, in file and cell order."""
    out = []
    for path, doc in runs:
        run = doc["run"]
        for c in doc["cells"]:
            out.append(
                {
                    "path": path,
                    "run": run,
                    "cell": c,
                    "scenario": run["scenario"],
                    "sources": sources(run, c),
                }
            )
    return out


def convert(
    runs: List[Tuple[Path, Dict[str, Any]]],
    vpb: Optional[derive.Vpb] = None,
) -> Tuple[store.Batch, Dict[str, Any]]:
    """Every run file's cells as results, with the binaries, hosts and configs they reference."""
    rows = readings(runs)
    batch = store.Batch()
    filled: Dict[Tuple[str, str, str], int] = collections.Counter()
    unrecorded: Dict[Tuple[str, str], set] = collections.defaultdict(set)
    docs = []
    collisions: Dict[str, set] = collections.defaultdict(set)
    for r in rows:
        run, c, scenario = r["run"], r["cell"], r["scenario"]
        reps = [
            cells.rep(
                i + 1,
                rep_values(rep),
                t=rep.get("t"),
                ok=rep.get("ok") is not False,
                why=rep.get("why"),
                data_set=run["data_set"],
                series=rep.get("series") if rep.get("series") is not True else None,
            )
            for i, rep in enumerate(c["reps"])
        ]
        for rep, old in zip(reps, c["reps"]):
            if old.get("series_match") and rep.get("series"):
                rep["series_match"] = old["series_match"]
        fp = run["fingerprint"]
        doc = reading.result(
            batch,
            scenario,
            c,
            binary_=reading.binary(run["build"], fp["build"]),
            host_=reading.host(fp["server"], fp["client"]),
            config_entry=run["configs"].get(c.get("config")),
            server_config=effective_server_config(run, c) or None,
            setup=effective_setup(run, c),
            load_generator=fp.get("load_generator"),
            network_path=fp.get("network_path"),
            harness=(run.get("harness") or {}).get("sha"),
            reps=reps,
            reproduce=run.get("reproduce"),
            key_names=run.get("key_names"),
            sampling=run.get("sampling"),
            vpb=vpb,
            started=run.get("started"),
        )
        for f, src in (doc.get("derived") or {}).items():
            filled[(scenario, f, src)] += 1
            if src == model.UNRECORDED:
                unrecorded[(scenario, f)].add(str(r["path"]))
        collisions[doc["cell"]["key"]].add(reading.workload(scenario, c["id"]))
        docs.append(doc)
    bad = {k: v for k, v in collisions.items() if len(v) > 1}
    if bad:
        raise SystemExit(
            "two readings resolve to one cell key and are not the same workload:\n"
            + "\n".join(f"  {k}: {sorted(v)}" for k, v in sorted(bad.items())[:10])
        )
    reading.collect(batch, docs)
    # only the blobs the results name: a run file read but converted to nothing leaves none behind
    keep = {
        "binary": {d["rundef"]["binary"] for d in batch.results},
        "host": {d["rundef"]["host"] for d in batch.results},
        "config": {
            d["rundef"]["inputs"]["config"]
            for d in batch.results
            if d["rundef"]["inputs"].get("config")
        },
    }
    batch.blobs = {
        kind: {k: v for k, v in values.items() if k in keep[kind]}
        for kind, values in batch.blobs.items()
    }
    return batch, {
        "filled": dict(filled),
        "unrecorded": {k: sorted(v) for k, v in unrecorded.items()},
        "readings": len(rows),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--repo", required=True, type=Path, help="a checkout of the results repository"
    )
    ap.add_argument(
        "--out",
        type=Path,
        default=None,
        help="write the new layout here instead of converting the checkout in place",
    )
    ap.add_argument(
        "--vpb-repo",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="a checkout of VPB, read at each run's own harness commit to fill the identity fields the run "
        "file did not record (default: this checkout)",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="report what it would write, write nothing",
    )
    a = ap.parse_args(argv)
    data = a.repo / "data"
    if not data.is_dir():
        raise SystemExit(f"{data}: not a results repository checkout")
    runs = []
    skipped = []
    for f in sorted(data.rglob("*.json")):
        if f.name.endswith(OLD_SERIES_SUFFIX):
            continue
        doc = read_run(f)
        if doc is None:
            text = f.read_text(encoding="utf-8", errors="replace")[:200]
            skipped.append((f, REDIRECTS_SCHEMA if REDIRECTS_SCHEMA in text else "?"))
            continue
        runs.append((f, doc))
    if not runs:
        raise SystemExit(f"no run files under {data}")
    batch, how = convert(runs, derive.Vpb(a.vpb_repo))
    print(f"read {len(runs)} run files, {how['readings']} cell readings")
    for (sc, f, src), n in sorted(how["filled"].items()):
        print(f"filled {sc} {f} from {src}: {n} readings")
    for (sc, f), paths in sorted(how["unrecorded"].items()):
        print(f"{sc} {f} is unrecorded in {len(paths)} files:")
        for q in paths:
            print(f"    {q}")
    for f, kind in skipped:
        print(f"dropped {f.relative_to(a.repo)} ({kind})")
    out = a.out or data
    if a.dry_run:
        counts = {
            "cells": len({d["cell"]["key"] for d in batch.results}),
            "results": len(batch.results),
            "reps": sum(len(d["reps"]) for d in batch.results),
            **{k: len(v) for k, v in batch.blobs.items()},
        }
        print("would write " + ", ".join(f"{v} {k}" for k, v in counts.items()))
        return 0
    if out == data:
        # the whole old layout goes: every run file, every series file and the redirect map
        shutil.rmtree(data)
    out.mkdir(parents=True, exist_ok=True)
    written = store.write(out, batch, merge_existing=False)
    s = store.read(out)
    index = store.index(s)
    (out / store.INDEX_FILE).write_text(
        json.dumps(index, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    c = store.counts(s)
    print(
        f"{out}: {len(written) + 1} files, "
        + ", ".join(f"{v} {k}" for k, v in c.items())
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
