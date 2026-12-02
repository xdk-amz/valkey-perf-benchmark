#!/usr/bin/env python3
"""Run a scenario's configs on one or more builds, cell by cell.

    python scenario.py --scenario mixed-rw --config zipf80,zipf80-tier \\
        --build unstable=../valkey --build tiering=../valkey-data-tiering \\
        --client ../valkey-data-tiering/src/valkey-benchmark \\
        --order aba --server-cpus 0-7 --client-cpus 8-15 --results-dir results/tiering-baseline

A build is a built valkey tree (src/valkey-server); its commit and repository are read from the tree. Any
build runs any config: a config that asks for tiering runs only on a build whose CONFIG GET ext-storage-* returns
the settings it sets (probed before the first rep); on other builds the run stops, or with --skip-unsupported
that leg is left out and listed in summary.json.

A cell is the configs that share a root config (the top of their extends chain) and sweep point, so they share a
data set. Its legs are every build x every config of the cell, and the anchor is the first build on the first
config given. --order aba runs each cell as A [B1..BK] A ... (matrix_runner.build_order); every rep starts the
server, populates and warms up. Each leg writes metrics.json and its vpb-result run file under
<results-dir>/<build>/<config>/; summary.json lists the order every rep ran in, its pair id and its directory.
"""

import argparse
import json
import logging
import platform
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

import benchmark
import matrix_runner
import vpb_result
from valkey_build import ServerBuilder
from scenarios import lib

# valkey_server.py starts a single server on 6379, so every leg and the probe use it
PORT = 6379
# when this sitting started: every run it writes is of this session
SESSION = vpb_result.now()


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="scenario.py", description=__doc__.split("\n\n")[0]
    )
    p.add_argument(
        "--scenario", required=True, help=f"one of {', '.join(lib.scenario_names())}"
    )
    p.add_argument(
        "--config",
        required=True,
        help="comma-separated configs of the scenario, or @<set> for a set's configs",
    )
    p.add_argument(
        "--build",
        action="append",
        required=True,
        metavar="LABEL=TREE",
        help="a built valkey tree; repeat for more builds, the first is the anchor",
    )
    p.add_argument(
        "--ref",
        action="append",
        default=[],
        metavar="LABEL=REF",
        help="the branch or tag a build is from, for its run file (default: the tree's branch)",
    )
    p.add_argument(
        "--client", required=True, help="the valkey-benchmark every leg runs"
    )
    p.add_argument("--order", choices=("rotate", "aba"), default="aba")
    p.add_argument(
        "--aba-rounds", type=int, default=3, help="B groups per cell with --order aba"
    )
    p.add_argument(
        "--reps", type=int, default=3, help="reps per leg with --order rotate"
    )
    p.add_argument("--results-dir", type=Path, required=True)
    p.add_argument(
        "--server-cpus", help="CPUs the server is pinned to, for example 0-7"
    )
    p.add_argument("--client-cpus", help="CPUs the clients are pinned to")
    p.add_argument(
        "--tiering-path", help="replace the configs' tiering path with this host's"
    )
    p.add_argument(
        "--skip-unsupported",
        action="store_true",
        help="leave out legs a build cannot run",
    )
    p.add_argument("--data-set", default="community", type=vpb_result._data_set)
    p.add_argument("--server-instance-type", type=vpb_result._instance_type)
    p.add_argument(
        "--shard",
        type=shard_arg,
        default=(1, 1),
        metavar="K/N",
        help="run only the cells of host K of N (whole cells, every leg and round on this host)",
    )
    p.add_argument("--dry-run", action="store_true", help="print the plan and stop")
    p.add_argument("--log-level", default="INFO")
    return p.parse_args(argv)


def shard_arg(text: str):
    k, _, n = text.partition("/")
    if not (k.isdigit() and n.isdigit() and 1 <= int(k) <= int(n)):
        raise argparse.ArgumentTypeError(f"--shard {text!r}: want K/N with 1 <= K <= N")
    return int(k), int(n)


def cell_weight(seq) -> int:
    """A cell's expected work: keys loaded over all its reps (a rep's time follows its keyspace)."""
    return sum(int(leg[2].get("keyspace") or 1) for _, leg, _ in seq)


def shard_cells(order, n: int) -> Dict[str, int]:
    """{cell id: host 1..n}: whole cells, heaviest first onto the least loaded host, so the hosts finish
    together; ties keep the plan's order."""
    load = [0] * n
    out = {}
    for cid, seq, _ in sorted(order, key=lambda o: -cell_weight(o[1])):
        h = min(range(n), key=lambda i: (load[i], i))
        load[h] += cell_weight(seq)
        out[cid] = h + 1
    return out


def builds(specs: List[str]) -> List[Dict[str, Any]]:
    out = []
    for spec in specs:
        label, _, tree = spec.partition("=")
        if not label or not tree or not vpb_result.PAIR_ID.match(label):
            raise SystemExit(f"--build {spec!r}: want LABEL=TREE")
        t = Path(tree).resolve()
        server = t / "src" / "valkey-server"
        if not server.is_file():
            raise SystemExit(f"--build {label}: {server} is not built")
        sha = vpb_result._git(t, "rev-parse", "HEAD")
        if not sha:
            raise SystemExit(f"--build {label}: {t} is not a git tree")
        out.append(
            {
                "label": label,
                "tree": t,
                "server": str(server),
                "sha": sha,
                "make": make_args(t),
            }
        )
    return out


def make_args(tree: Path) -> str:
    """The make arguments of the tree's last valkey_build.py build, from its build stamp ('' when none)."""
    stamp = ServerBuilder("HEAD", False, str(tree))._stamp_file()
    if not stamp or not stamp.is_file():
        return ""
    m = re.search(r" args=(.*)$", stamp.read_text().strip())
    return m.group(1) if m else ""


def plan(scenario: str, names: List[str], bs: List[Dict[str, Any]]):
    """[(base cell id, [(leg label, build, config point)])], in the order their first config was given: every build
    on every config of one base (lib.base_id) runs as one sequence."""
    cells: Dict[str, List] = {}
    for name in names:
        for point in lib.expand(lib.load(scenario, name)):
            cid = lib.base_id(point)
            for b in bs:
                cells.setdefault(cid, []).append((f"{b['label']}:{name}", b, point))
    # the anchor first: the first build on the first config of the cell
    out = []
    for cid, legs in cells.items():
        first_cfg = legs[0][2]["name"]
        anchor = next(l for l in legs if l[1] is bs[0] and l[2]["name"] == first_cfg)
        out.append((cid, [anchor] + [l for l in legs if l is not anchor]))
    return out


def main(argv=None) -> int:
    args = parse_args(argv)
    bs = builds(args.build)
    refs = dict(r.partition("=")[::2] for r in args.ref)
    for b in bs:
        b["ref"] = refs.pop(b["label"], None)
    if refs:
        raise SystemExit(f"--ref names no build: {', '.join(refs)}")
    if lib.engine(args.scenario) != "benchmark":
        raise SystemExit(f"{args.scenario} runs with matrix_runner.py")
    names = lib.config_list(args.scenario, args.config)[0]
    cells = plan(args.scenario, names, bs)
    out = args.results_dir
    out.mkdir(parents=True, exist_ok=True)
    benchmark.init_logging(out / "logs.txt", args.log_level)

    probed = {}
    for b in bs:
        probed[b["label"]] = lib.probe(b["server"], PORT, args.server_cpus)
        logging.info(
            f"probe {b['label']}: {len(probed[b['label']])} {lib.TIERING_PROBE} settings"
        )

    unsupported, runnable = [], []
    for cid, legs in cells:
        keep = []
        for leg in legs:
            try:
                lib.check_supported(leg[1]["label"], leg[2], probed[leg[1]["label"]])
                keep.append(leg)
            except lib.Unsupported as e:
                if not args.skip_unsupported:
                    raise SystemExit(f"{e} (--skip-unsupported leaves such legs out)")
                unsupported.append({"cell": cid, "leg": leg[0], "why": str(e)})
        if keep and keep[0] is not legs[0]:
            raise SystemExit(f"cell {cid}: the anchor {legs[0][0]} cannot run")
        if len(keep) == 1 and args.order == "aba":
            why = f"cell {cid} has one leg, {keep[0][0]}, and --order aba needs two"
            if not args.skip_unsupported:
                raise SystemExit(f"{why} (--order rotate runs it alone)")
            unsupported.append({"cell": cid, "leg": keep[0][0], "why": why})
        elif keep:
            runnable.append((cid, keep))

    order = []
    for ci, (cid, legs) in enumerate(runnable):
        seq = matrix_runner.build_order(
            legs, ci, args.order, args.reps, args.aba_rounds
        )
        pairs = (
            sequence_pairs(cid, legs[0][0], seq)
            if args.order == "aba"
            else [f"{cid}.{rep}" for _, _, rep in seq]
        )
        order.append((cid, seq, pairs))
    # cells keep their plan position (and so their ABA start) whichever host runs them
    hosts = shard_cells(order, args.shard[1])
    order = [o for o in order if hosts[o[0]] == args.shard[0]]

    summary = {
        "shard": f"{args.shard[0]}/{args.shard[1]}",
        "shards": hosts,
        "scenario": args.scenario,
        "configs": names,
        "order": args.order,
        "aba_rounds": args.aba_rounds if args.order == "aba" else None,
        "builds": {b["label"]: b["sha"] for b in bs},
        "tiering_probe": {k: sorted(v) for k, v in probed.items()},
        "unsupported": unsupported,
        "reps": [
            {
                "cell": cid,
                "slot": slot,
                "leg": leg[0],
                "build": leg[1]["label"],
                "config": leg[2]["name"],
                "rep": rep + 1,
                "pair": pair,
                "dir": f"{leg[1]['label']}/{leg[2]['name']}",
                "status": None,
            }
            for cid, seq, pairs in order
            for (slot, leg, rep), pair in zip(seq, pairs)
        ],
    }
    write_summary(out, summary)
    for r in summary["reps"]:
        logging.info(
            f"plan {r['cell']} #{r['slot']} {r['leg']} r{r['rep']} pair {r['pair']}"
        )
    if args.dry_run:
        return 0

    n = 0
    total = len(summary["reps"])
    for cid, seq, pairs in order:
        for (slot, leg, rep), pair in zip(seq, pairs):
            entry = summary["reps"][n]
            n += 1
            logging.info(f"[{n}/{total}] {cid} {leg[0]} r{rep + 1}")
            try:
                run_leg(args, leg, pair)
                entry["status"] = "ran"
                entry["phases"] = last_phases(args.results_dir / entry["dir"])
                logging.info(
                    f"[{n}/{total}] {cid} {leg[0]} r{rep + 1} phases "
                    + " ".join(
                        f"{k[6:-2]} {v:.0f}s" for k, v in entry["phases"].items()
                    )
                )
            except (
                Exception
            ) as e:  # one rep's failure is recorded and the order goes on
                logging.exception(f"{cid} {leg[0]} r{rep + 1} failed")
                entry["status"] = f"failed: {e}"
            write_summary(out, summary)
    logging.info("ALL_DONE")
    return 0


def sequence_pairs(cid: str, anchor: str, seq) -> List[str]:
    """One pair id per rep of a cell's sequence: the reps of one B group share ``<cell>.<group>``, and an anchor
    rep takes the group after it. An anchor with no group after it (the last one of a cell that starts with the
    anchor) gets the next unused group number, so it pairs with nothing and no two reps of a build share an id.
    """
    groups, g, in_group = [], -1, False
    for _, leg, _ in seq:
        if leg[0] == anchor:
            in_group = False
            groups.append(None)
        else:
            if not in_group:
                g += 1
                in_group = True
            groups.append(g)
    out = []
    for i, gi in enumerate(groups):
        if gi is None:
            after = next((x for x in groups[i:] if x is not None), None)
            gi = (
                after
                if after is not None
                else max(x for x in groups if x is not None) + 1
            )
        out.append(f"{cid}.{gi}")
    return out


def run_leg(args, leg, pair: str) -> None:
    label, b, point = leg
    scenario = args.scenario
    cfg = lib.vpb_config(
        scenario,
        point,
        port=PORT,
        server_cpus=args.server_cpus,
        client_cpus=args.client_cpus,
        tiering_path=args.tiering_path,
    )
    benchmark.validate_config(cfg)
    results = args.results_dir / b["label"] / point["name"]
    results.mkdir(parents=True, exist_ok=True)
    ns = argparse.Namespace(
        use_running_server=False,
        mode="both",
        skip_config_set=False,
        valkey_benchmark_path=args.client,
        valkey_path=str(b["tree"]),
        target_ip="127.0.0.1",
        runs=1,
        repository=vpb_result.github_repo(b["tree"]),
        data_set=args.data_set,
        ref=b.get("ref"),
        config=None,
        server_instance_type=args.server_instance_type,
        server_ssh=None,
        server_facts=None,
        pair_id=pair,
        reproduce=reproduce(args, b, point),
        # every leg of this sitting on one build writes into the build's folder, one run per build
        session=SESSION,
        runs_dir=args.results_dir / b["label"],
    )
    exec_config = {
        "cfg": cfg,
        "cluster_mode": False,
        "profiling_set": {"enabled": False},
        "config_set": {},
        "config_suffix": "default",
        "io_threads": cfg.get("io-threads"),
    }
    benchmark._execute_benchmark_run(
        exec_config,
        ns,
        results,
        b["tree"],
        b["sha"],
        None,
        platform.machine(),
        [args.client_cpus] if args.client_cpus else [],
    )


def reproduce(args, b, point) -> str:
    h = vpb_result.harness()
    repo = vpb_result.github_repo(b["tree"]) or vpb_result.BUILD_REPO
    cpus = ""
    if args.server_cpus:
        cpus += f" --server-cpus {args.server_cpus}"
    if args.client_cpus:
        cpus += f" --client-cpus {args.client_cpus}"
    make = f" {b['make']}" if b["make"] else ""
    return (
        f"git clone https://github.com/{h['repo']} vpb && cd vpb && git checkout {h['sha'] or '<harness commit>'}"
        f" && pip install -r requirements.txt && git clone https://github.com/{repo} ../valkey"
        f" && git -C ../valkey checkout {b['sha']} && python valkey_build.py ../valkey{make}"
        f" && python scenario.py --scenario {args.scenario} --config {point['name']} --build {b['label']}=../valkey"
        f" --client <valkey-benchmark> --order rotate --reps 1{cpus} --results-dir results"
    )


def last_phases(leg_dir: Path) -> Dict[str, float]:
    """Seconds per phase of the leg's last rep, from its metrics.json ({} when it has none)."""
    try:
        rows = json.loads((leg_dir / "metrics.json").read_text())
    except (OSError, ValueError):
        return {}
    last = rows[-1] if rows else {}
    return {
        k: v for k, v in last.items() if k.startswith("phase_") and k.endswith("_s")
    }


def write_summary(out: Path, summary: Dict[str, Any]) -> None:
    tmp = out / "summary.json.tmp"
    tmp.write_text(json.dumps(summary, indent=1) + "\n")
    tmp.replace(out / "summary.json")


if __name__ == "__main__":
    sys.exit(main())
