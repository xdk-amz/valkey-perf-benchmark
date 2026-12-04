# Run file (`vpb-result`)

| Term | Meaning |
|---|---|
| rep | One measurement of a cell. |
| cell | One config of a scenario (`mixed-rw` `zipf80-v5120-tiering`) on given hardware, branch and commit, with its reps. |
| run | The cells run for a scenario on the same host pair, branch, commit and session. One file. |
| session | One sitting of the harness: a `scenario.py` or `benchmark.py` invocation, or a matrix run. A sitting sharded over several hosts is one session, and every shard's runs carry its id. |

One file per run. What every cell of the run shares is the run's: the build, the
hosts, the load generator, network path, the harness commit, the scenario, the
server settings every cell has with one value, and the io-threads, pinning and
cores every cell has with one value. What a cell has of its own is the cell's:
its scenario config, its other server settings, its own io-threads, pinning and
cores when the run's cells differ in them (a perf matrix sweeps io-threads in one
session), its keyspace, value size and clients. In a same-host A/B the two builds are two runs,
two files, whose reps share pair ids. `vpb_result.py` writes them,
`<results>/<commit or build label>/vpb-runs/<run id>.json`; each write of a
session joins the run file of its build there.

```json
{
  "schema": "vpb-result",
  "run": {
    "id": "...", "data_set": "...", "scenario": "mixed-rw", "session": "...", "session_id": "...",
    "started": "...", "finished": "...",
    "build": {"repo": "...", "ref": "...", "sha": "...", "time": "...", "version": "...", "source_date_epoch": 0},
    "harness": {"repo": "...", "sha": "..."},
    "configs": {"<config id>": {"path": "scenarios/mixed-rw/configs/zipf80.json", "inline": null}},
    "fingerprint": {"hash": "...", "build": {}, "server": {}, "client": {}, "server_config": {},
                    "load_generator": "...", "network_path": "...", "pinning": "...", "io_threads": 4, "cores": 4},
    "reproduce": "<one command>",
    "key_names": {"prefixes": ["k:"], "index_digits": 12}
  },
  "cells": [
    {"id": "...", "family": "...", "command": "...", "command_line": "...",
     "shape": {"type": "...", "encoding": null, "size": 16, "size_unit": "B"}, "mix": "none",
     "pipeline": 1, "clients": 50, "keyspace": 4000000, "config": "<config id>",
     "server_config": {"maxmemory": "1072693248"},
     "metrics": {"server_ops": {"median": 0, "min": 0, "max": 0, "cv": 0}},
     "reps": [{"rep": 1, "pair": "u3r1", "t": "...", "ok": true, "server_ops": 0, "p50_ms": 0}],
     "missing": null}
  ]
}
```

A field the run could not read is null.

## Run

| Field | Meaning |
|---|---|
| `id` | Lowercase id, unique in a results repository; the file is `<id>.json`. Written as `<started date>-<scenario>-<ref>-<commit, 9 hex>-<8 hex of the fingerprint hash and the session>`. |
| `scenario` | The scenario every cell ran (each cell's `family`). |
| `session` | When the session that ran the run started (ISO 8601), or null. One invocation of the harness, so the shards of one sharded session each have their own. |
| `session_id` | The session the run was made in, the same in every run file of that one sitting: both builds of an A/B, every scenario leg, and every shard of a sitting a driver sharded over hosts, which names it with `--session-id`. Without one, `s<the session's start, compact UTC>-<4 hex of that start>` (`vpb_result.session_id`), so one invocation's runs share it on their own. Lowercase, at most 64 characters, and never a host name or id. Absent in files written before it, and in a run whose session is not known; a reader with no id to go on reads a run's data set as its sitting. Not a fingerprint field, and not part of the run id. |
| `data_set` | `official-ci`, `curated:<owner>`, `community`, `fork:<owner>/<repo>` (`--data-set`), or a published data set: `lineage-<lineage>-<node>-<screen\|certify>-<date>`, `pr-<repo>-<number>-<date>`, `version-matrix-<span>-<date>` or `baseline-<scenario>-<label>-<date>` (`publish --dataset`). |
| `started`, `finished` | ISO 8601 times of the first and last rep. |
| `build.repo`, `build.ref`, `build.sha` | `owner/name`, the branch or tag, the 40-hex commit. The repository and branch the build itself names, never a lookup by commit: GitHub answers a fork's commit through its parent repository. Per field, the first source that answers: the build's own checkout (its origin remote, and the branch HEAD was on or a branch at the commit), then a `build-info.json` beside the binary for a build shipped as a bare file, then `--repository` / `--ref` (`dashboards/explorer/README.md`). A run whose build has no repository or branch is not written. |
| `build.time` | Commit time. |
| `build.version` | Server version from `INFO server`. |
| `build.source_date_epoch` | The `SOURCE_DATE_EPOCH` the build was made with, from VPB's build stamp: the commit's committer time in Unix seconds. With it, and the checkout's path mapped out of the debug info, builds of one commit with one toolchain have one sha256 in any directory on any host. Null for a build VPB did not make. |
| `harness.repo`, `harness.sha` | The VPB checkout that ran. |
| `configs` | Every scenario config the cells ran, by id (12 hex of the sha256 of its canonical JSON): `path` in the harness repo, and `inline`, the config itself when the path does not say it all (overrides, a generated config). |
| `fingerprint.hash` | The Benchmark Fingerprint (below). |
| `fingerprint.build` | `settings` (allocator, bits, compiler, multiplexing, clock, git dirty flag from `INFO`), `args` (make arguments from VPB's build stamp), `binary_sha256`. |
| `fingerprint.server`, `fingerprint.client` | Host facts of the server's host and the client's (several client hosts: a value they agree on, else their values joined). |
| `fingerprint.server_config` | The server settings every cell has with one value: `CONFIG GET` of the performance settings and every setting the run set; secrets, paths and addresses are never asked for. |
| `fingerprint.load_generator` | The load generator's `--version`. |
| `fingerprint.network_path` | `loopback`, `same host, non-loopback address` or `network, separate hosts`, with `, TLS` when on. |
| `fingerprint.pinning` | CPUs the server and the client ran on, the value every cell has; null when the run's cells differ in it, as for io-threads. |
| `fingerprint.io_threads`, `fingerprint.cores` | Server io-threads and the number of server CPUs, the value every cell has; null when the run's cells differ in it, and then each cell's `setup` carries its own. |
| `reproduce` | One command that reruns the run. A config renamed after its runs were published (`scripts/rename_cells.py`) keeps the name it had in the harness commit this command checks out, so the config file it names can differ from `configs[].inline.scenario_model.config`. |
| `order` | The order the run's reps were made in, on a run that ran ABA (`--order aba`): `scheme` `"aba"` and `rounds`, its groups of B per cell (one group means every cell ran A B A, so a reader counts only a B rep with an A rep on both sides). Absent on any other run, and in files written before it. Not a fingerprint field. |
| `sampling` | The per-second sampling of a run that was sampled: `sources` (`valkey_info`, `latency_histogram`, `process_cpu`, `disk`) and `cpu`, the CPU the sampler thread was pinned to, or null when it ran unpinned. Absent on a run with no `series`, and in files written before it. Not a fingerprint field. |
| `series_file` | The file beside this one holding the reps' per-second series, `<run id>.series.json` (below). Absent in a run with no sampled rep, and in memory, where a run holds its series itself. Not a fingerprint field. |
| `key_names` | The key names the run's config writes itself, from its `key_names` declaration: `prefixes` (each one or more segments ending in `:`, none naming an identifier such as `account:` or `id:`) and `index_digits` (the zero-padded index width, default 12), or null. The identifier scan passes a 12-digit number in this file only when its whole token is VPB's own key name or a declared prefix and an index of that width. Absent in files written before it. Not a fingerprint field. |

| Host fact | Meaning |
|---|---|
| `instance_type` | From the instance metadata (IMDSv2), else the EC2 DMI product name. |
| `arch` | `uname -m`. |
| `cpu_model` | lscpu model name, else the Arm part from `/proc/cpuinfo`. |
| `cpu_microcode` | x86 microcode, else the Arm MIDR and REVIDR registers. |
| `cpu_topology` | CPUs, sockets, cores, threads, NUMA nodes, L3. |
| `memory` | `MemTotal`, GiB. |
| `nic` | Driver and link speed of the interface carrying the benchmark traffic, or `loopback`. |
| `virtualization` | `systemd-detect-virt`: VM type or `bare metal`, and any container. |
| `cgroup_cpu_limit` | cgroup v2 `cpu.max` of the measured process, `none` when unlimited. |
| `os` | `PRETTY_NAME` from `/etc/os-release`. |
| `kernel` | `uname -r`. |
| `kernel_boot_options` | `/proc/cmdline` without root devices, paths, addresses or ids. |
| `kernel_runtime_settings` | THP and its defrag, ASLR, NUMA balancing, cpufreq governor, turbo, idle states. |

## Cell

| Field | Meaning |
|---|---|
| `id` | The scenario's id in the run (`listpack16.none.sadd_new.P1`, `SET-d16-p1-c1600`). A `scenario.py` cell is its config and sweep point (`zipf80-tiering`, `size-sweep.item-size-500`). Unique in the file. |
| `base` | Optional: the id of the cell this one is a variant of, a config it extends (`zipf80` for `zipf80-tiering`). Compare pairs the cell with that cell of another build when the other build has no cell of this id. Absent when the cell is its own base. |
| `family` | Scenario family: the config's `test_name`, lowercased (`continuous` for the basic format). |
| `command` | Lowercase command or workload id. |
| `command_line` | The command template the load generator sent. |
| `shape` | `type` (`string`, `set`, `hash`, `list`, `zset`, `stream`), `encoding` (expected server encoding without TTLs), `size` (bytes, or members per key), `size_unit` (`B` or `members`). |
| `mix` | TTL or expiry mix: `none`, or the scenario's mix id (`10pct`, `exp_half`). |
| `pipeline`, `clients` | Pipeline depth per connection and total client connections. |
| `keyspace` | The keys the cell works on, from its config; null when the config does not say. |
| `config` | The id of the cell's scenario config in `run.configs`. Two cells of one id compare only when they name the same config; a variant (`base`) is meant to differ from its base. |
| `server_config` | The cell's server settings that not every cell of the run has with one value (`{}` when none). With `run.fingerprint.server_config` they are the cell's whole server config. |
| `setup` | Optional: the cell's own `io_threads`, `pinning` and `cores`, the ones not every cell of the run has with one value. With `run.fingerprint` they are the cell's whole setup. Absent on a cell that shares all three, and in files written before it. |
| `metrics` | Every metric a valid rep measured: `median`, `min`, `max` and `cv` of its valid reps. |
| `reps` | Every rep: `rep` (1, 2, ...), `pair` (shared by the reps of builds made back to back on one host pair, else null: `matrix_runner.py` sets it per rotation, or per ABA group as `<cell>.<group>` when it ran ABA, `benchmark.py` from `--pair-id`, `scenario.py` per ABA group as `<base>.<group>`), `t` (start time), `ok`, `why` when `ok` is false, each metric's value and, when the server was sampled (`per_second_sampling`), `series` and the optional `series_match`. |
| `missing` | Why no rep is valid; null when `metrics` has any. |

A rep's `series` holds its per-second readings of the server from the populate to the end of
the measured run (`metrics_sampler.series`): `t0` (the first reading's time), `t` (seconds
since `t0`, rising), `phases` (the `t` each phase's readings start at: `populate`,
`after_populate`, `warmup`, `run`) and a value or null per `t` for each series below, in the
sections the pages group them into. A run whose `per_second_sampling` is null was taken with
sampling off and its reps carry no per-second series.

A rep that carries `series` may carry `series_match`, how those series were matched to the readings
they were taken from, in the run file beside the marker and not in the series file, so a page knows
it before it fetches a chart's series. It is one of:

| `series_match` | The rep's series are |
|---|---|
| `exact` | the rep's own: the readings were recorded with its identity, or its cell's file held one rep per cell, read in rep order. The value when the field is absent. |
| `rate` | matched to it by its published rate: the readings were read back over the cell's window and laid against the rep whose rate they are. |
| `time-order` | matched to it by the order they were sampled in, which no rate confirms. |
| `unmatched` | one of the cell's own reps, which rep not established: the readings could not be matched to any (a window the sampler left a hole in reads back as no rate), and took the rep left over. |

`exact` and an absent field are a recorded match and the pages say nothing; a chart that draws a
series of the other three says so (`web/series.js` `MATCH_NOTES`). `cells.py` `SERIES_MATCHES` holds
the values the check accepts. `scripts/convert_series.py` writes `exact` for the reps it converts,
since it reads the cell's own file in rep order.

A rep of a perf matrix run (`matrix_runner.py`) is sampled through its measured window alone, so
its series is all `run`: the sampler starts before the window's first INFO reading and stops after
its last, never during the preload or the load's warm-up. Its thread takes the CPU named by
`run.sampling.cpu`: the config's own `per_second_sampling.cpu_range`, or else the highest CPU the
host it samples from leaves free of every range the run pins its server threads and its generators
to, so its own reads stay off a measured CPU. A run that pins neither side, and one whose ranges
cover every CPU of that host, sample unpinned.

## Series file (`vpb-series`)

A rep's series hold a value a second for each series below, which over a run's reps is many times the
rest of the run file, and only the pages' time charts read them. So a written run file names
`<run id>.series.json` beside it in `run.series_file`, carries `series: true` on each rep whose
series are in that file, and the pages fetch it only for a chart that needs it. The series file is
`{"schema": "vpb-series", "run": "<run id>", "cells": {"<cell id>": {"<rep>": {<the rep's series>}}}}`,
and holds an entry for exactly the reps the run file marks. `series_file.py` splits the two as a file
is written and joins them as it is read, so everything else works on one run with its series in it.
A file written before the split holds its series in the run file and reads unchanged.

A counter is recorded as its per-second rate over the two readings, a gauge as the reading, because
the pages chart every series over time. The readings they are taken from are not copied in: one
`INFO ALL` reply is larger than every series of its tick together, and nothing charts it. They stay
in the sampler's own `timeseries.jsonl` beside the run on the host that ran it, which
`scripts/convert_series.py` converts into these series again, under the same run id, when a series is
added or fixed. `cells.py` `SERIES_IDS` lists the ids the run-file check
accepts; `web/series.js` `SERIES_DEFS` holds the same ids with the section and unit the pages show.
A series no reading of the run has is left out of the file, and a section whose series are all
absent is not shown. Tiering, Throttle, Spill Pipeline and Promotion need a build with external storage on.

Builds name some of the same readings differently. Where a series has two sources below, the sampler takes the
first field the reading carries, so one series holds the same quantity whichever build wrote the run.

### Throughput

| Series | Unit | From |
|---|---|---|
| `ops` | ops/s | The change in every command's `cmdstat` calls, the sampler's own left out, over the change in `server_time_usec`. |
| `total_commands_s` | ops/s | `total_commands_processed`, rate. |
| `keyspace_hits_s`, `keyspace_misses_s` | ops/s | `keyspace_hits`, `keyspace_misses`, rate. |

### Memory

| Series | Unit | From |
|---|---|---|
| `used_memory`, `used_memory_rss` | B | `INFO memory`. |
| `maxmemory` | B | `maxmemory`. |
| `mem_frag_ratio` | ratio | `mem_fragmentation_ratio`. |

### Tiering

| Series | Unit | From |
|---|---|---|
| `values_in_memory_pct` | % | Keys (`INFO keyspace`) whose value is not in external storage (`storage_engine_total_num_items`). |
| `storage_bytes` | B | `storage_engine_allocated_db_size_bytes`: the values external storage holds. |
| `spilled_s` | items/s | `ext_storage_total_num_items_spilled_to_storage`, or `spill_serialized_count` on a build that names it that, rate. |
| `fetched_s` | items/s | `ext_storage_total_num_items_fetched_from_storage`, rate. |
| `spilling_items` | items | `ext_storage_num_items_spilling_to_storage`: the spills in flight. |

### Promotion

A value external storage holds is promoted when a read brings it back into memory: transiently for
that read, or permanently, so it stays. Only a build whose external storage promotes reports these
counters, and the data tiering build `7d134bd82` reports none of them, so its runs have no
Promotion section at all.

| Series | Unit | From |
|---|---|---|
| `transient_promotions_s` | items/s | `total_transient_promotions`, rate. |
| `promotion_clients_served_s` | clients/s | `transient_promotion_clients_served`, rate: the clients those promotions served, several of which one promotion can serve. |
| `permanent_promotions_s` | items/s | `total_permanent_promotions`, rate. |

### CPU

`host_cpu_user_pct`, `host_cpu_sys_pct` and `asio_cpu_pct` read `/proc` on the machine the sampler runs on, so a
run whose server is on another host has the INFO series and not these three.

| Series | Unit | From |
|---|---|---|
| `host_cpu_user_pct`, `host_cpu_sys_pct` | % | The `cpu` line of `/proc/stat` (`process_cpu.proc_stat`): the change in user and nice, and in system, over the change in user, nice, system and idle. |
| `valkey_cpu_user_pct`, `valkey_cpu_sys_pct` | % | `used_cpu_user_main_thread`, `used_cpu_sys_main_thread`: the change in seconds over the seconds between the readings. |
| `valkey_cpu_total_pct` | % | The two above added. |
| `asio_cpu_pct` | % | `process_cpu.threads`, the server threads whose `comm` starts `fc_io` (the storage engine's IO threads): the change in their `utime` and `stime` ticks over the ticks the interval holds, 100 a second. A thread read once, because it started or went inside the interval, is left out. |

### Disk

Every disk series but `disk_hit_pct` comes from the `stat` of the whole disk backing the server's
data directory (`disk.stat`, `/sys/block/<dev>/stat`), over the seconds between two readings. The
source reads `/sys`, so a run whose server is on another machine has none of them, and a rate is
absent for a reading whose device changed or whose counters went backwards.

| Series | Unit | From |
|---|---|---|
| `disk_read_iops`, `disk_write_iops` | IO/s | Reads and writes completed, rate. |
| `disk_read_mb`, `disk_write_mb` | MiB/s | Sectors read and written, 512 B each, rate. |
| `disk_read_merges_s`, `disk_write_merges_s` | /s | Reads and writes merged, rate. |
| `disk_r_await_ms`, `disk_w_await_ms` | ms | Milliseconds spent reading, and writing, over the reads, and writes, that completed. |
| `disk_aqu_sz` | requests | Time in queue over the interval. |
| `disk_util_pct` | % | Milliseconds the disk was busy over the interval, capped at 100. |
| `disk_in_flight` | requests | Requests in flight at the reading. |
| `disk_req_sz_kb` | KiB | Sectors read and written over the requests that completed. |
| `disk_hit_pct` | % | `completion_read_ok` over `dram_value_hits` on a build that reports the pair, else `ext_storage_total_num_items_fetched_from_storage` over `keyspace_hits`, each the change between two readings: the share of hits external storage served. From INFO, so a run whose server is on another machine has it. |

### Throttle

| Series | Unit | From |
|---|---|---|
| `throttled_s` | ops/s | `ext_storage_throttle_total_commands`, rate. |
| `throttle_queued_clients` | clients | `ext_storage_throttle_queued_clients`. |
| `throttle_rate` | ops/s | `ext_storage_throttle_rate`: the rate the throttler holds clients to. It is `null` while the server is not throttling, which the server reports as -1, a sentinel and not a rate, so the chart's line breaks over those seconds. |
| `throttle_allowed_ops_s` | ops/s | `ext_storage_throttle_baseline_ops_per_sec`: the baseline it allows. |
| `blocked_clients` | clients | `blocked_clients`. |

### Spill Pipeline

| Series | Unit | From |
|---|---|---|
| `spill_submitted_s` | items/s | `spill_submitted_count` on a build that counts the spills handed over itself, else `ext_storage_total_num_items_spilled_to_storage` and `ext_storage_num_items_spilling_to_storage` added, rate: the spills handed over, finished or still in flight. |
| `spill_mean_bytes` | B | `ext_storage_spilling_mean_bytes`. |
| `spill_inflight_bytes` | B | `ext_storage_spilling_bytes`: memory the spills in flight hold. |

Spills serialized are `spilled_s` in Tiering: the build counts an item as spilled when its write to
external storage finishes, so `spill_serialized_count` and
`ext_storage_total_num_items_spilled_to_storage` are one reading under two names and there is no
separate series for them.

### Latency (server)

| Series | Unit | From |
|---|---|---|
| `server_p50_us`, `server_p99_us` | µs | `LATENCY HISTOGRAM` over every command but the sampler's own, between two readings, interpolated inside its power-of-2 buckets: the server's time in the command, not the client's latency. |
| `server_get_us`, `server_set_us` | µs | `cmdstat_get`, `cmdstat_set`: the change in `usec` over the change in `calls`, so the server's mean time in that one command over the second. Null on the first tick, on a tick the command took no call in, and over a `CONFIG RESETSTAT`; absent when the workload never ran the command. |
| `server_get_p50_us`, `server_get_p99_us` | µs | `LATENCY HISTOGRAM` of `get` alone, between two readings, interpolated in its power-of-2 buckets: the quantile of that one command's calls, where `server_p50_us` and `server_p99_us` hold every command together. |
| `server_set_p50_us`, `server_set_p99_us` | µs | `LATENCY HISTOGRAM` of `set` alone, the same way. |

### Not recorded

| Section | Metric | Why |
|---|---|---|
| Tiering | kbc fetching block, flash admit writes | Fields of tiering branches other than the build benchmarked: `7d134bd82` reports neither, and its `Ext_storage` and `Storage_engine` INFO sections hold no field of that meaning. |
| Throttle | throttle total throttled, as the framework counts it | `total_throttled_commands` counts every throttler, so `throttled_s` takes the external storage throttler's own counter instead. |
| Latency (client) | client get latency, client set latency | No build reports a client latency per second. The load generator reports one latency per rep, which a cell's `p50_ms` and `p99_ms` metrics carry, and it suppresses its own per-interval line under `--csv`, which every run passes. A reading per second needs a `valkey-benchmark` change to print its per-interval histogram. |

A file written before December 2026 names `reps` `runs`. `check`, `build`,
`publish`, `vpb_result.py` and the pages read both and write `reps`.

## Benchmark Fingerprint

`fingerprint-fields.json` (`vpb-fingerprint-fields/4`, fingerprint v6)
names every field and its path in `run`: the build, the scenario, the server
settings every cell shares, the io-threads, pinning and cores every cell
shares, load generator, network path, every host fact of the server and the
client, and the harness commit. The
hash is sha256 over the canonical JSON (keys sorted, no whitespace, UTF-8) of
`{field: value}` over every field, null included. Two sessions on one
fingerprint are two runs; their ids differ in the 8 hex the session adds.

## Results repository

| Path | Holds |
|---|---|
| `data/<data set directory>/<run id>.json` | One run. `official-ci/`, `curated/<owner>/`, `community/`, `fork/<owner>/<repo>/`, or the published data set's name. |
| `data/<data set directory>/<run id>.series.json` | That run's per-second series, when its reps have any (`vpb-series`, above). |
| `metrics.json` | `{"schema": "vpb-metrics", "version": 2, "metrics": {<id>: {"name", "unit", "operator"}}}`, every metric the runs use. `operator` is `">"` or `"<"`: B is better than A in the metric when B `<operator>` A. A version 1 file says `"better"` `higher` or `lower` instead, and carries each metric's `bar`; it reads as the same operators and bars. |
| `data/redirects.json` | `{"schema": "vpb-redirects", "runs": {<old run id>: {"run": <run id>, "cell": <cell id or null>}}}`: where each run id no longer published went when its files joined into one run (`scripts/convert_runs.py`, `scripts/regroup_runs.py`), and for a one-cell file its cell. The pages open the run, and its cell. |

| Metric | Name | Unit | Operator |
|---|---|---|---|
| `ops` | Throughput, as the client counts it | ops/s | `>` |
| `server_ops` | Throughput, as the server counts it | ops/s | `>` |
| `avg_ms`, `p50_ms`, `p95_ms`, `p99_ms`, `p999_ms` | Client latency | ms | `<` |
| `bytes_per_key` | Memory per key after the preload | B | `<` |

The bar a change has to clear is the comparing tool's own, not the metric's:
the explorer's defaults are `dashboards/explorer/bars.json`,
`{"schema": "vpb-explorer-bars", "version": 1, "bars": {<id>: [<relative %>,
<absolute part>, <the absolute part's unit>]}}` (`ops` `[2, 20, "ns per call"]`),
and the Compare page's bar inputs start from them.

## Published site (`python -m dashboards.explorer build`)

| Path | Holds |
|---|---|
| `data/manifest.json.gz` | `{"runs": [<manifest entry>], "redirects": {...}}`: what the pages need to list and pick a run without loading it, and the redirect map. |
| `data/<run id>.json.gz` | One run, as the repo holds it. |
| `data/<run id>.series.json.gz` | That run's per-second series, only when `--series-source site` or the data is not a GitHub checkout. |
| `metrics.json`, `bars.json`, `fingerprint-fields.json` | The metric definitions, Compare's default bars and the fingerprint field spec, plain. |

Every file under `data/` is written gzipped (`gzip -9`, no timestamp, so the
same data rebuilds to the same bytes) and the pages inflate it in the browser
with `DecompressionStream`, or with `web/inflate.js` where the browser has none
(Chrome before 80, Firefox before 113, Safari before 16.4). A host that serves
a `.gz` with `Content-Encoding: gzip` has the browser inflate it on the way in;
either way the pages read the same file. The repo itself keeps plain JSON. A
site published before this holds plain `data/*.json` and the scripts that read
them, so it keeps loading.

A manifest entry's `series_url` says where a page reads that run's per-second
series when they are not on the site: with `--series-source raw`, the default,
the series file stays in the results repo and the entry names it on
`raw.githubusercontent.com` at the commit the data was checked out at, which
keeps the largest files out of the Pages artifact. `--series-source site` writes
them beside the run files instead, and is the whole of the way back.

## Rules a file must pass (`python -m dashboards.explorer check`)

- `schema` is `vpb-result`; `run`, each cell and each rep have exactly the
  fields above (a rep: `rep`, `pair`, `t`, `ok`, `why` exactly when `ok` is
  false, metric values and an optional `series` whose `t` rises and whose
  series each have a number or null per `t`, or `true` when the run names a
  `series_file`).
- A rep's `series_match`, where it has one, is `exact`, `rate`, `time-order` or
  `unmatched`, and the rep carries `series`.
- A run naming a `series_file`: it is `<run id>.series.json`, it sits beside the
  run file, and it holds the series of exactly the reps marked `true`, each
  checked as above.
- `run.id` is a lowercase id, `run.data_set` a data set, `run.build.sha` 40 hex.
- `run.fingerprint.hash` equals the hash of the run's fields.
- Every metric is defined in `metrics.json` (`--metrics`) and has an
  operator there; each cell's
  `metrics` summarize its valid reps; `missing` is set exactly when no metric
  was measured; rep numbers and cell ids do not repeat.
- Every cell's `family` is `run.scenario` and its `config` an id in
  `run.configs`, each config named by a cell and keyed by its own id;
  `run.fingerprint.server_config` is exactly the settings every cell has with one
  value, and no cell's `server_config` repeats one of them.
- `data/redirects.json` names only ids no longer published, each pointing at a
  published run and, when it names one, a cell of it.
- With `--data-root`, the file is `data/<data set directory>/<run id>.json`
  and no two files hold one run id.
- No key (outside the harness config) names a host identifier: hostname, IP,
  MAC, instance id, zone, account id, serial, machine id, UUID.
- No internal identifiers anywhere: no IP or MAC addresses, instance, account,
  security group, subnet or AMI ids, zones, UUIDs, internal or cloud
  hostnames, internal links, e-mail addresses or local paths (`idscan.py`).
