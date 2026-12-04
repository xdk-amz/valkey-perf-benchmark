#!/usr/bin/env python3
"""Run a window scenario's cells (scenarios/command-throughput): one server host, one or more generator hosts.

    python matrix_runner.py --scenario command-throughput --config @iot4-p1 \\
        --build unstable=<sha>:<path to valkey-server> \\
        --build frontier=<sha>:<path to valkey-server> \\
        --server-host <ssh target> --server-bind <server private ip> \\
        --target-ip <server private ip> --generator-hosts local \\
        --memtier <path> --cli <path to valkey-cli> --results-dir results

``--config`` names the scenario's configs (one cell each), or ``@<set>`` for a set's cells in its order with its
reps and instance shapes; ``--cells`` keeps some of them.

For every cell and rep the builds run in rotated order (rep k starts with
build k mod n), and the server is restarted before each build's turn. With
``--order aba`` the first build is the anchor A and the others B1..BK: each
cell runs A [B1..BK] A [B1..BK] ... with ``--aba-rounds`` groups of B, so
every B run sits between two A runs; with more than one B group, odd cells start
with the B group (one
more B group than A runs); with one group (certification) every cell is A B A.
The order of B1..BK rotates by one each group.
Every run is a full rep: server restart, preload, and the load's warm-up
before the window. A rep:

1. Stop the server this runner started on the port (pid file), start the
   build with the cell's io-threads and cluster mode, bound to
   ``--server-bind`` and loopback only, then pin its threads if
   ``--server-layout`` is given.
2. Load the cell's preload with ``valkey-cli --pipe``, then apply
   ``server_config`` with CONFIG SET.
3. Start the generator on every generator host, each with its exact share
   of the connections. Read INFO at the window's two edges (timed on this
   host's clock) and each generator host's CPU counters at the same moments.
4. Throughput is server-side: the change in commandstats calls (without the
   commands this runner and its sampler send themselves) over the change in
   server_time_usec.

Gates, from the config's ``gates`` block, mark a rep invalid with its reason:
every planned client connected at the window end; no generator host's CPUs
above ``max_generator_busy_pct`` busy; no generator error. Before the first
rep the median PING round trip from every generator host must be at most
``rtt_gate_ms``, or the run refuses to start; a rep whose p50 latency is less
than ``1 / rtt_flag_fraction`` round trips is flagged ``rtt_bound``.

Unless a config turns it off with ``per_second_sampling``, every rep's measured window is also
sampled once a second (``metrics_sampler.py``, the sampler ``benchmark.py`` runs), from the window's
first INFO reading to its last and never during the preload or the load's warm-up, on a CPU neither
the server nor the generators are pinned to. Its rows go to
``timeseries/<build label>/<cell>/timeseries.jsonl``, one file per build and cell, which is the
layout ``scripts/convert_series.py`` reads to give the run files' reps their per-second series.

Results: ``<results-dir>/<run>/metrics.json`` (rows for the static dashboard
and ``push_to_postgres.py``), ``vpb-runs/<run id>.json`` (the same reps as
vpb-result run files, one per build and fingerprint, ``vpb_result.py``), ``summary.json`` (verdicts per cell),
``cells.json``, ``manifest.json`` and ``progress.json`` (reps done of the
reps planned, rewritten after every rep). A rerun with the same
``--run-name`` skips reps already recorded, and ``--recorded`` names other
``metrics.json`` files whose reps also count as recorded when the cell, the
build label, its commit and the rep index all match. ``--cells-file`` limits
the run to a JSON list of cell ids, or of ``{"id", "builds", "reps"}`` entries
that also limit which builds and how many reps run in that cell. A file named
STOP in the run directory stops the run between reps.

Standard library only, so it runs on bench hosts with only Python 3.9. The one exception is the
per-second sampler, which reads the server with valkey-py: a host without it runs unsampled, which
the runner logs and the run files say by carrying no sampling and no series.
"""

import argparse
import hashlib
import json
import logging
import os
import re
import shlex
import socket
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import generators
import vpb_result

try:  # the per-second sampler is the one part of this runner that is not standard library
    from metrics_sampler import MetricsSampler, append_jsonl
    from samplers import DEFAULT_SOURCES, SOURCES

    SAMPLER_MISSING = None
except ImportError as e:  # a host without valkey-py runs unsampled
    MetricsSampler = None
    DEFAULT_SOURCES, SOURCES = (), {}
    SAMPLER_MISSING = str(e)

# Commands this runner and its sampler send the server themselves, left out of the window's ops/s.
RUNNER_COMMANDS = ("info", "auth", "latency|histogram", "config|get")
TIMESERIES_FILENAME = "timeseries.jsonl"
TIMESERIES_DIRNAME = "timeseries"
PASSWORD_ENV = "VPB_MATRIX_PASSWORD"
DEFAULT_GATES = {
    "require_all_clients": True,
    "max_generator_busy_pct": 90,
    "rtt_gate_ms": None,
    "rtt_flag_fraction": 0.5,
    "max_error_reply_pct": 1,
}
DEFAULT_VERDICT = {
    "min_valid_reps": 2,
    "tie_band_pct": 5,
    "require_no_overlap": True,
    "high_variance_cv_pct": 5,
}


# ---------------------------------------------------------------- hosts
class Host:
    """A host reached over ssh, or this host when the target is ``local``."""

    def __init__(self, target: str):
        self.target = target
        self.local = target == "local"

    def run(self, cmd: str, timeout: float = 120, stdin: Optional[str] = None):
        argv = ["bash", "-c", cmd] if self.local else ["ssh", self.target, cmd]
        try:
            p = subprocess.run(
                argv, input=stdin, capture_output=True, text=True, timeout=timeout
            )
            return p.returncode, p.stdout, p.stderr
        except subprocess.TimeoutExpired:
            return 124, "", f"timed out after {timeout}s"

    def check(self, cmd: str, timeout: float = 120, stdin: Optional[str] = None):
        rc, out, err = self.run(cmd, timeout, stdin)
        if rc:
            raise RuntimeError(
                f"{self.target}: {cmd[:120]} failed ({rc}): {err[-400:]}"
            )
        return out


# ---------------------------------------------------------------- RESP client
class Conn:
    """A minimal RESP2 client, enough for INFO, PING, CONFIG and CLUSTER."""

    def __init__(
        self, host: str, port: int, timeout: float = 30, password: Optional[str] = None
    ):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.buf = b""
        if password:
            self.call("AUTH", password)

    def close(self):
        self.sock.close()

    def _line(self) -> bytes:
        while b"\r\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("server closed the connection")
            self.buf += chunk
        line, _, self.buf = self.buf.partition(b"\r\n")
        return line

    def _exact(self, n: int) -> bytes:
        while len(self.buf) < n + 2:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("server closed the connection")
            self.buf += chunk
        data, self.buf = self.buf[:n], self.buf[n + 2 :]
        return data

    def _reply(self):
        line = self._line()
        kind, rest = line[:1], line[1:]
        if kind == b"+":
            return rest.decode()
        if kind == b"-":
            raise RuntimeError(rest.decode())
        if kind == b":":
            return int(rest)
        if kind == b"$":
            n = int(rest)
            return None if n < 0 else self._exact(n).decode()
        if kind == b"*":
            n = int(rest)
            return None if n < 0 else [self._reply() for _ in range(n)]
        raise RuntimeError(f"unexpected reply {line[:40]!r}")

    def call(self, *args):
        parts = [f"*{len(args)}\r\n".encode()]
        for a in args:
            b = str(a).encode()
            parts.append(b"$%d\r\n%s\r\n" % (len(b), b))
        self.sock.sendall(b"".join(parts))
        return self._reply()


def parse_info(text: str) -> Dict[str, str]:
    out = {}
    for line in text.splitlines():
        if ":" in line and not line.startswith("#"):
            k, _, v = line.partition(":")
            out[k] = v.strip()
    return out


def command_calls(info: Dict[str, str]) -> Dict[str, int]:
    calls = {}
    for key, value in info.items():
        if key.startswith("cmdstat_"):
            for part in value.split(","):
                name, _, number = part.partition("=")
                if name == "calls":
                    calls[key[len("cmdstat_") :]] = int(number)
    return calls


def window_throughput(first: Dict[str, str], second: Dict[str, str]) -> Dict[str, Any]:
    """Server ops/s between two INFO readings, without this runner's commands."""
    seconds = (int(second["server_time_usec"]) - int(first["server_time_usec"])) / 1e6
    if seconds <= 0:
        raise ValueError("INFO readings are not in time order")
    before, after = command_calls(first), command_calls(second)
    by_command = {
        cmd: round((n - before.get(cmd, 0)) / seconds, 2)
        for cmd, n in sorted(after.items())
        if cmd not in RUNNER_COMMANDS and n > before.get(cmd, 0)
    }
    ops = sum(by_command.values())
    cpu_s = None
    if "used_cpu_user" in first and "used_cpu_user" in second:
        cpu_s = sum(
            float(second[k]) - float(first[k])
            for k in ("used_cpu_user", "used_cpu_sys")
        )
    return {
        "server_ops_s": round(ops, 2),
        "by_command": by_command,
        "seconds": round(seconds, 3),
        # server process CPU (all threads) in the window: seconds of CPU per
        # second, and microseconds of CPU per operation
        "server_cpu_s_per_s": round(cpu_s / seconds, 4) if cpu_s is not None else None,
        "server_cpu_us_per_op": (
            round(cpu_s * 1e6 / (ops * seconds), 4)
            if cpu_s is not None and ops > 0
            else None
        ),
        "errors": int(second.get("total_error_replies", 0))
        - int(first.get("total_error_replies", 0)),
    }


# ---------------------------------------------------------------- CPU counters
def cpu_list(spec: Optional[str]) -> Optional[List[int]]:
    """Expand "1-3,8" into [1, 2, 3, 8]; None stays None (all CPUs)."""
    if not spec:
        return None
    out = []
    for part in spec.split(","):
        lo, _, hi = part.partition("-")
        out += list(range(int(lo), int(hi or lo) + 1))
    return out


def cpu_times(proc_stat: str, cpus: Optional[List[int]]) -> Tuple[int, int]:
    """(busy, total) jiffies over ``cpus`` (all CPUs when None) from /proc/stat."""
    busy = total = 0
    for line in proc_stat.splitlines():
        fields = line.split()
        if not fields or not fields[0].startswith("cpu"):
            continue
        name = fields[0]
        if cpus is None and name != "cpu":
            continue
        if cpus is not None and (name == "cpu" or int(name[3:]) not in cpus):
            continue
        values = [int(v) for v in fields[1:9]]
        idle = values[3] + values[4]  # idle + iowait
        busy += sum(values) - idle
        total += sum(values)
    return busy, total


def busy_pct(first: Tuple[int, int], second: Tuple[int, int]) -> Optional[float]:
    d_total = second[1] - first[1]
    if d_total <= 0:
        return None
    return round(100.0 * (second[0] - first[0]) / d_total, 1)


# ---------------------------------------------------------------- gates and verdicts
def gate_reasons(
    gates: Dict[str, Any],
    planned: int,
    connected: Optional[int],
    busy: Dict[str, Optional[float]],
    gen_results: Dict[str, Dict[str, Any]],
    ops: Optional[float] = None,
    error_replies: int = 0,
) -> List[str]:
    """Reasons a rep is invalid (empty when every gate passes)."""
    reasons = []
    limit = gates.get("max_error_reply_pct")
    if limit is not None and error_replies and ops is not None:
        pct = 100.0 * error_replies / max(error_replies + ops, 1)
        if pct > limit:
            reasons.append(
                f"{pct:.1f}% of replies in the window were errors (limit {limit}%)"
            )
    for host, result in gen_results.items():
        if result.get("error"):
            reasons.append(f"generator error on {host}: {result['error']}")
        elif result.get("connection_errors"):
            reasons.append(f"{result['connection_errors']} connection errors on {host}")
    if gates.get("require_all_clients") and (connected is None or connected < planned):
        reasons.append(f"{connected} of {planned} clients connected at the window end")
    limit = gates.get("max_generator_busy_pct")
    if limit is not None:
        for host, pct in busy.items():
            if pct is not None and pct > limit:
                reasons.append(
                    f"client-bound: {host} CPUs {pct:.0f}% busy (limit {limit}%)"
                )
    return reasons


def rtt_bound(gates: Dict[str, Any], rtt_ms: Optional[float], p50_ms) -> bool:
    fraction = gates.get("rtt_flag_fraction")
    if not fraction or rtt_ms is None or not p50_ms:
        return False
    return rtt_ms > fraction * p50_ms


def _cv(values: List[float]) -> float:
    if len(values) < 2:
        return 0.0
    return statistics.pstdev(values) / statistics.mean(values) * 100


def verdict(
    baseline: str,
    candidate: str,
    base_ops: List[float],
    cand_ops: List[float],
    rules: Dict[str, Any],
    base_reasons: Optional[List[str]] = None,
    cand_reasons: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Compare the valid reps of two builds for one cell.

    Higher when the medians differ by more than ``tie_band_pct`` and (with
    ``require_no_overlap``) the rep ranges do not overlap; otherwise a tie.
    Fewer than ``min_valid_reps`` valid reps on either side is MISSING, with
    the reasons; when only one side lost connections it is flagged.
    """
    need = rules.get("min_valid_reps", 2)
    if len(base_ops) < need or len(cand_ops) < need:
        out = {"verdict": "MISSING", "ratio": None, "high_variance": False, "flags": []}
        why = []
        for label, ops, rs in (
            (baseline, base_ops, base_reasons or []),
            (candidate, cand_ops, cand_reasons or []),
        ):
            if len(ops) < need:
                why.append(
                    f"{label}: {len(ops)} valid reps of {need} needed ({'; '.join(sorted(set(rs)))[:300]})"
                )
        out["reason"] = " / ".join(why)
        lost = {
            label: any("clients connected" in r for r in rs or [])
            for label, rs in ((baseline, base_reasons), (candidate, cand_reasons))
        }
        if len(base_ops) >= need and lost[candidate]:
            out["flags"].append(f"{candidate} drops connections")
        if len(cand_ops) >= need and lost[baseline]:
            out["flags"].append(f"{baseline} drops connections")
        return out
    mb, mc = statistics.median(base_ops), statistics.median(cand_ops)
    ratio = mc / mb if mb else None
    overlap = not (min(cand_ops) > max(base_ops) or max(cand_ops) < min(base_ops))
    band = rules.get("tie_band_pct", 5) / 100
    differs = ratio is not None and abs(ratio - 1) > band
    if differs and not (rules.get("require_no_overlap", True) and overlap):
        result = f"{candidate} higher" if ratio > 1 else f"{baseline} higher"
    else:
        result = "tie"
    limit = rules.get("high_variance_cv_pct", 5)
    return {
        "verdict": result,
        "ratio": round(ratio, 4) if ratio else None,
        "high_variance": _cv(base_ops) > limit or _cv(cand_ops) > limit,
        "flags": [],
    }


# ---------------------------------------------------------------- preload
def _resp(*args) -> bytes:
    out = [b"*%d\r\n" % len(args)]
    for a in args:
        b = a if isinstance(a, bytes) else str(a).encode()
        out.append(b"$%d\r\n%s\r\n" % (len(b), b))
    return b"".join(out)


def write_preload(spec: Dict[str, Any], gen: generators.Generator, path: Path) -> int:
    """Write the preload as RESP commands for ``valkey-cli --pipe``; return the count."""
    kind, n, size = spec["type"], spec["keys"], spec["value_size"]
    value = b"v" * size
    elements = spec.get("elements", 0)
    prefix = spec.get("element_prefix", "e")
    count = 0
    with open(path, "wb") as f:
        for i in range(n):
            key = gen.key_name(spec["key_prefix"], i)
            if kind == "string":
                f.write(_resp("SET", key, value))
            elif kind == "hash":
                args = []
                for e in range(elements):
                    args += [f"{prefix}{e}", value]
                f.write(_resp("HSET", key, *args))
            elif kind == "list":
                f.write(_resp("RPUSH", key, *([value] * elements)))
            elif kind == "set":
                f.write(_resp("SADD", key, *[f"{prefix}{e}" for e in range(elements)]))
            elif kind == "zset":
                args = []
                for e in range(elements):
                    args += [e, f"{prefix}{e}"]
                f.write(_resp("ZADD", key, *args))
            elif kind == "stream":
                fields = []
                for e in range(spec.get("fields_per_entry", 1)):
                    fields += [f"f{e}", value]
                for _ in range(elements):
                    f.write(_resp("XADD", key, "*", *fields))
                    count += 1
                continue
            else:
                raise ValueError(f"unknown preload type {kind!r}")
            count += 1
    return count


def server_version(text: str) -> Tuple[int, int]:
    """(major, minor) from a server's --version line, "Valkey server v=8.0.1 sha=..." or
    "Redis server v=7.2.4 ..."."""
    m = re.search(r"\bv=(\d+)\.(\d+)", text)
    if not m:
        raise SystemExit(f"cannot read a server version from {text.strip()!r}")
    return int(m[1]), int(m[2])


def versioned_args(since: Dict[str, List[Any]], version: Tuple[int, int]) -> List[str]:
    """The server_args_since args for a build: each "major.minor" entry applies to builds at or
    past that version, since older builds refuse to start on an option they do not know.
    """
    out: List[str] = []
    for v, extra in sorted(since.items(), key=lambda kv: server_version(f"v={kv[0]}")):
        if version >= server_version(f"v={v}"):
            out += [str(a) for a in extra]
    return out


# ---------------------------------------------------------------- the runner
class Runner:
    def __init__(self, cfg: Dict[str, Any], args: argparse.Namespace):
        self.cfg, self.args = cfg, args
        self.port = int(cfg.get("port", 6379))
        self.gates = dict(DEFAULT_GATES, **(cfg.get("gates") or {}))
        self.rules = dict(DEFAULT_VERDICT, **(cfg.get("verdict") or {}))
        self.run_settings = cfg.get("matrix_run") or {}
        self.reps = args.reps or self.run_settings.get("reps", 3)
        self.builds = [parse_build(b) for b in args.build]
        if not self.builds:
            raise SystemExit("give at least one --build label=sha:path")
        self.server = Host(args.server_host)
        self.gen_hosts = [Host(t) for t in args.generator_hosts.split(",")]
        self.bind = args.server_bind or ("127.0.0.1" if self.server.local else None)
        if not self.bind:
            raise SystemExit(
                "--server-bind (the server's private IP) is required for a remote server"
            )
        self.target = args.target_ip
        # Valkey's protected mode refuses every non-loopback client of a server
        # with no password, so a remote server runs with one. It comes from the
        # environment, reaches the server on stdin (not its argv) and is never
        # written to results or logs.
        self.password = os.environ.get(PASSWORD_ENV) or None
        if not self.server.local and not self.password:
            raise SystemExit(
                f"a remote server needs a password in ${PASSWORD_ENV}: protected "
                "mode refuses unauthenticated clients that are not on loopback"
            )
        self.layout = parse_layout(args.server_layout)
        self.gen_cpus = cpu_list(args.generator_cpus)
        self.work = args.work_dir
        name = (
            args.run_name
            or self.run_settings.get("set")
            or cfg["scenario_model"]["scenario"]
        )
        self.out = (Path(args.results_dir) / name).resolve()
        self.out.mkdir(parents=True, exist_ok=True)
        self.local_work = self.out / "work"
        self.local_work.mkdir(exist_ok=True)
        self.rows_path = self.out / "metrics.json"
        self.rows = (
            json.loads(self.rows_path.read_text()) if self.rows_path.exists() else []
        )
        # per-second sampling of each rep's measured window; absent means on with every source
        self.sampling = cfg.get("per_second_sampling", True)
        if self.sampling_on() and MetricsSampler is None:
            logging.warning(
                f"per-second sampling needs valkey-py, which this host does not "
                f"have ({SAMPLER_MISSING}); the run is not sampled"
            )
        elif self.sampling_on():
            # a source the sampler does not have would only surface mid-run, as a rep without samples
            unknown = sorted(set(self.sampling_sources()) - set(SOURCES))
            if unknown:
                raise SystemExit(
                    f"per_second_sampling names unknown source(s) {', '.join(unknown)}; "
                    f"sources: {', '.join(sorted(SOURCES))}"
                )
        self.recorded = load_recorded(getattr(args, "recorded", None) or [])
        self.plan = load_cell_plan(getattr(args, "cells_file", None))
        self.rtt_ms: Optional[float] = None
        self.manifest: Dict[str, Any] = {}
        # build label -> vpb_result.server_build(), read once per build from its server's INFO
        self.build_facts: Dict[str, Dict[str, Any]] = {}
        # binary -> (major, minor) from its --version, read once per binary
        self.versions: Dict[str, Tuple[int, int]] = {}
        self.run_files: set = set()

    # ---- helpers
    def conn(self) -> Conn:
        return Conn(self.target, self.port, password=self.password)

    def wdir(self, host: Host) -> str:
        return str(self.local_work) if host.local else self.work

    def cells(self) -> List[Dict[str, Any]]:
        groups = self.cfg.get("groups_to_run")
        ids = self.cfg.get("scenario_filter")
        out = []
        for g in self.cfg["test_groups"]:
            if groups and g["group"] not in groups:
                continue
            out += [c for c in g["scenarios"] if not ids or c["id"] in ids]
        if self.plan is not None:
            unknown = sorted(set(self.plan) - {c["id"] for c in out})
            if unknown:
                raise SystemExit(
                    f"--cells-file names cells the run does not have: {unknown}"
                )
            out = [c for c in out if c["id"] in self.plan]
        for c in out:
            if c["generator_hosts"] != len(self.gen_hosts):
                raise SystemExit(
                    f"cell {c['id']} wants {c['generator_hosts']} generator hosts, "
                    f"{len(self.gen_hosts)} given"
                )
        return out

    # ---- server control
    def stop_server(self):
        pid = f"{self.wdir(self.server)}/server-{self.port}.pid"
        self.server.run(
            f"if [ -f {pid} ]; then p=$(cat {pid}); kill $p 2>/dev/null; "
            f"for i in $(seq 50); do kill -0 $p 2>/dev/null || break; sleep 0.2; done; "
            f"kill -9 $p 2>/dev/null; rm -f {pid}; fi",
            timeout=30,
        )

    def version_args(self, binary: str) -> List[str]:
        since = self.cfg.get("server_args_since") or {}
        if not since:
            return []
        if binary not in self.versions:
            self.versions[binary] = server_version(
                self.server.check(f"{shlex.quote(binary)} --version", timeout=30)
            )
        return versioned_args(since, self.versions[binary])

    def start_server(self, binary: str, cell: Dict[str, Any]):
        w = self.wdir(self.server)
        bind = " ".join(dict.fromkeys([self.bind, "127.0.0.1"]))
        args = [
            binary, "-",  # "-": also read config from stdin (the password)
            "--port", str(self.port), "--bind", bind,
            "--daemonize", "yes", "--pidfile", f"{w}/server-{self.port}.pid",
            "--logfile", f"{w}/server-{self.port}.log", "--dir", w,
            "--save", "", "--appendonly", "no",
            "--io-threads", str(cell["io_threads"]),
        ]  # fmt: skip
        # start-only settings from the config, such as tcp-backlog (CONFIG SET cannot change it): with
        # Valkey's default backlog of 511, thousands of clients connecting at once overflow the accept
        # queue on a busy server, and the dropped connects retry for seconds past the window
        args += [str(a) for a in self.cfg.get("server_args", [])]
        # and the ones only some builds know, such as max-new-connections-per-cycle (8.0 and later): a build
        # gets them when its --version is at or past theirs, so 7.2 builds in a version matrix still start
        args += self.version_args(binary)
        if cell["cluster_mode"]:
            # announce the address clients use, or CLUSTER SLOTS gives them none
            args += ["--cluster-enabled", "yes", "--cluster-config-file", f"nodes-{self.port}.conf",
                     "--cluster-announce-ip", self.target]  # fmt: skip
        prefix = f"taskset -c {self.cpus_for(cell)} " if self.layout else ""
        self.server.check(
            f"mkdir -p {w} && rm -f {w}/nodes-{self.port}.conf && "
            + prefix
            + " ".join(shlex.quote(a) for a in args),
            timeout=30,
            stdin=f"requirepass {self.password}\n" if self.password else "",
        )
        deadline = time.time() + 30
        while True:
            try:
                c = self.conn()
                c.call("PING")
                break
            except (OSError, RuntimeError) as e:
                if time.time() > deadline:
                    raise RuntimeError(f"server did not answer PING within 30 s: {e}")
                time.sleep(0.2)
        try:
            if cell["cluster_mode"]:
                c.call("CLUSTER", "ADDSLOTSRANGE", 0, 16383)
                for _ in range(100):
                    if "cluster_state:ok" in c.call("CLUSTER", "INFO"):
                        break
                    time.sleep(0.1)
                else:
                    raise RuntimeError("cluster state did not become ok")
        finally:
            c.close()
        return self.pin_server(cell)

    def cpus_for(self, cell) -> str:
        """Every CPU the layout gives a server with this cell's io-threads."""
        L, n = self.layout, cell["io_threads"] - 1
        io = [f"{L['io']}-{L['io'] + n - 1}"] if n > 0 else []
        return ",".join([str(L["main"])] + io + [L["other"]])

    def pin_server(self, cell) -> Dict[str, Any]:
        """Pin main and each IO thread to its own CPU; report the threads found."""
        if not self.layout:
            return {}
        pid = f"{self.wdir(self.server)}/server-{self.port}.pid"
        main, io0, other = self.layout["main"], self.layout["io"], self.layout["other"]
        script = (
            f"p=$(cat {pid}); n=0; for t in /proc/$p/task/*; do id=${{t##*/}}; c=$(cat $t/comm); "
            f'case "$c" in io_thd_*) i=${{c#io_thd_}}; cpu=$(({io0} + i - 1)); n=$((n+1));; '
            f'*) if [ "$id" = "$p" ]; then cpu={main}; else cpu={other}; fi;; esac; '
            f"taskset -pc $cpu $id >/dev/null; done; echo $n"
        )
        found = int(self.server.check(script, timeout=30).strip() or 0)
        if found != cell["io_threads"] - 1:
            raise RuntimeError(
                f"found {found} IO threads, expected {cell['io_threads'] - 1}"
            )
        return {
            "main": main,
            "io_first": io0,
            "other": other,
            "io_threads_found": found,
        }

    # ---- preload
    def preload(self, cell: Dict[str, Any]):
        gen = generators.get(cell["generator"])
        spec = dict(cell["preload"], generator=gen.name)
        digest = hashlib.sha1(json.dumps(spec, sort_keys=True).encode()).hexdigest()[
            :12
        ]
        path = self.local_work / f"preload-{digest}.resp"
        if not path.exists():
            tmp = path.with_suffix(".tmp")
            write_preload(cell["preload"], gen, tmp)
            tmp.rename(path)
        env = dict(os.environ)
        if self.password:  # valkey-cli reads these; nothing on its argv
            env["VALKEYCLI_AUTH"] = env["REDISCLI_AUTH"] = self.password
        with open(path, "rb") as f:
            p = subprocess.run(
                [self.args.cli, "-h", self.target, "-p", str(self.port), "--pipe"],
                stdin=f,
                capture_output=True,
                timeout=900,
                env=env,
            )
        out = p.stdout.decode(errors="replace")
        if p.returncode or "errors: 0" not in out:
            raise RuntimeError(
                f"preload failed: {out[-300:]} {p.stderr.decode(errors='replace')[-300:]}"
            )
        c = self.conn()
        try:
            for k, v in (cell.get("server_config") or {}).items():
                c.call("CONFIG", "SET", k, v)
            keys = parse_info(c.call("INFO", "keyspace"))
        finally:
            c.close()
        return keys

    def memory(self, stage: str) -> Dict[str, Any]:
        """mem_<stage>_* (vpb_result.memory_reading) from the server's INFO memory; {} when it can't be read."""
        try:
            c = self.conn()
            try:
                info = parse_info(c.call("INFO", "memory"))
            finally:
                c.close()
            return vpb_result.memory_reading([info], stage)
        except (OSError, RuntimeError) as e:
            logging.warning(f"INFO memory ({stage}): {e}")
            return {}

    # ---- measurements
    def info(self, c: Optional[Conn] = None) -> Dict[str, str]:
        own = c is None
        c = c or self.conn()
        try:
            return parse_info(
                c.call("INFO", "server", "clients", "stats", "cpu", "commandstats")
            )
        finally:
            if own:
                c.close()

    def proc_stat(self, host: Host) -> Tuple[int, int]:
        rc, out, _ = host.run("cat /proc/stat", timeout=10)
        return cpu_times(out, self.gen_cpus) if rc == 0 else (0, 0)

    def measure_rtt(self) -> Dict[str, float]:
        """Median PING round trip from each generator host, in ms.

        The probe reads the password from its first stdin line, so it is
        never on a command line.
        """
        code = (
            "import socket,time,statistics,sys\n"
            "pw=sys.stdin.readline().strip()\n"
            f"s=socket.create_connection(({self.target!r},{self.port}),timeout=5)\n"
            "s.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)\nr=[]\n"
            "if pw:\n"
            "  s.sendall(('*2\\r\\n$4\\r\\nAUTH\\r\\n$%d\\r\\n%s\\r\\n'%(len(pw),pw)).encode()); s.recv(64)\n"
            "for _ in range(200):\n"
            "  a=time.perf_counter(); s.sendall(b'*1\\r\\n$4\\r\\nPING\\r\\n'); s.recv(64)\n"
            "  r.append((time.perf_counter()-a)*1000)\n"
            "print(round(statistics.median(r),4))\n"
        )
        out = {}
        for h in self.gen_hosts:
            script = f"{self.wdir(h)}/rtt_probe.py"
            h.check(
                f"mkdir -p {self.wdir(h)} && cat > {script}", timeout=30, stdin=code
            )
            line = (self.password or "") + "\n"
            out[h.target] = float(
                h.check(f"python3 {script}", timeout=60, stdin=line).strip()
            )
        return out

    def host_facts(self, host: Host) -> Dict[str, str]:
        script = (
            "t=$(curl -s -m 2 -X PUT http://169.254.169.254/latest/api/token "
            "-H 'X-aws-ec2-metadata-token-ttl-seconds: 60' 2>/dev/null); "
            'it=$(curl -s -m 2 -H "X-aws-ec2-metadata-token: $t" '
            "http://169.254.169.254/latest/meta-data/instance-type 2>/dev/null); "
            'echo "${it:-unknown}"; uname -r; nproc; uname -m'
        )
        rc, out, _ = host.run(script, timeout=20)
        lines = (out.splitlines() + ["unknown", "unknown", "0", "unknown"])[:4]
        return {
            "instance_type": lines[0] or "unknown",
            "kernel": lines[1],
            "cpus": lines[2],
            "arch": lines[3] or "unknown",
        }

    def server_facts(self, cell, label, sha, binary):
        """The build (once per label) and the CONFIG GET settings of the server just started, for
        its run file. The settings server_args_since gave this build are read too, so they are in its
        fingerprint."""
        keys = list((cell.get("server_config") or {}).keys())
        keys += [a[2:] for a in self.version_args(binary) if a.startswith("--")]
        c = self.conn()
        try:
            info = parse_info(c.call("INFO", "server", "memory"))
            conf = vpb_result.config_get(lambda *k: c.call("CONFIG", "GET", *k), keys)
        finally:
            c.close()
        if label not in self.build_facts:
            self.build_facts[label] = vpb_result.server_build(
                info, self.server.run, binary, sha
            )
        return self.build_facts[label], vpb_result.server_config(conf, keys)

    # ---- per-second sampling
    def sampling_on(self) -> bool:
        """Whether this run samples the server every second through each rep's measured window."""
        return self.sampling is True or isinstance(self.sampling, dict)

    def sampling_options(self) -> Dict[str, Any]:
        """The per_second_sampling object, empty when it is a bool."""
        return self.sampling if isinstance(self.sampling, dict) else {}

    def sampling_sources(self) -> Dict[str, Dict[str, Any]]:
        """Source name to its options, every default source when the run names none."""
        configured = self.sampling_options().get("sources")
        return {
            name: dict(options)
            for name, options in (
                configured or {name: {} for name in DEFAULT_SOURCES}
            ).items()
        }

    def measured_cpu_ranges(self) -> List[str]:
        """Every CPU range this run pins its server threads or its generators to."""
        ranges = [self.cpus_for(c) for c in self.cells()] if self.layout else []
        return [value for value in ranges + [self.args.generator_cpus] if value]

    def sampler_cpu_range(self) -> Optional[str]:
        """The CPU the sampler thread is pinned to, one for the whole run.

        The config's own ``per_second_sampling.cpu_range`` wins. Otherwise the
        sampler takes the highest CPU this host leaves free of every range the
        run pins its server threads and its generators to, so its INFO, LATENCY
        HISTOGRAM and /proc reads stay off a measured CPU; this is the rule
        ``valkey_benchmark.ClientRunner._sampler_cpu_range`` follows. A run that
        pins neither side, and one whose ranges cover every CPU this host has,
        leave the thread unpinned. The ranges of a host this runner is not on
        are counted too, which only narrows the choice.
        """
        explicit = self.sampling_options().get("cpu_range")
        if explicit:
            return explicit
        taken: set = set()
        for value in self.measured_cpu_ranges():
            taken.update(cpu_list(value) or [])
        if not taken:
            return None
        getaffinity = getattr(os, "sched_getaffinity", None)
        host = getaffinity(0) if getaffinity else set(range(os.cpu_count() or 0))
        free = sorted(set(host) - taken)
        return str(free[-1]) if free else None

    def sampling_record(self) -> Optional[Dict[str, Any]]:
        """What the run files say about the sampling: the sources it read and the CPU its thread
        took. None when the run is not sampled, so its reps carry no series either."""
        if not self.sampling_on() or MetricsSampler is None:
            return None
        return {
            "sources": sorted(self.sampling_sources()),
            "cpu": self.sampler_cpu_range(),
        }

    def start_sampler(self, cell, label, sha, rep, slot):
        """A sampler of this rep's measured window, started, or None when the run is not sampled.

        Its rows carry the rep's identity under benchmark.py's own field names, so a reader can give
        the rep of the run file its series. Sampling is observability: a failure is logged, never
        raised, and the rep stands without it.
        """
        if not self.sampling_on() or MetricsSampler is None:
            return None
        try:
            sampler = MetricsSampler(
                host=self.target,
                port=self.port,
                password=self.password,
                context={
                    "commit": sha,
                    "build": label,
                    "scenario": cell["id"],
                    "group": cell["group"],
                    "run": rep + 1,
                    "kind": getattr(self.args, "kind", "other"),
                    "order_slot": slot,
                    "order_rep": rep,
                },
                sources=self.sampling_sources(),
                cpu_range=self.sampler_cpu_range(),
                # this runner started the server itself, so the host sources
                # (process_cpu, disk) describe it only when it started it here
                server_local=self.server.local,
            )
            sampler.start()
            return sampler
        except Exception as e:  # noqa: BLE001 - sampling never fails a rep
            logging.warning(
                f"Per-second sampling disabled for {cell['id']} {label} r{rep + 1}: {e}"
            )
            return None

    def stop_sampler(self, sampler, cell, label: str) -> None:
        """Stop a sampler and append its rows to this build's readings of this cell.

        One file per build and cell, under a directory named by the cell, which is the layout
        ``scripts/convert_series.py`` reads: it gives a run file's reps their series from the file
        whose rows' commit is the run's build and whose directory names one of the run's cells. A
        cell's reps of one build append to one file, in the order they ran.
        """
        if sampler is None:
            return
        try:
            sampler.stop()
            append_jsonl(
                self.out
                / TIMESERIES_DIRNAME
                / label
                / cell["id"]
                / TIMESERIES_FILENAME,
                sampler.rows,
            )
        except Exception as e:  # noqa: BLE001 - the rep stands without its samples
            logging.warning(f"Failed to finalize per-second samples: {e}")

    # ---- one rep
    def run_rep(self, cell, label, sha, binary, rep, slot) -> Dict[str, Any]:
        gen = generators.get(cell["generator"])
        row: Dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "commit": sha,
            "build": label,
            "run": rep + 1,
            "test_name": self.cfg.get("test_name"),
            "group": cell["group"],
            "group_description": cell["description"],
            "scenario_id": cell["id"],
            "template": cell["template"],
            "generator": cell["generator"],
            "point": cell["point"],
            "window_order_slot": slot,
            "kind": getattr(self.args, "kind", "other"),
            "window_rtt_ms": self.rtt_ms,
        }
        self.stop_server()
        try:
            row["window_pinning"] = self.start_server(binary, cell)
            row["window_keyspace"] = self.preload(cell)
            # before any generator starts, so the reading is outside the window
            row.update(self.memory("load"))
            try:
                row["window_server_build"], row["window_server_config"] = (
                    self.server_facts(cell, label, sha, binary)
                )
            except (OSError, RuntimeError) as e:
                logging.warning(f"server facts for the run file: {e}")
            per_host = cell["connections"] // len(self.gen_hosts)
            threads = cell["client_threads"]
            results: Dict[str, Dict[str, Any]] = {}

            def drive(i: int, host: Host):
                run_id = f"{cell['id']}-{label}-r{rep}-g{i}"
                outfile = gen.output_file(run_id)
                outpath = f"{self.wdir(host)}/{outfile}" if outfile else None
                binary_gen = (
                    self.args.memtier
                    if gen.name == "memtier"
                    else self.args.valkey_benchmark
                )
                argv = gen.argv(
                    cell, binary=binary_gen, host=self.target, port=self.port,
                    connections=per_host, threads=threads, duration=cell["duration"],
                    cpus=self.args.generator_cpus, output=outpath,
                    password=self.password,
                )  # fmt: skip
                # timeout: the generator ends by itself even if this runner dies
                cmd = (
                    f"ulimit -n 65536 2>/dev/null; timeout {cell['duration'] + 60} "
                    + " ".join(shlex.quote(a) for a in argv)
                )
                rc, out, err = host.run(cmd, timeout=cell["duration"] + 120)
                output = None
                if outpath:
                    _, output, _ = host.run(
                        f"cat {outpath}; rm -f {outpath}", timeout=30
                    )
                res = gen.parse(out, output)
                if rc or res.get("error"):
                    tail = (err.strip() or out.strip())[-300:]
                    res["error"] = f"{res.get('error') or 'failed'} (exit {rc}: {tail})"
                results[host.target] = res

            threads_ = [
                threading.Thread(target=drive, args=(i, h))
                for i, h in enumerate(self.gen_hosts)
            ]
            # the window readings use one connection opened before the load: at io-threads 1 with
            # thousands of clients a new connection waits behind them in the accept queue
            ic = self.conn()
            t0 = time.time()
            for t in threads_:
                t.start()
            w0, w1 = cell["window"]
            time.sleep(max(0.0, t0 + w0 - time.time()))
            # the measured window, and the only phase sampled: the sampler starts before the
            # window's first reading and stops after its last
            sampler = self.start_sampler(cell, label, sha, rep, slot)
            info0, cpu0 = self.info(ic), {
                h.target: self.proc_stat(h) for h in self.gen_hosts
            }
            time.sleep(max(0.0, t0 + w1 - time.time()))
            info1, cpu1 = self.info(ic), {
                h.target: self.proc_stat(h) for h in self.gen_hosts
            }
            self.stop_sampler(sampler, cell, label)
            for t in threads_:
                t.join()
            ic.close()
            # after the window and the generators are done, so the window's ops/s does not see this INFO
            memory_run = self.memory("run")
            through = window_throughput(info0, info1)
            connected = int(info1.get("connected_clients", 0)) - 1  # minus this reading
            busy = {h: busy_pct(cpu0[h], cpu1[h]) for h in cpu0}
            reasons = gate_reasons(
                self.gates, cell["connections"], connected, busy, results,
                through["server_ops_s"] * through["seconds"], through["errors"],
            )  # fmt: skip
            ok = [r for r in results.values() if not r.get("error")]
            p50s = [r["p50_ms"] for r in ok if r.get("p50_ms") is not None]

            def worst(k):
                vals = [r[k] for r in ok if r.get(k) is not None]
                return max(vals) if vals else None

            row.update(
                {
                    "server_ops_s": through["server_ops_s"],
                    "generator_ops_s": round(sum(r.get("ops_s") or 0 for r in ok), 2),
                    "p50_ms": round(statistics.mean(p50s), 4) if p50s else None,
                    "p99_ms": worst("p99_ms"),
                    "p999_ms": worst("p999_ms"),
                    "max_ms": worst("max_ms"),
                    "window_ops_by_command": through["by_command"],
                    "window_seconds": through["seconds"],
                    "server_cpu_s_per_s": through["server_cpu_s_per_s"],
                    "server_cpu_us_per_op": through["server_cpu_us_per_op"],
                    "window_error_replies": through["errors"],
                    "window_connected_clients": connected,
                    "window_planned_connections": cell["connections"],
                    "window_client_busy_pct": max(
                        (b for b in busy.values() if b is not None), default=None
                    ),
                    # a generator failure is a harness error, rerun on resume
                    "status": (
                        "error"
                        if any(r.get("error") for r in results.values())
                        else ("invalid" if reasons else "ok")
                    ),
                    "error": "; ".join(reasons) if reasons else None,
                }
            )
            row.update(memory_run)
            if rtt_bound(self.gates, self.rtt_ms, row["p50_ms"]):
                row["window_flags"] = ["rtt_bound"]
        except Exception as e:  # noqa: BLE001 - a failed rep is recorded, not fatal
            row.update(
                {
                    "status": "error",
                    "error": f"{type(e).__name__}: {e}"[:1000],
                    "server_ops_s": None,
                }
            )
        finally:
            self.stop_server()
        return row

    # ---- the run
    def save(self):
        tmp = self.rows_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.rows, indent=1) + "\n")
        tmp.rename(self.rows_path)
        try:
            self.write_records()
        except (
            Exception
        ):  # noqa: BLE001 - metrics.json is written; the records are extra
            logging.exception("Could not write the run files")

    def write_records(self):
        """The run files in vpb-runs/ beside metrics.json, rewritten from every row so far; a file this
        runner wrote earlier that no run produces now (a fingerprint that changed) is removed.
        """
        cells = self.cells()
        docs = vpb_result.matrix_runs(
            self.cfg,
            cells,
            self.rows,
            self.manifest,
            data_set=getattr(self.args, "data_set", None) or "community",
            repository=getattr(self.args, "repository", None),
            ref=getattr(self.args, "ref", None),
            server_cpus={
                c["id"]: (
                    self.cpus_for(c)
                    if self.layout
                    else (self.manifest.get("vpb_hosts") or {}).get("server_cpus")
                )
                for c in cells
            },
            client_cpus=self.args.generator_cpus
            or ", ".join(
                (self.manifest.get("vpb_hosts") or {}).get("generator_cpus") or []
            )
            or None,
            network=vpb_result.network_path(
                self.same_host(),
                vpb_result.loopback(self.target),
                any(c["point"].get("tls") for c in cells),
            ),
            sampling=self.sampling_record(),
            # the shards of one driver session are told its id; without one this invocation takes its own
            session_id_=getattr(self.args, "session_id", None),
        )
        paths = {vpb_result.write_run(self.out, d, merge=False) for d in docs}
        for stale in self.run_files - paths:
            stale.unlink(missing_ok=True)
        self.run_files = paths

    def done(self, cell_id, label, rep) -> bool:
        if any(
            r["scenario_id"] == cell_id and r["build"] == label and r["run"] == rep + 1
            and r.get("status") in ("ok", "invalid")
            for r in self.rows
        ):  # fmt: skip
            return True
        sha = next((s for l, s, _ in self.builds if l == label), None)
        return (cell_id, label, sha, rep + 1) in self.recorded

    def planned(self, cell_id, label, rep) -> bool:
        """False when --cells-file leaves this build or rep out of the cell."""
        p = (self.plan or {}).get(cell_id)
        if not p:
            return True
        if p.get("builds") and label not in p["builds"]:
            return False
        return p.get("reps") is None or rep < p["reps"]

    def write_progress(self, done, total, current=None, state="running"):
        doc = {"state": state, "done": done, "total": total, "current": current,
               "updated": datetime.now(timezone.utc).isoformat()}  # fmt: skip
        tmp = self.out / "progress.tmp"
        tmp.write_text(json.dumps(doc) + "\n")
        tmp.rename(self.out / "progress.json")

    def log(self, msg: str):
        logging.info(msg)
        with open(self.out / "runner.log", "a") as f:
            f.write(time.strftime("%H:%M:%S ") + msg + "\n")

    def preflight(self, cells):
        shapes = self.run_settings.get("instance_shapes") or {}
        facts = {"server": self.host_facts(self.server)}
        facts.update(
            {f"generator:{h.target}": self.host_facts(h) for h in self.gen_hosts}
        )
        for role, fact in facts.items():
            want = shapes.get(role.split(":")[0])
            if want and fact["instance_type"] != want:
                raise SystemExit(
                    f"{role} is {fact['instance_type']}, the set expects {want}"
                )
        sums = {}
        for label, sha, binary in self.builds:
            sums[label] = self.server.check(f"sha256sum {shlex.quote(binary)}").split()[
                0
            ]
        _, mt, _ = self.gen_hosts[0].run(
            f"{shlex.quote(self.args.memtier)} --version 2>&1 | head -1"
        )
        _, vb, _ = self.gen_hosts[0].run(
            f"{shlex.quote(self.args.valkey_benchmark)} --version 2>&1 | head -1"
        )
        vpb_hosts = self.vpb_hosts()
        self.start_server(self.builds[0][2], cells[0])
        try:
            rtts = self.measure_rtt()
        finally:
            self.stop_server()
        self.rtt_ms = max(rtts.values())
        self.manifest = {
            "started": datetime.now(timezone.utc).isoformat(),
            "scenario": self.cfg["scenario_model"]["scenario"],
            "set": self.run_settings.get("set"),
            "reps": self.reps,
            "builds": [
                {"label": l, "sha": s, "binary_sha256": sums[l]}
                for l, s, _ in self.builds
            ],
            "hosts": facts,
            "rtt_ms": rtts,
            "memtier": mt.strip(),
            "valkey_benchmark": vb.strip(),
            "vpb_hosts": vpb_hosts,
            "server_layout": self.args.server_layout,
            "generator_cpus": self.args.generator_cpus,
            "gates": self.gates,
            "verdict_rules": self.rules,
            "cells": len(cells),
            "kind": self.args.kind,
            "order": getattr(self.args, "order", "rotate"),
            "aba_rounds": (
                self.args.aba_rounds
                if getattr(self.args, "order", "rotate") == "aba"
                else None
            ),
        }
        (self.out / "manifest.json").write_text(
            json.dumps(self.manifest, indent=1) + "\n"
        )
        gate = self.gates.get("rtt_gate_ms")
        if gate is not None and self.rtt_ms > gate:
            raise SystemExit(
                f"median PING round trip {self.rtt_ms} ms exceeds rtt_gate_ms {gate}"
            )
        self.log(
            f"preflight ok: {facts['server']['instance_type']} server, rtt {rtts}, builds {sums}"
        )

    def same_host(self) -> bool:
        return self.server.local and all(h.local for h in self.gen_hosts)

    def vpb_hosts(self) -> Dict[str, Any]:
        """Every host's facts for the run files (vpb_result.HOST_SCRIPT, over ssh for remote hosts)."""
        server, server_cpus = vpb_result.collect_host(
            self.server.run, peer=self.target if self.same_host() else None
        )
        gens = [
            vpb_result.collect_host(h.run, peer=self.target) for h in self.gen_hosts
        ]
        return {
            "server": server,
            "server_cpus": server_cpus,
            "generators": [g[0] for g in gens],
            "generator_cpus": [g[1] for g in gens if g[1]],
        }

    def sequence(self, ci: int):
        """[(slot, (label, sha, binary), rep)] for cell number ci, in run order."""
        return build_order(
            self.builds,
            ci,
            getattr(self.args, "order", "rotate"),
            self.reps,
            getattr(self.args, "aba_rounds", 3),
        )

    def run(self) -> Dict[str, Any]:
        cells = self.cells()
        (self.out / "cells.json").write_text(json.dumps(cells, indent=1) + "\n")
        self.preflight(cells)
        seqs = [
            [x for x in self.sequence(ci) if self.planned(cell["id"], x[1][0], x[2])]
            for ci, cell in enumerate(cells)
        ]
        total = sum(len(q) for q in seqs)
        self.log(
            f"{len(cells)} cells x {len(self.builds)} builds, order "
            f"{getattr(self.args, 'order', 'rotate')}: {total} reps planned"
        )
        n = done = 0
        self.write_progress(done, total)
        for cell, seq in zip(cells, seqs):
            for slot, (label, sha, binary), rep in seq:
                n += 1
                if self.done(cell["id"], label, rep):
                    done += 1
                    continue
                if (self.out / "STOP").exists():
                    self.log("STOP file found, stopping")
                    self.write_progress(done, total, state="stopped")
                    return self.summarize(cells)
                self.write_progress(
                    done, total, {"cell": cell["id"], "build": label, "run": rep + 1}
                )
                row = self.run_rep(cell, label, sha, binary, rep, slot)
                self.rows = [
                    r for r in self.rows
                    if not (r["scenario_id"] == cell["id"] and r["build"] == label and r["run"] == rep + 1)
                ] + [row]  # fmt: skip
                self.save()
                done += 1
                ops = row.get("server_ops_s")
                self.log(
                    f"[{n}/{total}] {cell['id']} {label} r{rep + 1}: "
                    f"{(ops or 0) / 1e3:.1f}k ops/s p99 {row.get('p99_ms')} ms "
                    f"busy {row.get('window_client_busy_pct')}% {row['status']} {row.get('error') or ''}"
                )
        summary = self.summarize(cells)
        self.write_progress(done, total, state="done")
        self.log("ALL_DONE")
        return summary

    def summarize(self, cells) -> Dict[str, Any]:
        labels = [b[0] for b in self.builds]
        out = {"builds": labels, "cells": []}
        for cell in cells:
            entry = {
                "id": cell["id"],
                "template": cell["template"],
                "point": cell["point"],
                "builds": {},
            }
            reasons = {}
            for label in labels:
                rows = [
                    r
                    for r in self.rows
                    if r["scenario_id"] == cell["id"] and r["build"] == label
                ]
                valid = [r["server_ops_s"] for r in rows if r.get("status") == "ok"]
                reasons[label] = [
                    r.get("error") or "" for r in rows if r.get("status") != "ok"
                ]
                entry["builds"][label] = {
                    "reps": len(rows),
                    "valid": len(valid),
                    "median_ops_s": statistics.median(valid) if valid else None,
                    "cv_pct": round(_cv(valid), 2) if valid else None,
                    "range": [min(valid), max(valid)] if valid else None,
                }
            if len(labels) >= 2:
                b, c = labels[0], labels[1]
                ops = lambda l: [r["server_ops_s"] for r in self.rows  # noqa: E731
                                 if r["scenario_id"] == cell["id"] and r["build"] == l and r.get("status") == "ok"]  # fmt: skip
                entry["compare"] = verdict(
                    b, c, ops(b), ops(c), self.rules, reasons[b], reasons[c]
                )
            out["cells"].append(entry)
        (self.out / "summary.json").write_text(json.dumps(out, indent=1) + "\n")
        return out


def build_order(builds: List[Any], ci: int, order: str, reps: int, aba_rounds: int):
    """[(slot, build, rep)] for cell (or unit) number ci, in run order; rep counts from 0 per build.

    rotate: every build once per rep, rep k starting with build k mod n. aba: the first build is the
    anchor A, the others B1..BK: A [B1..BK] A ... with aba_rounds groups of B, so every B run sits
    between two A runs; with more than one B group odd cells start with the B group, with one
    (certification) every cell is A B A; B1..BK rotate by one each group.
    benchmark.py orders scenario configs' test groups with it too."""
    if order != "aba":
        out = []
        for rep in range(reps):
            k = rep % len(builds)
            rotated = builds[k:] + builds[:k]
            out += [(slot, b, rep) for slot, b in enumerate(rotated)]
        return out
    a, bs = builds[0], builds[1:]
    if not bs:
        raise SystemExit("--order aba needs an anchor --build and at least one more")
    units, g = [], 0
    # certification (one B group) always starts with A, so every cell has two A runs: A B A
    start_b = ci % 2 == 1 and aba_rounds > 1
    for i in range(2 * aba_rounds + 1):
        if (i % 2 == 0) != start_b:
            units.append([a])
        else:
            k = g % len(bs)
            units.append(bs[k:] + bs[:k])
            g += 1
    count, out = {}, []
    for unit in units:
        for b in unit:
            rep = count.get(b[0], 0)
            count[b[0]] = rep + 1
            out.append((len(out), b, rep))
    return out


def load_recorded(paths: List[str]) -> set:
    """(cell, build label, commit, rep) of every ok or invalid rep in these metrics.json files."""
    out = set()
    for p in paths:
        for r in json.loads(Path(p).read_text()):
            if r.get("status") in ("ok", "invalid"):
                out.add((r["scenario_id"], r["build"], r.get("commit"), r["run"]))
    return out


def load_cell_plan(path: Optional[str]) -> Optional[Dict[str, Dict[str, Any]]]:
    """{cell id: {"builds": [...] or None, "reps": n or None}} from --cells-file, or None."""
    if not path:
        return None
    plan = {}
    for e in json.loads(Path(path).read_text()):
        e = {"id": e} if isinstance(e, str) else e
        plan[e["id"]] = {"builds": e.get("builds"), "reps": e.get("reps")}
    return plan


def parse_build(text: str) -> Tuple[str, str, str]:
    label, _, rest = text.partition("=")
    sha, _, path = rest.partition(":")
    if not (label and sha and path):
        raise SystemExit(f"--build {text!r}: expected label=sha:path")
    return label, sha, path


def parse_layout(text: Optional[str]) -> Optional[Dict[str, Any]]:
    """ "main=1;io=2;other=67-79": main on CPU 1, IO thread i on CPU 2+i-1,
    every other server thread on 67-79."""
    if not text:
        return None
    parts = dict(p.split("=", 1) for p in text.split(";") if p)
    return {"main": int(parts["main"]), "io": int(parts["io"]), "other": parts["other"]}


def load(
    scenario: str,
    spec: str,
    overrides: Optional[Dict[str, Any]] = None,
    cells: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """The run config of a window scenario's --config value: every config point compiled into a cell, one test
    group per cell in the order given, the run-level fields every config shares, and the set's run settings.

    overrides is merged into every config point first (objects key by key, null deletes); cells keeps those ids.
    """
    from scenarios import lib

    if lib.engine(scenario) != "window":
        raise SystemExit(
            f"{scenario} runs with scenario.py or benchmark.py, not matrix_runner.py"
        )
    mod = lib.runner(scenario)
    names, one_set = lib.config_list(scenario, spec)
    run_level, groups = None, []
    for name in names:
        base = lib.load(scenario, name)
        if overrides:
            base = lib.deep_merge(base, overrides)
            mod.check(base, f"{scenario}/{name}")
        for point in lib.expand(base):
            rl = mod.run_settings(point)
            if run_level is None:
                run_level = rl
            elif rl != run_level:
                raise SystemExit(
                    f"{scenario}/{name}: its run settings differ from {names[0]}'s; one run has one of each"
                )
            for cell in mod.vpb_cells(point):
                cell["group"] = len(groups) + 1
                groups.append(
                    {
                        "group": cell["group"],
                        "description": cell["description"],
                        "scenarios": [cell],
                    }
                )
    run = {"reps": 3, "set": None}
    if one_set:
        run.update(
            {
                k: v
                for k, v in one_set.items()
                if k not in ("configs", "description", "name")
            }
        )
        run["set"] = one_set["name"]
    cfg = dict(run_level or {})
    cfg.update(
        {
            "scenario_model": {
                "scenario": scenario,
                "configs": names,
                "set": run["set"],
                "overrides": overrides or None,
            },
            "test_groups": groups,
            "matrix_run": run,
        }
    )
    if cells:
        known = {c["id"] for g in groups for c in g["scenarios"]}
        unknown = sorted(set(cells) - known)
        if unknown:
            raise SystemExit(
                f"--cells names no cell of --config {spec}: {', '.join(unknown)}"
            )
        cfg["scenario_filter"] = set(cells)
    return cfg


def add_order_arguments(p) -> None:
    """--build, --order, --aba-rounds and --kind: the builds and the order they run in."""
    p.add_argument(
        "--build",
        action="append",
        default=[],
        help="label=sha:path to valkey-server on the server host; the first is the baseline "
        "(benchmark.py: the build's tree is the binary's ../..; a binary with no checkout names its "
        f"repository and branch in a {vpb_result.BUILD_INFO_FILE} beside it)",
    )
    p.add_argument(
        "--order",
        choices=("rotate", "aba"),
        default="rotate",
        help="rotate: every build once per rep, start rotated; aba: first build is the anchor",
    )
    p.add_argument(
        "--aba-rounds",
        type=int,
        default=3,
        help="B groups per cell with --order aba (3 for a screen, 1 for certification)",
    )
    p.add_argument(
        "--kind",
        choices=("screen", "certify", "recheck", "other"),
        default="other",
        help="what the run is for, recorded in manifest.json and on every metrics row",
    )


def add_arguments(p: argparse.ArgumentParser) -> None:
    add_order_arguments(p)
    p.add_argument(
        "--server-host", default="local", help="ssh target of the server host, or local"
    )
    p.add_argument(
        "--server-bind",
        default=None,
        help="address the server binds besides loopback (its private IP)",
    )
    p.add_argument(
        "--generator-hosts",
        default="local",
        help="comma-separated ssh targets, or local",
    )
    p.add_argument(
        "--server-layout",
        default=None,
        help="main=<cpu>;io=<first io cpu>;other=<cpu list>",
    )
    p.add_argument(
        "--generator-cpus",
        default=None,
        help="CPU list for the generator on each generator host",
    )
    p.add_argument("--memtier", default="memtier_benchmark")
    p.add_argument("--valkey-benchmark", default="valkey-benchmark")
    p.add_argument(
        "--cli", default="valkey-cli", help="valkey-cli on this host, for the preload"
    )
    p.add_argument(
        "--work-dir",
        default="/tmp/vpb-matrix",
        help="scratch directory on remote hosts",
    )
    p.add_argument(
        "--run-name",
        default=None,
        help="results subdirectory; defaults to the set's name, else the scenario's",
    )
    p.add_argument("--reps", type=int, default=None, help="override the set's reps")
    p.add_argument(
        "--cells-file",
        default=None,
        help='JSON list of cell ids, or of {"id", "builds", "reps"}: run only these',
    )
    p.add_argument(
        "--recorded",
        action="append",
        default=[],
        help="metrics.json whose reps count as recorded (same cell, build, commit, rep)",
    )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--scenario", default="command-throughput")
    p.add_argument(
        "--config",
        required=True,
        help="comma-separated configs of the scenario (one cell each), or @<set>",
    )
    p.add_argument("--cells", default=None, help="comma-separated cell ids to keep")
    p.add_argument("--overrides", default="{}", help="JSON merged into every config")
    p.add_argument("--target-ip", default="127.0.0.1")
    p.add_argument("--results-dir", default="results")
    p.add_argument(
        "--repository",
        default=None,
        help="owner/name the builds come from, for the run files, used only when neither a build's checkout "
        f"on the server host (its origin remote) nor a {vpb_result.BUILD_INFO_FILE} beside its binary can "
        "say; a run file whose build has no repository or branch is not written",
    )
    vpb_result.add_arguments(p, benchmark=False)
    add_arguments(p)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    cells = (
        [c.strip() for c in args.cells.split(",") if c.strip()] if args.cells else None
    )
    cfg = load(args.scenario, args.config, json.loads(args.overrides), cells)
    Runner(cfg, args).run()


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    main()
