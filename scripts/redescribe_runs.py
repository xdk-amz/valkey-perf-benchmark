"""Rewrite the config descriptions in published run files to the ones the configs generate, in place.

usage: scripts/redescribe_runs.py <vpb checkout> <data dir>

A run file carries the config it ran (run.configs[].inline, or run.harness.config_inline before
scripts/convert_runs.py), and that config carries a description of the workload. A scenario whose run.py has
describe(cfg) writes those descriptions from the config itself, so a file published before it did holds whatever
was written by hand. This rewrites the group description, every scenario description and the group's notes from
the config the file names, and touches nothing else: run ids, cells and measurements stay as they are.

A config name a run file gives is looked up in the checkout's scenario, with the legacy -hot20 suffix read as
-tiering (the same config, renamed). The compiled config's keyspace and value size must match the ones the file
recorded, or the file is left alone and reported: a description must not claim a data set the run did not use.
"""

import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from dashboards.explorer import cells  # noqa: E402
from scenarios import lib  # noqa: E402

LEGACY = {"-hot20": "-tiering"}


def config_name(name):
    """The config a run file names, as the checkout spells it today."""
    for old, new in LEGACY.items():
        if name.endswith(old):
            return name[: -len(old)] + new
    return name


def point_of(scenario, name, cell):
    """The config point a run file ran, or None. A config without a sweep is its own single point; for a swept
    one the cell id names the point. The recorded cell id can be older than the ids in use, so it only picks
    between the points of one config, never which config.
    """
    points = lib.expand(lib.load(scenario, config_name(name)))
    if len(points) == 1:
        return points[0]
    for p in points:
        if cell and cell.endswith(f".{p['point']}"):
            return p
    return None


def inlines(run):
    """Every inline config in a run, new format first."""
    for entry in (run.get("configs") or {}).values():
        if entry.get("inline"):
            yield entry["inline"]
    if not run.get("configs"):
        inline = (run.get("harness") or {}).get("config_inline")
        if inline:
            yield inline


def same_data_set(inline, fresh):
    """The recorded and the compiled config run the same keys of the same size."""
    keys = lambda cfg: sorted(  # noqa: E731
        (s.get("keyspacelen"), s.get("data_size"))
        for g in cfg.get("test_groups") or []
        for s in g.get("scenarios") or []
    )
    return keys(inline) == keys(fresh)


def redescribe(inline):
    """One inline config's descriptions, rewritten. Returns the fields changed."""
    model = inline.get("scenario_model") or {}
    scenario = model.get("scenario") or inline.get("test_name")
    if not scenario or not model.get("config"):
        return []
    # a scenario this checkout does not have (a run of another harness line) keeps what it published
    if scenario not in lib.scenario_names():
        return []
    if not getattr(lib.runner(scenario), "describe", None):
        return []
    point = point_of(scenario, model["config"], model.get("cell"))
    if point is None:
        raise SystemExit(
            f"{model['config']}: no config point for cell {model.get('cell')}"
        )
    fresh = lib.vpb_config(scenario, point)
    if not same_data_set(inline, fresh):
        raise SystemExit(
            f"{model['config']}: the config in the checkout runs a different data set"
        )
    want = fresh["test_groups"][0]
    changed = []
    for group in inline.get("test_groups") or []:
        if group.get("description") != want["description"]:
            group["description"] = want["description"]
            changed.append(f"test_groups[{group.get('group')}].description")
        if group.get("notes") != want.get("notes"):
            if want.get("notes") is None:
                group.pop("notes", None)
            else:
                group["notes"] = want["notes"]
            changed.append(f"test_groups[{group.get('group')}].notes")
        for sc in group.get("scenarios") or []:
            if "description" in sc and sc["description"] != want["description"]:
                sc["description"] = want["description"]
                changed.append(
                    f"test_groups[{group.get('group')}].scenarios[{sc['id']}].description"
                )
    return changed


def read(path):
    """A run file's text, and whether it is written one field per line (the layout it keeps)."""
    raw = (
        gzip.open(path, "rt", encoding="utf-8").read()
        if path.name.endswith(".gz")
        else path.read_text(encoding="utf-8")
    )
    return json.loads(raw), raw.strip().count("\n") > 0


def save(path, doc, indented):
    layout = {"indent": 1} if indented else {"separators": (",", ":")}
    text = json.dumps(doc, ensure_ascii=False, **layout) + "\n"
    if path.name.endswith(".gz"):
        with gzip.GzipFile(path, "wb", mtime=0) as out:
            out.write(text.encode("utf-8"))
    else:
        path.write_text(text, encoding="utf-8")


def rekey(doc):
    """A run's config ids after its configs changed: the id is the hash of the config, so it moves with the
    description, and every cell naming the old id names the new one."""
    run = doc["run"]
    if not run.get("configs"):
        return
    moved = {old: cells.config_key(entry) for old, entry in run["configs"].items()}
    run["configs"] = {moved[old]: entry for old, entry in run["configs"].items()}
    for cell in doc["cells"]:
        if cell.get("config") in moved:
            cell["config"] = moved[cell["config"]]


def main():
    files = sorted(
        p
        for p in Path(sys.argv[2]).rglob("*")
        if p.name.endswith(".json") or p.name.endswith(".json.gz")
    )
    done = 0
    for path in files:
        doc, indented = read(path)
        if "run" not in doc:
            continue
        changed = []
        for inline in inlines(doc["run"]):
            changed += redescribe(inline)
        if not changed:
            continue
        rekey(doc)
        save(path, doc, indented)
        done += 1
        print(f"{path}: {', '.join(sorted(set(changed)))}")
    print(f"{done} of {len(files)} files redescribed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
