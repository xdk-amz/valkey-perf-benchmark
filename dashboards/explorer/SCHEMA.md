# Result file (`vpb-result/2`)

One file per result: every rep of one rundef, pooled. The model is four things and nothing else
(`dashboards/explorer/model.py`, `web/model.js`, `model-fields.json`):

| Object | Is | Key |
|---|---|---|
| cell | a scenario and the values of the identity fields that scenario declares | 12 hex of sha256 over `{"scenario", "identity"}` |
| binary | server, load generator and other executables, by commit and build config | 12 hex over `binary_identity`: `repo`, `ref`, `sha`, `settings`, `args` |
| host | hardware, OS and its tuning, server side and client side | 12 hex over the host object |
| rundef | a cell, a binary, a host and the declared non-identity inputs | 64 hex over `{"cell", "binary", "host", "inputs"}` |
| rep | one execution of a rundef | its number in its result |
| result | every rep of one rundef, pooled | its rundef's fingerprint |
| comparison | two results of one cell, metric by metric | its two fingerprints |

A setting off a scenario's identity list never splits a cell: tiering on and tiering off are one cell
and two rundefs. Nothing splits a result either -- a rerun's reps join the ones they re-measured, and
the data set a rep was published in is a field on the rep.

```json
{
 "schema": "vpb-result/2",
 "cell": {
  "scenario": "mixed-rw",
  "identity": {"workload": "zipf80-v128", "command": "SET | GET", "data_size": 128, "key_size": null,
               "pipeline": 1, "clients": 200, "rw_mix": null, "zipfian": null, "ttl": "none",
               "io_threads": 1},
  "key": "7c1f0ab39d42",
  "label": "zipf80-v128 · SET | GET · size 128 · pipeline 1 · clients 200 · ttl none · io-threads 1"
 },
 "rundef": {
  "cell": "7c1f0ab39d42",
  "binary": "4d9e21ab77c0",
  "host": "11bc93de4a06",
  "inputs": {
   "server_config": {"maxmemory": "1072693248", "ext-storage-enabled": "yes"},
   "setup": {"pinning": "server CPUs 1-8, client CPUs 16-95", "cores": 8},
   "config": "b1f1d4a7c0c1",
   "load_generator": "valkey-benchmark 8.2.0",
   "network_path": "network, separate hosts",
   "harness": "3333333333333333333333333333333333333333"
  },
  "fingerprint": "9a2f...64 hex"
 },
 "metrics": {"server_ops": {"n": 3, "median": 1000000, "min": 990000, "max": 1010000,
                            "cv": 0.00816, "spread_pct": 2.0}},
 "missing": null,
 "reps": [{"rep": 1, "t": "2026-12-01T10:00:00+00:00", "ok": true, "data_set": "curated/xdk-amz",
           "server_ops": 1000000, "p50_ms": 0.2, "series": true, "series_match": "exact"}],
 "reproduce": "<one command>",
 "key_names": {"prefixes": ["k:"], "index_digits": 12},
 "series_file": "series.json"
}
```

## Cell

| Field | Meaning |
|---|---|
| `scenario` | The scenario the reading ran, as the results name it (`continuous`, `mixed-rw`, `set commands`, `perf matrix`, ...). It picks the identity list. |
| `identity` | Every identity field the scenario declares, in the spec's order, each the value the reading had. No field is left out and none is null: a field a run file did not write down is filled from what the reading ran, and one nothing determines reads `"unrecorded"` (below). |
| `key` | 12 hex of the sha256 of the canonical JSON of `{"scenario", "identity"}`. Two readings are of one cell exactly when these two fields agree. |
| `label` | The identity in words, for a list. Derived (`store.label`), never read back. |

`model-fields.json` (`vpb-model-fields/1`) is the spec: `identity_fields` names every field and the
paths it resolves from, and `cell_identity` names each scenario's own list. The lists for `commands`
and `read-write` are the ones the scenario runners declare in
[valkey-perf-benchmark#109](https://github.com/valkey-io/valkey-perf-benchmark/pull/109) (`a72ab677`,
`scenarios/<scenario>/run.py` `IDENTITY`); `perf matrix` and `set commands` are the fork's own, and a
scenario with no list of its own takes the `default` row.

### A field the reading did not record

An identity field is part of a cell whether the run file wrote it down or not; a null there would say
the reading ran with no keyspace, which is never true, and it would split one rundef's reps across
two cells. So a reading with a null is filled, in this order (`derive.py`):

| From | Source it records |
|---|---|
| the run's own scenario config: the `inline` config the file carries, or the config file the run named, at the VPB commit the run recorded (`run.harness.sha`), followed through its `extends` chain | `config@<sha>` |
| the runner's default at that commit: the abstract base config an `extends` chain ends at, or what the load generator does when the config names no flag (no `--zipfian` is a uniform key choice) | `default@<sha>` |
| the run recorded no commit, and the config it named held one value at every state the config files were in before the run started: the run read that value whichever commit drove it | `config@<first>..<last> (unchanged)`, or `default@<first>..<last> (unchanged)` for a value of the base config, naming the first and last commit that set those files up to the run |
| nothing determines it | `unrecorded`, which is also the value in `identity` |

`derived` on the result names each field that was filled and its source,
`{"keyspace": "config@b9c84839..."}`. It is absent on a result whose readings recorded every field. A
filled value equal to a recorded one is the same identity, so the reps of one rundef are still one
result; a merge of two writes keeps the union of what each filled.

`workload` is the cell id the harness gave the workload, with the scenario's non-identity markers
stripped: `mixed-rw`'s trailing `-tiering`, and `perf matrix`'s swept `-p<n>` and `-iot<n>` segments.
It is an identity field of every scenario, because the published data records neither read mix nor
access pattern per cell, so without it `unif80-v512` and `zipf80-v512` would be one cell.

## Rundef

| Field | Meaning |
|---|---|
| `cell` | The cell's key. |
| `binary` | The binary's key: `data/binary/<key>.json`. |
| `host` | The host's key: `data/host/<key>.json`. |
| `inputs` | The declared non-identity inputs: `server_config` (every server setting outside cell identity, null when none was read), `setup` (`pinning`, `cores`), `config` (the scenario config's key, `data/config/<key>.json`), `load_generator`, `network_path`, `harness` (the harness commit). |
| `fingerprint` | 64 hex over the four above, the binary and host by their keys. It names the result's folder. |

`harness` is the one input a run may leave unrecorded, and a run is not two runs for having been
published once with it and once without: a write of either lands on the result the other left, under
the rundef that recorded the commit, with each rep kept once (`store.one_rundef`).

A binary is `repo`, `ref`, `sha`, `version`, `time`, `source_date_epoch`, `settings`, `args` and
`binary_sha256`; a host is `server` and `client`, each the facts `model-fields.json` `host_facts`
names; a config is `{"path", "inline"}`. Each sits in one file named by its own hash, because every
result that ran on it references it: written into each result instead, the binary and host alone add
5.6 MB of the seed's 9.8 MB, and the configs 9.7 MB more.

### What makes a binary

A binary is the commit it was built from and the build config it was built with --
`model-fields.json` `binary_identity`: `repo`, `ref`, `sha`, `settings`, `args` -- and its key is 12
hex over those. The rest of the file is `binary_recorded`: `version`, `time`, `source_date_epoch` and
`binary_sha256`, what a run read off the build beside it. A run that recorded the build's source date
and one that did not measured one binary, so the recorded fields never split it: two readings of one
build are one file holding what either of them wrote down (`model.merge_binary`), and a recorded field
two runs state differently is an error, because one commit built one way has one build time and one
sha256 and picking between them would hide that the build is not reproducible.

`args` is a declaration, so `null` and `[]` are two binaries: a build that stated no make arguments
and a build that stated an empty list are not the same statement, and nothing in the data says the two
were built alike. The same holds for `settings`. Two builds of one commit are therefore two binaries
whenever either declares a build config the other does not -- `intern-root 9f22e5161` with
`BUILD_TLS=no` and without it stay two -- and only what a run recorded about a build is dropped from
its identity.

Every binary reads as itself in a picker or a label (`store.binary_labels`, `web/common.js`
`buildBinaryLabels`): the branch and the commit, short, and for each binary whose base another one
shares, the identity fields the group disagrees on -- `intern-root · 9f22e5161 · BUILD_TLS=no` against
`intern-root · 9f22e5161 · default args`. A build setting is named by the keys the group disagrees on,
not by the whole of it; a binary that declares nothing where another declares something reads as
`default args` or `default settings`, so the two are told apart by what each is rather than by a
marker on one. `check` reports two binaries whose labels read alike before the key is added as a last
resort, because the rule and not the key is what has to name the difference.

## Result

| Field | Meaning |
|---|---|
| `metrics` | Per metric the pooled `n`, `median`, `min`, `max`, `cv` and `spread_pct` over the reps that measured it (`model.result`). `check` recomputes them and compares. |
| `missing` | Why no metric was measured, set exactly when `metrics` is empty. |
| `reps` | Every rep of the rundef, numbered 1..n in this file and renumbered when a write merges reps in. |
| `reproduce` | One command that reruns the rundef. |
| `key_names` | The key names the scenario config writes itself, `{"prefixes": [...], "index_digits": n}` or null (`keynames.py`). The identifier scan reads it back. |
| `sampling` | The per-second sampling of a result whose reps carry series: the `sources` it read and the `cpu` its thread took. Absent on a result that was not sampled. |
| `series_file` | `series.json`, the file beside this one holding the series of the reps marked `series: true`. Absent when no rep has series. |
| `derived` | Each identity field the readings did not record, and where its value was filled from (`config@<sha>`, `default@<sha>`, either of those over a commit range the value was unchanged across, or `unrecorded`). Absent when every field was recorded. |

A rep is:

| Field | Meaning |
|---|---|
| `rep` | Its number in this result, 1..n. |
| `t` | Its start, which is the only record of the order reps were made in. |
| `ok` | Whether it measured anything. `why` is set exactly when it is false, with any address written as `<server-ip>`. |
| `unit` | The session unit this rep was measured in: one pod's run in one launch, e.g. `m035-P01`, which the runner records from its `--unit`. It is the unit a comparison's 95% interval reads a side's session-to-session spread over. A rep without one falls back to its `data_set`, which is a whole launch: that launch's pods then read as one session, which gives fewer sessions and so a wider interval. A label only -- letters, digits, dot, dash and underscore -- naming no host and no instance. |
| `pair` | The block this rep ran in within its session unit, when the run ran both builds of a comparison back to back on the same servers, e.g. `b3`: the other build's rep with the same `unit` and `pair` is its partner. With pairs on both sides over 2 or more session units, a comparison's interval is read over the block ratios (paired). Absent when the run made no such blocks. A label, like `unit`. |
| `data_set` | The published data set this rep came in: `official-ci`, `community`, `curated:<owner>`, `fork:<owner>/<repo>` or a published data set name (`lineage-...`, `pr-...`, `version-matrix-...`, `baseline-...`). `publish --dataset` writes it on every rep it adds. |
| `series` | `true` when the rep's per-second series are in `series.json` beside this file. |
| `series_match` | How those series were matched to the readings they were taken from: `exact`, `rate`, `time-order` or `unmatched`. Absent is `exact`. |
| anything else | A metric value, which must be defined in `metrics.json` with an operator. |

## Series file (`vpb-series/2`)

A rep's series hold a value a second for each series below, which over a result's reps is many times
the rest of the result file, and only the pages' time charts read them. So a written result names
`series.json` beside it in `series_file`, carries `series: true` on each rep whose series are in that
file, and the pages fetch it only for a chart that needs it. The series file is
`{"schema": "vpb-series/2", "rundef": "<fingerprint>", "reps": {"<rep>": {<the rep's series>}}}`, and
holds an entry for exactly the reps the result marks. `series_file.py` splits the two as a file is
written and joins them as it is read, so everything else works on one result with its series in it.

A counter is recorded as its per-second rate over the two readings, a gauge as the reading, because
the pages chart every series over time. The readings they are taken from are not copied in: one
`INFO ALL` reply is larger than every series of its tick together, and nothing charts it. They stay
in the sampler's own `timeseries.jsonl` beside the run on the host that ran it, which
`scripts/convert_series.py` converts into these series again, into the result whose binary commit and
cell the raw directory names, when a series is added or fixed. `cells.py` `SERIES_IDS` lists the ids
the check accepts; `web/series.js` `SERIES_DEFS` holds the same ids with the section and unit the
pages show. A series no reading of the run has is left out of the file, and a section whose series are
all absent is not shown. Tiering, Throttle, Spill Pipeline and Promotion need a build with external
storage on.

Builds name some of the same readings differently. Where a series has two sources below, the sampler takes the
first field the reading carries, so one series holds the same quantity whichever build wrote the result.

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

## Rundef fingerprint

The fingerprint is 64 hex of the sha256 of the canonical JSON of
`{"cell": <cell key>, "binary": <binary key>, "host": <host key>, "inputs": {...}}` -- the four
things a rundef is, and nothing else. Two readings land on one result exactly when all four agree, so
a rerun of the same cell on the same build and host with the same inputs joins the result that is
already there, and a change to any declared input is a second rundef in the same cell.

What the fingerprint does **not** hold: the data set, the time, the order the reps ran in, the key
names the config declares, and the `reproduce` line. Those are facts about a
publish or a rep, not about what was measured.

`model.key` hashes with keys sorted, no whitespace, UTF-8 and a float as its shortest decimal, so
Python and JavaScript hash one spelling of every value (`tests/test_model.py` holds the two to each
other, hash for hash).

## Results repository

`xdk-amz/valkey-perf-results`, branch `seed`:

| Path | Holds |
|---|---|
| `data/<rundef fingerprint>/result.json` | one result (`vpb-result/2`) |
| `data/<rundef fingerprint>/series.json` | the per-second series of the reps that carry them (`vpb-series/2`) |
| `data/binary/<binary key>.json` | one binary (`vpb-binary/1`) |
| `data/host/<host key>.json` | one host (`vpb-host/1`) |
| `data/config/<config key>.json` | one scenario config (`vpb-config/1`) |
| `data/index.json` | every cell, binary, host and result, for listing and filtering (`vpb-index/1`) |
| `metrics.json` | metric definitions (`vpb-metrics` version 2) |
| `VPB_PIN` | the explorer commit the data is checked and the site built with |

A result folder is named by the rundef fingerprint and not under a data set, so the reps of one rundef
are one result wherever they were measured. `python -m dashboards.explorer publish --dataset <name>
--repo <checkout> <layout>` writes `data_set` on each rep it adds, merges its reps into the result
that is already there, renumbers them, rebuilds `data/index.json`, commits and pushes. A rep already
in that result -- the same start, outcome and values -- is added no second time, so publishing the
same results twice writes nothing.

`data/index.json` is what the pages list and filter from without loading a result file:

| Field | Holds |
|---|---|
| `cells` | one entry per cell: its `key`, `scenario`, `identity`, the `fields` its scenario declares, its `label`, and the `results` in it |
| `results` | one entry per result: its `rundef`, `cell`, `binary`, `host`, the rundef's `inputs`, its `file` and `series_file`, a `series_url` when the series are read from the results repo, how many `reps` and how many `valid`, its `data_sets`, `first` and `last` rep times, the pooled summary per metric (`n`, `median`, `min`, `max`, `cv`, `spread_pct`), and `missing` |
| `binary`, `host` | the whole object of each, by key: a few dozen of them, and the Cell view names what differs between two rundefs from them |
| `config` | each config's `path` and `file`; the config itself stays in its own file |
| `metric_order` | the metrics in `metrics.json` order |

## Published site (`python -m dashboards.explorer build`)

The site is the pages in `web/`, `metrics.json`, `bars.json`, `model-fields.json`, and under `data/`
the same names as the results repo, each written gzipped as `<name>.json.gz` and inflated in the
browser: the data is all but a few kB of the site, and the Pages artifact and the repo have a size
limit. `--series-source raw` (the default) leaves the series files off the site and the index names
each one on `raw.githubusercontent.com`, in the results repo at the commit the data was read at;
`--series-source site` writes them beside the result files. `--inline` writes self-contained pages
with the index and every result inlined, for a viewer that serves one file with no network.

## Rules a file must pass (`python -m dashboards.explorer check`)

`check <layout root>` reads a whole layout and reports:

- the layout holds the paths in the table above and nothing else: a file under the data root that no
  reader loads -- a run file of the old `vpb-result`, `vpb-series` or `vpb-redirects` format, a result
  folder under a data set, a stray json, a note, a file in a blob folder that is not
  `<key>.json` -- is an error naming that file and what it is. `build` and `publish` read the same
  layout and stop on the same files, so published data cannot hold a file the pages do not show;
- every result file is `vpb-result/2` with exactly its own fields, and sits at `<its rundef fingerprint>/result.json`;
- its cell's identity holds every field its scenario declares and no other, in the spec's order, and
  its key is the key of its scenario and identity; its `derived`, when it is there, names fields of
  that identity and agrees with it on which of them are `unrecorded`;
- its rundef's fingerprint is the fingerprint of its cell, its binary, its host and its inputs, and its
  inputs hold only declared inputs;
- its reps are numbered 1..n, each with `rep`, `t` and `ok`, `why` set exactly when `ok` is false, a
  `data_set` that is a data set, series that are a number or null per rising `t`, and metric values
  that are numbers of metrics defined in `metrics.json` with an operator;
- its `metrics` pool its reps and `missing` is set exactly when no metric was measured, and its
  `label` is its cell's identity in words;
- every binary, host and config file is its own schema with its key over its own object -- a binary's
  over its identity -- and the layout holds exactly the ones its results name, no two of which read
  alike;
- `data/index.json`, when it is there, is the index of those results;
- no file holds a host identifier (a key naming one, an address, a cloud resource or account id, a
  zone, a UUID, a private hostname, an e-mail address, a local path, a key file name or a private
  project name), and every link points at a host on the allowlist. A 12-hex model key that happens to
  be all digits is passed as a key, not read as an account id.

`scripts/convert_results.py` is the one reader of the old run-file format left: it converts a results
repository from run files to this layout and nothing else reads them.
`scripts/rekey_binaries.py` re-keys published data under the binary identity above, merging the files
of one binary and moving the folders of the results whose fingerprints that changes. It is the one-off
that converted the published data; there is no second way to read the old keys.
