"""Write a run's results as vpb-result files (dashboards/explorer/SCHEMA.md), beside its metrics.json.

Every runner calls this module: benchmark.py and scenario.py, through ClientRunner, for the scenarios it runs,
and matrix_runner.py for command-throughput cells. One cell measured by one binary on one host with one set of
inputs is one rundef, and every rep of that rundef is one result, in
``<results>/<commit or run name>/vpb-results/<rundef fingerprint>/result.json``; a later invocation of the same
rundef adds its reps to that result. The binaries, hosts and scenario configs the results reference sit beside
them, one file each. metrics.json is unchanged.

Every runner records the same facts, read at run time: the build (repository, ref, commit, commit time, and
from the server's INFO its version and build settings, the binary's sha256 and VPB's make arguments), the
server's settings (CONFIG GET), and for the server's host and the client's host the instance type, CPU model,
microcode, topology, memory, NIC, virtualization, cgroup CPU limit, OS, kernel, boot options and kernel runtime
settings (HOST_SCRIPT, run here or over ssh), plus io-threads, cores, pinning, network path, load generator and
the harness commit. A fact a host cannot report is null. No host identifier is read into a result.

A server on a host the client cannot ssh to has its facts read there at setup, one entry per build in a
server-facts file (``python vpb_result.py server-facts``), which benchmark.py takes with --server-facts.

A benchmark.py run of a VPB without this module wrote only metrics.json; ``python vpb_result.py import-metrics``
writes its results through the same writer, from what its rows recorded and a run facts file for the rest.

Standard library only, so matrix_runner.py stays runnable on a bench host's Python 3.9.
"""

import argparse
import copy
import hashlib
import json
import logging
import os
import re
import shlex
import socket
import subprocess
import sys
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from dashboards.explorer import cells, idscan, keynames, reading, schema, store

RESULTS_DIR = "vpb-results"
# what an installed binary that is not part of a checkout says it was built from, beside the binary
BUILD_INFO_FILE = "build-info.json"
HARNESS_REPO = "valkey-io/valkey-perf-benchmark"
BUILD_REPO = "valkey-io/valkey"
ROOT = Path(__file__).resolve().parent
GITHUB_REMOTE = re.compile(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$")
SHA = re.compile(r"^[0-9a-f]{40}$")
INSTANCE_TYPE = re.compile(r"^[a-z][a-z0-9-]*\.[a-z0-9-]+$")
LOOPBACK = ("127.0.0.1", "localhost", "::1")
PAIR_ID = re.compile(r"^[\w.:-]{1,64}$")
PINNING = re.compile(r"^server CPUs (.*), client CPUs (.*)$")


# Value type of a command, by its name or the first word of its command line.
TYPES = {
    "string": {"SET", "GET", "MSET", "MGET", "INCR", "GETSET", "SETEX", "APPEND"},
    "list": {"LPUSH", "RPUSH", "LPOP", "RPOP", "LRANGE", "LINDEX", "LLEN"},
    "set": {"SADD", "SPOP", "SREM", "SISMEMBER", "SMISMEMBER", "SCARD", "SMEMBERS"},
    "hash": {"HSET", "HGET", "HMSET", "HGETALL", "HDEL", "HINCRBY"},
    "zset": {"ZADD", "ZRANGE", "ZSCORE", "ZPOPMIN", "ZRANK", "ZREM"},
    "stream": {"XADD", "XRANGE", "XREAD", "XLEN"},
}
# Members per key of a matrix template's collection, by the template parameter that sets it.
MATRIX_SIZES = {
    "hash": "fields_per_hash",
    "list": "list_length",
    "set": "set_size",
    "zset": "zset_size",
    "stream": "stream_length",
}


# ---------------------------------------------------------------- host and server facts
HOST_KEYS = schema.HOST_KEYS
# the build facts of a binary, read off the server that ran it
BUILD_FACT_KEYS = ("settings", "args", "binary_sha256")
# a runner's own label for the sitting it is running, which no result file carries
SESSION_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
PEER = re.compile(r"^[\w.:-]+$")
# CPU implementer and part numbers (MIDR) of the Arm cores lscpu may not name
ARM_PARTS = {
    ("0x41", "0xd08"): "Arm Cortex-A72",
    ("0x41", "0xd0b"): "Arm Cortex-A76",
    ("0x41", "0xd0c"): "Arm Neoverse-N1",
    ("0x41", "0xd40"): "Arm Neoverse-V1",
    ("0x41", "0xd49"): "Arm Neoverse-N2",
    ("0x41", "0xd4f"): "Arm Neoverse-V2",
    ("0x41", "0xd84"): "Arm Neoverse-V3",
    ("0x41", "0xd8e"): "Arm Neoverse-N3",
}
# Boot options that name a device, a file, an address or a host: never recorded
BOOT_DROP = {
    "BOOT_IMAGE",
    "root",
    "resume",
    "initrd",
    "ip",
    "hostname",
    "cryptdevice",
    "systemd.machine_id",
    "rd.luks.uuid",
    "rd.lvm.lv",
    "rd.md.uuid",
    "ifname",
    "nfsroot",
}
ID_LIKE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-|(?:\d{1,3}\.){3}\d{1,3}|(?:[0-9a-f]{2}:){5}|/|UUID|LABEL",
    re.I,
)
# server settings that shape performance; the keys a run sets itself are added to these
SERVER_CONFIG_KEYS = (
    "io-threads",
    "maxmemory",
    "maxmemory-policy",
    "maxclients",
    "appendonly",
    "appendfsync",
    "save",
    "activedefrag",
    "active-expire-effort",
    "hz",
    "dynamic-hz",
    "lazyfree-lazy-eviction",
    "lazyfree-lazy-expire",
    "lazyfree-lazy-server-del",
    "lazyfree-lazy-user-del",
    "lazyfree-lazy-user-flush",
    "cluster-enabled",
    "databases",
    "protected-mode",
    "tcp-nodelay",
    "hash-max-listpack-entries",
    "set-max-intset-entries",
    "set-max-listpack-entries",
    "zset-max-listpack-entries",
    "list-max-listpack-size",
)
# a setting with one of these words in its name holds a secret, a path or an address: never recorded
SECRET_WORDS = {
    "pass",
    "requirepass",
    "masterauth",
    "primaryauth",
    "masteruser",
    "primaryuser",
    "auth",
    "acl",
    "aclfile",
    "key",
    "cert",
    "ca",
    "dir",
    "file",
    "path",
    "bind",
    "announce",
    "ip",
    "logfile",
    "pidfile",
    "unixsocket",
    "dbfilename",
    "appendfilename",
    "appenddirname",
}

# One section per source, "@@<name>" then its raw output; parse_host reads it.
HOST_SCRIPT = r"""
export LC_ALL=C
pid=${VPB_PID:-$$}
s() { echo "@@$1"; }
s kernel; uname -r
s arch; uname -m
s os; ( . /etc/os-release 2>/dev/null && echo "$PRETTY_NAME" )
s lscpu; lscpu 2>/dev/null
s cpuinfo; sed '/^$/q' /proc/cpuinfo 2>/dev/null
s midr; cat /sys/devices/system/cpu/cpu0/regs/identification/midr_el1 2>/dev/null
s revidr; cat /sys/devices/system/cpu/cpu0/regs/identification/revidr_el1 2>/dev/null
s mem; sed -n 's/^MemTotal: *//p' /proc/meminfo 2>/dev/null
s vm; systemd-detect-virt --vm 2>/dev/null
s container; systemd-detect-virt --container 2>/dev/null || { [ -f /.dockerenv ] && echo docker; }
s hypervisor; cat /sys/hypervisor/type 2>/dev/null
s dmi_vendor; cat /sys/class/dmi/id/sys_vendor 2>/dev/null
s dmi_product; cat /sys/class/dmi/id/product_name 2>/dev/null
s imds; t=$(curl -s -m 1 -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' 2>/dev/null) && [ -n "$t" ] && curl -s -m 1 -H "X-aws-ec2-metadata-token: $t" http://169.254.169.254/latest/meta-data/instance-type 2>/dev/null; echo
s cpumax; cg=$(sed -n 's/^0:://p' /proc/$pid/cgroup 2>/dev/null); cat "/sys/fs/cgroup$cg/cpu.max" 2>/dev/null
s affinity; sed -n 's/^Cpus_allowed_list:[[:space:]]*//p' /proc/$pid/status 2>/dev/null
s cmdline; cat /proc/cmdline 2>/dev/null
s thp; cat /sys/kernel/mm/transparent_hugepage/enabled 2>/dev/null
s thp_defrag; cat /sys/kernel/mm/transparent_hugepage/defrag 2>/dev/null
s aslr; cat /proc/sys/kernel/randomize_va_space 2>/dev/null
s numa_balancing; cat /proc/sys/kernel/numa_balancing 2>/dev/null
s governor; cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null
s boost; cat /sys/devices/system/cpu/cpufreq/boost 2>/dev/null
s no_turbo; cat /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null
s idle; cat /sys/devices/system/cpu/cpu0/cpuidle/state*/disable 2>/dev/null
s nic
dev=
[ -n "$VPB_PEER" ] && dev=$(ip route get "$VPB_PEER" 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -1)
[ -z "$dev" ] && dev=$(ip route show default 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -1)
[ -z "$dev" ] && dev=$(awk 'NR>1 && $2=="00000000" {print $1; exit}' /proc/net/route 2>/dev/null)
echo "dev=$dev"
if [ -n "$dev" ]; then
  d=$(readlink "/sys/class/net/$dev/device/driver" 2>/dev/null); echo "driver=${d##*/}"
  echo "speed=$(cat "/sys/class/net/$dev/speed" 2>/dev/null)"
fi
"""

Run = Callable[..., Tuple[int, str, str]]


def local_run(cmd: str, timeout: float = 60, stdin: Optional[str] = None):
    try:
        p = subprocess.run(
            ["bash", "-c", cmd],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return p.returncode, p.stdout, p.stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        return 124, "", str(e)


def ssh_run(target: str) -> Run:
    def run(cmd: str, timeout: float = 60, stdin: Optional[str] = None):
        try:
            p = subprocess.run(
                ["ssh", target, cmd],
                input=stdin,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return p.returncode, p.stdout, p.stderr
        except (OSError, subprocess.TimeoutExpired) as e:
            return 124, "", str(e)

    return run


def _sections(out: str) -> Dict[str, List[str]]:
    sec: Dict[str, List[str]] = {}
    cur = None
    for line in out.splitlines():
        if line.startswith("@@"):
            cur = line[2:].strip()
            sec[cur] = []
        elif cur is not None:
            sec[cur].append(line.rstrip())
    return sec


def _first(sec, name) -> str:
    return next((x.strip() for x in sec.get(name, []) if x.strip()), "")


def _fields(lines: List[str], sep: str = ":") -> Dict[str, str]:
    out = {}
    for line in lines:
        k, s, v = line.partition(sep)
        if s and k.strip() not in out:
            out[k.strip()] = v.strip()
    return out


def boot_options(cmdline: str) -> Optional[str]:
    """The kernel command line without anything that names a device, file, address or host."""
    keep = []
    for tok in cmdline.split():
        key = tok.split("=", 1)[0]
        if key in BOOT_DROP or ID_LIKE.search(tok):
            continue
        keep.append(tok)
    return " ".join(keep) if cmdline.strip() else None


def _bracketed(text: str) -> str:
    m = re.search(r"\[(\w+)\]", text)
    return m.group(1) if m else (text or "not available")


def parse_host(out: str) -> Tuple[Dict[str, Any], Optional[str]]:
    """(host facts, CPUs the measured process may run on) from HOST_SCRIPT's output. A fact the host does not
    report is null."""
    sec = _sections(out)
    lscpu = _fields(sec.get("lscpu", []))
    cpuinfo = _fields(sec.get("cpuinfo", []))

    imds, product = _first(sec, "imds"), _first(sec, "dmi_product")
    if INSTANCE_TYPE.match(imds):
        itype = imds
    elif "Amazon EC2" in _first(sec, "dmi_vendor") and INSTANCE_TYPE.match(product):
        itype = product  # EC2 puts the instance type in the DMI product name
    else:
        itype = None

    model = lscpu.get("Model name", "")
    if not model or model == "-":
        impl, part = cpuinfo.get("CPU implementer", ""), cpuinfo.get("CPU part", "")
        name = ARM_PARTS.get((impl, part))
        if name:
            v, r = cpuinfo.get("CPU variant", "0x0"), cpuinfo.get("CPU revision", "0")
            model = f"{name} r{int(v, 16)}p{r}"
        elif impl:
            model = f"implementer {impl} part {part}"

    micro = cpuinfo.get("microcode") or None
    if not micro and _first(sec, "midr"):
        micro = f"midr {_first(sec, 'midr')} revidr {_first(sec, 'revidr') or 'n/a'}"

    cpus = lscpu.get("CPU(s)")
    sockets = lscpu.get("Socket(s)")
    if not sockets or sockets == "-":
        sockets = lscpu.get("Cluster(s)", "")
    cores = lscpu.get("Core(s) per socket") or lscpu.get("Core(s) per cluster")
    topo = None
    if cpus:
        topo = (
            f"{cpus} CPUs, {sockets or '?'} sockets x {cores or '?'} cores x "
            f"{lscpu.get('Thread(s) per core', '?')} threads, {lscpu.get('NUMA node(s)', '?')} NUMA nodes"
        )
        if lscpu.get("L3 cache"):
            topo += f", L3 {lscpu['L3 cache'].split(' (')[0]}"

    mem = _first(sec, "mem").split()
    memory = f"{round(int(mem[0]) / 1048576)} GiB" if mem and mem[0].isdigit() else None

    nic_f = _fields(sec.get("nic", []), "=")
    dev = nic_f.get("dev", "")
    nic = None
    if dev == "lo":
        nic = "loopback"
    elif dev:
        speed = nic_f.get("speed", "")
        speed = (
            f"{speed} Mb/s"
            if speed.isdigit() and int(speed) > 0
            else "speed not reported"
        )
        nic = f"{nic_f.get('driver') or 'virtual interface'}, {speed}"

    vm, ctr = _first(sec, "vm"), _first(sec, "container")
    hyp = lscpu.get("Hypervisor vendor") or _first(sec, "hypervisor")
    parts = []
    if vm:
        parts.append("bare metal" if vm == "none" else f"vm {vm}")
    elif hyp:
        parts.append(f"vm {hyp}")
    if ctr and ctr != "none":
        parts.append(f"container {ctr}")

    cpumax = _first(sec, "cpumax").split()
    cg = None
    if cpumax and cpumax[0] == "max":
        cg = "none"
    elif len(cpumax) == 2 and cpumax[0].isdigit():
        cg = f"{int(cpumax[0]) / int(cpumax[1]):g} CPUs"

    cmd = _first(sec, "cmdline")
    idle = [x.strip() for x in sec.get("idle", []) if x.strip()]
    boost, no_turbo = _first(sec, "boost"), _first(sec, "no_turbo")
    if boost in ("0", "1"):
        turbo = {"1": "on", "0": "off"}[boost]
    elif no_turbo in ("0", "1"):
        turbo = {"0": "on", "1": "off"}[no_turbo]
    else:
        turbo = "not available"
    if not idle:
        idle_states = "not available"
    elif all(x == "1" for x in idle):
        idle_states = "all disabled"
    else:
        idle_states = "some disabled" if any(x == "1" for x in idle) else "all enabled"
    runtime = {
        "thp": _bracketed(_first(sec, "thp")),
        "thp_defrag": _bracketed(_first(sec, "thp_defrag")),
        "aslr": {"0": "off", "1": "partial", "2": "full"}.get(
            _first(sec, "aslr"), "not available"
        ),
        "numa_balancing": {"0": "off", "1": "on", "2": "on"}.get(
            _first(sec, "numa_balancing"), "not available"
        ),
        "cpufreq_governor": _first(sec, "governor") or "not available",
        "turbo": turbo,
        "idle_states": idle_states,
    }
    host = {
        "instance_type": itype,
        "arch": _first(sec, "arch") or None,
        "cpu_model": model or None,
        "cpu_microcode": micro,
        "cpu_topology": topo,
        "memory": memory,
        "nic": nic,
        "virtualization": ", ".join(parts) or None,
        "cgroup_cpu_limit": cg,
        "os": _first(sec, "os") or None,
        "kernel": _first(sec, "kernel") or None,
        "kernel_boot_options": boot_options(cmd) if cmd else None,
        "kernel_runtime_settings": runtime,
    }
    return host, _first(sec, "affinity") or None


def collect_host(
    run: Run = local_run, pid: Optional[int] = None, peer: Optional[str] = None
) -> Tuple[Dict[str, Any], Optional[str]]:
    """Read a host's facts with HOST_SCRIPT. pid: the process whose cgroup and CPUs count (default the
    script's shell); peer: the address the benchmark traffic goes to, used only to pick the interface.
    """
    env = []
    if pid:
        env.append(f"VPB_PID={int(pid)}")
    if peer and PEER.match(peer):
        env.append(f"VPB_PEER={shlex.quote(peer)}")
    cmd = (" ".join(env) + " bash -s") if env else "bash -s"
    rc, out, _ = run(cmd, 60, HOST_SCRIPT)
    if rc and "@@" not in out:
        logging.warning(f"host facts unreadable (exit {rc})")
        return dict.fromkeys(HOST_KEYS), None
    return parse_host(out)


def host_from_info(info: Dict[str, Any]) -> Dict[str, Any]:
    """What a server on an unreachable host says about its host in INFO: kernel and CPU architecture."""
    words = str(info.get("os") or "").split()
    host = dict.fromkeys(HOST_KEYS)
    if len(words) >= 3:
        host["kernel"], host["arch"] = words[1], words[-1]
    return host


def merge_hosts(hosts: List[Dict[str, Any]]) -> Dict[str, Any]:
    """One host record for several hosts of one role: a field they agree on, else their values joined."""
    out = {}
    for k in HOST_KEYS:
        vals = []
        for h in hosts:
            if h.get(k) is not None and h[k] not in vals:
                vals.append(h[k])
        if not vals:
            out[k] = None
        elif len(vals) == 1:
            out[k] = vals[0]
        else:
            out[k] = ", ".join(
                sorted(json.dumps(v) if isinstance(v, dict) else str(v) for v in vals)
            )
    return out


# ---------------------------------------------------------------- the server
def server_config(
    config: Dict[str, Any], set_keys: List[str] = ()
) -> Optional[Dict[str, Any]]:
    """CONFIG GET values of the performance settings and of every setting the run set, without secrets,
    paths or addresses."""
    if not config:
        return None
    want = set(SERVER_CONFIG_KEYS) | {str(k) for k in set_keys}
    return {
        k: str(config[k])
        for k in sorted(want)
        if k in config and not (set(k.split("-")) & SECRET_WORDS)
    }


def build_info(
    info: Dict[str, Any], run: Optional[Run], executable: Optional[str], sha: str
) -> Dict[str, Any]:
    """The server build: its version and build settings from INFO, the binary's sha256, and the make
    arguments and SOURCE_DATE_EPOCH VPB's builder stamped into the tree (valkey_build.py), read on the server's
    host.
    """
    settings = {
        k: str(info[src])
        for k, src in (
            ("malloc", "mem_allocator"),
            ("bits", "arch_bits"),
            ("compiler", "gcc_version"),
            ("multiplexing", "multiplexing_api"),
            ("monotonic_clock", "monotonic_clock"),
            ("git_dirty", "valkey_git_dirty"),
        )
        if info.get(src) not in (None, "")
    } or None
    digest, args, epoch = None, None, None
    exe = executable or info.get("executable")
    if run and exe:
        rc, out, _ = run(f"sha256sum {shlex.quote(str(exe))}", 60)
        if rc == 0 and re.match(r"^[0-9a-f]{64}\s", out):
            digest = out.split()[0]
        tree = shlex.quote(os.path.dirname(os.path.dirname(str(exe))))
        rc, out, _ = run(
            f"p=$(git -C {tree} rev-parse --git-path vpb-build-stamp 2>/dev/null) && "
            f'cd {tree} && cat "$p" 2>/dev/null',
            30,
        )
        m = re.match(
            r"^([0-9a-f]{40}) tls=(\w+)(?: sde=(\d*))? args=(.*)$", out.strip()
        )
        if m and m.group(1) == sha:
            args = [f"BUILD_TLS={m.group(2)}"] + m.group(4).split()
            epoch = int(m.group(3)) if m.group(3) else None
    return {
        "version": info.get("valkey_version") or info.get("redis_version"),
        "source_date_epoch": epoch,
        "settings": settings,
        "args": args,
        "binary_sha256": digest,
    }


def network_path(same_host: bool, loopback: bool, tls: bool = False) -> str:
    if same_host and loopback:
        path = "loopback"
    elif same_host:
        path = "same host, non-loopback address"
    else:
        path = "network, separate hosts"
    return path + (", TLS" if tls else "")


def pinning(server_cpus: Optional[str], client_cpus: Optional[str]) -> str:
    return (
        f"server CPUs {cpu_list(server_cpus) or 'not recorded'}, "
        f"client CPUs {cpu_list(client_cpus) or 'not recorded'}"
    )


def _ranges(cpus: List[int]) -> str:
    ranges, start = [], None
    for i, c in enumerate(cpus):
        if start is None:
            start = c
        if i + 1 == len(cpus) or cpus[i + 1] != c + 1:
            ranges.append(f"{start}-{c}" if c != start else str(c))
            start = None
    return ",".join(ranges)


def cpu_list(cpus: Optional[str]) -> Optional[str]:
    """A CPU list in its shortest form: '60,61-61,61' -> '60-61'; anything unparsable as it is."""
    if not cpus:
        return None
    seen = set()
    try:
        for part in str(cpus).replace(" ", "").split(","):
            a, _, b = part.partition("-")
            seen.update(range(int(a), int(b or a) + 1))
    except ValueError:
        return str(cpus)
    return _ranges(sorted(seen))


def cpu_count(cpus: Optional[str]) -> Optional[int]:
    """'0-8' -> 9, '0,2-3' -> 3."""
    listed = cpu_list(cpus)
    if not listed or not re.match(r"^[\d,-]+$", listed):
        return None
    return sum(
        int(b or a) - int(a) + 1
        for a, _, b in (p.partition("-") for p in listed.split(","))
    )


def own_cpus() -> Optional[str]:
    """This process's CPU affinity as a list ('60-63')."""
    try:
        return _ranges(sorted(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        return None


def config_get(call: Callable[..., Any], set_keys: List[str] = ()) -> Dict[str, Any]:
    """CONFIG GET of the wanted settings only, so no secret is ever read; one key at a time for a server
    that takes a single pattern."""
    want = sorted(set(SERVER_CONFIG_KEYS) | {str(k) for k in set_keys})
    want = [k for k in want if not (set(k.split("-")) & SECRET_WORDS)]

    def pairs(got):
        return dict(zip(got[::2], got[1::2])) if isinstance(got, list) else got or {}

    out: Dict[str, Any] = {}
    try:
        out.update(pairs(call(*want)))
    except Exception:  # noqa: BLE001 - an older server takes one pattern per CONFIG GET
        for k in want:
            try:
                out.update(pairs(call(k)))
            except Exception:  # noqa: BLE001 - a setting this server does not have
                pass
    return out


def commit_time(run: Optional[Run], tree: Optional[str], sha: str) -> Optional[str]:
    if not run or not tree:
        return None
    rc, out, _ = run(f"git -C {shlex.quote(tree)} log -1 --format=%cI {sha}", 30)
    if rc:
        return None
    return out.strip() or None


def server_side(
    info: Dict[str, Any],
    config: Dict[str, Any],
    *,
    run: Optional[Run],
    sha: str,
    set_keys: List[str] = (),
    executable: Optional[str] = None,
    peer: Optional[str] = None,
    instance_type: Optional[str] = None,
) -> Dict[str, Any]:
    """The server's facts: its host (read with HOST_SCRIPT on the server's host when run reaches it, else the
    kernel and architecture INFO reports), its build and the settings it runs with."""
    pid = info.get("process_id")
    if run:
        host, cpus = collect_host(
            run, pid=int(pid) if str(pid).isdigit() else None, peer=peer
        )
    else:
        host, cpus = host_from_info(info), None
    if host["instance_type"] is None and instance_type:
        host["instance_type"] = instance_type
    return {
        "host": host,
        "cpus": cpus,
        "build_info": build_info(info, run, executable, sha),
        "server_config": server_config(config, set_keys),
    }


def server_facts(
    run: Run,
    info: Dict[str, Any],
    sha: str,
    *,
    tree: Optional[str] = None,
    peer: Optional[str] = None,
) -> Dict[str, Any]:
    """One build's entry in a server-facts file: what server_side reads over ssh, read on the server's own host
    while that build's server runs (its host and CPUs, the build, the commit time). tree: the build's checkout,
    default the one its executable sits in."""
    pid = info.get("process_id")
    host, cpus = collect_host(
        run, pid=int(pid) if str(pid).isdigit() else None, peer=peer
    )
    exe = info.get("executable")
    tree = tree or (os.path.dirname(os.path.dirname(exe)) if exe else None)
    return {
        "host": host,
        "cpus": cpus,
        "build_info": build_info(info, run, exe, sha),
        "time": commit_time(run, tree, sha),
    }


def read_server_facts(path) -> Dict[str, Dict[str, Any]]:
    """A server-facts file: commit SHA -> its server_facts() entry. Raises ValueError on anything else."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"{path}: not a server-facts file: {e}") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: not a server-facts file")
    out = {}
    for sha, e in doc.items():
        ok = (
            SHA.match(str(sha))
            and isinstance(e, dict)
            and isinstance(e.get("host"), dict)
            and not set(e["host"]) - set(HOST_KEYS)
            and isinstance(e.get("build_info"), dict)
            and isinstance(e.get("cpus"), (str, type(None)))
            and isinstance(e.get("time"), (str, type(None)))
        )
        if not ok:
            raise ValueError(f"{path}: bad entry for {sha!r}")
        out[sha] = {
            "host": {k: e["host"].get(k) for k in HOST_KEYS},
            "cpus": e["cpus"],
            "build_info": {
                k: e["build_info"].get(k)
                for k in ("version", "source_date_epoch", *BUILD_FACT_KEYS)
            },
            "time": e["time"],
        }
    return out


def with_server_facts(facts: Dict[str, Any], entry: Dict[str, Any]) -> Dict[str, Any]:
    """Run facts with the server's host, CPUs, make arguments and binary sha256 from its server-facts entry. The
    version and build settings stay the ones this run's server reported in INFO; a version that differs from the
    entry's means another binary, a ValueError."""
    b, e = dict(facts["build_info"]), entry["build_info"]
    if b.get("version") and e.get("version") and b["version"] != e["version"]:
        raise ValueError(
            f"the server runs {b['version']}, its server facts say {e['version']}"
        )
    for k in (
        "args",
        "binary_sha256",
        "source_date_epoch",
    ):  # read on the server's host
        if e.get(k) is not None:
            b[k] = e[k]
    for k in ("version", "settings"):  # INFO's, unless it said nothing
        if b.get(k) is None:
            b[k] = e.get(k)
    host = dict(entry["host"])
    if host.get("instance_type") is None:
        host["instance_type"] = facts["server_host"].get("instance_type")
    cpus = entry["cpus"] or facts.get("server_cpus")
    out = dict(facts, server_host=host, server_cpus=cpus, build_info=b)
    if facts.get("setup") is not None and cpus != facts.get("server_cpus"):
        # the entry names the CPUs the server really ran on, so the pinning and cores the run's cells share
        # follow them; one the cells do not share is null here and each cell's own, and stays as it is
        fresh = setup_of(out)
        out["setup"] = {
            k: fresh[k] if v is not None and k in ("pinning", "cores") else v
            for k, v in facts["setup"].items()
        }
    return out


def local_info(port: int, host: str = "127.0.0.1") -> Dict[str, str]:
    """INFO of a server on this host, over a plain socket. shortcut: no AUTH or TLS, add them when a server
    that needs them is benchmarked this way."""
    with socket.create_connection((host, port), timeout=10) as s:
        s.sendall(b"*1\r\n$4\r\nINFO\r\n")
        f = s.makefile("rb")
        head = f.readline()
        if not head.startswith(b"$"):
            raise ValueError(f"INFO failed: {head.decode(errors='replace').strip()}")
        body = f.read(int(head[1:]))
    return dict(
        line.split(":", 1)
        for line in body.decode(errors="replace").splitlines()
        if ":" in line and not line.startswith("#")
    )


# ---------------------------------------------------------------- run facts
def add_arguments(p, benchmark: bool = True) -> None:
    """The options every runner takes for its results. benchmark: also the options only benchmark.py takes
    (matrix_runner.py names its server host, reads its builds and pairs its reps itself).
    """
    p.add_argument(
        "--data-set",
        default="community",
        type=_data_set,
        help="data set of the results: official-ci, community, curated:<owner>, "
        "fork:<owner>/<repo> or a published data set name (dashboards/explorer/README.md) "
        "(default community)",
    )
    p.add_argument(
        "--unit",
        default=None,
        type=_unit,
        help="session unit these reps are measured in: one pod's run in one launch, e.g. m035-P01 "
        "(default: none, and a side's reps then read as one session per data set)",
    )
    p.add_argument(
        "--ref",
        default=None,
        help="branch or tag the builds come from, for the results, used only when neither the build's "
        f"checkout (its own branch, or a branch at the commit) nor a {BUILD_INFO_FILE} beside the binary "
        "can say; else, on benchmark.py, a --commits value that is not a SHA",
    )
    if benchmark:
        p.add_argument(
            "--server-ssh",
            default=None,
            help="ssh target of a server on another host, so its host facts and binary are read there "
            "for the results (a server on this host is read here)",
        )
        p.add_argument(
            "--server-instance-type",
            default=None,
            type=_instance_type,
            help="instance type of a server on another host when it cannot be read there",
        )
        p.add_argument(
            "--server-facts",
            default=None,
            help="server-facts file of a server on a host this client cannot ssh to, written there at setup "
            "(python vpb_result.py server-facts); its entry for the commit gives the server's host facts, CPUs, "
            "binary sha256 and make arguments",
        )


def _data_set(value: str) -> str:
    if not schema.DATA_SET.match(value):
        raise ValueError(f"not a data set: {value!r}")
    return value


def _unit(value: str) -> str:
    """One pod's run in one launch, the session unit a rep records (m035-P01): the unit the explorer reads a
    side's between-session spread over. A label the driver is given, naming no host and no instance.
    """
    if not schema.UNIT.match(value):
        raise ValueError(f"not a session unit: {value!r}")
    return value


def _session_id(value: str) -> str:
    """A runner's own label for the sitting it is running (scenario.py --session-id), which its summary.json
    records and no result file carries."""
    if not SESSION_ID.match(value):
        raise ValueError(f"not a session id: {value!r}")
    return value


def _instance_type(value: str) -> str:
    if not INSTANCE_TYPE.match(value):
        raise ValueError(f"not an instance type: {value!r}")
    return value


def _git(path: Path, *args: str) -> Optional[str]:
    try:
        p = subprocess.run(
            ["git", "-C", str(path), *args], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode:
        return None
    return p.stdout.strip() or None


def github_repo(path: Path) -> Optional[str]:
    """owner/name of a checkout's GitHub origin, or None."""
    m = GITHUB_REMOTE.search(_git(path, "remote", "get-url", "origin") or "")
    return m.group(1) if m else None


def _tree_git(run: Run, tree: str, args: str, timeout: float = 30) -> Optional[str]:
    rc, out, _ = run(f"git -C {shlex.quote(tree)} {args}", timeout)
    return (out.strip() or None) if rc == 0 else None


def checkout_repo(run: Optional[Run], tree: Optional[str]) -> Optional[str]:
    """owner/name of the GitHub repository a checkout was cloned from: its origin remote, read in the checkout
    itself (over run, so a tree on the server's host is read there). None when the checkout cannot say.
    """
    if not run or not tree:
        return None
    m = GITHUB_REMOTE.search(_tree_git(run, tree, "remote get-url origin") or "")
    return m.group(1) if m else None


def checkout_ref(run: Optional[Run], tree: Optional[str], sha: str) -> Optional[str]:
    """The branch a checkout's commit was taken from: the branch HEAD is on, else (a detached checkout) a tag
    or an origin branch at the commit, else an origin branch that holds it, shortest name first. None when the
    checkout cannot say. A commit is never looked up by SHA anywhere else: GitHub answers a fork's commit
    through its parent repository, which names the wrong repository."""
    if not run or not tree:
        return None
    head = _tree_git(run, tree, "symbolic-ref --quiet --short HEAD")
    if head:
        return head
    rev = shlex.quote(str(sha))
    # the format is quoted: these commands go through a shell, here or over ssh
    refs = f"{shlex.quote('--format=%(refname:short)')} refs/heads refs/remotes/origin"
    for args in (
        f"tag --points-at {rev}",
        f"for-each-ref --points-at {rev} {refs}",
        f"for-each-ref --contains {rev} {refs}",
    ):
        names = [
            n.split("/", 1)[1] if n.startswith("origin/") else n
            for n in (_tree_git(run, tree, args) or "").split()
            if n and n != "origin/HEAD"
        ]
        if names:
            return sorted(names, key=lambda n: (len(n), n))[0]
    return None


def installed_build(run: Optional[Run], executable: Optional[str]) -> Dict[str, str]:
    """What a binary that is not part of a checkout says it was built from: the build-info.json beside it,
    read over run so a binary on the server's host is read there. A build shipped as a bare file (copied to
    the host, no clone) has no checkout to ask, so whoever installs it writes

        {"repo": "<owner>/<name>", "ref": "<branch or tag>"}

    beside the binary. Both keys are optional and must be non-empty strings; a file that is not JSON, not an
    object, or holds anything else is logged as an error and ignored. Empty when there is no such file.
    """
    if not run or not executable:
        return {}
    path = os.path.join(os.path.dirname(executable), BUILD_INFO_FILE)
    rc, out, _ = run(f"cat {shlex.quote(path)}", 10)
    if rc != 0 or not out.strip():
        return {}
    try:
        doc = json.loads(out)
    except ValueError as e:
        logging.error(f"vpb-result: {path} is not JSON, ignored: {e}")
        return {}
    if not isinstance(doc, dict):
        logging.error(f"vpb-result: {path} is not a JSON object, ignored")
        return {}
    said = {}
    for key in ("repo", "ref"):
        value = doc.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            logging.error(
                f"vpb-result: {path}: {key} is not a non-empty string, ignored"
            )
            continue
        said[key] = value.strip()
    if "repo" in said and not GITHUB_REMOTE.search(f"github.com/{said['repo']}"):
        logging.error(f"vpb-result: {path}: repo is not <owner>/<name>, ignored")
        del said["repo"]
    return said


@lru_cache(maxsize=1)
def harness() -> Dict[str, Any]:
    """This checkout of VPB: its GitHub repository and commit."""
    sha = _git(ROOT, "rev-parse", "HEAD")
    return {
        "repo": github_repo(ROOT) or HARNESS_REPO,
        "sha": sha if sha and SHA.match(sha) else None,
    }


def build_ref(
    commit: str, ref: Optional[str], checkout: Optional[Path], sha: Optional[str] = None
) -> Optional[str]:
    """The branch a commit was taken from: the checkout's own branch (checkout_ref), else --ref, else the
    commit argument when it names a branch or tag. None when nothing says, so no result is written.
    """
    branch = checkout_ref(local_run, str(checkout), sha or commit) if checkout else None
    if branch:
        return branch
    if ref:
        return ref
    if commit and commit != "HEAD" and not SHA.match(commit):
        return commit
    return None


def family(cfg: Dict[str, Any]) -> str:
    """Scenario family: the config's test_name, lowercased; the basic commands format is the continuous
    benchmark's."""
    name = cfg.get("test_name")
    return name.strip().lower() if name else "continuous"


def value_type(command: Optional[str]) -> str:
    word = (command or "").split(" ", 1)[0].upper()
    return next((t for t, names in TYPES.items() if word in names), "string")


def harness_config(
    cfg: Dict[str, Any], path: Optional[str]
) -> Tuple[Optional[str], Any]:
    """(the config's path in the harness repo, scenarios/..., or None; the config itself when the path does not
    say it all, and the overrides a run applied to it)."""
    overrides = (cfg.get("scenario_model") or {}).get("overrides")
    if path and Path(path).parts[0] == "scenarios" and (ROOT / path).exists():
        return Path(path).as_posix(), ({"overrides": overrides} if overrides else None)
    drop = {"groups_to_run", "scenario_filter", "server_cpu_ranges"}
    inline = {k: v for k, v in cfg.items() if k not in drop}
    return None, json.loads(json.dumps(inline, default=sorted))


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def setup_of(facts: Dict[str, Any]) -> Dict[str, Any]:
    """A reading's setup: its io-threads, which is an identity field, and the pinning and cores a
    rundef's inputs hold."""
    return {
        "io_threads": facts.get("io_threads"),
        "pinning": pinning(facts.get("server_cpus"), facts.get("client_cpus")),
        "cores": cpu_count(facts.get("server_cpus")),
    }


def binary_of(build: Dict[str, Any], facts: Dict[str, Any]) -> Dict[str, Any]:
    """The binary a reading ran, from the build it names and the build facts read off the server."""
    return reading.binary(build, facts.get("build_info") or {})


def host_of(facts: Dict[str, Any]) -> Dict[str, Any]:
    """The host a reading ran on, from the facts both sides reported."""
    return reading.host(facts.get("server_host") or {}, facts.get("client_host") or {})


def config_entry(config: Tuple[Optional[str], Any]) -> Dict[str, Any]:
    """The config file of a scenario config (harness_config): its path in the harness repo, and the config
    itself when the path does not say it all."""
    return {"path": config[0], "inline": config[1]}


def read_result(
    batch: store.Batch,
    scenario: str,
    cell: Dict[str, Any],
    *,
    build: Dict[str, Any],
    facts: Dict[str, Any],
    config: Tuple[Optional[str], Any],
    reps: List[Dict[str, Any]],
    reproduce: Optional[str],
    key_names: Optional[Dict[str, Any]] = None,
    sampling: Optional[Dict[str, Any]] = None,
    harness_sha: Optional[str] = None,
) -> Dict[str, Any]:
    """One cell's reps as a result, with its binary, host and config added to the batch. facts: ``server_host``,
    ``client_host``, ``server_cpus``, ``client_cpus``, ``build_info``, ``server_config``, ``load_generator``,
    ``network_path``, ``io_threads``. harness_sha: the VPB commit that measured the reps, default this
    checkout's."""
    check_build(build)
    return reading.result(
        batch,
        scenario,
        cell,
        binary_=binary_of(build, facts),
        host_=host_of(facts),
        config_entry=config_entry(config),
        server_config=facts.get("server_config") or None,
        setup=setup_of(facts),
        load_generator=facts.get("load_generator"),
        network_path=facts.get("network_path"),
        harness=harness_sha or harness()["sha"],
        reps=reps,
        reproduce=reproduce,
        key_names=key_names,
        sampling=sampling,
    )


# ---------------------------------------------------------------- benchmark.py
def _worst(rows, field) -> Optional[float]:
    vals = [float(r[field]) for r in rows if r.get(field)]
    return max(vals) if vals else None


# INFO memory fields every measured rep records twice: at the end of the load (mem_load_<field>) and at the end
# of the measured run (mem_run_<field>), so a change in allocation shows in the result beside ops/s.
MEMORY_FIELDS = (
    "used_memory",
    "used_memory_rss",
    "allocator_allocated",
    "allocator_resident",
    "mem_fragmentation_ratio",
)
MEMORY_STAGES = ("load", "run")


def memory_reading(infos: List[Dict[str, Any]], stage: str) -> Dict[str, Any]:
    """mem_<stage>_<field> for MEMORY_FIELDS from the INFO memory of every node of a server: bytes summed over the
    nodes, and the fragmentation ratio a single node reports (over several, their summed rss over their summed
    used_memory). A field no node reports is left out."""
    if stage not in MEMORY_STAGES:
        raise ValueError(f"memory stage {stage!r}")
    out: Dict[str, Any] = {}
    for f in MEMORY_FIELDS[:-1]:
        vals = [int(i[f]) for i in infos if i.get(f) not in (None, "")]
        if vals and len(vals) == len(infos):
            out[f"mem_{stage}_{f}"] = sum(vals)
    ratio = "mem_fragmentation_ratio"
    if len(infos) == 1 and infos[0].get(ratio) not in (None, ""):
        out[f"mem_{stage}_{ratio}"] = round(float(infos[0][ratio]), 3)
    elif len(infos) > 1 and out.get(f"mem_{stage}_used_memory"):
        rss = out.get(f"mem_{stage}_used_memory_rss")
        if rss is not None:
            out[f"mem_{stage}_{ratio}"] = round(
                rss / out[f"mem_{stage}_used_memory"], 3
            )
    return out


# metrics measure() derives itself from differently named row fields
BUILTIN_ROW_METRICS = {
    "ops",
    "server_ops",
    "avg_ms",
    "p50_ms",
    "p95_ms",
    "p99_ms",
    "p999_ms",
    "bytes_per_key",
}


def measure(
    rows: List[Dict[str, Any]], windowed: bool = False
) -> Tuple[Dict[str, Any], bool, Optional[str]]:
    """Metric values and validity of one scenario in one invocation. The rows of the parallel clients of a
    mixed scenario belong together: client ops/s are summed, latency is the worst row, and the server-side
    rate, read over the window, is the first row's."""
    first = rows[0]
    why = next((r.get("error") for r in rows if r.get("error")), None)
    if not all(r.get("status", "success") == "success" for r in rows):
        ok, why = False, why or "failed"
    elif "window_complete" in first and not first["window_complete"]:
        ok, why = False, "measurement window incomplete"
    elif first.get("window_error_replies"):
        ok, why = False, f"{first['window_error_replies']} error replies in the window"
    elif "window_complete" in first and not first.get("server_ops_s"):
        ok, why = False, "no server-side rate"
    else:
        ok = True
    vals = {
        "ops": sum(float(r.get("rps") or 0) for r in rows) or None,
        "avg_ms": _worst(rows, "avg_latency_ms"),
        "p50_ms": _worst(rows, "p50_latency_ms"),
        "p95_ms": _worst(rows, "p95_latency_ms"),
        "p99_ms": _worst(rows, "p99_latency_ms"),
    }
    if windowed or first.get("server_ops_s") is not None:
        vals["server_ops"] = first.get("server_ops_s")
    # populate_bytes_per_key includes the server's fixed memory, so it means something only over many keys
    if (first.get("populate_keys") or 0) >= 1000:
        vals["bytes_per_key"] = first.get("populate_bytes_per_key")
    # any other defined metric a scenario step measured onto the row (after_populate, after_run)
    for k in cells.METRICS:
        if k not in vals and k not in BUILTIN_ROW_METRICS and first.get(k) is not None:
            vals[k] = first[k]
    return {k: v for k, v in vals.items() if v is not None}, ok, why


def _cell(cfg, inv) -> Dict[str, Any]:
    """The fields that define the cell of one invocation of a scenario."""
    sc, rows, group = inv["scenario"], inv["rows"], inv.get("group")
    first = rows[0]
    fam = family(cfg)
    if "set_matrix" in cfg:
        shape_id, mix, cmd, ptag = sc["id"].split(".")
        sh = cfg["set_matrix"]["shapes"][shape_id]
        return {
            "id": sc["id"],
            "family": fam,
            "command": cmd,
            "command_line": " | ".join(r["command"] for r in rows),
            "shape": {
                "type": "set",
                "encoding": sh.get("encoding"),
                "size": sh["members"],
                "size_unit": "members",
            },
            "mix": mix,
            "pipeline": int(ptag[1:]),
        }
    basic = "commands" in cfg
    if sc.get("type") == "mixed":
        line = " | ".join(dict.fromkeys(r["command"] for r in rows if r.get("command")))
    else:
        line = sc.get("command")
    size = first.get("data_size")
    pipe = int(first.get("pipeline") or sc.get("pipeline") or 1)
    if basic:
        # a basic config's compiled scenarios are all named after their command
        cid = f"{sc['id']}-d{size}-p{pipe}-c{first.get('clients')}"
        if len(cfg.get("keyspacelen") or []) > 1:
            cid += f"-k{sc.get('keyspacelen')}"
    elif (cfg.get("scenario_model") or {}).get("cell"):
        # a one-group scenario config: the cell is the config and sweep point; its base, when another, is the cell
        # Compare pairs it with on a build that ran only the base
        cid = sc["id"]
    else:
        cid = f"{group}.{sc['id']}"
    base = (cfg.get("scenario_model") or {}).get("base")
    return {
        "id": cid,
        **({"base": base} if base and base != cid and not basic else {}),
        "family": fam,
        "command": sc["test"].lower() if "test" in sc else cid.lower(),
        "command_line": line,
        "shape": {
            "type": value_type(sc.get("test") or line),
            "encoding": None,
            "size": size,
            "size_unit": "B",
        },
        "mix": "none",
        "pipeline": pipe,
    }


def keyspace(cfg: Dict[str, Any], sc: Dict[str, Any]) -> Optional[int]:
    """The keys a scenario's cell works on: its keyspacelen, else the config's one keyspacelen, else for a set
    matrix its shape's population; None when the config does not say."""
    v = sc.get("keyspacelen")
    if v is None:
        ks = cfg.get("keyspacelen")
        v = ks[0] if isinstance(ks, list) and len(ks) == 1 else ks
    if v is None and "set_matrix" in cfg:
        shape = (cfg["set_matrix"].get("shapes") or {}).get(
            str(sc.get("id", "")).split(".")[0]
        ) or {}
        v = shape.get("population")
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def benchmark_cells(
    cfg: Dict[str, Any],
    invocations: List[Dict[str, Any]],
    data_set: str,
    unit: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """The cells benchmark.py invocations measured, each with the reps it made of that cell.

    invocations: one per scenario run, ``{"scenario", "group", "rows", "time", "rep"}``, with the metric rows
    it wrote to metrics.json. Reps of a cell are numbered in order unless an invocation gives its own.
    """
    out: Dict[str, Dict[str, Any]] = {}
    for inv in invocations:
        if not inv["rows"]:
            continue
        cell = _cell(cfg, inv)
        # a scenario with a window measures server-side throughput, so a failed rep of it still counts there
        windowed = inv["scenario"].get("window", cfg.get("window")) is not None
        vals, ok, why = measure(inv["rows"], windowed)
        # the parallel clients of a mixed scenario add up; other rows of one invocation share theirs
        rows = (
            inv["rows"] if inv["scenario"].get("type") == "mixed" else inv["rows"][:1]
        )
        cell["clients"] = sum(int(r.get("clients") or 0) for r in rows)
        cell["keyspace"] = keyspace(cfg, inv["scenario"])
        c = out.setdefault(cell["id"], dict(cell, reps=[]))
        n = inv.get("rep") or len(c["reps"]) + 1
        c["reps"].append(
            cells.rep(
                n,
                vals,
                t=inv.get("time"),
                ok=ok,
                why=why,
                data_set=data_set,
                unit=unit,
                series=inv.get("series"),
                pair=inv.get("pair"),
            )
        )
    for c in out.values():  # a cell's reps are 1..n in its own result
        for i, r in enumerate(sorted(c["reps"], key=lambda r: r["rep"])):
            r["rep"] = i + 1
        c["reps"].sort(key=lambda r: r["rep"])
    return list(out.values())


def benchmark_reproduce(h, b, config, rerun: str) -> str:
    cfg = config[0] or "config.json"
    saved = "" if config[0] else " (harness.config_inline saved as config.json)"
    return (
        f"git clone https://github.com/{h['repo']} vpb && cd vpb && git checkout {h['sha'] or '<harness commit>'}"
        f" && pip install -r requirements.txt && git clone https://github.com/{b['repo']} ../valkey"
        f" && git -C ../valkey checkout {b['sha']} && python benchmark.py --commits {b['sha']}"
        f" --repository {b['repo']} --valkey-path ../valkey --config {cfg} --runs 1 {rerun}".rstrip()
        + saved
    )


def benchmark_results(
    cfg: Dict[str, Any],
    invocations: List[Dict[str, Any]],
    *,
    data_set: str,
    unit: Optional[str] = None,
    build: Dict[str, Any],
    config: Tuple[Optional[str], Any],
    facts: Dict[str, Any],
    rerun: str = "",
    reproduce: Optional[str] = None,
    harness_: Optional[Dict[str, Any]] = None,
) -> store.Batch:
    """The results of benchmark.py invocations of one build on one setup: one per cell they measured, with the
    binary, host and config they ran on. facts: ``server_host``, ``client_host``, ``server_cpus``,
    ``client_cpus``, ``build_info``, ``server_config``, ``load_generator``, ``network_path``, ``io_threads``.
    reproduce replaces the benchmark.py command line (scenario.py runs give their own). harness_: the VPB
    ``{"repo", "sha"}`` that measured them, default this checkout (import_metrics names the one a run recorded).
    """
    batch = store.Batch()
    h = harness_ or harness()
    line = reproduce or benchmark_reproduce(h, build, config, rerun)
    docs = [
        read_result(
            batch,
            family(cfg),
            cell,
            build=build,
            facts=facts,
            config=config,
            reps=cell.pop("reps"),
            reproduce=line,
            key_names=cfg.get("key_names"),
            harness_sha=h["sha"],
        )
        for cell in benchmark_cells(cfg, invocations, data_set, unit)
    ]
    reading.collect(batch, docs)
    return batch


# ---------------------------------------------------------------- matrix_runner.py
def _matrix_cell(cell: Dict[str, Any], fam: str) -> Dict[str, Any]:
    p = cell["point"]
    line = " | ".join(c["command"] for c in cell["commands"])
    t = value_type(cell["commands"][0]["command"])
    size_key = MATRIX_SIZES.get(t)
    ttl = p.get("ttl_range")
    return {
        "id": cell["id"],
        "family": fam,
        "command": cell["template"],
        "command_line": line,
        "shape": {
            "type": t,
            "encoding": None,
            "size": p.get(size_key) if size_key else cell.get("value_size"),
            "size_unit": "members" if size_key else "B",
        },
        "mix": f"key ttl {ttl[0]}-{ttl[1]} s" if ttl else "none",
        "pipeline": int(cell["pipeline"]),
        "clients": int(cell["connections"]),
    }


MATRIX_METRICS = {
    "server_ops": "server_ops_s",
    "ops": "generator_ops_s",
    "p50_ms": "p50_ms",
    "p99_ms": "p99_ms",
    "p999_ms": "p999_ms",
}


def matrix_results(
    cfg: Dict[str, Any],
    cells_: List[Dict[str, Any]],
    rows: List[Dict[str, Any]],
    manifest: Dict[str, Any],
    *,
    data_set: str,
    unit: Optional[str] = None,
    repository: Optional[str],
    ref: Optional[str] = None,
    server_cpus: Dict[str, Optional[str]],
    client_cpus: Optional[str],
    network: str,
    sampling: Optional[Dict[str, Any]] = None,
) -> store.Batch:
    """The results of a matrix run: one per build and cell, with the binaries, hosts and config they ran on.

    manifest["vpb_hosts"] holds the server's and each generator host's facts (preflight), and each rep row its
    server's build and CONFIG GET (run_rep). server_cpus: cell id -> the server's CPUs; network:
    network_path() of the run; sampling: the run's per-second sampling (sources and the sampler thread's CPU),
    None when it was not sampled.
    """
    h = harness()
    fam = family(cfg)
    vh = manifest.get("vpb_hosts") or {}
    server_host = vh.get("server") or dict.fromkeys(HOST_KEYS)
    gens = vh.get("generators") or []
    client_host = merge_hosts(gens) if gens else dict.fromkeys(HOST_KEYS)
    # every cell's definition is in the config file, so a window run names its scenario, not its set
    config = harness_config(cfg, f"scenarios/{cfg['scenario_model']['scenario']}")
    versions = {
        "memtier": manifest.get("memtier") or None,
        "valkey-benchmark": manifest.get("valkey_benchmark") or None,
    }
    by_cell = {c["id"]: c for c in cells_}
    reps_of: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for r in rows:
        if r.get("scenario_id") in by_cell and r.get("commit"):
            reps_of.setdefault((r["build"], r["scenario_id"]), []).append(r)
    batch = store.Batch()
    docs = []
    for (label, cid), reps in reps_of.items():
        spec = by_cell[cid]
        sha = reps[0]["commit"]
        built = next(
            (r["window_server_build"] for r in reps if r.get("window_server_build")), {}
        )
        conf = next(
            (r["window_server_config"] for r in reps if r.get("window_server_config")),
            None,
        )
        tls = bool(spec["point"].get("tls"))
        facts = {
            "server_host": server_host,
            "client_host": client_host,
            "server_cpus": server_cpus.get(cid),
            "client_cpus": client_cpus,
            "build_info": built.get("info")
            or dict.fromkeys(("version", "source_date_epoch", *BUILD_FACT_KEYS)),
            "server_config": conf,
            "load_generator": versions.get(spec["generator"]),
            "network_path": network + (", TLS" if tls and "TLS" not in network else ""),
            "io_threads": int(spec["io_threads"]),
        }
        cell = dict(
            _matrix_cell(spec, fam),
            keyspace=spec["point"].get("keys"),
        )
        reps = sorted(reps, key=lambda r: r["run"])
        build = {
            "repo": built.get("repo") or repository,
            # the repository and branch the build itself names (its checkout, else the build-info file beside
            # its binary), never the --build label or a default; --repository and --ref are used only when
            # neither of those could be read
            "ref": built.get("ref") or ref,
            "sha": sha,
            "time": built.get("time"),
        }
        reproduce = (
            f"git clone https://github.com/{h['repo']} vpb && cd vpb && git checkout {h['sha'] or '<harness commit>'}"
            f" && git clone https://github.com/{build['repo']} ../valkey && git -C ../valkey checkout {sha}"
            f" && make -C ../valkey -j && python matrix_runner.py --scenario {cfg['scenario_model']['scenario']}"
            f" --config {cid}"
            f" --build {label}={sha}:../valkey/src/valkey-server --results-dir results"
            " --server-host <ssh target> --server-bind <server-ip> --target-ip <server-ip>"
            " --generator-hosts <ssh targets>"
        )
        docs.append(
            read_result(
                batch,
                fam,
                cell,
                build=build,
                facts=facts,
                config=config,
                reps=[
                    cells.rep(
                        i + 1,
                        {
                            **{
                                m: r.get(f)
                                for m, f in MATRIX_METRICS.items()
                                if r.get(f) is not None
                            },
                            **{
                                k: r[k]
                                for k in cells.METRICS
                                if k.startswith("mem_") and r.get(k) is not None
                            },
                        },
                        t=r.get("timestamp"),
                        ok=r.get("status") == "ok",
                        why=r.get("error") or r.get("status") or "invalid",
                        data_set=data_set,
                        unit=unit,
                    )
                    for i, r in enumerate(reps)
                ],
                reproduce=reproduce,
                key_names=cfg.get("key_names"),
                sampling=sampling,
            )
        )
    reading.collect(batch, docs)
    return batch


# ---------------------------------------------------------------- metrics.json runs
# What a run facts file may say: what a benchmark.py run of a VPB without this module did not write down.
RUN_FACT_KEYS = (
    "harness",
    "builds",
    "server_host",
    "client_host",
    "io_threads",
    "network_path",
)
BUILD_FACT_FILE_KEYS = ("repo", "ref", "version", "binary_sha256", "settings", "args")
# host facts a metrics.json row records, from the host benchmark.py ran on: the client's
ROW_HOST_FACTS = {
    "arch": "architecture",
    "kernel": "env_kernel_version",
    "os": "env_os",
}


def read_run_facts(path) -> Dict[str, Any]:
    """A run facts file: what a run that wrote only metrics.json did not record, as the run's own notes say.

        {"harness": {"repo": "<owner>/<name>", "sha": "<40 hex>"},          the VPB commit that measured it
         "builds": {"<40 hex>": {"ref": "<branch>", "repo": ..., "version": ..., "binary_sha256": ...}},
         "server_host": {<host fact>: ...}, "client_host": {...},            instance type and the like
         "io_threads": <int>, "network_path": "<network_path()>"}

    Only "harness" and "builds" (with a ref for each build) are required; a fact left out is null. Raises
    ValueError on anything else.
    """
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"{path}: not a run facts file: {e}") from None
    if not isinstance(doc, dict) or set(doc) - set(RUN_FACT_KEYS):
        raise ValueError(
            f"{path}: a run facts file holds only {', '.join(RUN_FACT_KEYS)}"
        )
    h = doc.get("harness")
    if not (
        isinstance(h, dict)
        and SHA.match(str(h.get("sha")))
        and GITHUB_REMOTE.search(f"github.com/{h.get('repo')}")
    ):
        raise ValueError(f"{path}: harness needs a repo <owner>/<name> and a full sha")
    builds = doc.get("builds")
    if not isinstance(builds, dict) or not builds:
        raise ValueError(f"{path}: builds names no build")
    for sha, b in builds.items():
        if (
            not SHA.match(sha)
            or not isinstance(b, dict)
            or set(b) - set(BUILD_FACT_FILE_KEYS)
        ):
            raise ValueError(f"{path}: bad build entry {sha!r}")
        if not b.get("ref"):
            raise ValueError(f"{path}: build {sha} names no ref")
    for side in ("server_host", "client_host"):
        if set(doc.get(side) or {}) - set(HOST_KEYS):
            raise ValueError(f"{path}: {side} holds a field that is not a host fact")
    io = doc.get("io_threads")
    if io is not None and (not isinstance(io, int) or isinstance(io, bool) or io < 1):
        raise ValueError(f"{path}: io_threads is not a positive integer")
    return doc


def _agree(what: str, recorded: Any, said: Any) -> Any:
    """The value the run recorded, else the facts file's; the two differing is a ValueError."""
    if recorded not in (None, "") and said not in (None, "") and recorded != said:
        raise ValueError(
            f"{what}: the run recorded {recorded!r}, the run facts say {said!r}"
        )
    return recorded if recorded not in (None, "") else said


def block_of(root: Path, path: Path, blocks: Optional[str]) -> Optional[str]:
    """The block a run's metrics.json ran in: the first directory between the run directory and the file whose
    name matches the blocks pattern, else None. Both builds of a block ran back to back on the same servers, so
    the block is the pair id their reps share."""
    if not blocks:
        return None
    for part in path.relative_to(root).parts[:-1]:
        if re.fullmatch(blocks, part):
            if not schema.PAIR.match(part):
                raise ValueError(f"{path}: block {part!r} is not a label")
            return part
    raise ValueError(f"{path}: no directory matches the blocks pattern {blocks!r}")


def metrics_invocations(
    root: Path, blocks: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Every benchmark.py invocation under a run directory, one per scenario per metrics.json, in path order:
    ``{"scenario", "group", "rows", "time", "path", "pair"}``. The rows of one scenario in one file are its
    parallel clients, so more than one makes it a mixed scenario. blocks: block_of's pattern.
    """
    out = []
    for path in sorted(Path(root).rglob("metrics.json")):
        pair = block_of(Path(root), path, blocks)
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            raise ValueError(f"{path}: not a metrics.json row list")
        by: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            if isinstance(r, dict) and r.get("scenario") and r.get("commit"):
                by.setdefault(str(r["scenario"]), []).append(r)
        for sid, rs in by.items():
            sc = {"id": sid, **({"type": "mixed"} if len(rs) > 1 else {})}
            # shortcut: metrics.json records no start time (its timestamp is the commit's), so a rep's t is null;
            # read one from the run's own log if a page ever needs the order reps ran in
            out.append(
                {
                    "scenario": sc,
                    "group": rs[0].get("group"),
                    "rows": rs,
                    "time": None,
                    "path": path,
                    "pair": pair,
                }
            )
    return out


def metrics_facts(
    rows: List[Dict[str, Any]], cfg: Dict[str, Any], run_facts: Dict[str, Any]
) -> Dict[str, Any]:
    """The facts of one build's invocations, from what their metrics.json rows recorded and, for what they did
    not, the run facts file."""
    first = rows[0]

    def one(field):
        vals = {r.get(field) for r in rows if r.get(field) not in (None, "")}
        if len(vals) > 1:
            raise ValueError(
                f"the rows of one build record {field} as {sorted(map(str, vals))}"
            )
        return next(iter(vals), None)

    client = dict.fromkeys(HOST_KEYS)
    client.update(run_facts.get("client_host") or {})
    for k, field in ROW_HOST_FACTS.items():
        client[k] = _agree(f"client {k}", one(field), client.get(k))
    server = dict.fromkeys(HOST_KEYS)
    server.update(run_facts.get("server_host") or {})
    entry = run_facts["builds"].get(first["commit"]) or {}
    set_keys = {
        **(cfg.get("custom-server-configs") or {}),
        **(first.get("config_set") or {}),
    }
    tls = bool(first.get("tls"))
    path = run_facts.get("network_path")
    if path and tls and "TLS" not in path:
        path += ", TLS"
    return {
        "server_host": server,
        "client_host": client,
        "server_cpus": one("env_server_cpu_range"),
        "client_cpus": one("env_client_cpu_range"),
        "build_info": {
            "version": entry.get("version"),
            "source_date_epoch": None,
            "settings": entry.get("settings"),
            "args": entry.get("args"),
            "binary_sha256": entry.get("binary_sha256"),
        },
        # the settings the run set itself; it read no CONFIG GET
        "server_config": server_config(set_keys, list(set_keys)) or None,
        "load_generator": one("env_benchmark_tool_version"),
        "network_path": path,
        "io_threads": run_facts.get("io_threads"),
    }


def import_metrics(
    roots: List[Path],
    cfg: Dict[str, Any],
    run_facts: Dict[str, Any],
    *,
    data_set: str,
    blocks: Optional[str] = None,
) -> List[store.Batch]:
    """The results of benchmark.py runs that wrote only metrics.json, one batch per session unit and build.

    roots: one run directory per session unit (one pod's run in one launch), named by that unit, holding the
    run's metrics.json files at any depth. cfg: the config the run measured with. run_facts: read_run_facts.
    Every rep records its root's name as its unit, so the sessions stay apart in the interval. blocks: a
    pattern for the directory in each file's path that names the block it ran in (block_of), for a run that
    ran both builds of each block back to back on the same servers; each rep then records it as its pair.
    """
    h = run_facts["harness"]
    rerun = "--mode client --use-running-server --target-ip <server-ip>"
    config = harness_config(cfg, None)
    out = []
    for root in roots:
        unit = _unit(Path(root).name)
        by_sha: Dict[str, List[Dict[str, Any]]] = {}
        for inv in metrics_invocations(Path(root), blocks):
            by_sha.setdefault(inv["rows"][0]["commit"], []).append(inv)
        for sha, invs in sorted(by_sha.items()):
            rows = [r for inv in invs for r in inv["rows"]]
            entry = run_facts["builds"].get(sha)
            if entry is None:
                raise ValueError(f"{root}: the run facts name no build {sha}")
            repos = {r.get("repository") for r in rows if r.get("repository")}
            if len(repos) > 1:
                raise ValueError(
                    f"{root}: build {sha} records repositories {sorted(repos)}"
                )
            times = {r.get("timestamp") for r in rows if r.get("timestamp")}
            build = {
                "repo": _agree(
                    f"build {sha} repo", next(iter(repos), None), entry.get("repo")
                ),
                "ref": entry["ref"],
                "sha": sha,
                # upstream benchmark.py stamps every row with the commit's time
                "time": next(iter(times)) if len(times) == 1 else None,
            }
            out.append(
                benchmark_results(
                    cfg,
                    invs,
                    data_set=data_set,
                    unit=unit,
                    build=build,
                    config=config,
                    facts=metrics_facts(rows, cfg, run_facts),
                    rerun=rerun,
                    harness_=h,
                )
            )
    return out


def server_build(
    info: Dict[str, Any], run: Optional[Run], executable: Optional[str], sha: str
) -> Dict[str, Any]:
    """A matrix rep's record of its server build: build_info, the commit time, and the repository and branch
    it was built from -- what its checkout says (the tree the binary sits in, read on the server's host),
    else the build-info.json beside the binary (installed_build), for a binary shipped as a bare file.
    """
    tree = os.path.dirname(os.path.dirname(executable)) if executable else None
    repo, ref = checkout_repo(run, tree), checkout_ref(run, tree, sha)
    said = installed_build(run, executable) if not (repo and ref) else {}
    return {
        "info": build_info(info, run, executable, sha),
        "time": commit_time(run, tree, sha),
        "repo": repo or said.get("repo"),
        "ref": ref or said.get("ref"),
    }


# ---------------------------------------------------------------- files
def _dump(path: Path, doc: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    tmp.replace(path)


def check_build(build: Dict[str, Any]) -> None:
    """Raise when a reading cannot say which repository, branch and commit its build came from. A result names
    what the build's checkout said; a build it cannot identify is not written at all."""
    missing = [k for k in ("repo", "ref", "sha") if not (build or {}).get(k)]
    if missing:
        raise ValueError(
            f"the build's {', '.join(missing)} is not known "
            f"(its checkout's origin remote and branch, a {BUILD_INFO_FILE} beside its binary, "
            "or --repository/--ref); no result written"
        )


def write_results(
    results_dir: Path, batch: store.Batch, merge: bool = True
) -> List[Path]:
    """Write a batch to results_dir/vpb-results/, one folder per rundef. With merge, a result already there
    takes the batch's reps as well; without it the batch's result replaces it. Problems are logged, never
    raised: the run's metrics.json stands either way.
    """
    root = Path(results_dir) / RESULTS_DIR
    written = store.write(root, batch, merge_existing=merge)
    for doc in batch.results:
        path = store.result_path(root, doc["rundef"]["fingerprint"])
        for e in schema.check_doc(doc, str(path), None, batch.blobs):
            logging.warning(f"vpb-result: {e}")
    for path in written:
        for hit in idscan.scan(path):
            logging.warning(f"vpb-result: {hit}")
    logging.info(
        f"Wrote {len(batch.results)} results ({sum(len(d['reps']) for d in batch.results)} reps) to {root}"
    )
    return written


def loopback(target: str) -> bool:
    return target in LOOPBACK


# ---------------------------------------------------------------- command line
def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(
        prog="vpb_result.py",
        description="Server facts for the results a runner writes, and results from a run that wrote only "
        "metrics.json.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser(
        "import-metrics",
        help="write the results of benchmark.py runs that wrote only metrics.json (a VPB without this module) "
        "to OUT/vpb-results/",
    )
    m.add_argument(
        "runs",
        nargs="+",
        type=Path,
        help="one run directory per session unit, named by that unit (e.g. m035-P01), with its metrics.json "
        "files at any depth",
    )
    m.add_argument(
        "--config",
        required=True,
        type=Path,
        help="the config file the runs measured with",
    )
    m.add_argument(
        "--facts",
        required=True,
        type=Path,
        help="run facts file: the harness commit, each build's ref, and the host facts the runs did not record "
        "(read_run_facts)",
    )
    m.add_argument(
        "--out",
        required=True,
        type=Path,
        help="results directory; the results go in OUT/vpb-results/",
    )
    m.add_argument(
        "--data-set",
        default="community",
        type=_data_set,
        help="data set of the results (default community)",
    )
    m.add_argument(
        "--blocks",
        default=None,
        help="for a run that ran both builds of each block back to back on the same servers: a pattern for "
        "the directory in each metrics.json path that names its block (e.g. 'b[0-9]+'); each rep records it as "
        "its pair, and Compare reads the comparison over the block ratios",
    )
    f = sub.add_parser(
        "server-facts",
        help="on the server's host, with a build's server running: add its entry to a server-facts file",
    )
    f.add_argument("file", type=Path)
    f.add_argument("--sha", required=True, help="the build's full commit SHA")
    f.add_argument("--host", default="127.0.0.1", help="the server's address here")
    f.add_argument("--port", type=int, default=6379)
    f.add_argument(
        "--tree", default=None, help="the build's checkout (default: its executable's)"
    )
    f.add_argument(
        "--peer", default=None, help="the client's address, to pick the interface"
    )
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if a.cmd == "import-metrics":
        try:
            cfgs = json.loads(a.config.read_text(encoding="utf-8"))
            cfg = cfgs[0] if isinstance(cfgs, list) and len(cfgs) == 1 else cfgs
            if not isinstance(cfg, dict):
                raise ValueError(f"{a.config}: not one config")
            batches = import_metrics(
                a.runs,
                cfg,
                read_run_facts(a.facts),
                data_set=a.data_set,
                blocks=a.blocks,
            )
        except (OSError, ValueError) as e:
            p.error(str(e))
        for batch in batches:
            write_results(a.out, batch)
        return 0
    if not SHA.match(a.sha):
        p.error(f"not a full commit SHA: {a.sha}")
    if a.peer and not PEER.match(a.peer):
        p.error(f"not an address: {a.peer}")
    facts = read_server_facts(a.file) if a.file.exists() else {}
    facts[a.sha] = server_facts(
        local_run, local_info(a.port, a.host), a.sha, tree=a.tree, peer=a.peer
    )
    _dump(a.file, facts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
