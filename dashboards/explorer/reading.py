"""One cell reading as the model holds it: the cell it measured, the binary and host it ran on, the rundef's
non-identity inputs, and the result its reps make.

A runner describes the cell it is about to measure the way the harness names it -- the workload's id, its
command, its shape, its pipeline and clients -- and the model asks for identity fields (model-fields.json).
This module is the one mapping between the two, which `vpb_result.py` writes through and
`scripts/convert_results.py` converts published data through, so a converted reading and a written one of the
same benchmark land on the same cell key and the same rundef fingerprint.
"""

import re
from typing import Any, Dict, List, Optional

from . import derive, model, store

# A scenario's non-identity markers in a cell id: they name server settings, not the workload, so the cell id
# with one stripped is the workload both readings share (mixed-rw: the data tiering variant of a workload).
MARKERS = {"mixed-rw": ("-tiering",)}
# perf matrix sweeps pipeline and io-threads into the cell id; both are identity fields of their own
SWEPT = re.compile(r"-(?:p\d+|iot\d+)(?=-|$)")
# The setup facts of a rundef's inputs. io_threads is an identity field, so it is the cell's, not an input.
SETUP_INPUTS = ("pinning", "cores")


def workload(scenario: str, cell_id: str) -> str:
    """The cell id the harness gave the workload, with the scenario's non-identity markers stripped."""
    out = str(cell_id)
    for m in MARKERS.get(scenario, ()):
        if out.endswith(m):
            out = out[: -len(m)]
    return SWEPT.sub("", out) if scenario == "perf matrix" else out


def cell_source(scenario: str, cell: Dict[str, Any]) -> Dict[str, Any]:
    """The `cell` source identity resolves from: the cell as the harness describes it, plus its workload, and
    with `command` left out when it is only the cell id again (mixed-rw and the interning scenarios name their
    cells after the workload, so the command is the command line)."""
    out = dict(cell)
    out["workload"] = workload(scenario, cell.get("id"))
    if str(cell.get("command") or "").lower() == str(cell.get("id") or "").lower():
        out["command"] = None
    return out


def sources(
    scenario: str,
    cell: Dict[str, Any],
    *,
    config: Optional[Dict[str, Any]] = None,
    setup: Optional[Dict[str, Any]] = None,
    server_config: Optional[Dict[str, Any]] = None,
    fingerprint: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Every source an identity field may resolve from, for one cell reading."""
    return {
        "cell": cell_source(scenario, cell),
        "config": config if isinstance(config, dict) else {},
        "setup": setup or {},
        "server_config": server_config or {},
        "fingerprint": fingerprint or {},
    }


def binary(build: Dict[str, Any], facts: Dict[str, Any]) -> Dict[str, Any]:
    """The binary a reading ran: its commit (repo, ref, sha, version, time, source date) and the build config
    it was built with (settings, make arguments, the binary's own sha256)."""
    out = {
        "repo": build.get("repo"),
        "ref": build.get("ref"),
        "sha": build.get("sha"),
        "version": (facts or {}).get("version") or build.get("version"),
        "time": build.get("time"),
        "source_date_epoch": (facts or {}).get("source_date_epoch")
        or build.get("source_date_epoch"),
        "settings": (facts or {}).get("settings"),
        "args": (facts or {}).get("args"),
        "binary_sha256": (facts or {}).get("binary_sha256"),
    }
    return {k: out[k] for k in model.SPEC["binary"]}


def host(server: Dict[str, Any], client: Dict[str, Any]) -> Dict[str, Any]:
    """The host a reading ran on: the server's and the client's hardware and OS config."""
    facts = model.SPEC["host_facts"]
    return {
        "server": {k: (server or {}).get(k) for k in facts},
        "client": {k: (client or {}).get(k) for k in facts},
    }


def inputs(
    *,
    server_config: Optional[Dict[str, Any]],
    setup: Optional[Dict[str, Any]],
    config: Optional[str],
    load_generator: Optional[str],
    network_path: Optional[str],
    harness: Optional[str],
) -> Dict[str, Any]:
    """A rundef's declared non-identity inputs, in the spec's order."""
    out = {
        "server_config": dict(server_config) if server_config else None,
        "setup": {k: (setup or {}).get(k) for k in SETUP_INPUTS},
        "config": config,
        "load_generator": load_generator,
        "network_path": network_path,
        "harness": harness,
    }
    return {k: out[k] for k in model.SPEC["inputs"]}


def result(
    batch: store.Batch,
    scenario: str,
    cell: Dict[str, Any],
    *,
    binary_: Dict[str, Any],
    host_: Dict[str, Any],
    config_entry: Optional[Dict[str, Any]],
    server_config: Optional[Dict[str, Any]],
    setup: Optional[Dict[str, Any]],
    load_generator: Optional[str] = None,
    network_path: Optional[str] = None,
    harness: Optional[str] = None,
    reps: List[Dict[str, Any]],
    reproduce: Optional[str] = None,
    key_names: Optional[Dict[str, Any]] = None,
    sampling: Optional[Dict[str, Any]] = None,
    config_inline: Optional[Dict[str, Any]] = None,
    vpb: Optional[Any] = None,
    started: Optional[str] = None,
) -> Dict[str, Any]:
    """One cell reading as a result, with its binary, host and config added to the batch.

    cell is the harness's own description of the cell (`id`, `command`, `command_line`, `shape`, `mix`,
    `pipeline`, `clients`, `keyspace`). Every identity field the scenario declares is part of the cell: one
    the reading does not state is filled from the run's own config or the runner's default at the harness
    commit, or, for a run that recorded no commit, from the states the config was in before `started`, and
    `derived` says from which (`derive.py`).
    """
    inline = (
        config_inline
        if config_inline is not None
        else (config_entry or {}).get("inline")
    )
    ident = model.identity(
        scenario,
        sources(
            scenario,
            cell,
            config=inline,
            setup=setup,
            server_config=server_config,
        ),
    )
    ident, derived = derive.fill(
        scenario,
        cell,
        ident,
        config_entry=(
            config_entry if config_inline is None else {"inline": config_inline}
        ),
        harness_sha=harness,
        vpb=vpb,
        setup=setup,
        server_config=server_config,
        started=started,
    )
    c = model.cell(scenario, ident)
    config_key = batch.add_blob("config", config_entry) if config_entry else None
    binary_key = batch.add_blob("binary", binary_)
    host_key = batch.add_blob("host", host_)
    rundef = model.rundef(
        c["key"],
        batch.blobs["binary"][binary_key],
        batch.blobs["host"][host_key],
        inputs(
            server_config=server_config,
            setup=setup,
            config=config_key,
            load_generator=load_generator,
            network_path=network_path,
            harness=harness,
        ),
    )
    return store.result_doc(
        c,
        rundef,
        reps,
        reproduce=reproduce,
        key_names=key_names,
        sampling=sampling,
        derived=derived,
    )


def collect(batch: store.Batch, docs: List[Dict[str, Any]]) -> None:
    """Add results to a batch, the readings of one rundef joined into one result."""
    by_fp: Dict[str, Dict[str, Any]] = {
        d["rundef"]["fingerprint"]: d for d in batch.results
    }
    for doc in docs:
        fp = doc["rundef"]["fingerprint"]
        by_fp[fp] = store.merge(by_fp[fp], doc) if fp in by_fp else doc
    batch.results = [by_fp[fp] for fp in sorted(by_fp)]
