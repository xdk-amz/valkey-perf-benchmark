"""vpb_result.py: every benchmark.py scenario config writes vpb-result run files that pass the explorer's check
with every fingerprint fact filled, one file per build and fingerprint; the host facts are parsed from what the
hosts print, and nothing identifies a host.

The rows are built with the runners' own code (MetricsProcessor for benchmark.py, the matrix row fields for
matrix_runner.py), one invocation per compiled scenario, so each config's scenario shapes go through the writer.
"""

import copy
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

import benchmark
import matrix_runner
import vpb_result
from dashboards.explorer import cells, cli, idscan, model, reading, schema, store
from process_metrics import MetricsProcessor
from scenarios import lib

ROOT = Path(__file__).resolve().parents[1]
SHA = "c" * 40
HARNESS = {"repo": "o/vpb", "sha": "d" * 40}
CONFIGS = [
    f"{s}/{c}"
    for s in lib.scenario_names()
    if lib.engine(s) == "benchmark"
    for c in lib.config_names(s)
    if not json.loads((lib.ROOT / s / "configs" / f"{c}.json").read_text()).get(
        "abstract"
    )
]


def load(name):
    """The compiled configs of '<scenario>/<config>'."""
    scenario, _, config = name.partition("/")
    return benchmark.load_configs(scenario, config)


BENCH = {
    "rps": 1000.0,
    "avg_latency_ms": 0.5,
    "p50_latency_ms": 0.4,
    "p95_latency_ms": 0.9,
    "p99_latency_ms": 1.2,
}
HOST = {
    "instance_type": "r7g.2xlarge",
    "arch": "aarch64",
    "cpu_model": "Arm Neoverse-V1 r1p1",
    "cpu_microcode": "midr 0x411fd401 revidr 0x1",
    "cpu_topology": "8 CPUs, 1 sockets x 8 cores x 1 threads, 1 NUMA nodes",
    "memory": "62 GiB",
    "nic": "ena, speed not reported",
    "virtualization": "vm amazon",
    "cgroup_cpu_limit": "none",
    "os": "Amazon Linux 2023",
    "kernel": "6.1.0",
    "kernel_boot_options": "ro quiet",
    "kernel_runtime_settings": {"thp": "madvise", "aslr": "full"},
}
FACTS = {
    "server_host": HOST,
    "client_host": dict(HOST, instance_type="c8g.4xlarge"),
    "server_cpus": "0-3",
    "client_cpus": "4-7",
    "build_info": {
        "version": "9.0.0",
        "source_date_epoch": 1795031192,
        "settings": {"malloc": "jemalloc-5.3.0", "bits": "64"},
        "args": ["BUILD_TLS=no"],
        "binary_sha256": "e" * 64,
    },
    "server_config": {"io-threads": "4", "save": ""},
    "load_generator": "valkey-benchmark 9.0.0",
    "network_path": "network, separate hosts",
    "io_threads": 4,
}
BUILD = {
    "repo": "valkey-io/valkey",
    "ref": "unstable",
    "sha": SHA,
    "time": "2026-11-19T10:00:00Z",
}


@pytest.fixture(autouse=True)
def facts(monkeypatch):
    monkeypatch.setattr(vpb_result, "harness", lambda: HARNESS)


def rows_for(proc, scenario):
    """The metric rows one invocation of scenario writes to metrics.json."""
    subs = (
        scenario.get("writes", []) + scenario.get("reads", [])
        if scenario.get("type") == "mixed"
        else [scenario]
    )
    rows = []
    for sub in subs:
        row = proc.create_metrics(
            BENCH,
            sub.get("command") or sub.get("test"),
            sub.get("data_size", scenario.get("data_size", 100)),
            sub.get("pipeline", scenario.get("pipeline", 1)),
            sub.get("clients", scenario.get("clients", 1)),
            duration=scenario.get("duration"),
        )
        row["status"] = "success"
        if scenario.get("window"):
            row.update(server_ops_s=900.0, window_complete=True, window_error_replies=0)
        rows.append(row)
    return rows


def invocations(cfg):
    proc = MetricsProcessor(SHA, False, False, "2026-11-19T10:00:00Z", None, None, "aarch64",
                            "valkey-io/valkey")  # fmt: skip
    return [
        {
            "scenario": s,
            "group": g["group"],
            "rows": rows_for(proc, s),
            "time": "2026-11-19T10:01:00Z",
        }
        for g in cfg["test_groups"]
        for s in g["scenarios"]
    ]


def emit(path, cfg, facts=None, invs=None):
    """(the batch of results one invocation of cfg writes, the invocations it was built from)."""
    invs = invs if invs is not None else invocations(cfg)
    batch = vpb_result.benchmark_results(
        cfg,
        invs,
        data_set="official-ci",
        build=BUILD,
        config=vpb_result.harness_config(cfg, cfg["scenario_model"]["path"]),
        facts=copy.deepcopy(facts or FACTS),
    )
    return batch, invs


def nulls(batch, doc):
    """The facts of a result that no source could fill: the binary's, the host's and its inputs'."""
    fp = doc["rundef"]["fingerprint"]
    binary = batch.blobs["binary"][doc["rundef"]["binary"]]
    host = batch.blobs["host"][doc["rundef"]["host"]]
    out = [k for k, v in binary.items() if v is None]
    out += [
        f"{side}.{k}"
        for side in ("server", "client")
        for k, v in host[side].items()
        if v is None
    ]
    out += [k for k, v in doc["rundef"]["inputs"].items() if v is None]
    return out


def one(batch, cell_id=None):
    """One result of a batch: the only one, or the one whose workload is cell_id."""
    if cell_id is None:
        assert len(batch.results) == 1, [d["cell"]["label"] for d in batch.results]
        return batch.results[0]
    want = [d for d in batch.results if d["cell"]["identity"]["workload"] == cell_id]
    assert len(want) == 1, cell_id
    return want[0]


CHECKOUT = {"unstable": ("valkey-io/valkey", "unstable"),
            "candidate": ("o/valkey", "a-candidate-branch")}  # fmt: skip
BUILDS = (("unstable", "a" * 40), ("candidate", "b" * 40))


def matrix_batch(
    io_threads=None,
    rows_extra=None,
    checkout=CHECKOUT,
    repository=None,
    ref=None,
    cpus_per_io_thread=False,
    reps_so_far=None,
    no_hosts=False,
):
    """(the batch of one matrix session, its cells). cpus_per_io_thread: the server takes a CPU per io thread,
    as a matrix run does, so the pinning and cores follow a cell's io-threads. reps_so_far: keep only the first
    N reps of every cell, what an incremental save part way through a run holds.
    """
    cfg = matrix_runner.load("command-throughput", "@iot4-p1")
    cells_ = [c for g in cfg["test_groups"] for c in g["scenarios"]]
    for c, n in zip(cells_, io_threads or []):
        c["io_threads"] = n

    def built(label):
        repo, ref_ = checkout.get(label, (None, None))
        return {"info": FACTS["build_info"], "time": "2026-11-19T10:00:00+00:00",
                "repo": repo, "ref": ref_}  # fmt: skip

    def row(c, label, sha, rep):
        return {"scenario_id": c["id"], "build": label, "commit": sha, "run": rep, "status": "ok",
                "timestamp": f"2026-11-19T10:{rep:02d}:00+00:00",
                "server_ops_s": 1000.0 + rep, "generator_ops_s": 990.0,
                "p50_ms": 0.3, "p99_ms": 0.9, "p999_ms": None, "window_server_build": built(label),
                "window_server_config": {"io-threads": str(c["io_threads"])}, **(rows_extra or {})}  # fmt: skip

    rows = [
        row(c, label, sha, rep)
        for c in cells_
        for label, sha in BUILDS
        for rep in (1, 2, 3)
    ]
    manifest = {
        "vpb_hosts": {} if no_hosts else
        {"server": HOST, "server_cpus": "0-63", "generators": [FACTS["client_host"]]},
        "memtier": "memtier_benchmark 2.5.2", "valkey_benchmark": "valkey-benchmark 9.0.0", "reps": 3,
    }  # fmt: skip
    if reps_so_far is not None:
        rows = [r for r in rows if r["run"] <= reps_so_far]
    server_cpus = {
        c["id"]: f"0-{c['io_threads'] - 1}" if cpus_per_io_thread else "1-6"
        for c in cells_
    }
    batch = vpb_result.matrix_results(
        cfg, cells_, rows, manifest, data_set="community", repository=repository,
        ref=ref, server_cpus=server_cpus, client_cpus="16-31",
        network="network, separate hosts")  # fmt: skip
    return batch, cells_


def check(batch, name="x"):
    """Every result of a batch against the format, with the batch's own binaries and hosts."""
    return [
        e for d in batch.results for e in schema.check_doc(d, name, None, batch.blobs)
    ]


# ---------- what one invocation writes


@pytest.mark.parametrize("name", CONFIGS)
def test_every_scenario_config_writes_results_with_every_fact(name, tmp_path):
    for cfg in load(name):
        batch, invs = emit(name, cfg)
        assert batch.results, name
        assert check(batch, name) == []
        for doc in batch.results:
            # every fact a run reads is filled, and every result names a cell, a binary and a host
            assert nulls(batch, doc) == [], (name, doc["cell"]["label"])
            assert doc["cell"]["key"] and doc["rundef"]["fingerprint"]
            assert doc["reps"] and {r["data_set"] for r in doc["reps"]} == {
                "official-ci"
            }
        # one result per cell the invocations measured
        assert len(batch.results) == len({d["cell"]["key"] for d in batch.results})
        assert vpb_result.write_results(tmp_path / name.replace("/", "-"), batch)


def test_a_fact_the_host_cannot_report_is_null():
    facts = copy.deepcopy(FACTS)
    facts["server_host"] = dict(HOST, nic=None, cpu_microcode=None)
    facts["load_generator"] = None
    batch, _ = emit("sampler-smoke.json", load("write-read/sampler-smoke")[0], facts)
    doc = batch.results[0]
    assert sorted(nulls(batch, doc)) == [
        "load_generator",
        "server.cpu_microcode",
        "server.nic",
    ]
    assert check(batch) == []


def test_a_failed_invocation_is_a_result_with_no_metric_and_a_later_one_fills_it(
    tmp_path,
):
    cfg = load("write-read/sampler-smoke")[0]
    invs = invocations(cfg)
    for inv in invs:
        for row in inv["rows"]:
            row["status"] = "failed"
            row["error"] = "the server at 10.0.0.5 went away"
    batch, _ = emit("sampler-smoke.json", cfg, invs=invs)
    doc = batch.results[0]
    assert doc["metrics"] == {} and doc["missing"]
    # the address is never written out
    assert "10.0.0.5" not in json.dumps(doc)
    assert "<server-ip>" in doc["reps"][0]["why"]
    assert check(batch) == []
    vpb_result.write_results(tmp_path, batch)
    # a later invocation that worked joins the same result
    good, _ = emit("sampler-smoke.json", cfg)
    for d in good.results:
        for r in d["reps"]:
            r["t"] = "2026-11-19T12:00:00Z"
        store.finish(d)
    vpb_result.write_results(tmp_path, good)
    st = store.read(tmp_path / vpb_result.RESULTS_DIR)
    joined = st.results[doc["rundef"]["fingerprint"]]
    assert len(joined["reps"]) == len(doc["reps"]) * 2
    assert joined["metrics"] and joined["missing"] is None


def test_a_second_invocation_of_one_rundef_joins_its_reps(tmp_path):
    cfg = load("write-read/sampler-smoke")[0]
    batch, _ = emit("sampler-smoke.json", cfg)
    vpb_result.write_results(tmp_path, batch)
    again, _ = emit("sampler-smoke.json", cfg)
    for d in again.results:
        for r in d["reps"]:
            r["t"] = "2026-11-19T13:00:00Z"
        store.finish(d)
    vpb_result.write_results(tmp_path, again)
    st = store.read(tmp_path / vpb_result.RESULTS_DIR)
    assert len(st.results) == len(batch.results)
    for doc in st.results.values():
        assert [r["rep"] for r in doc["reps"]] == list(range(1, len(doc["reps"]) + 1))
    assert cli.main(["check", str(tmp_path / vpb_result.RESULTS_DIR)]) == 0


def test_the_results_carry_no_run_session_or_pair(tmp_path):
    batch, _ = emit("sampler-smoke.json", load("write-read/sampler-smoke")[0])
    vpb_result.write_results(tmp_path, batch)
    for f in sorted((tmp_path / vpb_result.RESULTS_DIR).rglob("*.json")):
        doc = json.loads(f.read_text(encoding="utf-8"))
        for word in ("run", "session", "session_id", "pair", "order", "id"):
            assert word not in doc, (f, word)


# ---------- what a matrix session writes


def test_a_matrix_session_writes_one_result_per_build_and_cell(tmp_path):
    batch, cells_ = matrix_batch()
    assert len(batch.results) == len(cells_) * len(BUILDS)
    assert check(batch) == []
    assert len(batch.blobs["binary"]) == len(BUILDS)
    assert len(batch.blobs["host"]) == 1
    vpb_result.write_results(tmp_path, batch, merge=False)
    assert cli.main(["check", str(tmp_path / vpb_result.RESULTS_DIR)]) == 0


def test_a_matrix_cell_keeps_the_io_threads_it_ran_at():
    batch, cells_ = matrix_batch(io_threads=[1, 9], cpus_per_io_thread=True)
    by_io = {}
    for d in batch.results:
        by_io.setdefault(d["cell"]["identity"]["io_threads"], []).append(d)
    assert {1, 9} <= set(by_io)
    # io-threads is an identity field, and the CPUs that follow it are an input
    for n, docs in by_io.items():
        for d in docs:
            assert d["rundef"]["inputs"]["setup"]["cores"] == n


def test_a_matrix_result_carries_the_memory_readings():
    mem = vpb_result.memory_reading(
        [{"used_memory": "1000", "used_memory_rss": "3000", "allocator_allocated": "1100",
          "allocator_resident": "2900", "mem_fragmentation_ratio": "2.73"}], "run",
    )  # fmt: skip
    batch, _ = matrix_batch(rows_extra=mem)
    assert check(batch) == []
    for d in batch.results:
        assert d["reps"][0]["mem_run_used_memory"] == 1000
        assert d["metrics"]["mem_run_mem_fragmentation_ratio"]["median"] == 2.73


def test_a_matrix_save_part_way_through_a_run_holds_the_reps_so_far(tmp_path):
    batch, _ = matrix_batch(reps_so_far=1)
    for d in batch.results:
        assert len(d["reps"]) == 1
    assert check(batch) == []
    vpb_result.write_results(tmp_path, batch, merge=False)
    full, _ = matrix_batch()
    vpb_result.write_results(tmp_path, full, merge=False)
    st = store.read(tmp_path / vpb_result.RESULTS_DIR)
    assert {len(d["reps"]) for d in st.results.values()} == {3}


def test_matrix_rows_without_server_facts_leave_those_facts_null():
    """A host that reported nothing is every fact null, and a result of it still checks out."""
    host = reading.host({}, {})
    assert set(host) == {"server", "client"}
    assert all(v is None for side in host.values() for v in side.values())
    batch, _ = matrix_batch(no_hosts=True)
    for d in batch.results:
        assert batch.blobs["host"][d["rundef"]["host"]] == host
    assert check(batch) == []


# ---------- host facts
ARM_OUT = """@@kernel
6.12.115-140.210.amzn2023.aarch64
@@arch
aarch64
@@os
Amazon Linux 2023.12.20261120
@@lscpu
Architecture:                            aarch64
CPU(s):                                  64
Thread(s) per core:                      1
Core(s) per cluster:                     64
Socket(s):                               -
Cluster(s):                              1
NUMA node(s):                            1
L3 cache:                                32 MiB (1 instance)
@@cpuinfo
processor\t: 0
CPU implementer\t: 0x41
CPU variant\t: 0x1
CPU part\t: 0xd40
CPU revision\t: 1
@@midr
0x00000000411fd401
@@revidr
0x0000000000000001
@@mem
518835404 kB
@@vm
amazon
@@container
docker
@@dmi_vendor
Amazon EC2
@@dmi_product
r7g.16xlarge
@@imds

@@cpumax
max 100000
@@affinity
60-63
@@cmdline
BOOT_IMAGE=(hd0,gpt1)/boot/vmlinuz-6.12 root=UUID=12345678-aaaa-4bbb-8ccc-1234567890ab ro console=ttyS0,115200n8 ip=10.0.0.5 quiet
@@thp
always defer defer+madvise [madvise] never
@@thp_defrag
always defer defer+madvise [madvise] never
@@aslr
2
@@numa_balancing
0
@@governor
@@boost
@@no_turbo
@@idle
@@nic
dev=lo
"""

X86_OUT = """@@kernel
6.1.0
@@arch
x86_64
@@os
Ubuntu 24.04 LTS
@@lscpu
CPU(s):                                  16
Model name:                              AMD EPYC 9R14
Thread(s) per core:                      2
Core(s) per socket:                      8
Socket(s):                               1
NUMA node(s):                            1
@@cpuinfo
processor\t: 0
microcode\t: 0xa101148
@@mem
65000000 kB
@@vm
none
@@container
none
@@imds
m7a.4xlarge
@@cpumax
400000 100000
@@affinity
0-15
@@cmdline
root=/dev/nvme0n1p1 mitigations=off
@@thp
always [never]
@@thp_defrag
[always] never
@@aslr
0
@@numa_balancing
1
@@governor
performance
@@boost
@@no_turbo
1
@@idle
1
1
@@nic
dev=eth0
driver=ena
speed=-1
"""


def test_host_facts_from_an_arm_vm_in_a_container():
    host, cpus = vpb_result.parse_host(ARM_OUT)
    assert cpus == "60-63"
    assert host == {
        "instance_type": "r7g.16xlarge",  # DMI, when the metadata endpoint is out of reach
        "arch": "aarch64",
        "cpu_model": "Arm Neoverse-V1 r1p1",
        "cpu_microcode": "midr 0x00000000411fd401 revidr 0x0000000000000001",
        "cpu_topology": "64 CPUs, 1 sockets x 64 cores x 1 threads, 1 NUMA nodes, L3 32 MiB",
        "memory": "495 GiB",
        "nic": "loopback",
        "virtualization": "vm amazon, container docker",
        "cgroup_cpu_limit": "none",
        "os": "Amazon Linux 2023.12.20261120",
        "kernel": "6.12.115-140.210.amzn2023.aarch64",
        "kernel_boot_options": "ro console=ttyS0,115200n8 quiet",
        "kernel_runtime_settings": {"thp": "madvise", "thp_defrag": "madvise", "aslr": "full",
                                    "numa_balancing": "off", "cpufreq_governor": "not available",
                                    "turbo": "not available", "idle_states": "not available"},
    }  # fmt: skip


def test_host_facts_from_x86_bare_metal():
    host, _ = vpb_result.parse_host(X86_OUT)
    assert (host["instance_type"], host["cpu_model"], host["cpu_microcode"]) == (
        "m7a.4xlarge",
        "AMD EPYC 9R14",
        "0xa101148",
    )
    assert (host["virtualization"], host["cgroup_cpu_limit"], host["nic"]) == (
        "bare metal",
        "4 CPUs",
        "ena, speed not reported",
    )
    assert host["kernel_boot_options"] == "mitigations=off"
    assert (
        host["kernel_runtime_settings"]["turbo"] == "off"
        and host["kernel_runtime_settings"]["idle_states"] == "all disabled"
    )


def test_a_host_that_reports_nothing_leaves_its_facts_null():
    host, cpus = vpb_result.parse_host("@@kernel\n6.1\n")
    assert host["kernel"] == "6.1" and cpus is None
    assert {k for k, v in host.items() if v is None} >= {
        "instance_type",
        "cpu_model",
        "os",
        "memory",
    }


def test_collect_host_runs_the_script_through_the_runner():
    seen = {}

    def run(cmd, timeout=60, stdin=None):
        seen.update(cmd=cmd, stdin=stdin)
        return 0, ARM_OUT, ""

    host, _ = vpb_result.collect_host(run, pid=42, peer="127.0.0.1; rm -rf x")
    assert (
        seen["cmd"] == "VPB_PID=42 bash -s" and seen["stdin"] == vpb_result.HOST_SCRIPT
    )
    assert host["arch"] == "aarch64"


def test_server_on_an_unreachable_host_records_what_info_says():
    info = {"os": "Linux 6.1.0 aarch64", "valkey_version": "9.0.0", "mem_allocator": "jemalloc-5.3.0",
            "arch_bits": 64, "process_id": 7, "executable": "/opt/valkey/src/valkey-server"}  # fmt: skip
    s = vpb_result.server_side(
        info,
        {"io-threads": "4", "requirepass": "x"},
        run=None,
        sha=SHA,
        instance_type="r7g.2xlarge",
    )
    assert (s["host"]["kernel"], s["host"]["arch"], s["host"]["instance_type"]) == (
        "6.1.0",
        "aarch64",
        "r7g.2xlarge",
    )
    assert (
        s["build_info"]["version"] == "9.0.0"
        and s["build_info"]["binary_sha256"] is None
    )
    assert s["server_config"] == {"io-threads": "4"} and s["cpus"] is None


def test_build_args_come_from_vpbs_build_stamp():
    def run(cmd, timeout=60, stdin=None):
        if cmd.startswith("sha256sum"):
            return 0, "f" * 64 + "  x\n", ""
        return 0, stamp, ""

    stamp = f"{SHA} tls=no sde=1795031192 args=BUILD_EXT_STORAGE=yes\n"
    binfo = vpb_result.build_info(
        {"valkey_version": "9.0.0", "mem_allocator": "libc"},
        run,
        "/v/src/valkey-server",
        SHA,
    )
    assert binfo == {
        "version": "9.0.0",
        "source_date_epoch": 1795031192,
        "settings": {"malloc": "libc"},
        "args": ["BUILD_TLS=no", "BUILD_EXT_STORAGE=yes"],
        "binary_sha256": "f" * 64,
    }
    stamp = (
        f"{SHA} tls=no args=\n"  # a tree built before the builder set SOURCE_DATE_EPOCH
    )
    binfo = vpb_result.build_info({}, run, "/v/src/valkey-server", SHA)
    assert (binfo["args"], binfo["source_date_epoch"]) == (["BUILD_TLS=no"], None)
    binfo = vpb_result.build_info(
        {}, lambda *a, **k: (0, "", ""), "/v/src/valkey-server", SHA
    )
    assert binfo["args"] is None


def test_config_get_never_asks_for_secrets_and_falls_back_per_key():
    asked = []

    def old_server(*keys):
        asked.append(keys)
        if len(keys) > 1:
            raise RuntimeError("ERR wrong number of arguments")
        return [keys[0], "1"]

    got = vpb_result.config_get(
        old_server, ["requirepass", "ext-storage-path", "maxmemory"]
    )
    flat = {k for ks in asked for k in ks}
    assert (
        "requirepass" not in flat
        and "ext-storage-path" not in flat
        and "maxmemory" in got
    )
    assert vpb_result.server_config(
        {"tls-key-file": "k", "io-threads": 4, "masterauth": "x"}
    ) == {"io-threads": "4"}


def test_boot_options_drop_devices_paths_and_addresses():
    line = "BOOT_IMAGE=/boot/vmlinuz root=UUID=12345678-aaaa-4bbb-8ccc-1234567890ab ro ip=10.0.0.5::10.0.0.1 hostname=h1 mitigations=off isolcpus=4-7"
    assert vpb_result.boot_options(line) == "ro mitigations=off isolcpus=4-7"


def test_idscan_flags_macs_uuids_zones_and_cloud_hostnames(tmp_path):
    f = tmp_path / "x.json"
    f.write_text('{"a": "0a:1b:2c:3d:4e:5f", "b": "12345678-aaaa-4bbb-8ccc-1234567890ab", "c": "us-east-1a", '
                 '"d": "use1-az4", "e": "ec2-3-4-5-6", "f": "set:a:000000000000", "g": "6.12.115-140.210"}')  # fmt: skip
    hits = "\n".join(idscan.scan(f))
    for what in ("MAC address", "UUID", "availability zone", "public cloud hostname"):
        assert what in hits
    assert "set:a:" not in hits and "6.12.115" not in hits


def test_cpu_count_and_build_ref():
    assert (
        vpb_result.cpu_count("0-8"),
        vpb_result.cpu_count("0,2-3"),
        vpb_result.cpu_count("1,1-2"),
    ) == (9, 3, 2)
    assert (
        vpb_result.cpu_list("60,61-61,61") == "60-61"
        and vpb_result.cpu_count(None) is None
    )
    assert vpb_result.build_ref("a" * 40, None, None) is None
    assert vpb_result.build_ref("v8.1.0", None, None) == "v8.1.0"
    assert vpb_result.build_ref("a" * 40, "unstable", None) == "unstable"


# ---------- the repository and branch a build was cloned from
def a_checkout(path: Path, remote: str, branch: str) -> str:
    """A checkout of remote on branch, with one commit; returns its commit."""
    path.mkdir(parents=True, exist_ok=True)
    git = lambda *a: subprocess.run(  # noqa: E731
        ["git", "-C", str(path), *a], check=True, capture_output=True, text=True
    )
    git("init", "--quiet", f"--initial-branch={branch}")
    git("remote", "add", "origin", remote)
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "T")
    (path / "f").write_text("x")
    git("add", "f")
    git("commit", "--quiet", "-m", "one")
    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_a_build_names_the_repository_and_branch_of_its_own_checkout(tmp_path):
    tree = tmp_path / "valkey"
    sha = a_checkout(tree, "https://github.com/o/valkey.git", "my-branch")
    run = vpb_result.local_run
    assert vpb_result.checkout_repo(run, str(tree)) == "o/valkey"
    assert vpb_result.checkout_ref(run, str(tree), sha) == "my-branch"
    # --ref and a --commits value that names a branch only answer for a checkout that cannot say
    assert vpb_result.build_ref(sha, "other", tree) == "my-branch"
    assert vpb_result.build_ref(sha, "other", None) == "other"


def test_a_detached_checkout_names_the_branch_at_its_commit(tmp_path):
    tree = tmp_path / "valkey"
    sha = a_checkout(tree, "git@github.com:o/valkey", "my-branch")
    subprocess.run(
        ["git", "-C", str(tree), "checkout", "--quiet", "--detach", sha], check=True
    )
    assert vpb_result.checkout_repo(vpb_result.local_run, str(tree)) == "o/valkey"
    assert vpb_result.checkout_ref(vpb_result.local_run, str(tree), sha) == "my-branch"


def test_a_checkout_that_cannot_say_leaves_the_build_unidentified(tmp_path):
    (tmp_path / "plain").mkdir()
    for f in (
        vpb_result.checkout_repo,
        lambda r, t: vpb_result.checkout_ref(r, t, "a" * 40),
    ):
        assert f(vpb_result.local_run, str(tmp_path / "plain")) is None
        assert f(None, str(tmp_path / "plain")) is None


def a_bare_binary(path: Path, info=None) -> str:
    """A valkey-server installed as a bare file, no checkout anywhere above it; info, when given, is the
    build-info.json written beside it (a string is written as it is, so a bad file can be tested).
    """
    path.mkdir(parents=True, exist_ok=True)
    (path / "valkey-server").write_text("#!/bin/sh\n")
    if info is not None:
        (path / vpb_result.BUILD_INFO_FILE).write_text(
            info if isinstance(info, str) else json.dumps(info)
        )
    return str(path / "valkey-server")


def test_a_bare_binary_names_its_build_in_the_file_beside_it(tmp_path):
    exe = a_bare_binary(
        tmp_path / "builds" / ("a" * 40), {"repo": "o/valkey", "ref": "my-branch"}
    )
    said = vpb_result.installed_build(vpb_result.local_run, exe)
    assert said == {"repo": "o/valkey", "ref": "my-branch"}
    build = vpb_result.server_build({}, vpb_result.local_run, exe, "a" * 40)
    assert (build["repo"], build["ref"]) == ("o/valkey", "my-branch")
    # a checkout answers first: it is read where the build is, the file only says what it was told
    tree = tmp_path / "valkey"
    sha = a_checkout(tree, "https://github.com/o/fork", "checkout-branch")
    in_tree = a_bare_binary(tree / "src", {"repo": "o/valkey", "ref": "my-branch"})
    build = vpb_result.server_build({}, vpb_result.local_run, in_tree, sha)
    assert (build["repo"], build["ref"]) == ("o/fork", "checkout-branch")


def test_a_build_info_file_that_says_nothing_usable_is_ignored(tmp_path, caplog):
    for n, info in enumerate(
        (
            None,  # no file at all
            "{not json",
            '["o/valkey"]',
            {"repo": 7, "ref": ""},
            {"repo": "not-a-repo", "ref": "my-branch"},
        )
    ):
        exe = a_bare_binary(tmp_path / f"b{n}", info)
        said = vpb_result.installed_build(vpb_result.local_run, exe)
        assert "repo" not in said, info
        if n == 4:  # a bad repo does not take the ref down with it
            assert said == {"ref": "my-branch"}
        elif n:
            assert said == {} and caplog.records, info
        caplog.clear()
    assert (
        vpb_result.installed_build(None, str(tmp_path / "b0" / "valkey-server")) == {}
    )


# ---------- a server on a host the client cannot reach, and reps paired across builds
INFO = {"os": "Linux 6.1.0 aarch64", "valkey_version": "9.0.0", "mem_allocator": "jemalloc-5.3.0",
        "arch_bits": "64", "process_id": "7", "executable": "/v/src/valkey-server"}  # fmt: skip


def on_server(cmd, timeout=60, stdin=None):
    """The server's host, as server_facts reads it: HOST_SCRIPT, sha256sum, the build stamp, git log."""
    if stdin == vpb_result.HOST_SCRIPT:
        return 0, ARM_OUT, ""
    if cmd.startswith("sha256sum"):
        return 0, "f" * 64 + "  x\n", ""
    if "vpb-build-stamp" in cmd:
        return 0, f"{SHA} tls=no sde=1795031192 args=\n", ""
    if cmd.startswith("git -C /v log"):
        return 0, "2026-11-18T10:00:00Z\n", ""
    return 1, "", ""


def entry():
    return vpb_result.server_facts(on_server, INFO, SHA, peer="10.0.0.9")


def test_server_facts_entry_round_trips_and_bad_files_are_refused(tmp_path):
    e = entry()
    assert (e["cpus"], e["time"], e["host"]["cpu_model"]) == (
        "60-63",
        "2026-11-18T10:00:00Z",
        "Arm Neoverse-V1 r1p1",
    )
    assert e["build_info"] == {"version": "9.0.0", "source_date_epoch": 1795031192,
                               "settings": {"malloc": "jemalloc-5.3.0", "bits": "64"},
                               "args": ["BUILD_TLS=no"], "binary_sha256": "f" * 64}  # fmt: skip
    f = tmp_path / "server-facts.json"
    f.write_text(
        json.dumps({SHA: dict(e, tag="9.0.0")})
    )  # a key it does not know is dropped
    assert vpb_result.read_server_facts(f) == {SHA: e}
    for bad in (
        [e],
        {"v9.0.0": e},
        {SHA: dict(e, host=dict(e["host"], hostname="h1"))},
        {SHA: dict(e, cpus=4)},
        {SHA: {"host": e["host"]}},
    ):
        f.write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            vpb_result.read_server_facts(f)


def test_server_facts_fill_what_info_alone_cannot_say():
    seen = vpb_result.server_side(
        INFO, {"io-threads": "4"}, run=None, sha=SHA, instance_type="r7g.16xlarge"
    )
    facts = dict(FACTS, server_host=seen["host"], server_cpus=None,
                 build_info=dict(seen["build_info"], settings={"malloc": "libc"}))  # fmt: skip
    got = vpb_result.with_server_facts(facts, entry())
    assert got["server_host"] == entry()["host"] and got["server_cpus"] == "60-63"
    assert got["build_info"] == {"version": "9.0.0", "settings": {"malloc": "libc"},  # this server's INFO
                                 "source_date_epoch": 1795031192, "args": ["BUILD_TLS=no"],
                                 "binary_sha256": "f" * 64}  # fmt: skip
    nodmi = dict(entry(), host=dict(entry()["host"], instance_type=None))
    assert (
        vpb_result.with_server_facts(facts, nodmi)["server_host"]["instance_type"]
        == "r7g.16xlarge"
    )
    other = dict(facts, build_info=dict(facts["build_info"], version="8.1.0"))
    with pytest.raises(ValueError, match="another|8.1.0"):
        vpb_result.with_server_facts(other, entry())


class FakeServer:
    def info(self, section):
        return {"server": INFO, "memory": {}}[section]

    def config_get(self, *keys):
        return {"io-threads": "4"}


def client_runner(tmp_path, monkeypatch, runs=1, **info):
    import contextlib

    import valkey_benchmark

    monkeypatch.setattr(valkey_benchmark, "resolve_ref", lambda c, p: SHA)
    monkeypatch.setattr(
        vpb_result, "collect_host", lambda *a, **k: (FACTS["client_host"], None)
    )
    monkeypatch.setattr(vpb_result, "local_run", lambda *a, **k: (0, "valkey-benchmark 9.0.0\n", ""))  # fmt: skip
    cfg = load("write-read/sampler-smoke")[0]
    r = valkey_benchmark.ClientRunner(
        commit_id=SHA, config=cfg, cluster_mode=False, tls_mode=False, target_ip="10.0.0.5",
        results_dir=tmp_path, valkey_path=str(tmp_path), cores="4-7", runs=runs, repository="valkey-io/valkey",
        result_info={"data_set": "community", "ref": "9.0.0", "server_local": False, **info},
    )  # fmt: skip
    r._client_context = lambda *a, **k: contextlib.nullcontext(FakeServer())
    return r, cfg


def written(tmp_path):
    """(the layout the writer wrote under tmp_path, its one result)."""
    st = store.read(tmp_path / vpb_result.RESULTS_DIR)
    assert len(st.results) == 1, sorted(st.results)
    return st, next(iter(st.results.values()))


def test_server_facts_command_adds_one_build_to_the_file(tmp_path, monkeypatch):
    import socket
    import threading

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    body = "".join(f"{k}:{v}\r\n" for k, v in INFO.items()).encode()

    def serve():
        c, _ = srv.accept()
        c.recv(64)
        c.sendall(b"$%d\r\n%s\r\n" % (len(body), body))
        c.close()

    threading.Thread(target=serve, daemon=True).start()
    assert vpb_result.local_info(srv.getsockname()[1]) == INFO
    srv.close()
    monkeypatch.setattr(vpb_result, "local_info", lambda port, host: INFO)
    monkeypatch.setattr(vpb_result, "local_run", on_server)
    f = tmp_path / "server-facts.json"
    f.write_text(json.dumps({"a" * 40: entry()}))
    assert (
        vpb_result.main(["server-facts", str(f), "--sha", SHA, "--peer", "10.0.0.9"])
        == 0
    )
    assert vpb_result.read_server_facts(f) == {"a" * 40: entry(), SHA: entry()}
    with pytest.raises(SystemExit):
        vpb_result.main(["server-facts", str(f), "--sha", "v9.0.0"])


def session_doc(name, maxmemory, session="2026-12-01T21:00:00+00:00"):
    """A scenario.py leg's run file: one config of mixed-rw in one session, its server at a maxmemory."""
    cfg = load(f"mixed-rw/{name}")[0]
    f = copy.deepcopy(FACTS)
    f["server_config"] = dict(f["server_config"], maxmemory=maxmemory)
    doc = vpb_result.benchmark_run(
        cfg,
        invocations(cfg),
        data_set="community",
        build=BUILD,
        config=vpb_result.harness_config(cfg, cfg["scenario_model"]["path"]),
        facts=f,
        session=session,
    )
    return doc


def regroup_module():
    """scripts/regroup_runs.py as a module."""
    path = Path(__file__).resolve().parent.parent / "scripts" / "regroup_runs.py"
    spec = importlib.util.spec_from_file_location("regroup_runs", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def published(data: Path, docs):
    """The docs written where a results repo keeps them, data/<data set>/<run id>.json with their series."""
    mod = regroup_module()
    for d in docs:
        folder = data / schema.data_set_dir(d["run"]["data_set"])
        folder.mkdir(parents=True, exist_ok=True)
        mod.write(d, folder / f"{d['run']['id']}.json", True)
    return data


def session_ids_module():
    """scripts/set_session_ids.py as a module."""
    path = Path(__file__).resolve().parent.parent / "scripts" / "set_session_ids.py"
    spec = importlib.util.spec_from_file_location("set_session_ids", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GATE_SET = "lineage-superset-main-v2-faa60ac72-certify-2026-12-02"
SCREEN_SET = "lineage-superset-main-v2-001-xadd-screen-2026-12-03"


def published_in(doc, data_set, run_id, session):
    """A copy of a run published under a data set, made in a session that started then."""
    d = copy.deepcopy(doc)
    d["run"].update(data_set=data_set, id=run_id, session=session)
    d["run"].pop("session_id", None)
    return schema.finish(d)


def convert_module(data_dir):
    """scripts/convert_runs.py as a module. Its command line runs on import, so it is given an empty data
    directory to convert."""
    path = Path(__file__).resolve().parent.parent / "scripts" / "convert_runs.py"
    argv = sys.argv
    sys.argv = ["convert_runs.py", str(path.parent.parent), str(data_dir)]
    try:
        spec = importlib.util.spec_from_file_location("convert_runs", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = argv


def old_format(doc):
    """A run file as it was written before runs were grouped: its one config in harness, no scenario or session,
    and no config, keyspace or settings of its own on a cell."""
    d = copy.deepcopy(doc)
    r = d["run"]
    (entry,) = r.pop("configs").values()
    r["harness"] = dict(
        r["harness"], config=entry["path"], config_inline=entry["inline"]
    )
    for k in ("scenario", "session"):
        r.pop(k)
    for c in d["cells"]:
        for k in ("config", "keyspace", "server_config"):
            c.pop(k, None)
    return d


def fix_module():
    """scripts/fix_build_identity.py as a module."""
    path = Path(__file__).resolve().parent.parent / "scripts" / "fix_build_identity.py"
    spec = importlib.util.spec_from_file_location("fix_build_identity", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_check_rejects_host_identifier_keys():
    batch, _ = emit("sampler-smoke.json", load("write-read/sampler-smoke")[0])
    doc = batch.results[0]
    for bad in (
        "hostname",
        "instance_id",
        "private_ip",
        "availability_zone",
        "mac_address",
    ):
        d = copy.deepcopy(doc)
        d["rundef"]["inputs"]["server_config"][bad] = "x"
        assert any(
            "names a host identifier" in e
            for e in schema.check_doc(d, "x", None, batch.blobs)
        ), bad
    d = copy.deepcopy(doc)
    d["reps"][0]["hostname"] = "x"
    assert schema.check_doc(d, "x", None, batch.blobs)


def test_the_matrix_flags_name_the_build_no_other_source_can(tmp_path):
    batch, _ = matrix_batch(checkout={}, repository="o/valkey", ref="my-branch")
    for binary in batch.blobs["binary"].values():
        assert (binary["repo"], binary["ref"]) == ("o/valkey", "my-branch")
    assert check(batch) == []
    assert vpb_result.write_results(tmp_path, batch)
    # the branch is a binary field, so the same cells under another branch are other rundefs
    other, _ = matrix_batch(checkout={}, repository="o/valkey", ref="other-branch")
    assert {d["rundef"]["fingerprint"] for d in other.results} & {
        d["rundef"]["fingerprint"] for d in batch.results
    } == set()
    # and the checkout still wins over the flags
    batch, _ = matrix_batch(repository="o/valkey", ref="my-branch")
    assert sorted(b["ref"] for b in batch.blobs["binary"].values()) == [
        "a-candidate-branch",
        "unstable",
    ]


def test_a_matrix_run_no_source_can_name_is_not_written(tmp_path):
    with pytest.raises(ValueError, match="build's repo, ref"):
        matrix_batch(checkout={})
    assert not (tmp_path / vpb_result.RESULTS_DIR).exists()


def test_a_run_whose_build_is_not_identified_is_not_written(tmp_path):
    cfg = load("write-read/sampler-smoke")[0]
    for key in ("repo", "ref", "sha"):
        with pytest.raises(ValueError, match=f"build's {key}"):
            vpb_result.benchmark_results(
                cfg,
                invocations(cfg),
                data_set="official-ci",
                build=dict(BUILD, **{key: None}),
                config=vpb_result.harness_config(cfg, cfg["scenario_model"]["path"]),
                facts=copy.deepcopy(FACTS),
            )
    assert not (tmp_path / vpb_result.RESULTS_DIR).exists()
    batch, _ = emit("sampler-smoke.json", cfg)
    assert vpb_result.write_results(tmp_path, batch)


def test_client_run_takes_the_remote_servers_facts_from_its_file(tmp_path, monkeypatch):
    e = entry()  # before client_runner stubs the host reads
    r, cfg = client_runner(tmp_path, monkeypatch, server_facts={SHA: e})
    s = cfg["test_groups"][0]["scenarios"][0]
    proc = MetricsProcessor(SHA, False, False, "t", None, None, None, None)
    r._write_result_records(
        [{"scenario": s, "group": 1, "rows": rows_for(proc, s)}], None
    )
    st, doc = written(tmp_path)
    fp = doc["rundef"]["fingerprint"]
    assert schema.check_doc(doc, "x", None, st.blobs) == []
    host, binary = st.host(fp), st.binary(fp)
    setup = doc["rundef"]["inputs"]["setup"]
    assert host["server"] == e["host"]
    assert setup["pinning"] == "server CPUs 60-63, client CPUs 4-7"
    assert (setup["cores"], binary["args"], binary["binary_sha256"]) == (
        4,
        ["BUILD_TLS=no"],
        "f" * 64,
    )
    assert binary["time"] == "2026-11-18T10:00:00Z"
    # no entry for the build: the results are written with what INFO says
    other = tmp_path / "other"
    r, _ = client_runner(other, monkeypatch, server_facts={"a" * 40: e})
    r._write_result_records(
        [{"scenario": s, "group": 1, "rows": rows_for(proc, s)}], None
    )
    st2, doc2 = written(other)
    assert st2.host(doc2["rundef"]["fingerprint"])["server"]["cpu_model"] is None


def test_source_date_epoch_is_an_integer_or_null():
    batch, _ = emit("sampler-smoke.json", load("write-read/sampler-smoke")[0])
    binary = next(iter(batch.blobs["binary"].values()))
    for ok in (1795031192, None):
        doc = store.blob("binary", dict(binary, source_date_epoch=ok))
        assert schema.check_blob("binary", doc, "x") == []
    bad = store.blob("binary", dict(binary, source_date_epoch="1795031192"))
    assert any(
        "source_date_epoch is not an integer" in e
        for e in schema.check_blob("binary", bad, "x")
    )


def test_a_config_declares_its_key_names_and_the_results_record_them():
    cfg = load("write-read/sampler-smoke")[0]
    cfg["key_names"] = {"prefixes": ["t:"], "index_digits": 12}
    benchmark.validate_config(cfg)
    batch, _ = emit("sampler-smoke.json", cfg)
    assert batch.results[0]["key_names"] == {"prefixes": ["t:"], "index_digits": 12}
    assert check(batch) == []
    plain, _ = emit("sampler-smoke.json", load("write-read/sampler-smoke")[0])
    assert plain.results[0]["key_names"] is None
    # a declaration is no part of the rundef: the same cells either way
    assert {d["rundef"]["fingerprint"] for d in plain.results} == {
        d["rundef"]["fingerprint"] for d in batch.results
    }
    with pytest.raises(ValueError):
        benchmark.validate_config(dict(cfg, key_names={"prefixes": ["id:"]}))


def test_a_rep_carries_its_per_second_series_and_check_reads_it():
    cfg = load("write-read/sampler-smoke")[0]
    invs = invocations(cfg)
    s = {"t0": "2026-12-02T10:00:00+00:00", "phases": {"populate": 0, "run": 2.0}}
    invs[0]["series"] = dict(s, t=[0, 1.0, 2.0], ops=[None, 10, 20])
    batch, _ = emit("sampler-smoke.json", cfg, invs=invs)
    rep = next(r for d in batch.results for r in d["reps"] if r.get("series"))
    assert rep["series"]["ops"] == [None, 10, 20]
    assert "series" not in cells.rep_metrics(rep)
    assert check(batch) == []
    for bad, why in [
        (
            dict(s, t=[0, 1.0, 2.0], ops=[1, 2]),
            "series ops is not a number or null per t",
        ),
        (dict(s, t=[0, 2.0, 1.0]), "series t does not rise"),
        (dict(s, t=[0], qps=[1]), "series qps is not one of"),
        ({"t": [0]}, "series needs t0, phases and t"),
    ]:
        rep["series"] = bad
        assert any(why in e for e in check(batch)), why
