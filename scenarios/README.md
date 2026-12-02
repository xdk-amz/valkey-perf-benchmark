# Scenarios

Every benchmark VPB runs is a scenario and its configs. A scenario is a flow with every stage in one runner,
`scenarios/<scenario>/run.py`. A config, `scenarios/<scenario>/configs/<config>.json`, says how to run it: data
type, access pattern, read/write ratio, clients, run length, keyspace, key and value size, maxmemory, eviction and
tiering, and server settings. A set, `scenarios/<scenario>/sets/<set>.json`, lists configs to run together in
order (`configs`) with the run settings they are meant for; `--config @<set>` runs it.

| Scenario | Runs with | What it measures |
|---|---|---|
| `mixed-rw` | `scenario.py`, `benchmark.py` | mixed reads and writes of one data type, in memory and tiered |
| `mixed-size` | `scenario.py` | value-size classes of different types on one server |
| `tiering-latency` | `scenario.py` | read latency of the storage layer alone |
| `commands` | `benchmark.py` | one valkey-benchmark test at a time, every combination of the config's lists |
| `command-throughput` | `matrix_runner.py` | server-side ops/s of one command shape in a fixed window, load from generator hosts |
| `set-commands` | `benchmark.py` | set commands over set shapes and TTL mixes |
| `search` | `benchmark.py` | valkey-search indexes, loaded from a dataset and then queried |
| `write-read` | `benchmark.py` | a write test, then a read test of the keyspace it wrote |
| `string-interning` | `benchmark.py` | what string interning saves and costs on repeated hash field names, hash values, set members and string values |

The same scenario runs plain Valkey and data tiering. An in-memory config has no maxmemory. Its `-tier` sibling
extends it with a maxmemory cap and a `tiering` block, so both run the same data set and the difference is the
cost of tiering.

```
scenarios/
├── lib.py                # configs, sets, sizing rules, the server's start line, the tiering probe, populate helpers
├── mixed-rw/             # run.py + configs + sets (nightly, nightly-mem)
├── mixed-size/           # run.py + configs
├── tiering-latency/      # run.py + configs
├── commands/             # run.py + configs
├── command-throughput/   # run.py + shapes.json + configs (one per cell) + sets
├── set-commands/         # run.py + configs
├── search/               # run.py + configs
├── write-read/           # run.py + configs
└── string-interning/     # run.py + configs (requirements, step) + sets
```

`scenario.py` runs the `mixed-rw`, `mixed-size` and `tiering-latency` configs on any build. A build is a built
valkey tree (`python valkey_build.py <tree> [MAKE_ARG ...]`, for example `BUILD_EXT_STORAGE=yes` for the tiering
fork). Configs carry no build arguments; a set run by `benchmark.py`, which builds commits itself, may name them
(the tiering nightly's `build_args`).

```bash
python scenario.py --scenario mixed-rw --config zipf80,zipf80-tier \
  --build unstable=../valkey --build tiering=../valkey-data-tiering \
  --client ../valkey-data-tiering/src/valkey-benchmark \
  --order aba --server-cpus 0-7 --client-cpus 8-15 --skip-unsupported \
  --results-dir results/tiering-baseline
```

## Builds and tiering

Before the first rep every build is started once with no settings and asked `CONFIG GET ext-storage-*`. A config
with a `tiering` block runs only on a build that returns every `ext-storage-*` setting the block sets. On any
other build the run stops before it starts, with

```
build unstable has no ext-storage-* configs; zipf80-tier needs tiering
```

and with `--skip-unsupported` that leg is left out and listed under `unsupported` in `summary.json`. The probe
looks at the settings, never at the build's name. The `ext-storage-*` settings can't be changed at runtime, so
they go on the server's start line.

Tiering needs the host's local NVMe under the tiering path. `scripts/host_setup_tiering.sh` prepares it as
the host setup step before `scenario.py`, with the same scenario, configs and `--tiering-path`:

```bash
scripts/host_setup_tiering.sh --scenario mixed-rw --config zipf80,zipf80-tier --tiering-path /mnt/nvme/flashcache
```

The mount is the directory holding the tiering path (`/mnt/nvme`), and the space it needs is the largest
tiering capacity of the configs, since the storage file is removed before every server start. A mount already
there is left alone. Otherwise the script finds the instance-store disk by its model, `Amazon EC2 NVMe Instance
Storage`. A disk with no filesystem gets XFS labelled `vpb-tier`, and a disk with that label is mounted as it is.
It mounts the disk `noatime`, gives it to the run user and checks the free space covers the capacity. It refuses
any disk that has another filesystem, has partitions, is mounted elsewhere or holds the root filesystem, and
changes nothing then. In-memory configs need no disk and the script exits without touching one. Instance store is
wiped when a host stops, so the step runs after every start.
`scripts/install_host_setup_unit.sh` with the same arguments installs it as `vpb-tiering-setup.service`, which runs
it at every boot, so a restarted host is ready again with nobody touching it.

`--tiering-path` replaces the configs' tiering path with the host's NVMe directory. `--client` is the one
`valkey-benchmark` every leg runs, and the run file records its `--version`. The scenarios use `--zipfian`,
`--keysize` and `--rps`, so it has to be a client that has them, such as the tiering fork's.

## Cells, legs and order

The configs that share a root (the top of their `extends` chain) and a sweep point are one cell, and share its
data set. A cell's legs are every build on every one of its configs. The anchor is the first build on the first
config given.

`--order aba` runs each cell as A [B1..BK] A [B1..BK] ... A, with `--aba-rounds` groups of B (3 by default).
Odd cells start with the B group, and the order of B1..BK rotates by one each group, as in `matrix_runner.py`.
Every rep starts the server, populates and runs the warm-up. The reps of one B group share a pair id
(`<cell>.<group>`), and an anchor rep takes the pair id of the group after it, or of the group before it for the
last anchor. `--order rotate` runs `--reps` rotations of every leg.

`--shard K/N` runs only host K's share of the cells, so N hosts run one matrix at once. Cells stay whole: every leg
and round of a cell runs on one host in one session, and keeps its plan position and ABA start. Cells go to hosts
heaviest first (keys loaded over the cell's reps) onto the least loaded host. Each rep's seconds per phase
(`phase_restart_s`, `phase_populate_s`, `phase_after_populate_s`, `phase_run_s`, `phase_after_run_s`,
`phase_teardown_s`) are in the run file and in its `summary.json` entry and progress line.

Each leg writes `metrics.json` and its vpb-result run file to `<results-dir>/<build>/<config>/`.
`summary.json` lists every rep in the order it ran, with its pair id, directory and status, the builds' commits
and what each build's probe returned.

## Config fields

| Field | Meaning | Default |
|---|---|---|
| `extends` | Config of the same scenario this one starts from | |
| `abstract` | A base other configs extend: it does not run and is no cell's root | false |
| `description` | One line | |
| `datatype` | `string`, `hash`, `list`, `set`, `zset`, `stream` | `string` |
| `access_pattern`, `zipfian_alpha` | `uniform` or `zipfian`, and the Zipfian exponent | `uniform`, 1.0 |
| `read_pct` | Share of the clients and ops that read | 80 |
| `scan_pct` | Share of clients that also run a sequential GET pass | 0 |
| `clients`, `pipeline` | Measured connections, split by `read_pct`, and pipeline depth | 200, 1 |
| `ops` or `duration` | Run length: operations split by `read_pct`, or seconds | 1000000 ops |
| `warmup` | Seconds of load before the measured run | 0 |
| `ttl` | Seconds every write expires after, 0 for none | 0 |
| `keyspace`, `item_size`, `keysize`, `items_per_key` | Keys, bytes per value or item, key length, items of a compound key | 500000, 400, 0, 10 |
| `dataset_bytes`, `hot_pct`, `maxmemory_mb`, `overhead_mb`, `maxmemory_override`, `per_key_bytes`, `value_mem_bytes` | Sizing rules, below | |
| `populate_clients`, `populate_retries` | String populate connections, and how often it is retried until `DBSIZE` is the keyspace | 50, 20 |
| `maxmemory`, `maxmemory_policy` | Memory cap (0 is in memory, left off the start line) and its policy | 0, `noeviction` |
| `tiering` | null, or `engine`, `path`, `capacity`, `spill_policy`, `throttle_*`: each becomes `ext-storage-<name>` | null |
| `server` | Other server settings, on the start line | {} |
| `io_threads` | Server io-threads | |
| `sweep` | `{field: [values]}`: one cell per combination, named `<root>.<field>-<value>` | |
| `post_commands` | Server commands after the run, kept in post_commands.json | |
| `after_populate`, `after_run` | Steps between the load and the run, and after the run: `command`, `spill_all`, `wait_info`, `key_states` (the share of keys whose value is in memory, recorded in the run file as the step's `as` metric) | |
| `spill_command` | tiering-latency: the command that sends one key to the storage engine | `DEBUG SPILL` |

Sizing rules, in this order. `dataset_bytes` sets keyspace to `dataset_bytes` over the value bytes of a key.
`maxmemory_mb` holds maxmemory there and sets keyspace to (maxmemory - overhead) / (keysize + 64 + `hot_pct`% of
the value bytes of a key). Without it, `hot_pct` sets maxmemory to keyspace x (keysize + 64) + overhead +
`hot_pct`% of the data set. Per-key bytes are `per_key_bytes`, the memory one key costs on the build with its value in external storage (measured, see `-hot20`), else keysize + 64. With `value_mem_bytes`, what one value costs in memory (measured), the data set is keyspace x `value_mem_bytes`. Overhead is `overhead_mb` (20). `maxmemory_override` then sets maxmemory and leaves the
keyspace alone, so an in-memory config can keep the keyspace of the cap it was sized for.

## mixed-rw

Mixed reads and writes of one data type. Every key 0..keyspace-1 is populated once: strings with
`valkey-benchmark SET --sequential`, compound types with a server-side script writing `items_per_key` members of
`item_size` bytes. Then `read_pct`% of the clients read (GET, HGETALL, LRANGE, SMEMBERS, ZRANGE, XRANGE) and the
rest write (SET, HSET, LSET, SADD, ZADD, XADD) at the same time, with the config's access pattern.

| Config | In memory | `-tier` |
|---|---|---|
| `zipf80` | Zipfian 80/20, 4M keys of 512 B, 60 s | 1gb cap, FlashCache 8gb |
| `unif80` | Uniform 80/20, same data set | 1gb cap, FlashCache 8gb |
| `bal50` | Zipfian 50/50 | 1gb cap, FlashCache 8gb |
| `zipfttl` | Zipfian 80/20, every write `EX 120`, 180 s | 1gb cap, FlashCache 8gb |
| `v500` | Zipfian 80/20, 2410744 keys of 500 B | 512mb cap, FlashCache 10gb |
| `v5k` | Zipfian 80/20, 776956 keys of 5 KB | 512mb cap, FlashCache 10gb |
| `uniform`, `zipfian` | 500K keys of 400 B, 10M ops | `zipfian-tier`: 100mb cap |
| `compound` | Every compound type, 100K keys of 10 x 100 B | 50mb cap |
| `size-sweep` | 500 B, 5 KB, 500 KB, 5 MB values, keyspace so 10% fits in 512mb | 512mb cap, 10gb |
| `size-sweep-large` | 500 KB and 5 MB values, keyspace so half fits in 512mb, 50 clients | 512mb cap, 10gb |
| `smoke` | 20K keys of 512 B for 5 s, to check a host | 4mb cap, 1gb |
| `zipf80-hot20`, `unif80-hot20` | zipf80 and unif80 with maxmemory = 4M x (140 B + 20% x 640 B) + 1 MiB, so about 20% of the values stay in DRAM. On the tiering fork a key costs about 140 B in memory with its value on flash, its share of the hashtable included, and a 512 B value held in memory takes jemalloc's 640 B size class (fits of used_memory at the cap). They count every key's `storage_state` with `DEBUG OBJECT` after the load and after the run (`mem_values_pct`, `mem_values_pct_end`) | FlashCache 8gb |
| `zipf80-tier-split` | zipf80-tier with the share of values in DRAM counted the same way | |
| `zipf80-v<size>`, `unif80-v<size>` (128, 256, 512, 1024, 5120) | zipf80 and unif80 at that value size, keysize 100, with the key count set so 20% of the values fit in 1023 MiB: (maxmemory - 1 MiB) / (per_key_bytes + 20% x value_mem_bytes), from the fork's measured cost per spilled key and jemalloc's size class per value. 512 B keeps 4M keys | `-hot20`: the 1023 MiB cap, FlashCache 8gb, the DRAM share counted after the load and the run, INFO storage_engine after the run |

## mixed-size

Value-size classes of different types on one server. `classes` lists `type:value_size:keysize:weight`, and class
i lives under the key prefix `c<i>:`. Each class gets `weight`% of the clients and ops, split by `read_pct`, all at
the same time, so every class reports its own throughput and latency. `default` is 512 B strings at 70% and 4 KB
sets at 30%, in memory.

## tiering-latency

Read latency of the storage layer alone. `key_count` keys are populated, every key is sent to the storage engine
with `DEBUG SPILL`, and the run waits until no spill is in flight. Then every key is read once, in order, by
`clients` clients at `rps` requests per second (0 is unpaced). The server's own percentiles (`INFO
latencystats`) go to `post_commands.json`. The `-notier` configs skip the spill and keep the keys in memory, the
same reads with no fetch path.

| Config | Keys | Reads |
|---|---|---|
| `idle` | 10 strings of 400 B | 1 client at 1 per second |
| `idle-hash` | 10 hashes of 1000 fields of 1 KB | 1 client at 1 per second |
| `slam` | 1M strings of 400 B | 200 clients, unpaced |

## The tiering nightly

The data tiering nightly (`.github/workflows/tiering_benchmark.yml`) runs `benchmark.py --scenario mixed-rw
--config @nightly`: `zipf80-tier`, `unif80-tier`, `bal50-tier`, `zipfttl-tier`, `v500-tier` and `v5k-tier`, with
the set's run settings (`test_name` tiering, `build_args` `BUILD_EXT_STORAGE=yes`, io-threads 1, 8 server cores and
24 per client process). `@nightly-mem` runs their in-memory siblings on the same build, and the mock engine is
`--overrides '{"tiering": {"engine": "mock", "path": null, "capacity": null}, "maxmemory_policy": "allkeys-lru"}'`.

## commands

One valkey-benchmark test (`-t`) at a time over a fresh keyspace. For every `requests` x `keyspacelen` x
`data_sizes` x `pipelines` x `clients` x `commands` combination, in that order, the server is restarted, a read
command's keyspace is populated with its write command (GET with SET, LPOP with LPUSH, ...), and the test runs for
`duration` seconds (or `requests` requests) after `warmup` seconds of inline warm-up. Every combination is one group
of one scenario, named after its command; run files name its cell `<command>-d<size>-p<pipeline>-c<clients>`.
`io_threads` (one value or a list), `cluster_mode` (a list runs each), `tls_mode`, `benchmark_threads` and the CPU
ranges are run-level. Configs: `default` (the continuous benchmark), `arm`, `tag-arm` (release tags) and
`cluster-tls`.

## command-throughput

Server-side throughput of one command shape in a fixed window, with the load from one or more generator hosts,
run by `matrix_runner.py`. A config is one cell, named by the cell's id; `template` picks the command shape from
`shapes.json`, which also gives every parameter's meaning, type, unit and domain. The abstract `base`,
`base-iot4-p1` and `base-smoke` configs hold the values cells start from. `test_name`, `port`, `server_args`,
`gates` and `verdict` are run-level, the same in every config of one run.

| Set | Cells | Shapes |
|---|---|---|
| `full` | every cell: strings, hashes, lists, sets, sorted sets, streams and multi-key commands at pipeline 1, 16 and 64 and io-threads 1, 8 and 32, value sizes, Zipf, hot keys, keyspace sizes, TTLs, eviction, cluster mode | server and generators c8g.metal-24xl |
| `quick` | a 68-cell subset of `full` | c8g.metal-24xl |
| `scaling-2c` .. `scaling-16c` | core scaling cells of one server size | c8gn.large .. c8gn.4xlarge server |
| `iot4-p1` | every template once at io-threads 4, pipeline 1, one generator host | c8g.metal-24xl |
| `smoke-loopback` | every template and feature once, small keyspace, short reps, one host | any |

`python -m scenarios.lib cells --scenario command-throughput --config @full` prints a set's cells as JSON.

## set-commands

Set commands over set shapes and TTL mixes: every shape x TTL mix is one group, and every command x pipeline in it
one scenario with its own preload, named `<shape>.<ttl mix>.<command>.P<pipeline>`. `run_shapes`, `run_ttl_mixes` and
`run_commands` keep some of them. Configs: `full` (683 scenarios at pipeline 1) and `smoke`.

## search

valkey-search phases. A phase builds one index and its documents with its `load` steps (write scenarios with
`setup_commands` such as FT.CREATE and a dataset), then runs its `queries` (read and mixed scenarios). Every phase
is one group, numbered in order, and the run-level fields (modules, cluster mode and nodes, CPU allocation,
io-threads, config sets, profiling sets, the datasets `scripts/setup_datasets.py` generates) apply to all of them.
Configs: `fts-arm` (16 phases), `fts-shortened-arm` (4) and `module-smoke-arm`.

## write-read

A `write` test (SET) for `duration` seconds over `keyspace` keys of `item_size` bytes, then a `read` test (GET) of
the keyspace populated with the same write. `sampler-smoke` checks the per-second sampler.

## string-interning

What string interning saves and costs, over the datasets `scripts/string_interning_datasets.py` writes. This
scenario takes its own fields, not the ones above. `datasets` is the facts of each TSV: its `datatype` (`hash`,
`set` or `string`), the key `prefix`, the `keys` it holds, the `encodings` to probe with `OBJECT ENCODING`, and
the `converge_duration` its convergence deadline allows. Everything a cell runs follows from the datatype: the
populate command (`HSET`, `SADD` or `SET`), the read (`HGETALL` or `GET` over `keyspacelen`, `SISMEMBER` over
the dataset's own rows) and the write that replays the dataset. `key_names` is the prefixes of the datasets a
config uses.

`shapes` is one group per shape, `cells` `full` or `control`: an ON load and replay, and for `full` the switch
flipped off over loaded data, the OFF load and replay, and a read through the convergence deadline. `ramp`
appends a cell that changes the ramp speed while ON. `steps` is the step bar: one row per step, each loading a
dataset (`load`), deleting its keys (`delete`), reading it (`read`) or holding a connection open (`ping`), with
`flush` (`sync` or `async`), `reset` for the latency monitor, `configs`, `probe` and `snapshot`. The run-level
fields are `test_name`, `port`, `cluster_mode`, `tls_mode`, `io_threads`, `server_cpu_range`,
`client_cpu_range`, `benchmark_threads` and `per_second_sampling`; `clients`, `pipeline`, `populate_clients`,
`read_duration`, `read_window`, `flip_duration`, `converge_window`, `ramp_speed`, `ramp_speed_fast`,
`step_duration`, `dataset_dir` and `index_digits` are the shared workload knobs. Configs: `requirements` (every
requirement in one pass over the eight shapes) and `step`, both extending `base`.

The generator's `overrides.json` binds a run to the datasets it wrote:

```bash
python benchmark.py --scenario string-interning --config @requirements \
  --overrides "$(cat .astra/interning-data/overrides.json)"
```

## Adding a scenario

Add `scenarios/<name>/run.py` and `scenarios/<name>/configs/*.json`. `run.py` gives either:

- `vpb_scenarios(cfg)`: the `test_groups` scenarios of one config point, one group that is the config's cell; or
- `vpb_groups(cfg)`: every group of a config point, each its own cell, with `vpb_settings(cfg)` for the run-level
  fields of the run config (cluster and TLS mode, io-threads, modules, profiling sets), which replace lib's and
  where None removes one; or
- `ENGINE = "window"` and `vpb_cells(cfg)`: the compiled cells `matrix_runner.py` runs, with `run_settings(cfg)`
  for the run-level fields.

A run.py with its own `DEFAULTS` takes only its own fields (`DEFAULTS`, `FIELDS` and the common `extends`,
`abstract`, `description`, `sweep`) and checks them with `check(cfg, where)`; one without uses lib's `DEFAULTS`
and `FIELDS`. New config fields go in the run.py's `FIELDS` (or `lib.FIELDS`) and its section above.
