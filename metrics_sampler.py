"""Per-second metrics sampler for Valkey benchmarks.

Records one row per tick of a benchmark's measured phase: the run identity,
`sample_time`, `elapsed_sec` (the x-axis, so several commits overlay on one
chart) and one key per source holding that source's raw reading. A source that
fails a tick is absent from that row. Sampling runs on a background daemon
thread and never raises into the caller. Sources that read /proc or /sys are
dropped when the server does not run on this machine, and on platforms without
/proc and /sys.
"""

import ipaddress
import json
import logging
import math
import os
import socket
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import valkey

from dashboards.explorer.cells import SERIES_IDS
from samplers import DEFAULT_SOURCES, SOURCES, SamplerContext, SampleSource
from utils.cpu_utils import parse_core_range

TICK_FIELDS = ("sample_time", "elapsed_sec")

# Bounds every server read, so a tick can never hang and stop() can join. INFO waits its turn behind every
# client, so under 50 clients of a slow command (SUNIONSTORE on two 100k-member sets takes about 35 ms) its
# reply can take a few seconds; a shorter bound loses every reading of the window.
SOCKET_TIMEOUT_SEC = 10


def create_client(
    host: str,
    port: int,
    tls_kwargs: Dict[str, Any],
    password: Optional[str] = None,
) -> valkey.Valkey:
    """Return a client whose INFO replies are the raw text the server sent."""
    kwargs = dict(tls_kwargs)
    if password:
        kwargs["password"] = password
    client = valkey.Valkey(
        host=host,
        port=port,
        decode_responses=True,
        socket_timeout=SOCKET_TIMEOUT_SEC,
        socket_connect_timeout=SOCKET_TIMEOUT_SEC,
        **kwargs,
    )
    client.set_response_callback("INFO", lambda response, **options: response)
    return client


def append_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
    """Append rows to path as JSON Lines, one compact object per line."""
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")


# Commands the sampler sends itself; they are left out of server_ops_s.
SAMPLER_COMMANDS = ("info", "latency|histogram")


def _command_calls(info: Dict[str, str]) -> Dict[str, int]:
    """Return calls per command from the cmdstat_* fields of an INFO reading."""
    calls = {}
    for key, value in info.items():
        if not key.startswith("cmdstat_"):
            continue
        for part in value.split(","):
            name, _, number = part.partition("=")
            if name == "calls":
                calls[key[len("cmdstat_") :]] = int(number)
    return calls


def summarize_window(rows: List[Dict[str, Any]], window: List[int]) -> Dict[str, Any]:
    """Derive server-side throughput over ``[start, end]`` from sampled rows.

    Uses the ``valkey_info`` readings taken at ``elapsed_sec`` start and end:
    the change in each command's ``cmdstat_<cmd>`` calls divided by the change
    in ``server_time_usec``, both read from the same INFO reply. The sampler's
    own commands are excluded. ``window_complete`` is false when either edge
    reading is missing or no tick came after the end, which means the client
    stopped inside the window. Returns ``{}`` when no edge reading exists.

    A slow command can delay a tick's INFO past its slot, so an edge reading
    may be missing. The window then uses the first and last readings inside
    it (``window_used_sec``), still divided by the server time between those
    two replies, when they span at least 60% of the window and a later
    reading shows the commands still running, so the client had not stopped.
    """
    start, end = window
    readings = {
        row["elapsed_sec"]: row["valkey_info"]
        for row in rows
        if isinstance(row.get("valkey_info"), dict)
    }
    last_tick = max((row["elapsed_sec"] for row in rows), default=-1)
    used = None
    if start not in readings or end not in readings:
        inside = sorted(t for t in readings if start <= t <= end)
        later = sorted(t for t in readings if t > end)
        if len(inside) < 2 or not later:
            return {"window_sec": [start, end], "window_complete": False}
        a, b = inside[0], inside[-1]
        span = (
            int(readings[b]["server_time_usec"]) - int(readings[a]["server_time_usec"])
        ) / 1e6
        total = lambda t: sum(
            n
            for c, n in _command_calls(readings[t]).items()
            if c not in SAMPLER_COMMANDS
        )
        if span < 0.6 * (end - start) or total(later[0]) <= total(b):
            return {"window_sec": [start, end], "window_complete": False}
        used = [a, b]
        start, end, last_tick = a, b, later[0]
    first, second = readings[start], readings[end]
    seconds = (int(second["server_time_usec"]) - int(first["server_time_usec"])) / 1e6
    if seconds <= 0:
        return {"window_sec": [start, end], "window_complete": False}
    before, after = _command_calls(first), _command_calls(second)
    by_command = {
        cmd: round((calls - before.get(cmd, 0)) / seconds, 2)
        for cmd, calls in sorted(after.items())
        if cmd not in SAMPLER_COMMANDS and calls > before.get(cmd, 0)
    }
    errors = int(second.get("total_error_replies", 0)) - int(
        first.get("total_error_replies", 0)
    )
    return {
        "server_ops_s": round(sum(by_command.values()), 2),
        "server_ops_s_by_command": by_command,
        "window_sec": list(window),
        "window_complete": last_tick > end,
        "window_error_replies": errors,
        **({"window_used_sec": used} if used else {}),
    }


# INFO fields a series takes as they are; a build that does not report one has no such series
SERIES_INFO = {
    "used_memory": "used_memory",
    "used_memory_rss": "used_memory_rss",
    # bytes of values an external storage engine holds, its garbage not counted
    "storage_bytes": "storage_engine_allocated_db_size_bytes",
}
# items an external storage engine holds: the keys whose value is not in memory
STORAGE_ITEMS = "storage_engine_total_num_items"


def _keys(info: Dict[str, Any]) -> int:
    """Keys over every db<n> line of an INFO keyspace reading."""
    n = 0
    for k, v in info.items():
        if k.startswith("db") and k[2:].isdigit():
            for part in str(v).split(","):
                name, _, number = part.partition("=")
                if name == "keys":
                    n += int(number)
    return n


def _histogram(row: Dict[str, Any]) -> Dict[int, int]:
    """Calls at or under each bucket (µs) over the commands in a LATENCY HISTOGRAM reading, the sampler's left out."""
    cmds = [
        {int(b): int(n) for b, n in h.get("histogram_usec", {}).items()}
        for cmd, h in (row.get("latency_histogram") or {}).items()
        if cmd not in SAMPLER_COMMANDS and isinstance(h, dict)
    ]
    # a bucket a command does not list holds what its next lower bucket does
    at = lambda h, b: max((n for c, n in h.items() if c <= b), default=0)
    return {
        b: sum(at(h, b) for h in cmds) for b in sorted({b for h in cmds for b in h})
    }


def _percentiles(before: Dict[int, int], after: Dict[int, int], qs) -> List[Any]:
    """The qs quantiles of the calls between two cumulative histograms, in µs, interpolated inside the
    power-of-2 bucket the quantile falls in; None when no call came in between."""
    buckets = sorted(set(before) | set(after))
    at = lambda h, b: max((n for c, n in h.items() if c <= b), default=0)
    delta = [(b, at(after, b) - at(before, b)) for b in buckets]
    total = delta[-1][1] if delta else 0
    if total <= 0:
        return [None for _ in qs]
    out = []
    for q in qs:
        want, lo, below = q * total, 0, 0
        for b, n in delta:
            if n >= want:
                frac = (want - below) / (n - below) if n > below else 1
                out.append(float(f"{lo + frac * (b - lo):.3g}"))
                break
            lo, below = b, n
    return out


# USER_HZ: /proc counts CPU and thread time in it, and Linux reports it as 100 whatever its own tick rate.
CLOCK_TICKS_PER_SEC = 100
# the storage engine's IO threads name themselves this; a thread of any other name is not one of them
ASIO_THREAD_PREFIX = "fc_io"


def _interval_sec(
    info: Dict[str, Any], pinfo: Optional[Dict[str, Any]]
) -> Optional[float]:
    """The seconds between two INFO readings by the server's own clock; None without an earlier reading or a
    clock that reads."""
    if pinfo is None:
        return None
    try:
        secs = (int(info["server_time_usec"]) - int(pinfo["server_time_usec"])) / 1e6
    except (KeyError, ValueError):
        return None
    return secs if secs > 0 else None


def _number(value: Any) -> Optional[float]:
    """An INFO reading as a number, an int when the server reported no decimals; None when it is absent or is
    not a number."""
    if value is None or value == "":
        return None
    try:
        return float(value) if "." in str(value) else int(value)
    except ValueError:
        return None


def _rate(
    info: Dict[str, Any],
    pinfo: Optional[Dict[str, Any]],
    field: str,
    secs: Optional[float],
) -> Optional[float]:
    """A cumulative INFO counter per second between two readings; None when either reading, or the interval, is
    missing, and across a counter that fell (a stats reset)."""
    now, before = _number(info.get(field)), _number((pinfo or {}).get(field))
    if secs is None or now is None or before is None or now < before:
        return None
    return round((now - before) / secs, 2)


def _throughput_series(
    vals: Dict[str, List[Any]], row: Dict[str, Any], prev: Optional[Dict[str, Any]]
) -> None:
    """Append one tick of the Throughput section: the commands the server processed and its keyspace hits and
    misses, each per second over this reading and the one before."""
    info, pinfo = row["valkey_info"], (prev or {}).get("valkey_info")
    secs = _interval_sec(info, pinfo)
    for key, field in (
        ("total_commands_s", "total_commands_processed"),
        ("keyspace_hits_s", "keyspace_hits"),
        ("keyspace_misses_s", "keyspace_misses"),
    ):
        vals[key].append(_rate(info, pinfo, field, secs))


def _cpu_series(
    vals: Dict[str, List[Any]], row: Dict[str, Any], prev: Optional[Dict[str, Any]]
) -> None:
    """Append one tick of the CPU section: the machine's user and system CPU over every core (/proc/stat), the
    server main thread's user and system CPU and the two added (INFO), and the storage engine's IO threads
    (/proc/<pid>/task). The /proc readings are None unless the server runs on the machine that sampled it.
    """
    info, pinfo = row["valkey_info"], (prev or {}).get("valkey_info")
    secs = _interval_sec(info, pinfo)
    now, before = row.get("process_cpu") or {}, (prev or {}).get("process_cpu") or {}
    host_user = host_sys = None
    a = (before.get("proc_stat") or {}).get("cpu")
    b = (now.get("proc_stat") or {}).get("cpu")
    if a and b and len(a) >= 4 and len(b) >= 4:
        # user, nice, system, idle, as /proc/stat orders them
        user, nice, system, idle = (y - x for x, y in zip(a[:4], b[:4]))
        busy = user + nice + system + idle
        if busy > 0:
            host_user = round(100 * (user + nice) / busy, 2)
            host_sys = round(100 * system / busy, 2)
    vals["host_cpu_user_pct"].append(host_user)
    vals["host_cpu_sys_pct"].append(host_sys)
    main = []
    for key, field in (
        ("valkey_cpu_user_pct", "used_cpu_user_main_thread"),
        ("valkey_cpu_sys_pct", "used_cpu_sys_main_thread"),
    ):
        spent, spent_before = _number(info.get(field)), _number(
            (pinfo or {}).get(field)
        )
        pct = None
        if secs is not None and None not in (spent, spent_before):
            pct = round(100 * max(0.0, spent - spent_before) / secs, 2)
        vals[key].append(pct)
        main.append(pct)
    vals["valkey_cpu_total_pct"].append(
        None if None in main else round(main[0] + main[1], 2)
    )
    ticks = lambda reading: {
        tid: thread.get("utime", 0) + thread.get("stime", 0)
        for tid, thread in (reading.get("threads") or {}).items()
        if str(thread.get("comm", "")).startswith(ASIO_THREAD_PREFIX)
    }
    then, this = ticks(before), ticks(now)
    # a thread that started or went inside the interval has no pair of readings, so it is left out
    paired = [this[tid] - then[tid] for tid in this if tid in then]
    asio = None
    if secs is not None and paired:
        asio = round(100 * sum(paired) / (secs * CLOCK_TICKS_PER_SEC), 2)
    vals["asio_cpu_pct"].append(asio)


def _throttle_series(
    vals: Dict[str, List[Any]], row: Dict[str, Any], prev: Optional[Dict[str, Any]]
) -> None:
    """Append one tick of the Throttle section: the commands the external storage throttler held back per second,
    the clients it has queued, the rate it holds them to (None while it is not throttling, which the server
    reports as -1), the baseline it allows, and the clients the server has blocked."""
    info, pinfo = row["valkey_info"], (prev or {}).get("valkey_info")
    vals["throttled_s"].append(
        _rate(
            info,
            pinfo,
            "ext_storage_throttle_total_commands",
            _interval_sec(info, pinfo),
        )
    )
    rate = _number(info.get("ext_storage_throttle_rate"))
    vals["throttle_rate"].append(rate if rate is not None and rate >= 0 else None)
    for key, field in (
        ("throttle_queued_clients", "ext_storage_throttle_queued_clients"),
        ("throttle_allowed_ops_s", "ext_storage_throttle_baseline_ops_per_sec"),
        ("blocked_clients", "blocked_clients"),
    ):
        vals[key].append(_number(info.get(field)))


def _memory_series(info: Dict[str, Any], vals: Dict[str, List[Any]]) -> None:
    """Append the Memory section's readings of one tick: the memory limit the server runs under and how
    fragmented its heap is. used_memory and used_memory_rss come from SERIES_INFO."""
    vals["maxmemory"].append(_number(info.get("maxmemory")))
    vals["mem_frag_ratio"].append(_number(info.get("mem_fragmentation_ratio")))


# Items whose write to external storage finished. A build reports one of the two names, so spilled_s takes
# whichever it has: the second is the field the data tiering dashboard charted as spills serialized.
STORAGE_SPILLED = (
    "ext_storage_total_num_items_spilled_to_storage",
    "spill_serialized_count",
)


def _tiering_series(
    prev: Optional[Dict[str, Any]], info: Dict[str, Any], vals: Dict[str, List[Any]]
) -> None:
    """Append the Tiering section's readings of one tick: items spilled to and fetched from external storage per
    second, and the spills in flight. storage_bytes comes from SERIES_INFO and values_in_memory_pct from the
    keyspace. A build without external storage reports none of these, so the series are left out.
    """
    secs = _interval_sec(info, prev)
    spilled = next((f for f in STORAGE_SPILLED if f in info), STORAGE_SPILLED[0])
    vals["spilled_s"].append(_rate(info, prev, spilled, secs))
    vals["fetched_s"].append(
        _rate(info, prev, "ext_storage_total_num_items_fetched_from_storage", secs)
    )
    vals["spilling_items"].append(
        _number(info.get("ext_storage_num_items_spilling_to_storage"))
    )


# The /sys/block/<dev>/stat counters the Disk series read (a `disk` reading's `stat`), by position: reads and
# writes completed, merged, their sectors and the milliseconds spent on them, the milliseconds the disk was busy
# and the milliseconds requests spent in its queue. Position 8, requests in flight, is a gauge, not a counter.
DISK_COUNTERS = {
    "read_ios": 0,
    "read_merges": 1,
    "read_sectors": 2,
    "read_ms": 3,
    "write_ios": 4,
    "write_merges": 5,
    "write_sectors": 6,
    "write_ms": 7,
    "io_ms": 9,
    "queue_ms": 10,
}
DISK_IN_FLIGHT = 8
SECTOR_BYTES = 512
# INFO fields the Spill Pipeline series take as they are, each a gauge only a build with external storage reports
SERIES_SPILL = {
    "spill_mean_bytes": "ext_storage_spilling_mean_bytes",
    "spill_inflight_bytes": "ext_storage_spilling_bytes",
}
# Items fetched from external storage: a read external storage had to serve. Over the key hits of the same
# interval it is the share of hits that did not come from memory.
STORAGE_FETCHED = "ext_storage_total_num_items_fetched_from_storage"
# The spills submitted: the ones whose write to external storage finished, plus the ones still in flight. The
# build counts an item as spilled when its write finishes, so the two added are what was handed over.
SPILL_SUBMITTED = (
    "ext_storage_total_num_items_spilled_to_storage",
    "ext_storage_num_items_spilling_to_storage",
)
# A build that counts the spills handed over itself; where it does, spill_submitted_s takes this one counter
# instead of adding the two above.
SPILL_SUBMITTED_COUNT = "spill_submitted_count"
# The reads external storage served and the hits to compare them with, where a build counts the pair itself. Where
# it does, disk_hit_pct is their share instead of the fetches over the keyspace hits.
DISK_HIT_COUNTERS = ("completion_read_ok", "dram_value_hits")


def _disk_series(
    vals: Dict[str, List[Any]], prev: Optional[Dict[str, Any]], r: Dict[str, Any]
) -> None:
    """Append the Disk series of one row: every rate and time from the change in the `disk` stat counters since the
    row before, over the seconds between the two INFO readings, and the requests in flight as read. A rate is None
    on the first row, when the sampler took no `disk` reading (the server does not run on this machine, or the
    source is off), when the device changed between the two rows, or when a counter went backwards, which is a
    device that was swapped under us or a counter that wrapped. `disk_hit_pct` is the one series here that comes
    from INFO instead of the disk's stat, so a run whose server is on another machine still has it.
    """
    reading = lambda row: row.get("disk") if isinstance(row.get("disk"), dict) else {}
    now, was = reading(r), reading(prev or {})
    stat, before = now.get("stat") or [], was.get("stat") or []
    size = max(*DISK_COUNTERS.values(), DISK_IN_FLIGHT) + 1
    d: Dict[str, int] = {}
    secs = 0.0
    if (
        len(stat) >= size
        and len(before) >= size
        and now.get("device") == was.get("device")
    ):
        secs = _interval_sec(r["valkey_info"], (prev or {}).get("valkey_info")) or 0.0
        d = {name: stat[i] - before[i] for name, i in DISK_COUNTERS.items()}
        if secs <= 0 or any(n < 0 for n in d.values()):
            d, secs = {}, 0.0
    sig = lambda n: float(f"{n:.4g}")
    rate = lambda name: sig(d[name] / secs) if d else None
    # a time per request, undefined when no request completed between the two readings
    per = lambda name, over: (sig(d[name] / d[over]) if d and d[over] > 0 else None)
    mb = lambda name: sig(d[name] * SECTOR_BYTES / 2**20 / secs) if d else None
    vals["disk_read_iops"].append(rate("read_ios"))
    vals["disk_write_iops"].append(rate("write_ios"))
    vals["disk_read_mb"].append(mb("read_sectors"))
    vals["disk_write_mb"].append(mb("write_sectors"))
    vals["disk_read_merges_s"].append(rate("read_merges"))
    vals["disk_write_merges_s"].append(rate("write_merges"))
    vals["disk_r_await_ms"].append(per("read_ms", "read_ios"))
    vals["disk_w_await_ms"].append(per("write_ms", "write_ios"))
    vals["disk_aqu_sz"].append(sig(d["queue_ms"] / (secs * 1000)) if d else None)
    vals["disk_util_pct"].append(
        sig(min(100.0, d["io_ms"] / (secs * 10))) if d else None
    )
    vals["disk_in_flight"].append(
        stat[DISK_IN_FLIGHT] if len(stat) > DISK_IN_FLIGHT else None
    )
    sectors, ios = ("read_sectors", "write_sectors"), ("read_ios", "write_ios")
    vals["disk_req_sz_kb"].append(
        sig(sum(d[k] for k in sectors) * SECTOR_BYTES / 1024 / sum(d[k] for k in ios))
        if d and sum(d[k] for k in ios) > 0
        else None
    )
    # the share of this interval's hits that external storage served, from the two INFO counters the build has
    info = r["valkey_info"]
    served, over = (
        DISK_HIT_COUNTERS
        if all(f in info for f in DISK_HIT_COUNTERS)
        else (STORAGE_FETCHED, "keyspace_hits")
    )
    from_storage = None
    try:
        before = prev["valkey_info"]
        hits = int(info[over]) - int(before[over])
        fetched = int(info[served]) - int(before[served])
        if hits > 0 and fetched >= 0:
            from_storage = sig(100 * fetched / hits)
    except (KeyError, TypeError, ValueError):
        pass  # the first row, a build without external storage, or a counter reset
    vals["disk_hit_pct"].append(from_storage)


def _spill_series(
    vals: Dict[str, List[Any]], prev: Optional[Dict[str, Any]], r: Dict[str, Any]
) -> None:
    """Append the Spill Pipeline series of one row: the spills submitted per second, the mean size of a value
    being spilled and the memory the spills in flight hold. The spills submitted come from the build's own
    counter of them where it has one, else from the finished and the in-flight counters added. The two gauges are
    read as they are. None where the build reports no such field, and None for the rate on the first row or
    across a counter reset.
    """
    info = r["valkey_info"]
    fields = (
        (SPILL_SUBMITTED_COUNT,) if SPILL_SUBMITTED_COUNT in info else SPILL_SUBMITTED
    )
    submitted = None
    try:
        before = prev["valkey_info"]
        secs = (int(info["server_time_usec"]) - int(before["server_time_usec"])) / 1e6
        n = sum(int(info[f]) for f in fields) - sum(int(before[f]) for f in fields)
        if secs > 0 and n >= 0:
            submitted = round(n / secs)
    except (KeyError, TypeError, ValueError):
        pass
    vals["spill_submitted_s"].append(submitted)
    for k, f in SERIES_SPILL.items():
        vals[k].append(_number(info.get(f)))


# The INFO counters the Promotion series rate, by series id. Only a build with promotion reports them, and it
# names the last one total_permanent_promotions.
SERIES_PROMOTION = {
    "transient_promotions_s": "total_transient_promotions",
    "promotion_clients_served_s": "transient_promotion_clients_served",
    "permanent_promotions_s": "total_permanent_promotions",
}


def _promotion_series(
    vals: Dict[str, List[Any]], info: Dict[str, Any], pinfo: Optional[Dict[str, Any]]
) -> None:
    """Append the Promotion section's readings of one tick: the values external storage promoted back into
    memory for the read that wanted them, the clients such a promotion served, and the values promoted for good,
    each per second. A build that reports none of the counters gives all-null series, which series() leaves out.
    """
    secs = _interval_sec(info, pinfo)
    for key, field in SERIES_PROMOTION.items():
        vals[key].append(_rate(info, pinfo, field, secs))


# the commands the Latency (server) section times one by one, by series id
SERIES_COMMAND_US = {"server_get_us": "get", "server_set_us": "set"}


def _cmdstat(info: Dict[str, Any], cmd: str) -> Dict[str, int]:
    """The calls and usec of one command's cmdstat_<cmd> field of an INFO reading, both cumulative; empty when
    the reading has no such field, which is how a command with no call yet reads."""
    out = {}
    for part in str(info.get(f"cmdstat_{cmd}", "")).split(","):
        name, _, number = part.partition("=")
        if name in ("calls", "usec") and number.isdigit():
            out[name] = int(number)
    return out


def _latency_server(
    vals: Dict[str, List[Any]], info: Dict[str, Any], pinfo: Optional[Dict[str, Any]]
) -> None:
    """Append the server's mean time in µs in GET and in SET over the calls between two INFO readings: the
    change in the command's cmdstat usec over the change in its calls. None on the first row, when the command
    took no call in between, and across a stats reset."""
    for key, cmd in SERIES_COMMAND_US.items():
        after = _cmdstat(info, cmd) if pinfo is not None else {}
        before = _cmdstat(pinfo, cmd) if pinfo is not None else {}
        calls = after.get("calls", 0) - before.get("calls", 0)
        usec = after.get("usec", 0) - before.get("usec", 0)
        vals[key].append(round(usec / calls, 2) if calls > 0 and usec >= 0 else None)


# the commands LATENCY HISTOGRAM gives a percentile of its own, by series id: the quantile of that one command's
# calls, where SERIES_COMMAND_US holds its mean and server_p50_us and server_p99_us hold every command together
SERIES_COMMAND_PERCENTILE = {
    "get": ("server_get_p50_us", "server_get_p99_us"),
    "set": ("server_set_p50_us", "server_set_p99_us"),
}


def _command_histogram(row: Optional[Dict[str, Any]], cmd: str) -> Dict[int, int]:
    """Calls at or under each bucket (µs) of one command's LATENCY HISTOGRAM reading, cumulative; empty when the
    row has no reading of that command, which is how a command with no call yet reads.
    """
    h = (row or {}).get("latency_histogram") or {}
    buckets = (h.get(cmd) or {}).get("histogram_usec") if isinstance(h, dict) else None
    if not isinstance(buckets, dict):
        return {}
    return {int(b): int(n) for b, n in buckets.items()}


def _latency_command(
    vals: Dict[str, List[Any]], prev: Optional[Dict[str, Any]], row: Dict[str, Any]
) -> None:
    """Append the p50 and p99 of each timed command's own calls between two LATENCY HISTOGRAM readings, in µs,
    interpolated inside the power-of-2 bucket the quantile falls in. None on the first row, on a row the command
    took no call in, and across a `LATENCY RESET`; a command the workload never ran has no reading, so its
    series are all null and series() leaves them out."""
    for cmd, (p50_key, p99_key) in SERIES_COMMAND_PERCENTILE.items():
        after = _command_histogram(row, cmd)
        before = _command_histogram(prev, cmd) if prev is not None else {}
        p50, p99 = (
            _percentiles(before, after, (0.5, 0.99))
            if prev is not None and after
            else (None, None)
        )
        vals[p50_key].append(p50)
        vals[p99_key].append(p99)


def series(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The per-second series of one rep from its sampled rows, in time order: t (seconds since the first row),
    phases (the t each phase's rows start at), and for each of SERIES_IDS a value per t, null where a reading is
    missing: ops (server-side calls per second, the sampler's left out), server_p50_us and server_p99_us
    (server-side command time from LATENCY HISTOGRAM, in µs), used_memory, used_memory_rss, storage_bytes and
    values_in_memory_pct (keys whose value is not in external storage). A series no row has is left out; None
    when no row has an INFO reading."""
    rows = sorted(
        (r for r in rows if isinstance(r.get("valkey_info"), dict)),
        key=lambda r: r["sample_time"],
    )
    if not rows:
        return None
    t0 = datetime.fromisoformat(rows[0]["sample_time"])
    at = lambda r: round(
        (datetime.fromisoformat(r["sample_time"]) - t0).total_seconds(), 1
    )
    # a row within 0.1 s of the one before (the measured phase's first tick right after the setup's last) takes its place
    kept: List[Dict[str, Any]] = []
    for r in rows:
        if kept and at(r) <= at(kept[-1]):
            kept.pop()
        kept.append(r)
    rows = kept
    out: Dict[str, Any] = {"t0": rows[0]["sample_time"], "phases": {}, "t": []}
    vals: Dict[str, List[Any]] = {k: [] for k in SERIES_IDS}
    prev = None
    for r in rows:
        info = r["valkey_info"]
        t = at(r)
        out["phases"].setdefault(r.get("phase", "run"), t)
        out["t"].append(t)
        ops = p50 = p99 = None
        if prev is not None:
            pinfo = prev["valkey_info"]
            try:
                secs = (
                    int(info["server_time_usec"]) - int(pinfo["server_time_usec"])
                ) / 1e6
            except (KeyError, ValueError):
                secs = 0
            if secs > 0:
                calls = lambda i: sum(
                    n for c, n in _command_calls(i).items() if c not in SAMPLER_COMMANDS
                )
                n = calls(info) - calls(pinfo)
                ops = round(n / secs) if n >= 0 else None  # None across a stats reset
            p50, p99 = _percentiles(_histogram(prev), _histogram(r), (0.5, 0.99))
        vals["ops"].append(ops)
        vals["server_p50_us"].append(p50)
        vals["server_p99_us"].append(p99)
        _latency_server(vals, info, prev["valkey_info"] if prev is not None else None)
        _latency_command(vals, prev, r)
        for k, f in SERIES_INFO.items():
            v = info.get(f)
            vals[k].append(int(v) if v not in (None, "") else None)
        keys, items = _keys(info), info.get(STORAGE_ITEMS)
        pct = None
        if keys and items not in (None, ""):
            pct = round(100 * max(0, keys - int(items)) / keys, 2)
        vals["values_in_memory_pct"].append(pct)
        _throughput_series(vals, r, prev)
        _cpu_series(vals, r, prev)
        _throttle_series(vals, r, prev)
        _memory_series(info, vals)
        _tiering_series(prev["valkey_info"] if prev is not None else None, info, vals)
        _promotion_series(vals, info, prev["valkey_info"] if prev is not None else None)
        _disk_series(vals, prev, r)
        _spill_series(vals, prev, r)
        prev = r
    out.update({k: v for k, v in vals.items() if any(x is not None for x in v)})
    return out


def _can_bind(family: int, address: str) -> bool:
    """Return True when address belongs to an interface on this machine."""
    sock = socket.socket(family, socket.SOCK_DGRAM)
    try:
        sock.bind((address, 0))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def is_local_address(host: str) -> bool:
    """Return True when host names an interface on this machine.

    A private IP that this machine answers on is local, which is what a
    self-hosted runner passes as its own target.
    """
    if str(host).strip().lower() == "localhost":
        return True
    try:
        resolved = socket.getaddrinfo(host, None)
    except (socket.gaierror, OSError):
        return False

    for family, _, _, _, sockaddr in resolved:
        address = sockaddr[0]
        try:
            if ipaddress.ip_address(address).is_loopback:
                return True
        except ValueError:
            continue
        if _can_bind(family, address):
            return True
    return False


class MetricsSampler:
    """Sample a set of sources on a background thread at a fixed rate."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 6379,
        tls_kwargs: Optional[Dict[str, Any]] = None,
        interval: float = 1.0,
        context: Optional[Dict[str, Any]] = None,
        sources: Optional[Dict[str, Dict[str, Any]]] = None,
        cpu_range: Optional[str] = None,
        server_local: Optional[bool] = None,
        start_delay: float = 0.0,
        password: Optional[str] = None,
    ):
        """Initialize the sampler.

        Args:
            host: Valkey host to sample
            port: Valkey port to sample
            tls_kwargs: valkey-py TLS arguments for the sampler's client
            interval: seconds between samples
            context: run identity fields leading every emitted row
            sources: source name to options, every DEFAULT_SOURCES entry with
                no options when None
            cpu_range: cores to pin the sampler thread to, unpinned when None
            server_local: whether the server runs on this machine, resolved
                from host when None
            start_delay: seconds to wait before the first sample, so an inline
                benchmark warmup is not sampled
            password: the server's password, when it runs with one
        """
        self.host = host
        self.server_local = (
            server_local if server_local is not None else is_local_address(host)
        )
        self.port = port
        self.tls_kwargs = dict(tls_kwargs or {})
        self.interval = interval
        self.context = dict(context or {})
        self.source_options = (
            dict(sources) if sources else {name: {} for name in DEFAULT_SOURCES}
        )
        collisions = set(self.context) & {*TICK_FIELDS, *SOURCES}
        if collisions:
            raise ValueError(
                f"Row identity field(s) {sorted(collisions)} collide with sample keys"
            )
        self.cpu_range = cpu_range
        self.start_delay = start_delay
        self.password = password

        self._client: Optional[valkey.Valkey] = None
        self._sources: List[SampleSource] = []
        self._rows: List[Dict[str, Any]] = []
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._sampler_thread: Optional[threading.Thread] = None
        self._warned: set = set()

    @property
    def rows(self) -> List[Dict[str, Any]]:
        """Return a copy of the rows collected so far."""
        with self._lock:
            return list(self._rows)

    def start(self) -> None:
        """Start sampling on a background thread."""
        self._client = create_client(
            self.host, self.port, self.tls_kwargs, self.password
        )
        self._sources = self._build_sources()
        self._stop_event.clear()
        self._sampler_thread = threading.Thread(target=self._sample_loop, daemon=True)
        self._sampler_thread.start()
        logging.info(
            f"Started metrics sampler ({self.interval}s interval, "
            f"start delay {self.start_delay}s, "
            f"sources={[source.name for source in self._sources]})"
        )

    def stop(self) -> None:
        """Stop sampling, join the background thread and close the client."""
        self._stop_event.set()
        if self._sampler_thread is not None:
            self._sampler_thread.join()
            self._sampler_thread = None
        if self._client is not None:
            self._client.close()
            self._client = None

        logging.info(f"Stopped metrics sampler after {len(self._rows)} samples")

    def _warn_once(self, key: str, message: str) -> None:
        """Log a warning the first time key is seen, to avoid 1 Hz log spam."""
        if key in self._warned:
            return
        self._warned.add(key)
        logging.warning(message)

    def _build_sources(self) -> List[SampleSource]:
        """Instantiate and start the selected sources, dropping those that fail."""
        selected = [
            SOURCES[name](options) for name, options in self.source_options.items()
        ]

        if not sys.platform.startswith("linux"):
            platform_only = [source.name for source in selected if source.linux_only]
            if platform_only:
                self._warn_once(
                    "non_linux",
                    f"{sys.platform} has no /proc or /sys, skipping "
                    f"{', '.join(platform_only)}",
                )
            selected = [source for source in selected if not source.linux_only]

        if not self.server_local:
            host_only = [source.name for source in selected if source.local_only]
            if host_only:
                self._warn_once(
                    "remote_host",
                    f"Target {self.host} is not an address of this machine, "
                    f"skipping {', '.join(host_only)}",
                )
            selected = [source for source in selected if not source.local_only]

        ctx = SamplerContext(
            client=self._client,
            warn_once=self._warn_once,
        )

        started: List[SampleSource] = []
        for source in selected:
            try:
                source.start(ctx)
                started.append(source)
            except Exception as e:
                self._warn_once(
                    f"start_failed_{source.name}",
                    f"Source {source.name} failed to start and is dropped: {e}",
                )
        return started

    def _pin_thread(self) -> None:
        """Pin the sampler thread to cores."""
        if self.cpu_range is None:
            return
        if not hasattr(os, "sched_setaffinity"):
            self._warn_once(
                "pin_unsupported",
                "CPU pinning is not supported on this platform, sampling unpinned",
            )
            return
        try:
            os.sched_setaffinity(0, set(parse_core_range(self.cpu_range)))
        except (ValueError, OSError) as e:
            self._warn_once(
                "pin_failed",
                f"Could not pin the sampler thread to {self.cpu_range}, "
                f"sampling unpinned: {e}",
            )

    def _sample_loop(self) -> None:
        """Sample until stopped, one tick at each multiple of the interval.

        Tick k is due at the first tick's time plus k intervals. A tick that
        overruns skips the slots it missed, so ticks are never back to back.
        """
        self._pin_thread()
        if self._stop_event.wait(self.start_delay):
            return
        start = time.monotonic()
        tick = 0
        while not self._stop_event.is_set():
            try:
                self._sample_once(int(round(tick * self.interval)))
            except Exception as e:
                self._warn_once("sample_failed", f"Metrics sample failed: {e}")
            now = time.monotonic()
            tick = max(tick + 1, math.floor((now - start) / self.interval) + 1)
            self._stop_event.wait(max(0.0, start + tick * self.interval - now))

    def _sample_once(self, elapsed_sec: int) -> None:
        """Collect one row and append it to the series."""
        row: Dict[str, Any] = {
            **self.context,
            "sample_time": datetime.now(timezone.utc).isoformat(
                timespec="milliseconds"
            ),
            "elapsed_sec": elapsed_sec,
        }
        for source in self._sources:
            try:
                reading = source.sample()
            except Exception as e:
                reading = None
                self._warn_once(
                    f"sample_failed_{source.name}",
                    f"Source {source.name} failed to sample: {e}",
                )
            if reading is not None:
                row[source.name] = reading

        with self._lock:
            self._rows.append(row)
