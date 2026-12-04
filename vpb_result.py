"""Write a run's results as vpb-result run files (dashboards/explorer/SCHEMA.md), beside its metrics.json.

Every runner calls this module: benchmark.py and scenario.py, through ClientRunner, for the scenarios it runs,
and matrix_runner.py for command-throughput cells. A run file holds one build on one setup with one config: one
fingerprint. Its file is ``<results>/<commit or run name>/vpb-runs/<run id>.json``; a later invocation with the
same fingerprint adds its reps to the same file. metrics.json is unchanged.

Every runner records the same facts, read at run time: the build (repository, ref, commit, commit time, and
from the server's INFO its version and build settings, the binary's sha256 and VPB's make arguments), the
server's settings (CONFIG GET), and for the server's host and the client's host the instance type, CPU model,
microcode, topology, memory, NIC, virtualization, cgroup CPU limit, OS, kernel, boot options and kernel runtime
settings (HOST_SCRIPT, run here or over ssh), plus io-threads, cores, pinning, network path, load generator and
the harness commit. A fact a host cannot report is null. No host identifier is read into a run file.

A server on a host the client cannot ssh to has its facts read there at setup, one entry per build in a
server-facts file (``python vpb_result.py server-facts``), which benchmark.py takes with --server-facts.
--pair-id pairs the reps of builds run back to back on one host pair. ``python vpb_result.py rewrite`` adds
both to run files written without them.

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

from dashboards.explorer import cells, fingerprint, idscan, keynames, schema

RUNS_DIR = "vpb-runs"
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


def sequence_pairs(cid: str, anchor: str, seq) -> List[str]:
    """One pair id per rep of a cell's sequence: the reps of one B group share ``<cell>.<group>``, and an anchor
    rep takes the group after it. An anchor with no group after it (the last one of a cell that starts with the
    anchor, or any of them in a part of a sequence that has no B group yet, as an incremental save sees) gets
    the next unused group number, so it pairs with nothing and no two reps of a build share an id.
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
    out, unused = [], g  # g is the last group number, -1 when the sequence has none
    for i, gi in enumerate(groups):
        if gi is None:
            after = next((x for x in groups[i:] if x is not None), None)
            if after is None:
                unused += 1
                gi = unused
            else:
                gi = after
        out.append(f"{cid}.{gi}")
    return out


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
                for k in ("version", "source_date_epoch", *schema.BUILD_FACT_KEYS)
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
    """The options every runner takes for its run files. benchmark: also the options only benchmark.py takes
    (matrix_runner.py names its server host, reads its builds and pairs its reps itself).
    """
    p.add_argument(
        "--data-set",
        default="community",
        type=_data_set,
        help="data set of the run files: official-ci, community, curated:<owner>, "
        "fork:<owner>/<repo> or a published data set name (dashboards/explorer/README.md) "
        "(default community)",
    )
    p.add_argument(
        "--session-id",
        default=None,
        type=_session_id,
        help="id of the session these runs belong to, for the run files: a driver that shards one session "
        "over several hosts gives every shard the same id, so a reader knows their runs are one sitting "
        "(default: one derived from this invocation's session start). No host name or id in it",
    )
    p.add_argument(
        "--ref",
        default=None,
        help="branch or tag the builds come from, for the run file, used only when neither the build's "
        f"checkout (its own branch, or a branch at the commit) nor a {BUILD_INFO_FILE} beside the binary "
        "can say; else, on benchmark.py, a --commits value that is not a SHA",
    )
    if benchmark:
        p.add_argument(
            "--server-ssh",
            default=None,
            help="ssh target of a server on another host, so its host facts and binary are read there "
            "for the run file (a server on this host is read here)",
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
        p.add_argument(
            "--pair-id",
            default=None,
            type=_pair_id,
            help="pair id of this invocation's reps, the same for every build run back to back on one host "
            "pair, so each cell's reps pair up across those builds' run files (with --runs N: <id>.<run>)",
        )


def _data_set(value: str) -> str:
    if not schema.DATA_SET.match(value):
        raise ValueError(f"not a data set: {value!r}")
    return value


def _session_id(value: str) -> str:
    if not schema.SESSION_ID.match(value):
        raise ValueError(f"not a session id: {value!r}")
    return value


def _pair_id(value: str) -> str:
    if not PAIR_ID.match(value):
        raise ValueError(f"not a pair id: {value!r}")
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
    commit argument when it names a branch or tag. None when nothing says, so the run file is not written.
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


def session_id(session: Optional[str]) -> Optional[str]:
    """The id of the session a run was made in, from when that session started: ``s<start, compact UTC>-<4 hex
    of the start>``, such as ``s20261202t210133z-9b41``. Derived, so every run and both builds of one
    invocation take the same id without being told it; the shards of one driver session run as invocations of
    their own and take the driver's id from --session-id. Holds no host name or id. None for a run with no
    session.
    """
    if not session:
        return None
    try:
        t = datetime.fromisoformat(str(session).replace("Z", "+00:00"))
    except ValueError:
        return None
    stamp = t.astimezone(timezone.utc).strftime("%Y%m%dt%H%M%Sz")
    return f"s{stamp}-{hashlib.sha256(str(session).encode('utf-8')).hexdigest()[:4]}"


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9.]+", "-", str(text).lower()).strip("-.") or "x"


def setup_of(facts: Dict[str, Any]) -> Dict[str, Any]:
    """A cell's setup facts (cells.SETUP_KEYS) from the facts it was measured with."""
    return {
        "io_threads": facts.get("io_threads"),
        "pinning": pinning(facts.get("server_cpus"), facts.get("client_cpus")),
        "cores": cpu_count(facts.get("server_cpus")),
    }


def fingerprint_of(facts: Dict[str, Any]) -> Dict[str, Any]:
    """The run-level fingerprint object (its hash is set by schema.finish). facts["setup"], when given, is the
    setup facts every cell has with one value (cells.split_setup); each other cell carries its own.
    """
    b = facts["build_info"]
    setup = facts["setup"] if facts.get("setup") is not None else setup_of(facts)
    return {
        "hash": None,
        "build": {k: b.get(k) for k in schema.BUILD_FACT_KEYS},
        "server": {k: facts["server_host"].get(k) for k in HOST_KEYS},
        "client": {k: facts["client_host"].get(k) for k in HOST_KEYS},
        "server_config": facts["server_config"],
        "load_generator": facts["load_generator"],
        "network_path": facts["network_path"],
        "pinning": setup.get("pinning"),
        "io_threads": setup.get("io_threads"),
        "cores": setup.get("cores"),
    }


def config_entry(config: Tuple[Optional[str], Any]) -> Tuple[str, Dict[str, Any]]:
    """(its id, the run's configs entry) of a scenario config (harness_config)."""
    entry = {"path": config[0], "inline": config[1]}
    return cells.config_key(entry), entry


def run_hash(run: Dict[str, Any]) -> str:
    """The 8 hex a run's id ends in: of its fingerprint and its session, so two sessions on one setup are two runs."""
    h = run["fingerprint"]["hash"]
    if run.get("session"):
        h = hashlib.sha256(f"{h} {run['session']}".encode("utf-8")).hexdigest()
    return h[:8]


def new_run_id(run: Dict[str, Any], id_parts: List[str]) -> str:
    """'<started date>-<id parts>-<run hash>'."""
    date = (run["started"] or now())[:10]
    return "-".join([date, *map(slug, id_parts), run_hash(run)])[:128]


def run_doc(
    *,
    run_id: Optional[str],
    data_set: str,
    scenario: str,
    session: Optional[str],
    build: Dict[str, Any],
    harness_: Dict[str, Any],
    configs: Dict[str, Dict[str, Any]],
    facts: Dict[str, Any],
    cells_: List[Dict[str, Any]],
    reproduce: str,
    started: Optional[str],
    finished: Optional[str],
    id_parts: List[str] = (),
    key_names: Optional[Dict[str, Any]] = None,
    order: Optional[Dict[str, Any]] = None,
    sampling: Optional[Dict[str, Any]] = None,
    session_id_: Optional[str] = None,
) -> Dict[str, Any]:
    """A vpb-result run file. facts["server_config"] is the settings every cell shares; each cell carries its
    config's id in configs and its own other settings. run_id None: new_run_id(id_parts). key_names: the config's
    declaration of the key names it writes itself (keynames.declaration). order: the run's ABA order
    (matrix_order), on the run of a run that ran ABA so a reader judges its reps by the order they ran in.
    sampling: the per-second sampling of a run that was sampled, its sources and the CPU the sampler thread took.
    session_id_: the session's id, the driver's own when it named one (--session-id), else session_id(session).
    """
    sid = session_id_ or session_id(session)
    run = {
        "id": run_id,
        "data_set": data_set,
        "scenario": scenario,
        "session": session,
        # absent in files written before it, and in a run whose session is not known
        **({"session_id": sid} if sid else {}),
        "started": started,
        "finished": finished,
        "build": {
            "repo": build["repo"],
            "ref": build["ref"],
            "sha": build["sha"],
            "time": build.get("time"),
            "version": facts["build_info"].get("version"),
            "source_date_epoch": facts["build_info"].get("source_date_epoch"),
        },
        "harness": {"repo": harness_["repo"], "sha": harness_["sha"]},
        "configs": configs,
        "fingerprint": fingerprint_of(facts),
        "reproduce": reproduce,
        "key_names": keynames.declaration(key_names),
    }
    if order:
        run["order"] = dict(order)
    if sampling:
        run["sampling"] = dict(sampling)
    doc = schema.finish({"schema": schema.SCHEMA, "run": run, "cells": cells_})
    if run_id is None:
        doc["run"]["id"] = new_run_id(doc["run"], id_parts)
    return doc


# ---------------------------------------------------------------- one run from several writes
CONFIG_ARG = re.compile(r"--config (\S+)")


def merge_reproduce(a: Optional[str], b: Optional[str]) -> Optional[str]:
    """One command for two writes of a run: the same command once; two that differ only in --config, with both
    configs; else each command on its own line."""
    if not a or not b or a == b:
        return a or b
    ma, mb = CONFIG_ARG.search(a), CONFIG_ARG.search(b)
    if (
        ma
        and mb
        and CONFIG_ARG.sub("--config ?", a, 1) == CONFIG_ARG.sub("--config ?", b, 1)
    ):
        names = ",".join(dict.fromkeys(ma.group(1).split(",") + mb.group(1).split(",")))
        return CONFIG_ARG.sub(lambda _: f"--config {names}", a, 1)
    return a if b in a.split("\n") else f"{a}\n{b}"


def merge_key_names(a: Optional[Dict[str, Any]], b: Optional[Dict[str, Any]]):
    """The key names two writes of a run declare: every prefix of either, at the first's index width."""
    if not a or not b or a == b:
        return a or b
    if a.get("index_digits") != b.get("index_digits"):
        logging.warning(
            f"key_names index widths differ: {a} and {b}, keeping the first"
        )
    return dict(a, prefixes=list(dict.fromkeys(a["prefixes"] + b["prefixes"])))


# the fingerprint fields that split between a run and its cells, so two writes that differ only in them are
# still one run: the server settings, and the setup facts a session can set per cell (cells.SETUP_KEYS, named
# cpu_pinning in the fingerprint spec)
PER_CELL_FIELDS = ("server_config", "io_threads", "cores", "cpu_pinning")


def group_key(run: Dict[str, Any]) -> str:
    """What makes two writes one run: the data set, the session (when it started and its id) and every
    fingerprint field but the ones that split between the run and its cells (PER_CELL_FIELDS).
    """
    f = fingerprint.fields(run)
    for k in PER_CELL_FIELDS:
        f.pop(k, None)
    return fingerprint.canonical(
        {
            "fields": f,
            "session": run["session"],
            "session_id": run.get("session_id"),
            "data_set": run["data_set"],
        }
    )


def canonical_order(run: Dict[str, Any]) -> str:
    """A run's recorded order, for comparing two writes of one run."""
    return fingerprint.canonical(run.get("order") or None)


def cell_setup(run: Dict[str, Any], cell: Dict[str, Any]) -> Dict[str, Any]:
    """A cell's whole setup: its run's facts, with the cell's own over them."""
    return {
        **{k: run["fingerprint"][k] for k in cells.SETUP_KEYS},
        **(cell.get("setup") or {}),
    }


def regroup(docs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """One run file of several writes of one run (group_key): every cell once, the reps of a cell in more than one
    joined, the run's server settings and setup facts the ones every cell has with one value and each cell's own
    the rest, the order they all ran in. One write keeps its id, several take new_run_id.
    """
    docs = sorted(docs, key=lambda d: d["run"]["started"] or "")
    if len({group_key(d["run"]) for d in docs}) != 1:
        raise ValueError("regroup: the writes are not of one run")
    if len({canonical_order(d["run"]) for d in docs}) != 1:
        raise ValueError("regroup: the writes ran in different orders")
    seen: Dict[str, str] = {}
    setups: Dict[str, Dict[str, Any]] = {}
    for d in docs:
        for c in d["cells"]:
            if seen.setdefault(c["id"], c["config"]) != c["config"]:
                raise ValueError(f"regroup: cell {c['id']} ran under two configs")
            # one cell measured on two setups (a CI run at io-threads 1 and at 9) is two runs, not one cell's
            # reps: a run holds every cell once
            eff = cell_setup(d["run"], c)
            if setups.setdefault(c["id"], eff) != eff:
                raise ValueError(f"regroup: cell {c['id']} ran on two setups")
    merged: List[Dict[str, Any]] = []
    for d in docs:
        shared = d["run"]["fingerprint"]["server_config"]
        own = copy.deepcopy(d["cells"])
        for c in own:
            c["server_config"] = (
                None
                if shared is None and not c["server_config"]
                else {**(shared or {}), **c["server_config"]}
            )
            # every cell carries its whole setup while the writes merge; split again below
            c["setup"] = cell_setup(d["run"], c)
        merged = cells.merge_cells(merged, own)
    shared, own = cells.split_server_config([c["server_config"] for c in merged])
    for c, o in zip(merged, own):
        c["server_config"] = o
    setup, own_setup = cells.split_setup([c["setup"] for c in merged])
    for c, o in zip(merged, own_setup):
        if o:
            c["setup"] = o
        else:
            c.pop("setup", None)
    run = copy.deepcopy(docs[0]["run"])
    for d in docs[1:]:
        r = d["run"]
        run["configs"].update(r["configs"])
        run["reproduce"] = merge_reproduce(run["reproduce"], r["reproduce"])
        run["key_names"] = merge_key_names(run["key_names"], r["key_names"])
    times = [d["run"]["started"] for d in docs if d["run"]["started"]]
    ends = [d["run"]["finished"] for d in docs if d["run"]["finished"]]
    run["started"] = min(times) if times else None
    run["finished"] = max(ends) if ends else None
    run["fingerprint"]["server_config"] = shared
    for k in cells.SETUP_KEYS:
        run["fingerprint"][k] = setup.get(k)
    doc = schema.finish({"schema": schema.SCHEMA, "run": run, "cells": merged})
    if len(docs) > 1:
        b = run["build"]
        doc["run"]["id"] = new_run_id(run, [run["scenario"], b["ref"], b["sha"][:9]])
    return doc


def facts_of(run: Dict[str, Any]) -> Dict[str, Any]:
    """The facts a run file was written from, read back from its fingerprint."""
    fp = run["fingerprint"]
    m = PINNING.match(fp.get("pinning") or "")
    cpus = [
        None if not m or v == "not recorded" else v
        for v in (m.groups() if m else (None, None))
    ]
    return {
        "server_host": dict(fp["server"]),
        "client_host": dict(fp["client"]),
        "server_cpus": cpus[0],
        "client_cpus": cpus[1],
        "build_info": dict(
            fp["build"],
            version=run["build"].get("version"),
            source_date_epoch=run["build"].get("source_date_epoch"),
        ),
        "server_config": fp["server_config"],
        "load_generator": fp["load_generator"],
        "network_path": fp["network_path"],
        "io_threads": fp["io_threads"],
        # the setup facts the run's cells share, read back as they stand: a run whose cells differ in one of
        # them has it null here and in each cell's own setup
        "setup": {k: fp[k] for k in cells.SETUP_KEYS},
    }


def rewrite(
    doc: Dict[str, Any],
    entry: Optional[Dict[str, Any]] = None,
    pair: Optional[str] = None,
    key_names: Optional[Dict[str, Any]] = None,
    name: Optional[str] = None,
) -> Dict[str, Any]:
    """A run file written again (name: a word for its id after the family, such as the config it ran): with its server's facts from a server-facts entry, and with pair as the pair id of
    its reps (<pair>.<rep> in a cell with several), and with key_names as its declared key names. Its fingerprint, and so its id, follow the new facts.
    """
    r = doc["run"]
    facts = facts_of(r)
    if entry:
        facts = with_server_facts(facts, entry)
    cells_ = copy.deepcopy(doc["cells"])
    for c in cells_:
        for x in c["reps"]:
            if pair:
                x["pair"] = pair if len(c["reps"]) == 1 else f"{pair}.{x['rep']}"
            if x.get("why"):
                x["why"] = cells.IPV4.sub("<server-ip>", x["why"])
    build = dict(r["build"])
    if not build.get("time") and entry:
        build["time"] = entry["time"]
    return run_doc(
        run_id=None,
        data_set=r["data_set"],
        scenario=r["scenario"],
        session=r["session"],
        session_id_=r.get("session_id"),
        build=build,
        harness_=r["harness"],
        configs=r["configs"],
        facts=facts,
        cells_=cells_,
        reproduce=r["reproduce"],
        started=r["started"],
        finished=r["finished"],
        id_parts=[
            r["scenario"],
            *([name] if name else []),
            build["ref"],
            build["sha"][:9],
        ],
        key_names=key_names if key_names is not None else r.get("key_names"),
    )


# ---------------------------------------------------------------- benchmark.py
def _worst(rows, field) -> Optional[float]:
    vals = [float(r[field]) for r in rows if r.get(field)]
    return max(vals) if vals else None


# INFO memory fields every measured rep records twice: at the end of the load (mem_load_<field>) and at the end
# of the measured run (mem_run_<field>), so a change in allocation shows in the run file beside ops/s.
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
    cfg: Dict[str, Any], invocations: List[Dict[str, Any]], config_id: str
) -> List[Dict[str, Any]]:
    """The cells of benchmark.py invocations of one run, each with config_id, its config's id in the run's
    configs, and no settings of its own (one write reads the server's settings once).

    invocations: one per scenario run, ``{"scenario", "group", "rows", "time", "pair", "rep"}``, with the metric
    rows it wrote to metrics.json. Reps of a cell are numbered in order unless an invocation gives its own.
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
        cell.update(
            keyspace=keyspace(cfg, inv["scenario"]), config=config_id, server_config={}
        )
        c = out.setdefault(cell["id"], dict(cell, metrics={}, reps=[], missing=None))
        n = inv.get("rep") or len(c["reps"]) + 1
        c["reps"].append(
            cells.rep(
                n,
                vals,
                pair=inv.get("pair"),
                t=inv.get("time"),
                ok=ok,
                why=why,
                series=inv.get("series"),
            )
        )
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


def benchmark_run(
    cfg: Dict[str, Any],
    invocations: List[Dict[str, Any]],
    *,
    data_set: str,
    build: Dict[str, Any],
    config: Tuple[Optional[str], Any],
    facts: Dict[str, Any],
    rerun: str = "",
    run_id: Optional[str] = None,
    reproduce: Optional[str] = None,
    session: Optional[str] = None,
    session_id_: Optional[str] = None,
) -> Dict[str, Any]:
    """The run file of benchmark.py invocations of one build on one setup in one session (session: when the
    harness sitting started; write_run joins the writes of one session; session_id_: the session's id, the
    driver's own when it named one, else one derived from its start). facts: ``server_host``,
    ``client_host``, ``server_cpus``, ``client_cpus``, ``build_info``, ``server_config``, ``load_generator``,
    ``network_path``, ``io_threads``. reproduce replaces the benchmark.py command line (scenario.py runs give
    their own)."""
    h = harness()
    times = [i["time"] for i in invocations if i.get("time")]
    cid, entry = config_entry(config)
    return run_doc(
        run_id=run_id,
        data_set=data_set,
        scenario=family(cfg),
        session=session,
        session_id_=session_id_,
        build=build,
        harness_=h,
        configs={cid: entry},
        facts=facts,
        cells_=benchmark_cells(cfg, invocations, cid),
        reproduce=reproduce or benchmark_reproduce(h, build, config, rerun),
        started=min(times) if times else None,
        finished=now(),
        id_parts=[family(cfg), build["ref"], build["sha"][:9]],
        key_names=cfg.get("key_names"),
    )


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


def matrix_order(manifest: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A matrix run's ABA order, for the run file: its scheme and how many groups of B it ran
    (matrix_runner's --order aba --aba-rounds). None when the run did not run ABA."""
    if (manifest.get("order") or "rotate") != "aba":
        return None
    rounds = manifest.get("aba_rounds")
    return {"scheme": "aba", "rounds": int(rounds) if rounds else None}


def aba_pairs(
    rows: List[Dict[str, Any]], by_cell: Dict[str, Any], manifest: Dict[str, Any]
) -> Dict[Tuple[str, str, int], str]:
    """(build, cell, rep) -> ABA pair id for an ABA matrix run: every build's reps of a cell in the order they
    ran (window_order_slot), paired by sequence_pairs with manifest's first build as the anchor.
    """
    builds = manifest.get("builds") or []
    anchor = (builds[0] or {}).get("label") if builds else None
    if not anchor:
        return {}
    of_cell: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        if r.get("scenario_id") in by_cell and r.get("commit"):
            if r.get("window_order_slot") is None:
                return {}  # no run order recorded: the rotation's own pair ids stand
            of_cell.setdefault(r["scenario_id"], []).append(r)
    out = {}
    for cid, reps in of_cell.items():
        reps = sorted(reps, key=lambda r: r["window_order_slot"])
        seq = [(r["window_order_slot"], (r["build"],), r["run"]) for r in reps]
        for r, pair in zip(reps, sequence_pairs(cid, anchor, seq)):
            out[(r["build"], cid, r["run"])] = pair
    return out


def matrix_runs(
    cfg: Dict[str, Any],
    cells_: List[Dict[str, Any]],
    rows: List[Dict[str, Any]],
    manifest: Dict[str, Any],
    *,
    data_set: str,
    repository: Optional[str],
    ref: Optional[str] = None,
    server_cpus: Dict[str, Optional[str]],
    client_cpus: Optional[str],
    network: str,
    sampling: Optional[Dict[str, Any]] = None,
    session_id_: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """The run files of a matrix run, one session: one per build, holding every cell that build ran. The server
    settings and the setup facts (io-threads, pinning, cores) a run's cells do not all share are each cell's own;
    a cell's generator and TLS are run-level facts, so cells that differ in them are in different runs.

    manifest["vpb_hosts"] holds the server's and each generator host's facts (preflight), and each rep row its
    server's build and CONFIG GET (run_rep). Reps of one cell made in the same rotation share a pair id; in an
    ABA run (manifest["order"] "aba") the reps of a cell take the ABA pair ids of their run order instead
    (sequence_pairs over window_order_slot, the anchor manifest["builds"][0]), and the run records its order.
    server_cpus: cell id -> the server's CPUs; network: network_path() of the run; sampling: the run's per-second
    sampling (sources and the sampler thread's CPU), None when it was not sampled. session_id_: the session's
    id, the driver's own when it named one (--session-id), so every shard of one driver session shares it; else
    one derived from this invocation's session start, which both builds' runs here take.
    """
    h = harness()
    fam = family(cfg)
    vh = manifest.get("vpb_hosts") or {}
    server_host = vh.get("server") or dict.fromkeys(HOST_KEYS)
    gens = vh.get("generators") or []
    client_host = merge_hosts(gens) if gens else dict.fromkeys(HOST_KEYS)
    # every cell's definition is in the run file, so a window run names its scenario, not its configs or set
    config = harness_config(cfg, f"scenarios/{cfg['scenario_model']['scenario']}")
    config_id, config_doc = config_entry(config)
    session = min((r["timestamp"] for r in rows if r.get("timestamp")), default=None)
    versions = {
        "memtier": manifest.get("memtier") or None,
        "valkey-benchmark": manifest.get("valkey_benchmark") or None,
    }
    by_cell = {c["id"]: c for c in cells_}
    reps_of: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for r in rows:
        if r.get("scenario_id") in by_cell and r.get("commit"):
            reps_of.setdefault((r["build"], r["scenario_id"]), []).append(r)
    order = matrix_order(manifest)
    pairs = aba_pairs(rows, by_cell, manifest) if order else {}
    runs: Dict[Tuple[str, str], Dict[str, Any]] = {}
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
            or dict.fromkeys(("version", "source_date_epoch", *schema.BUILD_FACT_KEYS)),
            "server_config": conf,
            "load_generator": versions.get(spec["generator"]),
            "network_path": network + (", TLS" if tls and "TLS" not in network else ""),
            "io_threads": int(spec["io_threads"]),
        }
        cell = dict(
            _matrix_cell(spec, fam),
            keyspace=spec["point"].get("keys"),
            config=config_id,
            server_config=conf,
            setup=setup_of(
                facts
            ),  # its whole setup; split below into the run's and the cell's own
            metrics={},
            missing=None,
        )
        cell["reps"] = [
            cells.rep(
                r["run"],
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
                pair=pairs.get((label, cid, r["run"]), f"r{r['run']}"),
                t=r.get("timestamp"),
                ok=r.get("status") == "ok",
                why=r.get("error") or r.get("status") or "invalid",
            )
            for r in sorted(reps, key=lambda r: r["run"])
        ]
        # one run per build and setup, the server settings and the per-cell setup facts left out of the key:
        # they split between the run and its cells, so a build's cells are one run however they differ in them
        key = (
            label,
            json.dumps(
                dict(
                    fingerprint_of(facts),
                    server_config=None,
                    **dict.fromkeys(cells.SETUP_KEYS),
                ),
                sort_keys=True,
            ),
        )
        g = runs.setdefault(
            key,
            {
                "label": label,
                "sha": sha,
                "time": built.get("time"),
                # the repository and branch the build itself names (its checkout, else the build-info file
                # beside its binary), never the --build label or a default; --repository and --ref are used
                # only when neither of those could be read
                "repo": built.get("repo") or repository,
                "ref": built.get("ref") or ref,
                "facts": facts,
                "cells": [],
                "t": [],
            },
        )
        g["cells"].append(cell)
        g["t"] += [r.get("timestamp") for r in reps if r.get("timestamp")]
    out = []
    sm = cfg["scenario_model"]
    for g in runs.values():
        shared, own = cells.split_server_config(
            [c["server_config"] for c in g["cells"]]
        )
        for c, o in zip(g["cells"], own):
            c["server_config"] = o
        setup, own_setup = cells.split_setup([c["setup"] for c in g["cells"]])
        for c, o in zip(g["cells"], own_setup):
            if o:
                c["setup"] = o
            else:
                c.pop("setup", None)
        g["facts"] = dict(g["facts"], server_config=shared, setup=setup)
        reproduce = (
            f"git clone https://github.com/{h['repo']} vpb && cd vpb && git checkout {h['sha'] or '<harness commit>'}"
            f" && git clone https://github.com/{g['repo']} ../valkey && git -C ../valkey checkout {g['sha']}"
            f" && make -C ../valkey -j && python matrix_runner.py --scenario {sm['scenario']}"
            f" --config {','.join(c['id'] for c in g['cells'])}"
            f" --build {g['label']}={g['sha']}:../valkey/src/valkey-server --results-dir results"
            " --server-host <ssh target> --server-bind <server-ip> --target-ip <server-ip>"
            " --generator-hosts <ssh targets>"
        )
        out.append(
            run_doc(
                run_id=None,
                data_set=data_set,
                scenario=fam,
                session=session,
                session_id_=session_id_,
                build={
                    "repo": g["repo"],
                    "ref": g["ref"],
                    "sha": g["sha"],
                    "time": g["time"],
                },
                harness_=h,
                configs={config_id: config_doc},
                facts=g["facts"],
                cells_=g["cells"],
                reproduce=reproduce,
                started=min(g["t"]) if g["t"] else None,
                finished=max(g["t"]) if g["t"] else None,
                id_parts=[fam, g["label"], g["sha"][:9]],
                key_names=cfg.get("key_names"),
                order=order,
                sampling=sampling,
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
def _check(path: Path, doc: Dict[str, Any]) -> None:
    for e in schema.check_doc(doc, str(path)):
        logging.warning(f"vpb-result: {e}")
    for hit in idscan.scan(path):
        logging.warning(f"vpb-result: {hit}")


def _dump(path: Path, doc: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    tmp.replace(path)


def check_build(run: Dict[str, Any]) -> None:
    """Raise when a run cannot say which repository, branch and commit its build came from. A run file names
    what the build's checkout said; a build it cannot identify is not written at all."""
    b = run.get("build") or {}
    missing = [k for k in ("repo", "ref", "sha") if not b.get(k)]
    if missing:
        raise ValueError(
            f"run {run.get('id')}: the build's {', '.join(missing)} is not known "
            f"(its checkout's origin remote and branch, a {BUILD_INFO_FILE} beside its binary, "
            "or --repository/--ref); no run file written"
        )


def write_run(results_dir: Path, doc: Dict[str, Any], merge: bool = True) -> Path:
    """Write a run file to results_dir/vpb-runs/<run id>.json. With merge, a file there of the same run (the same
    data set, session and setup: group_key) takes the new cells and reps (regroup), under the id the joined run
    takes. A build the run cannot identify (check_build) raises; other problems are logged, never raised: the
    run's metrics.json stands either way.
    """
    check_build(doc["run"])
    folder = Path(results_dir) / RUNS_DIR
    old_path = None
    if merge and folder.is_dir():
        key = group_key(doc["run"])
        for f in sorted(folder.glob("*.json")):
            try:
                old = json.loads(f.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if not schema.is_run_doc(old) or schema.check_doc(old, str(f)):
                continue
            if group_key(old["run"]) != key:
                continue
            try:
                doc, old_path = regroup([old, doc]), f
            except (
                ValueError
            ) as e:  # a cell id under another config or setup: its own run file
                logging.warning(f"vpb-result: {e}, written apart")
                # another setup is another fingerprint, so only a run of the same one needs the config in its id
                if (folder / f"{doc['run']['id']}.json").exists():
                    doc["run"][
                        "id"
                    ] = f"{doc['run']['id']}-{doc['cells'][0]['config'][:6]}"
            break
    path = folder / f"{doc['run']['id']}.json"
    _dump(path, doc)
    if old_path is not None and old_path != path:
        old_path.unlink()
    _check(path, doc)
    logging.info(f"Wrote run {doc['run']['id']} ({len(doc['cells'])} cells) to {path}")
    return path


def loopback(target: str) -> bool:
    return target in LOOPBACK


# ---------------------------------------------------------------- command line
def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(
        prog="vpb_result.py", description="Server facts and run files."
    )
    sub = p.add_subparsers(dest="cmd", required=True)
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
    w = sub.add_parser(
        "rewrite",
        help="write run files again into OUT_DIR/vpb-runs with their server facts and a pair id; files of one "
        "build and fingerprint join",
    )
    w.add_argument("out", type=Path)
    w.add_argument("runs", nargs="+", type=Path)
    w.add_argument("--server-facts", default=None, type=Path)
    w.add_argument("--pair-id", default=None, type=_pair_id)
    w.add_argument(
        "--name",
        default=None,
        type=_pair_id,
        help="a word for the new ids after the family, such as the config the runs ran",
    )
    w.add_argument(
        "--key-names",
        default=None,
        type=Path,
        help="a config whose key_names declaration the run files get, for files written before they carried it",
    )
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if a.cmd == "server-facts":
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
    try:
        facts = read_server_facts(a.server_facts) if a.server_facts else None
    except ValueError as e:
        p.error(str(e))
    declared = None
    if a.key_names:
        try:
            cfg = json.loads(a.key_names.read_text(encoding="utf-8"))
            found = {
                json.dumps(keynames.declaration(c.get("key_names")), sort_keys=True)
                for c in (cfg if isinstance(cfg, list) else [cfg])
                if isinstance(c, dict) and c.get("key_names")
            }
        except (OSError, ValueError) as e:
            p.error(f"{a.key_names}: {e}")
        if len(found) != 1:
            p.error(
                f"{a.key_names}: needs one key_names declaration, found {len(found)}"
            )
        declared = json.loads(found.pop())
    docs = []
    for path in a.runs:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not schema.is_run_doc(doc):
            p.error(f"{path}: not a {schema.SCHEMA} file")
        cells.with_reps(doc)
        entry = None
        if facts is not None:
            entry = facts.get(doc["run"]["build"]["sha"])
            if entry is None:
                p.error(f"{path}: {a.server_facts} has no entry for its commit")
        try:
            docs.append(rewrite(doc, entry, a.pair_id, declared, a.name))
        except ValueError as e:
            p.error(f"{path}: {e}")
    for doc in docs:
        write_run(a.out, doc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
