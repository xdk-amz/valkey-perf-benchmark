# Templates

The explorer draws one model and nothing else: a **cell** is a scenario and the values of the identity fields
that scenario declares; a **binary** is commits and build configs; a **host** is hardware and OS config; a
**rundef** is a cell, a binary, a host and the declared non-identity inputs; a **rep** is one execution; a
**result** is every rep of one rundef, pooled; a **comparison** is two results of one cell. `web/model.js` holds
the keys, the pooling and the comparison rule, and `model-fields.json` is the spec of what each object is made
of. No page holds any other concept: a setting off a scenario's identity list never splits a cell, it makes
another rundef of it, and nothing splits a result.

| View | Page | Inputs | Shows |
|---|---|---|---|
| Cells | `web/index.html`, `web/templates/cells-index.js` | the scenario, any identity field value, a binary, a host, words to find, the metric tab (`#s=`, `#f.<field>=`, `#binary=`, `#host=`, `#q=`, `#m=`) | One table per scenario: a row per cell, a column per identity field that scenario declares, how many rundefs the cell has, and each rundef's median in the metric shown, each median a link to that result. The cell's own words open the Cell view. |
| Cell | `web/cell.html`, `web/templates/cell.js` | the cell key and the metric tab (`#c=`, `#m=`) | The cell's identity field by field, then its rundefs side by side: a column per rundef (its binary, its host, the settings that tell it apart, and a box that picks it), the reading with its rep spread, how many reps, and then a group of rows per difference -- Binary, Host, Setting -- each row one field the rundefs do not agree on. Two picked rundefs open Compare; two or more open Overlay. |
| Result | `web/result.html`, `web/templates/result.js` | the rundef fingerprint, the metric tab, the series not drawn and the reps not drawn (`#r=`, `#m=`, `#off=`, `#hide=`) | One result: its cell, its rundef and the keys of its binary, host and inputs, then a panel per metric with the pooled median and every rep drawn as the spread behind it, every rep with its time and the data set it came in, the reps' per-second series, and the one command that makes it again. |
| Compare | `web/compare.html`, `web/templates/compare.js` | the scenario, any identity field value, each side's own fields, the cell opened, the metric tab and the bar (`#s=`, `#f.<field>=`, `#a.<side field>=`, `#b.<side field>=`, `#c=`, `#m=`, `#rel=`, `#abs=`) | One comparison over every cell the filters match: the cells are picked the way the Cells view picks them, each side is a side of a rundef (its binary, its host, or any leaf of a declared input), and the table is a row per cell with each side's median, the change and the outcome in the tab's metric. A row a side does not name exactly one rundef of says so instead. An outcome opens that cell metric by metric: the change against the bar band, each side's median with its reps, and what the two rundefs differ in. |
| Over commits | `web/commits.html`, `web/templates/commits.js` | the cell key and the metric tab (`#c=`, `#m=`) | One cell's results on the binary's commit axis: a line per rundef (the same host and inputs, only the binary moving), a point per result with its min-to-max whisker, and each point opens that result. |
| Overlay | `web/overlay.html`, `web/templates/overlay.js` | the results, the series not drawn and the results not drawn (`#r=` once per result, `#off=`, `#hide=`) | The per-second series of several results on one set of charts, a line per result, with a card per result naming its median throughput over the measured phase. |

Navigation is Cells to Cell to Result to Compare. Over commits is reached from a cell; Overlay from a result and
from Compare. The three views a reader can open with no key in hand -- Cells, Compare and Overlay -- are the nav
links on every page; the other three are reached by the links of the view above them.

Keys are the only names in a link: a cell is its 12-hex cell key, a result its 64-hex rundef fingerprint. A link
whose key is not in the published data opens the view's own default and says so in a notice. Compare's link
names a selection instead of two results: the scenario, the identity filters and each side's fields, so one
link is a comparison over as many cells as the filters match. `web/compare.html` with no selection opens on the
scenario filter and nothing read.

Cells and Compare narrow cells with the same code (`common.js` `cellsMatching`, `fieldValues`, `pickOne`), and
the sides a comparison picks are the rundef's own (`common.js` `sideFields`, `sideValue`, `sideResults`).

## What a page reads

`data/index.json` (`vpb-index/1`) lists every cell, binary, host and result; one `data/<rundef
fingerprint>/result.json` (`vpb-result/2`) holds a result with every rep it pools, and `series.json` beside it
holds the per-second series of the reps that carry them. A page loads the index, then only the results it opens:
Cells and Over commits read the index alone, since each result's pooled metrics are in it. The series file is
fetched only by a view that charts series.

`metrics.json` gives each metric its unit and its operator, which is the only thing that says which direction is
better; `bars.json` gives each metric its default bar; `model-fields.json` is the one place a page reads what a
cell, a rundef, a binary or a host is made of.

## The comparison

`model.compareResults` is the rule, and Compare adds no reading of its own. Each side is the median of every
valid rep of that rundef, pooled, and its reps are grouped into session units (`unit`, else the data set).
With 2 or more units a side the bar is its relative part, raised to the absolute part where that is wider: for
a metric in ops/s that is min(5,000 ops/s, 1% of A); and when both sides record blocks (`pair`) over 2 or more
units, the interval is read over the block ratios (paired, measurement-confidence SPEC.md section 5), else over
the two sides (section 1). With fewer units the bar is also raised to the two sides' rep spreads (B's capped
at twice A's). The bar is drawn
as a band on the change scale and the 95% interval around the change as a whisker through the diamond: beyond
the band on the better side is faster, beyond it on the worse side is slower, entirely inside it is within
bar, and an interval crossing a band edge is unclear. Under 2 reps a side is invalid; two results of different
cells, or measured on different host shapes (the server's and the client's instance type), are not comparable.
The outcome words are slower, within bar, faster, unclear, invalid and not comparable, and the colour of a
change is its own size on a log ramp from 0.5% to full at 100%, on the side the metric's operator puts it.
Each panel also prints both sides' reps and session units, and the view's own line counts how many of its
metrics read as each class.

Two rundefs whose non-identity settings differ are comparable: that is what a cell with several rundefs is for,
so tiering on against tiering off reads like any other two results. The bar's two parts stay editable on the
page (`rel=`, `abs=`).

## Metric tabs

On every page but Overlay, in the same place under the title: TPS (the server-side rate when the results have
it, else the client's), p50, p99 and memory per key (B). The chosen tab drives every table, chart and
comparison on the page and stays in the address (`m=tps`, `p50`, `p99`, `mem`). Overlay has no tabs: it draws
every series.

## Named elements

Every element the pages draw has a name. `ui/schema.json` holds an entry per element: what it is for, the
fields it renders, the format of its text with an example, when it is hidden, and the views that draw it. Each
page carries the name on the element where it creates it, `data-ui="<Name>"`, and where one entry covers many
elements of a kind (a chart per series, a panel per metric, a chip per result) the instance is named by
`data-ui-of`.

`tests/test_explorer_ui.py` builds the site from the shared core's own fixture, in the published layout alone,
walks every view and state in a browser (`tests/schema_ui.js`) and holds the pages to the schema: every
`data-ui` is a schema key, every key is drawn in some state, each element is drawn only on the views its entry
names, no visible text sits outside a named element, and no visible text of the pages' own holds a word the
model does not have (run, single run, session, sitting) -- a value a publisher recorded is printed verbatim in
the mono font and is not the pages' word. That test needs `node` and `playwright-core`, taken from
`PLAYWRIGHT_CORE` when it is set and otherwise from node's own module path, and skips where neither finds it.

`tests/explorer_harness.js` runs `model.js`, `common.js`, `series.js` and one template in node with no DOM over
the same layout, which is how `tests/test_explorer.py` reads what each view computes.
