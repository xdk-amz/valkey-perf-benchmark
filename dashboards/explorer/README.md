# Explorer

Static views of VPB results: Single run, Compare and History (`TEMPLATES.md`), built
from `vpb-result/2` results (`SCHEMA.md`), one folder per rundef. The site is
plain HTML, CSS and JS with no library; the selection is in the URL.

Every VPB run writes its results beside its `metrics.json`: `benchmark.py`
in `<results>/<commit>/vpb-results/`, `matrix_runner.py` in
`<results>/<run>/vpb-results/`. The writer is `vpb_result.py` at the repo root;
it reads the host, build and server facts every run carries. Its options on
both runners:

| Option | Records |
|---|---|
| `--data-set` | `official-ci`, `community` (default), `curated:<owner>`, `fork:<owner>/<repo>`, or a published data set name (below) |
| `--ref` | the branch or tag the builds come from, used only when neither the build's own checkout nor a `build-info.json` beside its binary can say (below); on `benchmark.py` a `--commits` value that is not a SHA answers too |
| `--server-ssh` | the ssh target of a server on another host, so its host facts and binary are read there (`benchmark.py`; `matrix_runner.py` uses `--server-host`) |
| `--server-instance-type` | the type of a server on another host when it cannot be read there (`benchmark.py`) |
| `--repository` | the builds' `owner/name`, used only when neither the build's own checkout nor a `build-info.json` beside its binary can say (below) |
| `--server-facts` | a server-facts file for a server on a host the client cannot ssh to: its entry for the commit gives the server's host facts, CPUs, binary sha256 and make arguments (`benchmark.py`) |
| `--pair-id` | the pair id of the invocation's reps, the same for every build run back to back on one host pair (`benchmark.py`; with `--runs N` the reps get `<id>.<rep>`; `matrix_runner.py` pairs the reps of a rotation itself) |

A build names the repository and branch it came from itself: the writer reads
them in the build's own checkout, the tree the binary sits in (`--build
label=sha:path`, the binary's `../..`). A binary shipped as a bare file --
copied to the server host with no clone beside it -- has no checkout to ask, so
whoever installs it writes a `build-info.json` next to the binary:

```json
{"repo": "<owner>/<name>", "ref": "<branch or tag>"}
```

Both keys are optional and must be non-empty strings; a file that is not JSON,
not an object, or holds anything else is logged as an error and ignored. The
writer takes the first source that answers, per field: the checkout, then
`build-info.json`, then `--repository` / `--ref`. A build's own identity wins
because it is read where the build is, while the flags are one value for every
build on the command line. A run whose build still has no repository or branch
is not written at all.

A server-facts file is written on the server's host at setup, once per build
with that build's server running as it will for the benchmark:

```
python vpb_result.py server-facts server-facts.json --sha <commit> --host <server-ip> --port 6379 --peer <client-ip>
```

A later invocation of a rundef already written adds its reps to that result, so
a run split over several invocations is one result per rundef either way.

## Views from a VPB run

From the VPB checkout:

```
python -m dashboards.explorer build results/ --out site/
python3 -m http.server 8000 --bind 127.0.0.1 --directory site
```

`build` takes a results layout: a results repo's `data/`, or the
`vpb-results/` a runner wrote. `--inline` writes every page with the data,
scripts and styles inlined, for a viewer that serves single files with no
network. `--metrics` names the metric definitions (default `metrics.json`
here).

The site's data files are written gzipped, as `data/<name>.json.gz`, and the
pages inflate them in the browser; `--series-source` says where a page reads a
result's per-second series, the largest files of all: `raw` (the default) leaves
them in the results repo and the index names each one on
`raw.githubusercontent.com` at the commit the data is checked out at, `site`
writes them beside the result files. `SCHEMA.md` has both.

```
python -m dashboards.explorer check data/ --metrics metrics.json
```

checks the format, every fingerprint, that each result sits at
`<its rundef fingerprint>/result.json`, that the layout holds exactly the
binaries, hosts and configs its results name, that `data/index.json` is the
index of those results, and the identifier scan.

Each page ends with the VPB commit it was built from.

## Key names

The identifier scan flags any 12-digit number as a possible account id unless
its whole token is a key name: VPB's own (`keynames.py`), or one the run's
config declares. A config that writes keys of its own declares them at its top
level,

```json
"key_names": {"prefixes": ["k:", "u:"], "index_digits": 12}
```

and the writer records the declaration as `key_names` on each result. A
prefix no one declared stays flagged, and a declared prefix that names an
identifier (`account:`, `id:`, `owner:` ...) is refused. A config file sits
apart from the results that name it, so the scan reads it with every
declaration the layout holds. A 12-hex cell, binary, host or config key that
happens to be all digits is passed as a key.

## Links

The selection is in the URL, so a page opens where a link says:

| Link | Opens |
|---|---|
| `index.html#s=<scenario>&run=<run id>&m=tps` | one run in Single run |
| `compare.html#a=<repo>@<sha>&af=<scenario>&b=<repo>@<sha>&bf=<scenario>` | build B against build A, every run file of each |
| `compare.html#a=<run id>&b=<run id>&m=tps` | the same comparison of the builds those runs are of; the page says the link named a run |
| `compare.html#a=<repo>@<sha>&af=<scenario>&ad=<data set>&b=...&bd=<data set>` | the same, the data set read and ignored; the page says so |
| `history.html#b=<repo>:<ref>&s=<scenario>` | a branch over commits; `<repo>:*releases` for a repo's releases |
| `cells.html#c=<run id>/<cell id>` | cells over time, one `c` per cell |
| `scenarios.html#repo=<repo>&branch=<ref>&s=<scenario>&run=<run id>&f.<dimension>=<value>` | the cells of a scenario that take the ticked values, over time; one `f.<dimension>` per value ticked, such as `f.tiering=On&f.data-size=512 B` |

`m` is `tps`, `p50`, `p99` or `mem`, and Compare also takes `rel` and `abs` for the bar.

### A Compare side is a build

A side of Compare is a build, never a run: the picker holds one entry per
build, and that entry is every run file of the commit in the scenario,
whichever data set, screen, certification or shard each run came from.

A comparison is **data, not a judgement**: no cell passes or fails here, and
which run or session a reading came from decides nothing. A cell's result on a
side is **every valid rep of it that build made**, pooled across all of its run
files, and the median and the spread are over all of them: a rerun adds its
reps to the ones it was made to re-measure instead of replacing them, so a cell
noisy in a screen and steady in its rerun reads over both. Nothing splits a
result by date, data set, session or run file -- only the host shape does, which
splits the comparison itself. A cell's benchmark set counts it once, however
many runs read it, and its cell view names every run file the reps came from.

**Comparable, or not.** Two readings are comparable when they are of the same
scenario, the same config fields and the same host shape. A cell whose two
readings differ in any of them reads `Not comparable` and shows no change, with
the field that differs and both values named:
`not comparable: different host shape r7gd.4xlarge vs c8g.metal-24xl`, or the
first config key that differs. Cells both sides read but never on one host
shape are listed under **Not comparable** below the comparison.

**One rule reads every comparable cell**, the medians rule, which is the
lineage tooling's own, ported here so the two read a cell alike: each side's
median over its pooled reps, the bar `max(the bar's %, A's pooled rep spread,
B's capped at twice A's)` where a rep spread is `(max - min) / median`, and the
change must also pass the absolute part (throughput:
`min(5,000 ops/s, 1% of A)`, else the bar's own absolute part in the metric's
unit). A cell whose A side's own pooled reps are more than 5% apart is `Noisy`:
too unsteady to read a change against, and that spread and nothing else makes a
cell noisy. Two reps a side are enough; a side with fewer has no spread to
read, so the cell is `Invalid`, which is now only that -- a missing side or a
side with no readable value. The words are `Better`, `Worse`, `Within bar`,
`Noisy`, `Not comparable` and `Invalid`, and which way is better is the
metric's own (`operator` in metrics.json).

Where the explorer and the lineage tooling still differ: a rep counts here when
it did not fail and carries a value of the metric being read, where the tooling
counts a rep by its status and its throughput reading for every metric; a
metric that is not throughput takes the explorer's absolute bar in the metric's
unit, where the tooling has none unless a lineage gives it one; and the tooling
splits a cell by the server boot it was measured in, which run files do not
record. The spread, the bar, which side's spread makes a cell noisy and the 5%
it is read against are the same in both.

A comparison is grouped by host shape: the server's and the client's
`instance_type`. A build whose runs span two shapes gives one comparison per
shape both sides ran on, titled `on c8g.metal-24xl` (with `client <type>` after
it when another shape in view has the same server type), and a shape only one
side ran on is named under the header. Nothing else groups a comparison -- not
the date, the data set or the run -- and within a shape only the knobs the
benchmark set (io-threads, cores, pinning, the server config, the load
generator) keep two readings of one cell on rows of their own; which machine of
that shape a run landed on does not, so the shards of one sharded run are one
reading of their cells.

The header reads `71 of 94 cells compared`: M is **the node's benchmark set**
and N the cells of it the page read on both sides and read a change for
(`Better`, `Worse`, `Within bar` or `Noisy`; not `Not comparable`, not
`Invalid`). The node is the B side, the build being judged; where the two
sides' sets differ, B's is the one counted, and in a shape B has no run of,
A's. A run file declares no planned set, so a build's set is read from the data
set it was **first measured in** -- its screen or its certification -- and the
note under the header says which data set that is. A build measured again later
as another node's stored baseline reads cells outside its own set: those are
compared all the same, and the note says how many. The set is counted in cells,
not in the rows the page draws, so a cell the other side holds a config and its
variants of is one cell of the set and several rows of the totals; the note
says so when the two differ. With several shapes each comparison repeats its
own count under its title.

`run.session_id` stays in the run files and in the writer as provenance, and
`scripts/set_session_ids.py` still fills it in; Compare does not read it.

## Publishing

```
python -m dashboards.explorer publish --dataset <data set> --repo <results checkout> <layout...>
```

checks the results as they will be published, with each rep's `data_set` set to
the data set, and stops before writing anything when one fails the format, the
fingerprint or the identifier scan (host ids, addresses, instance and account
ids, local paths, private project names). It then brings the checkout up to its
remote branch (fast-forward only), merges each result's reps into the result at
`data/<rundef fingerprint>/result.json`, rebuilds `data/index.json`, commits
with a sign-off, pushes that commit by its SHA to `--branch` (default `seed`,
the branch the site is built from) and prints the explorer links to the cells.
A rep already in a result -- the same start, outcome and values -- is added no
second time, so publishing the same results twice writes nothing. `--no-push`
commits only.

Data set names:

| Runs | Name |
|---|---|
| a lineage node | `lineage-<lineage>-<node>-<screen\|certify>-<date>` |
| a pull request | `pr-<repo>-<number>-<date>` |
| a version matrix | `version-matrix-<span>-<date>` |
| a scenario's baseline runs | `baseline-<scenario>-<label>-<date>` |

lowercase, with the date as `YYYY-MM-DD`, for example
`lineage-intern-017-screen-2026-11-30`, `version-matrix-7.2-9.2-2026-11-25` or
`baseline-mixed-rw-data-tiering-2026-12-01`.

| Path | What it is |
|---|---|
| `cli.py` | `build`, `check`, `publish` |
| `publish.py` | the publish to a results repo |
| `schema.py` | the `vpb-result/2` checks, and the binary, host, config and index files |
| `model.py`, `web/model.js`, `model-fields.json` | the model: the cell key, the rundef fingerprint, the pooling of a result's reps, the comparison of two results, and the spec both read |
| `store.py` | the published layout: reading and writing it, merging a rundef's reps, and the index |
| `reading.py` | one cell reading as the model holds it, which the writer and the converter both go through |
| `cells.py` | the metric definitions, the series ids, and the rep builder |
| `metrics.json` | the metric definitions: each metric's name, unit and comparison operator |
| `bars.json` | the Compare page's default bars |
| `site.py` | writes the site, or the inlined pages |
| `idscan.py` | the identifier scan |
| `keynames.py` | VPB's own key names, and the `key_names` declarations of keys a config writes itself |
| `web/` | the pages: `common.js` and `app.css` shared, one script per template, `inflate.js` for a browser with no `DecompressionStream` |

Tests: `tests/test_explorer_2a.py` (the format, the layout, the converter,
publish and the site), `tests/test_vpb_result.py` (the writer) and
`tests/test_explorer.py`, whose template tests run the pages' own scripts in
node through `tests/explorer_harness.js`.
