"""Join the published run files of one run into one file, in place, with a redirect map for the ids that go.

usage: scripts/regroup_runs.py <data dir> [--dry-run]

A run is every cell of a scenario one build ran in one session (SCHEMA.md), so the files whose runs share a
vpb_result.group_key -- the same data set and session and every fingerprint field but the ones that split
between a run and its cells -- are one run and join into one (vpb_result.regroup). A perf matrix session that
wrote a file per io-threads value joins here: each cell keeps the io-threads, pinning and cores it ran at, in
the run when every cell shares it and in the cell when it does not.

A run that is one file already keeps its id and its file. The files of a joined run are replaced by it, each
rep's per-second series moved into the joined run's series file, and <data dir>/redirects.json maps each old id
to the joined run and, for a one-cell file, its cell, so published links still open. With --dry-run nothing is
written and the counts are printed.
"""

import collections
import json
import sys
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1])
)  # the VPB checkout this script sits in
import vpb_result  # noqa: E402
from dashboards.explorer import cells, schema, series_file  # noqa: E402


def read(path: Path):
    """(the run file with its series file joined into it, whether it is written indented), or None when the
    file is not a run file."""
    try:
        raw = path.read_text(encoding="utf-8")
        doc = json.loads(raw)
    except (OSError, ValueError):
        return None
    if not schema.is_run_doc(doc):
        return None
    cells.with_reps(doc)
    return series_file.join(doc, series_file.read_beside(path, doc)), raw.startswith(
        "{\n"
    )


def text(doc, indented: bool) -> str:
    layout = {"indent": 1} if indented else {"separators": (",", ":")}
    return json.dumps(doc, ensure_ascii=False, **layout) + "\n"


def write(doc, path: Path, indented: bool) -> None:
    """A run file and, when its reps carry series, its series file beside it."""
    out, series = series_file.split(doc)
    path.write_text(text(out, indented), encoding="utf-8")
    if series is not None:
        series_file.beside(path, out["run"]["id"]).write_text(
            series_file.text(series), encoding="utf-8"
        )


def joins(files, doc) -> bool:
    """Whether doc is a write of the same run as these files: every cell id it shares with them it holds on the
    same setup under the same config, and they ran in the same order. Anything else is another run, which
    vpb_result.regroup refuses -- a CI commit measured at io-threads 1 and at 9 is two runs, not one cell's
    reps."""
    mine = {c["id"]: c for c in doc["cells"]}
    for _, _, d in files:
        if vpb_result.canonical_order(d["run"]) != vpb_result.canonical_order(
            doc["run"]
        ):
            return False
        for c in d["cells"]:
            other = mine.get(c["id"])
            if other is None:
                continue
            if other["config"] != c["config"] or vpb_result.cell_setup(
                doc["run"], other
            ) != vpb_result.cell_setup(d["run"], c):
                return False
    return True


def regroup_dir(data: Path, dry_run: bool = False):
    """(runs before, runs after) per data set, the files of each run joined into one."""
    groups = collections.defaultdict(list)
    for f in sorted(data.rglob("*.json")):
        got = read(f)
        if got is None:
            continue
        doc, indented = got
        key = vpb_result.group_key(doc["run"])
        # one group key can still hold several runs: they take the first set of files they join
        parts = groups[key]
        part = next((p for p in parts if joins(p, doc)), None)
        if part is None:
            parts.append(part := [])
        part.append((f, indented, doc))
    groups = {
        (key, i): files
        for key, parts in groups.items()
        for i, files in enumerate(parts)
    }
    redirect_file = data / schema.REDIRECTS_FILE
    redirects = (
        json.loads(redirect_file.read_text(encoding="utf-8"))["runs"]
        if redirect_file.exists()
        else {}
    )
    before, after = collections.Counter(), collections.Counter()
    for files in groups.values():
        doc = vpb_result.regroup([d for *_, d in files])
        errors = schema.check_doc(doc, doc["run"]["id"])
        if errors:
            raise SystemExit("\n".join(errors[:5]))
        ds = doc["run"]["data_set"]
        before[ds] += len(files)
        after[ds] += 1
        if len(files) == 1 or dry_run:
            continue
        dst = data / schema.data_set_dir(ds) / f"{doc['run']['id']}.json"
        for f, _, d in files:
            if f != dst:
                f.unlink()
                side = series_file.beside(f, d["run"]["id"])
                if side.exists() and side != series_file.beside(dst, doc["run"]["id"]):
                    side.unlink()
                redirects[d["run"]["id"]] = {
                    "run": doc["run"]["id"],
                    "cell": d["cells"][0]["id"] if len(d["cells"]) == 1 else None,
                }
        write(doc, dst, any(x[1] for x in files))
    # a link to an id redirected before still opens: follow it to where its run is now
    for old, t in redirects.items():
        while t["run"] in redirects:
            t = {"run": redirects[t["run"]]["run"], "cell": t["cell"]}
        redirects[old] = t
    if redirects and not dry_run:
        redirect_file.write_text(
            json.dumps(
                {"schema": schema.REDIRECTS, "runs": dict(sorted(redirects.items()))},
                indent=1,
            )
            + "\n",
            encoding="utf-8",
        )
    return before, after


def main(argv) -> int:
    args = [a for a in argv if a != "--dry-run"]
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    before, after = regroup_dir(Path(args[0]), dry_run="--dry-run" in argv)
    for ds in sorted(before):
        print(f"{ds}: {before[ds]} runs -> {after[ds]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
