#!/usr/bin/env python3
"""Re-key the binaries of published data under the binary identity the model holds now
(dashboards/explorer/SCHEMA.md): the commit and the build config, and nothing a run recorded beside them.

    python scripts/rekey_binaries.py --repo <results checkout> [--out DIR] [--dry-run]

Published data was keyed over the whole binary file, so one commit built one way read as two binaries when one
run wrote down the build's source date and another did not -- two entries in every picker, and the readings of
one build split over two rundefs. This pass is the one-off that puts it right: every binary is keyed over its
identity, the files of one binary become one file holding what either run recorded, and every result and
rundef that named an old key is re-keyed, which moves its folder because the rundef fingerprint covers the
binary. Reps of two results that become one rundef are joined and deduplicated by rep identity (`store.merge`,
`store.merge_reps`), so no rep is added twice and none is lost.

Without `--out` it converts the checkout in place. It prints what it did -- each binary merged, and the counts
before and after -- and writes nothing when anything is wrong. Nothing is committed and nothing is pushed.
"""

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dashboards.explorer import cells, cli, model, store  # noqa: E402

DATA = "data"


def rekeyed(st: store.Store) -> store.Batch:
    """Every result of a layout under the new binary keys, the ones that become one rundef joined."""
    batch = store.Batch()
    docs: List[Dict[str, Any]] = []
    for fp, doc in store.pairs(st):
        binary = st.blobs["binary"].get(doc["rundef"]["binary"])
        host = st.blobs["host"].get(doc["rundef"]["host"])
        if binary is None or host is None:
            raise SystemExit(f"{fp}: names a binary or host the layout does not hold")
        inputs = doc["rundef"]["inputs"]
        config = (inputs or {}).get("config")
        if config:
            batch.add_blob("config", st.blobs["config"][config])
        batch.add_blob("binary", binary)
        batch.add_blob("host", host)
        docs.append(
            {**doc, "rundef": model.rundef(doc["cell"]["key"], binary, host, inputs)}
        )
    merged: Dict[str, Dict[str, Any]] = {}
    for doc in docs:
        fp = doc["rundef"]["fingerprint"]
        merged[fp] = store.merge(merged[fp], doc) if fp in merged else doc
    batch.results = [merged[fp] for fp in sorted(merged)]
    return batch


def merges(st: store.Store) -> List[str]:
    """One line per binary that becomes another: the old keys, the new key, its label and what they share."""
    groups: Dict[str, List[str]] = {}
    for k in sorted(st.blobs["binary"]):
        groups.setdefault(model.binary_key(st.blobs["binary"][k]), []).append(k)
    labels = store.binary_labels(
        {k: st.blobs["binary"][v[0]] for k, v in groups.items()}
    )
    out = []
    for new, old in sorted(groups.items()):
        if len(old) > 1:
            b = st.blobs["binary"][old[0]]
            out.append(
                f"{' '.join(old)} -> {new}  {labels[new]}  one commit {b['sha'][:9]} of "
                f"{b['repo']} built one way, recorded by {len(old)} runs"
            )
    return out


def write_layout(out: Path, batch: store.Batch) -> store.Store:
    """The batch as a whole layout, index and all, in an empty directory."""
    out.mkdir(parents=True, exist_ok=True)
    store.write(out, batch, merge_existing=False)
    st = store.read(out)
    (out / store.INDEX_FILE).write_text(
        json.dumps(store.index(st), indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return store.read(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--repo", required=True, type=Path, help="a local checkout of the results repo"
    )
    ap.add_argument(
        "--out",
        type=Path,
        help="write the converted layout here instead of in the checkout",
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="say what would change, write nothing"
    )
    a = ap.parse_args(argv)

    root = a.repo / DATA
    st = store.read(root)
    if not st.results:
        raise SystemExit(f"no results under {root}")
    before = store.counts(st)
    # The data this runs over is keyed the old way, so the checks the model makes now -- a binary's key, a
    # rundef's fingerprint -- do not hold over it yet. The converted layout is what is checked, below.
    for line in merges(st):
        print(line)

    tmp = Path(tempfile.mkdtemp(prefix="rekey-", dir=str(a.repo.parent)))
    try:
        new = write_layout(tmp / DATA, rekeyed(st))
        errors = cli.check_store(new, cells.METRICS, scan=False)
        if errors:
            print("\n".join(errors[:50]), file=sys.stderr)
            return 1
        after = store.counts(new)
        print(
            "before: " + ", ".join(f"{v} {k}" for k, v in before.items()) + "\n"
            "after:  " + ", ".join(f"{v} {k}" for k, v in after.items())
        )
        if after["reps"] != before["reps"]:
            print("the reps changed, which a re-key never does", file=sys.stderr)
            return 1
        if a.dry_run:
            return 0
        out = a.out / DATA if a.out else root
        if out.exists():
            shutil.rmtree(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp / DATA), str(out))
        print(f"{out}: re-keyed")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
