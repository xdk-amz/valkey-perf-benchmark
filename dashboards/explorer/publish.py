"""Publish run files to a results repo: check them, copy them to data/<data set>/<run id>.json in a local checkout,
commit, and push the commit to the branch the site is built from.

A run is checked as it will be published, with run.data_set set to the data set, so a file that fails the format,
the fingerprint or the identifier scan (host ids, addresses, instance and account ids, local paths, private
project names) stops the publish before anything is written. The checkout is first brought up to its remote
branch, fast-forward only, and the push names the commit by its SHA, so a publish never overwrites the branch.
"""

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from . import cells, idscan, schema, series_file


class PublishError(Exception):
    pass


def _git(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if p.returncode:
        raise PublishError(f"git {' '.join(args)}: {(p.stderr or p.stdout).strip()}")
    return p.stdout.strip()


def _text(doc: Dict[str, Any]) -> str:
    return json.dumps(doc, indent=1, ensure_ascii=False) + "\n"


def prepare(
    files: List[Path], data_set: str, metrics: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """The run files as they will be published, each checked. Raises PublishError listing every problem."""
    if not schema.NAMED_DATA_SET.match(data_set):
        raise PublishError(
            f"not a data set name: {data_set!r} (lineage-<lineage>-<node>-<screen|certify>-<date>, "
            "pr-<repo>-<number>-<date>, version-matrix-<span>-<date> or baseline-<scenario>-<label>-<date>, "
            "lowercase, date YYYY-MM-DD)"
        )
    docs, errors, ids = [], [], {}
    for f in files:
        try:
            doc = json.loads(Path(f).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            errors.append(f"{f}: {e}")
            continue
        if not schema.is_run_doc(doc):
            errors.append(f"{f}: not a {schema.SCHEMA} run file")
            continue
        cells.with_reps(doc)
        # a file already written with its series beside it: read as one run, written as two files again
        series_file.join(doc, series_file.read_beside(Path(f), doc))
        doc["run"]["data_set"] = data_set  # not a fingerprint field: the hash stands
        rid = doc["run"]["id"]
        if rid in ids:
            errors.append(f"{f}: run id {rid} is also {ids[rid]}")
        ids[rid] = str(f)
        errors += schema.check_doc(doc, str(f), metrics)
        with tempfile.TemporaryDirectory() as d:
            # both files as they will be published: the run file and, when its reps have series, the series file
            written, series = series_file.split(doc)
            tmp = Path(d) / f"{rid}.json"
            tmp.write_text(_text(written), encoding="utf-8")
            errors += [h.replace(str(tmp), str(f)) for h in idscan.scan(tmp)]
            if series is not None:
                side = Path(d) / series_file.file_name(rid)
                side.write_text(series_file.text(series), encoding="utf-8")
                errors += [
                    h.replace(str(side), f"{f} series") for h in idscan.scan(side)
                ]
        docs.append(doc)
    if errors:
        raise PublishError("\n".join(errors))
    return docs


def publish(
    files: List[Path],
    data_set: str,
    repo: Path,
    *,
    branch: str = "seed",
    remote: str = "origin",
    push: bool = True,
    metrics_path: Optional[Path] = None,
    site: str = "",
) -> Dict[str, Any]:
    """Check, copy, commit and (with push) push. Returns what was done: the commit, the files, the run ids and
    the explorer links (under site, the site's URL, when given)."""
    repo = Path(repo)
    metrics_path = metrics_path or (
        repo / "metrics.json"
        if (repo / "metrics.json").exists()
        else cells.METRICS_PATH
    )
    docs = prepare(files, data_set, cells.load_metrics(metrics_path))
    if _git(repo, "status", "--porcelain", "--untracked-files=no"):
        raise PublishError(f"{repo} has uncommitted changes")
    if _git(repo, "rev-parse", "--abbrev-ref", "HEAD") != branch:
        _git(repo, "checkout", "-q", branch)
    if push:
        _git(repo, "fetch", "-q", remote, branch)
        _git(repo, "merge", "-q", "--ff-only", f"{remote}/{branch}")
    folder = repo / "data" / schema.data_set_dir(data_set)
    # a run id names one file in the whole repo: the site lists runs by id
    elsewhere = {
        f.stem: f for f in (repo / "data").rglob("*.json") if f.parent != folder
    }
    new, same = [], []
    for doc in docs:
        dst = folder / f"{doc['run']['id']}.json"
        if doc["run"]["id"] in elsewhere:
            raise PublishError(
                f"run {doc['run']['id']} is already published as {elsewhere[doc['run']['id']].relative_to(repo)}"
            )
        # the reps' series go to <run id>.series.json beside the run file, which only the time charts fetch
        written, series = series_file.split(doc)
        if dst.exists():
            if dst.read_text(encoding="utf-8") != _text(written):
                raise PublishError(f"{dst} holds a different run with the same id")
            same.append(dst)
            if series is not None:
                beside = folder / series_file.file_name(doc["run"]["id"])
                if not beside.exists() or beside.read_text(
                    encoding="utf-8"
                ) != series_file.text(series):
                    raise PublishError(
                        f"{beside} does not hold this run's series; the run file is already published"
                    )
                same.append(beside)
        else:
            new.append((dst, written))
            if series is not None:
                new.append((folder / series_file.file_name(doc["run"]["id"]), series))
    for dst, doc in new:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if series_file.is_series_doc(doc):
            dst.write_text(series_file.text(doc), encoding="utf-8")
            continue
        dst.write_text(_text(doc), encoding="utf-8")
        errors = schema.check_location(doc, dst, repo / "data")
        if errors:
            raise PublishError("\n".join(errors))
    out = {
        "data_set": data_set,
        "runs": [d["run"]["id"] for d in docs],
        "written": [str(p.relative_to(repo)) for p, _ in new],
        "unchanged": [str(p.relative_to(repo)) for p in same],
        "commit": None,
        "pushed": False,
        "links": links(docs, site),
    }
    if not new:
        return out
    _git(repo, "add", "--", *[str(p.relative_to(repo)) for p, _ in new])
    _git(repo, "commit", "-q", "-s", "-m", f"Publish {data_set}: {len(new)} run files")
    sha = _git(repo, "rev-parse", "HEAD")
    out["commit"] = sha
    if push:
        _git(repo, "push", "-q", remote, f"{sha}:refs/heads/{branch}")
        out["pushed"] = True
    return out


def links(runs: List[Dict[str, Any]], site: str = "") -> List[str]:
    """Explorer links to the published runs: each run in Single run and, for two runs, the second against the
    first in Compare."""
    base = site.rstrip("/") + "/" if site else ""
    out = [
        f"{base}index.html#{urlencode({'s': d['cells'][0]['family'], 'run': d['run']['id']})}"
        for d in runs
        if d["cells"]
    ]
    if len(runs) == 2:
        out.append(
            f"{base}compare.html#{urlencode({'a': runs[0]['run']['id'], 'b': runs[1]['run']['id']})}"
        )
    return out
