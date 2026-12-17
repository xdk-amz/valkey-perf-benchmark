# Explorer

Static views of VPB results: Cells, Cell, Result, Compare, Over commits and
Overlay (`TEMPLATES.md`), built from `vpb-result/2` results (`SCHEMA.md`), one
folder per rundef. The site is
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

A `benchmark.py` run of a VPB without this writer left only `metrics.json`.
`import-metrics` writes its results through the same writer, one run directory
per session unit (named by the unit, so each rep keeps it), with a run facts
file for what `metrics.json` does not record: the VPB commit that measured it,
each build's branch, and host facts such as the instance types
(`vpb_result.read_run_facts`). A fact `metrics.json` does record wins, and a
facts file that says otherwise stops the import. A run that ran both builds of
each block back to back on the same servers names the block's directory with
`--blocks` (a pattern such as `'b[0-9]+'`); each rep records it as its `pair`,
and Compare then reads the comparison over the block ratios.

```
python vpb_result.py import-metrics <run-dir>... --config <config.json> --facts run-facts.json --out <dir>
```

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
| `index.html#s=<scenario>&f.<field>=<value>&binary=<key>&host=<key>&q=<text>&m=tps` | the Cells index, filtered by scenario, by any identity field, by binary or host, and by a search |
| `cell.html#c=<cell key>&m=tps` | one cell: its identity, and its rundefs side by side with what differs between them |
| `result.html#r=<rundef fingerprint>&m=tps&off=<series>&hide=<series>` | one result: the pooled median per metric with its reps behind it, and the reps' per-second series |
| `compare.html#s=<set>&a=<rundef key>&b=<rundef key>&m=tps&cols=<field>,<field>&x.<field>=<value>` | two rundefs over every cell of a set, as a heat map: a tile per cell under the column fields, the values `x.` names hidden |
| `commits.html#c=<cell key>&m=tps` | one cell over the binaries' commit times, a line per rundef |
| `overlay.html#r=<fingerprint>&r=<fingerprint>&off=&hide=` | several results' per-second series on one set of charts |

`m` is `tps`, `p50`, `p99` or `mem`; Compare has no `mem` tab.

### Compare reads two rundefs over a set

A set is a scenario. A rundef over a set is every result that shares a binary,
a host shape, a harness and a load generator, split by the server settings that
tell two of its results of one cell apart, so tiering on and tiering off are two
rundefs. A and B are two rundefs over the set, picked from the ones that ran it;
with none in the link, A is the base branch's (`unstable`) rundef with the most
cells and B the newest rundef on A's host shape that shares the most cells with
it. A side may also be a result's fingerprint, which reads as the rundef that
result is in: that is the link Cell, Result and `publish` give.

Every cell both rundefs hold is one tile, B against A in the tab's metric: the
95% interval below against a flat 2% bar, so the class is the interval's alone.
The left table holds the cell fields, the right one the tiles under the column
fields. Columns is io-threads unless the reader picks another field, and each
`+` adds an outer level over it; a field a level's values fix (clients follows
pipeline, keyspace follows data size) rides in that level's header, and rows
carry every other field that varies. The workload is a hand-written name, not a
cell field: it is never a column, and is a row only where the cell fields leave
two cells in one tile. Each column level has a checkbox per value; an unchecked
value hides its tiles, a column or row left with no tile is dropped, and the
counts read the tiles shown.

A comparison is **data, not a judgement**: no cell passes or fails here. A
side's reading is every valid rep of its rundef, pooled, whenever and in
whichever data set each rep was measured: a rerun's reps join the ones they were
made to re-measure instead of replacing them, so a rundef read in a screen and
again in its certification reads over both. Nothing splits a result -- not the
date, the data set or the file a rep arrived in.

**Comparable, or not.** Two results are comparable when they are of the same
cell and were measured on the same host shape (the server's and the client's
`instance_type`). Anything else reads `Not comparable` and shows no change,
with what differs named: `not comparable: different host shape r7gd.4xlarge vs
c8g.metal-24xl`, or the two cells.

**One rule reads a comparison**, in `model.py` and `model.js` so Python and the
pages read a cell alike: each side's median over its pooled reps, the bar
`max(the bar's %, A's rep spread, B's capped at twice A's)` where a rep spread
is `(max - min) / median`, raised to the absolute part where that is wider
(throughput: `min(5,000 ops/s, 1% of A)`, else the bar's own absolute part in
the metric's unit), and a 95% confidence interval around the change which reads
each side as its session units. `bar_band` turns the bar into a band on the
change scale, `interval` gives the interval, and `classify` is the only thing
that names a class:

| Class | The interval against the band |
|---|---|
| `faster` | entirely beyond the band on the metric's better side |
| `slower` | entirely beyond it on the worse side |
| `within` | entirely inside the band, its edges included |
| `unclear` | anything else: it crosses a band edge |

Two reps a side are enough; a side with fewer, or a metric measured on neither
side, is `Invalid`. The words are `Faster`, `Slower`, `Within bar`, `Unclear`,
`Not comparable` and `Invalid`, and which way is faster is the metric's own
(`operator` in `metrics.json`).

`interval` is the 95% interval around the change. Each side is read on
y = ln(value) as one mean per session unit: its estimate is the mean of those
unit means, its within-unit variance is pooled over its reps, and its
session-to-session variance is the operating point's floor raised by what the
cell's own units disagree by, with three units' worth of weight on the floor.
The interval is the difference of the two sides' estimates, Welch's degrees of
freedom over the two, and the 0.975 quantile of Student's t, turned back into
per cent. The floor is the cell's own operating point's -- its pipeline and its
io-threads, and the 16 KiB and 128 KiB values at pipeline 1 with 8 or more
io-threads are their own family -- and a cell that names neither pipeline nor
io-threads takes the largest floor. A metric a fall is better for is read the
same way: the direction is the operator's. A side with no positive value is
`Invalid`.

A side's session units come from each rep's `unit`, one pod's run in one launch;
a rep that carries none falls back to its `data_set`, which is a whole launch,
so that launch's pods read as one session and the interval is the wider for it.

Where the explorer and the lineage tooling still differ: a rep counts here when
it did not fail and carries a value of the metric being read, where the tooling
counts a rep by its status and its throughput reading for every metric; a
metric that is not throughput takes the explorer's absolute bar in the metric's
unit, where the tooling has none unless a lineage gives it one; and the tooling
splits a cell by the server boot it was measured in, which the published data
does not record. The spread and the bar are the same in both.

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
