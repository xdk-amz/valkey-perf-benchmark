"""Publish results to a results repo: check them, merge them into data/<rundef fingerprint>/ in a local
checkout, rebuild data/index.json, commit, and push the commit to the branch the site is built from.

Each rep the publish adds carries the data set it came in (`--dataset`), and its reps join the result already
there: a rundef measured again is the same result with more reps, never a second result. A rep already in that
result -- the same start, outcome and values -- is added no second time, so publishing the same files twice
writes nothing.

A result is checked as it will be published, so a file that fails the format, the fingerprint or the identifier
scan (host ids, addresses, instance and account ids, local paths, private project names) stops the publish
before anything is written. The checkout is first brought up to its remote branch, fast-forward only, and the
push names the commit by its SHA, so a publish never overwrites the branch.

The new layout is the only thing published, and the only thing accepted: a root holding a run file of the old
format, or any other path the layout does not declare (`store.unexpected`), stops the publish and names the
file, because a reader would load it as nothing. Convert such a root first (`scripts/convert_results.py`).
"""

import copy
import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from . import cells, idscan, schema, series_file, store


class PublishError(Exception):
    pass


def _git(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if p.returncode:
        raise PublishError(f"git {' '.join(args)}: {(p.stderr or p.stdout).strip()}")
    return p.stdout.strip()


def _text(doc: Dict[str, Any]) -> str:
    return json.dumps(doc, indent=1, ensure_ascii=False) + "\n"


def prepare(roots: List[Path], data_set: str, metrics: Dict[str, Any]) -> store.Batch:
    """The results as they will be published -- every rep stamped with the data set -- each checked. Raises
    PublishError listing every problem."""
    if not schema.NAMED_DATA_SET.match(data_set):
        raise PublishError(
            f"not a data set name: {data_set!r} (lineage-<lineage>-<node>-<screen|certify>-<date>, "
            "pr-<repo>-<number>-<date>, version-matrix-<span>-<date> or baseline-<scenario>-<label>-<date>, "
            "lowercase, date YYYY-MM-DD)"
        )
    batch = store.Batch()
    errors: List[str] = []
    seen: Dict[str, str] = {}
    for root in roots:
        st = store.read(root)
        # a root holding anything the layout does not declare stops the publish: an old run file handed to it
        # would otherwise be read by nothing and published as nothing, silently
        errors += store.unexpected(root) + st.errors
        for kind, values in st.blobs.items():
            for k, value in values.items():
                batch.blobs.setdefault(kind, {})[k] = value
        for fp, doc in store.pairs(st):
            where = str(st.paths[fp])
            if fp in seen:
                errors.append(f"{where}: rundef {fp} is also {seen[fp]}")
                continue
            seen[fp] = where
            doc = copy.deepcopy(doc)
            for r in doc["reps"]:
                r["data_set"] = data_set
            store.finish(doc)
            errors += schema.check_doc(doc, where, metrics, st.blobs)
            with tempfile.TemporaryDirectory() as d:
                for p in store.write_result(Path(d) / fp / store.RESULT_FILE, doc):
                    errors += [
                        h.replace(str(p), f"{where}{p.suffix}") for h in idscan.scan(p)
                    ]
            batch.add(doc)
    if not batch.results:
        errors.append(f"no results in {', '.join(map(str, roots))}")
    if errors:
        raise PublishError("\n".join(errors))
    return batch


def publish(
    roots: List[Path],
    data_set: str,
    repo: Path,
    *,
    branch: str = "seed",
    remote: str = "origin",
    push: bool = True,
    metrics_path: Optional[Path] = None,
    site: str = "",
) -> Dict[str, Any]:
    """Check, merge, commit and (with push) push. Returns what was done: the commit, the files, the rundefs and
    the explorer links (under site, the site's URL, when given)."""
    repo = Path(repo)
    metrics_path = metrics_path or (
        repo / "metrics.json"
        if (repo / "metrics.json").exists()
        else cells.METRICS_PATH
    )
    batch = prepare(roots, data_set, cells.load_metrics(metrics_path))
    if _git(repo, "status", "--porcelain", "--untracked-files=no"):
        raise PublishError(f"{repo} has uncommitted changes")
    if _git(repo, "rev-parse", "--abbrev-ref", "HEAD") != branch:
        _git(repo, "checkout", "-q", branch)
    if push:
        _git(repo, "fetch", "-q", remote, branch)
        _git(repo, "merge", "-q", "--ff-only", f"{remote}/{branch}")
    data = repo / "data"
    before = store.read(data)
    written = store.write(data, batch, merge_existing=True)
    after = store.read(data)
    errors = (
        store.unexpected(data)
        + after.errors
        + [
            e
            for fp, doc in store.pairs(after)
            for e in schema.check_doc(doc, str(after.paths[fp]), None, after.blobs)
            + schema.check_location(doc, after.paths[fp], data)
        ]
    )
    if errors:
        _git(repo, "checkout", "--", "data")
        _git(repo, "clean", "-qfd", "--", "data")
        raise PublishError("\n".join(errors[:50]))
    index = store.index(after)
    (data / store.INDEX_FILE).write_text(
        json.dumps(index, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    written.append(data / store.INDEX_FILE)

    # a result already published without its harness commit, or with one these files do not carry, reads under
    # the rundef that recorded it, which is not always the fingerprint the batch came in under
    def by_blind(st: store.Store) -> Dict[str, str]:
        return {store.blind_fingerprint(d["rundef"]): fp for fp, d in store.pairs(st)}

    held, landed = by_blind(before), by_blind(after)
    added = {}
    for doc in batch.results:
        fp = doc["rundef"]["fingerprint"]
        blind = store.blind_fingerprint(doc["rundef"])
        now = fp if fp in after.results else landed.get(blind, fp)
        was = fp if fp in before.results else held.get(blind)
        added[now] = len((after.results.get(now) or {"reps": []})["reps"]) - len(
            (before.results.get(was) or {"reps": []})["reps"]
        )
    out = {
        "data_set": data_set,
        "rundefs": sorted(added),
        "reps_added": sum(n for n in added.values() if n > 0),
        "written": sorted(str(p.relative_to(repo)) for p in set(written)),
        "commit": None,
        "pushed": False,
        "links": links(batch.results, site),
    }
    if not _git(repo, "status", "--porcelain", "--", "data"):
        return out
    _git(repo, "add", "--", "data")
    _git(
        repo,
        "commit",
        "-q",
        "-s",
        "-m",
        f"Publish {data_set}: {len(batch.results)} results, {out['reps_added']} reps",
    )
    sha = _git(repo, "rev-parse", "HEAD")
    out["commit"] = sha
    if push:
        _git(repo, "push", "-q", remote, f"{sha}:refs/heads/{branch}")
        out["pushed"] = True
    return out


def links(results: List[Dict[str, Any]], site: str = "") -> List[str]:
    """Explorer links to the published results: each result's cell, and for two results of one cell the second
    against the first in Compare.

    Compare takes a selection, not two fingerprints: the scenario and the cell's identity as the filters, the
    cell opened, and the binary or the host the two rundefs differ in as the two sides. Two rundefs that differ
    in neither get the selection without sides, which the reader picks on the page.
    """
    base = site.rstrip("/") + "/" if site else ""
    out = [
        f"{base}cell.html#{urlencode({'c': k})}"
        for k in dict.fromkeys(d["cell"]["key"] for d in results)
    ]
    if len(results) == 2 and results[0]["cell"]["key"] == results[1]["cell"]["key"]:
        a, b = results
        cell = a["cell"]
        q = {"s": cell["scenario"]}
        for field, value in sorted(cell["identity"].items()):
            if value is not None:
                q[f"f.{field}"] = value
        for field in ("binary", "host"):
            if a["rundef"][field] != b["rundef"][field]:
                q[f"a.{field}"] = a["rundef"][field]
                q[f"b.{field}"] = b["rundef"][field]
        q["c"] = cell["key"]
        out.append(f"{base}compare.html#{urlencode(q)}")
    return out
