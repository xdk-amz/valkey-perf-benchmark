#!/usr/bin/env python3
"""Correct the build identity of published run files, and check every build in a results tree.

A run file names the repository and branch its build was cloned from. Run files written before the harness read
that from the checkout name the repository a commit looks up under, which is the parent repository for a fork
commit, with no commit time. This script sets a named build's repository and branch, fills its commit time and
SOURCE_DATE_EPOCH from the commit itself, and recomputes the run's fingerprint hash (build.repo is a
fingerprint field). Run ids and file names are left as they are, so every published link keeps opening.

    python scripts/fix_build_identity.py <data root> \\
        --build <sha>=<owner/repo>:<branch> [--build ...] \\
        --clone <path to a checkout of that repository> [--clone ...] \\
        --scratch <dir> [--apply]

Every build in the tree is checked whichever builds are named: its commit must be reachable from the
repository and branch the file records (git fetch that ref, git merge-base --is-ancestor). The table it prints
has one row per build; a build whose branch is not on the remote is reported, never guessed at.
"""

import argparse
import json
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dashboards.explorer import fingerprint, schema  # noqa: E402

Build = Tuple[Optional[str], Optional[str], Optional[str]]  # repo, ref, sha


def git(cwd: Path, *args: str, timeout: float = 600) -> Tuple[int, str]:
    p = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=timeout
    )
    return p.returncode, (p.stdout or "").strip()


def parse_build(text: str) -> Tuple[str, str, str]:
    sha, _, rest = text.partition("=")
    repo, _, ref = rest.partition(":")
    if not (len(sha) == 40 and repo.count("/") == 1 and ref):
        raise SystemExit(
            f"--build {text!r}: expected <40 hex sha>=<owner/repo>:<branch>"
        )
    return sha, repo, ref


def run_files(root: Path) -> List[Path]:
    return [
        p
        for p in sorted(root.rglob("*.json"))
        if p.name != schema.REDIRECTS_FILE and schema.is_run_doc(_read(p))
    ]


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None


class Commits:
    """The commits of the repositories a tree names: a bare mirror per repository under scratch, plus any
    checkout given with --clone (a branch that was never pushed is only in a checkout).
    """

    def __init__(self, scratch: Path, clones: List[Path]):
        self.scratch = scratch
        self.clones = clones
        self.scratch.mkdir(parents=True, exist_ok=True)

    def mirror(self, repo: str) -> Path:
        path = self.scratch / repo.replace("/", "__")
        if not (path / "HEAD").exists() and not (path / ".git").exists():
            subprocess.run(
                [
                    "git",
                    "clone",
                    "--filter=blob:none",
                    "--bare",
                    f"https://github.com/{repo}",
                    str(path),
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=1800,
            )
        return path

    def trees(self, repo: str) -> List[Path]:
        """The --clone checkouts that have the repository as one of their remotes."""
        out = []
        for c in self.clones:
            rc, urls = git(c, "config", "--get-regexp", r"remote\..*\.url")
            if rc == 0 and any(repo in line for line in urls.splitlines()):
                out.append(c)
        return out

    def reachable(self, repo: str, ref: str, sha: str) -> Tuple[bool, str]:
        """(the commit is reachable from repo's ref, how that was read). A ref the remote does not have is
        said so, with where the commit is instead: another ref of the remote, or a checkout's own branch.
        """
        m = self.mirror(repo)
        for spec in (
            f"+refs/heads/{ref}:refs/fix/{ref}",
            f"+refs/tags/{ref}:refs/fix/{ref}",
        ):
            rc, _ = git(m, "fetch", "--quiet", "--force", "origin", spec)
            if rc == 0:
                ok, _ = git(m, "merge-base", "--is-ancestor", sha, f"refs/fix/{ref}")
                kind = "branch" if "heads" in spec else "tag"
                return ok == 0, f"{repo} {ref} is a {kind} of the remote"
        elsewhere = [
            n
            for n in (
                git(m, "for-each-ref", "--contains", sha, "--format=%(refname)")[1]
                or ""
            ).split()
            if not n.startswith("refs/fix/")
        ]
        where = f"the commit is on {elsewhere[0]} of the remote" if elsewhere else None
        for tree in self.trees(repo):
            if git(tree, "cat-file", "-e", f"{sha}^{{commit}}")[0]:
                continue
            if git(tree, "merge-base", "--is-ancestor", sha, ref)[0] == 0:
                where = f"{ref} is a branch of a checkout, not pushed" + (
                    f"; {where}" if where else ""
                )
                break
        return False, f"{repo} has no {ref}" + (f"; {where}" if where else "")

    def commit(self, repo: str, sha: str) -> Tuple[Optional[str], Optional[int]]:
        """(commit time, its epoch) of a commit, from the mirror or a checkout."""
        for where in [self.mirror(repo), *self.trees(repo)]:
            rc, out = git(where, "log", "-1", "--format=%cI %ct", sha)
            if rc == 0 and out:
                t, _, epoch = out.partition(" ")
                return t, int(epoch)
        return None, None


def build_of(doc) -> Build:
    b = doc["run"]["build"]
    return b.get("repo"), b.get("ref"), b.get("sha")


def correct(
    doc, repo: str, ref: str, time: Optional[str], epoch: Optional[int]
) -> bool:
    """Set a run's build identity, keeping its id, and name the same repository in the run's reproduce
    command. True when the file changed."""
    b = doc["run"]["build"]
    before = json.dumps(doc, sort_keys=True)
    if b.get("repo") and b["repo"] != repo and doc["run"].get("reproduce"):
        # the clone the command makes is the build's, not the harness's (<repo>-perf-benchmark)
        doc["run"]["reproduce"] = doc["run"]["reproduce"].replace(
            f"github.com/{b['repo']} ", f"github.com/{repo} "
        )
    b["repo"], b["ref"] = repo, ref
    if time and not b.get("time"):
        b["time"] = time
    if epoch and not b.get("source_date_epoch"):
        b["source_date_epoch"] = epoch
    doc["run"]["fingerprint"]["hash"] = fingerprint.compute(doc["run"])
    return json.dumps(doc, sort_keys=True) != before


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path, help="the results tree's data root (data/)")
    p.add_argument(
        "--build", action="append", default=[], help="<sha>=<owner/repo>:<branch>"
    )
    p.add_argument(
        "--clone",
        action="append",
        default=[],
        type=Path,
        help="a checkout of a named repository",
    )
    p.add_argument(
        "--scratch", type=Path, required=True, help="where the mirrors are kept"
    )
    p.add_argument(
        "--apply",
        action="store_true",
        help="write the corrections (default: say what would change)",
    )
    a = p.parse_args(argv)
    fixes = dict((sha, (repo, ref)) for sha, repo, ref in map(parse_build, a.build))
    commits = Commits(a.scratch, a.clone)

    docs = [(f, _read(f)) for f in run_files(a.root)]
    changed: Dict[str, List[str]] = {}
    for f, doc in docs:
        _, _, sha = build_of(doc)
        if sha not in fixes:
            continue
        repo, ref = fixes[sha]
        time, epoch = commits.commit(repo, sha)
        if correct(doc, repo, ref, time, epoch):
            changed.setdefault(f"{repo}@{sha[:9]}", []).append(str(f))
            if a.apply:
                f.write_text(
                    json.dumps(doc, indent=1, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
    for key, fs in sorted(changed.items()):
        print(f"{'corrected' if a.apply else 'would correct'} {key}: {len(fs)} files")
        for name in sorted(Path(x).name for x in fs):
            print(f"  {name}")

    print("\nevery build of the tree, as the files now name it:")
    seen: Dict[Build, int] = {}
    for _, doc in docs:
        b = build_of(doc)
        seen[b] = seen.get(b, 0) + 1
    for (repo, ref, sha), n in sorted(
        seen.items(), key=lambda kv: (kv[0][0] or "", kv[0][1] or "")
    ):
        if not (repo and ref and sha):
            print(
                f"{sha or '?'}  {repo or 'not recorded'} {ref or 'not recorded'}  build not identified"
            )
            continue
        ok, how = commits.reachable(repo, ref, sha)
        print(
            f"{sha[:9]} ({n:2d} files)  {repo:24s} {ref:28s} {'yes' if ok else 'NO'}  [{how}]"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
