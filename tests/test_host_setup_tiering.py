"""scripts/host_setup_tiering.sh against stub lsblk, findmnt, blkid, df, mount, chown and the XFS maker.

No disk is touched: every command the script runs on a disk is a stub that records its call in a log and
keeps the disk's state in files under the test's directory.
"""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "host_setup_tiering.sh"
MODEL = "Amazon EC2 NVMe Instance Storage"
MAKER = "mkfs" + ".xfs"

STUBS = {
    "lsblk": r"""#!/bin/bash
s=$STATE
case "$*" in
  "-dnpo NAME,MODEL") cat $s/disks ;;
  "-no PKNAME "*) cat $s/root_disk ;;
  "-nlpo NAME "*) echo "$3"; cat $s/parts 2>/dev/null ;;
  "-nlpo MOUNTPOINT "*) cat $s/elsewhere 2>/dev/null; echo ;;
  *) echo "lsblk stub: $*" >&2; exit 2 ;;
esac
""",
    "findmnt": r"""#!/bin/bash
s=$STATE
if [ "$*" = "-n -o SOURCE /" ]; then cat $s/root_src; exit 0; fi
mnt=${@: -1}
[ -f $s/mounted ] && [ "$(cut -d' ' -f1 $s/mounted)" = "$mnt" ] || exit 1
[ "$2" = "-o" ] && cut -d' ' -f2 $s/mounted
exit 0
""",
    "blkid": r"""#!/bin/bash
s=$STATE
case "$4" in
  TYPE) [ -f $s/fstype ] && cat $s/fstype || exit 2 ;;
  LABEL) [ -f $s/label ] && cat $s/label || exit 2 ;;
esac
""",
    MAKER: r"""#!/bin/bash
echo "make $*" >> $STATE/log
echo xfs > $STATE/fstype; echo "$3" > $STATE/label
""",
    "mount": r"""#!/bin/bash
echo "mount $*" >> $STATE/log
echo "$4 $3" > $STATE/mounted
""",
    "chown": r"""#!/bin/bash
echo "chown $*" >> $STATE/log
""",
    "df": r"""#!/bin/bash
echo Avail; cat $STATE/avail
""",
}


@pytest.fixture
def host(tmp_path):
    bin_ = tmp_path / "bin"
    state = tmp_path / "state"
    bin_.mkdir()
    state.mkdir()
    for name, body in STUBS.items():
        p = bin_ / name
        p.write_text(body)
        p.chmod(0o755)
    (state / "disks").write_text(
        f"/dev/nvme0n1 Amazon Elastic Block Store\n/dev/nvme1n1 {MODEL}\n"
    )
    (state / "root_src").write_text("/dev/nvme0n1p1\n")
    (state / "root_disk").write_text("nvme0n1\n")
    (state / "avail").write_text(f"{900 << 30}\n")
    (state / "log").write_text("")
    mnt = tmp_path / "nvme"

    def run(*configs, check=True):
        env = dict(
            os.environ, PATH=f"{bin_}:{os.environ['PATH']}", STATE=str(state), SUDO=""
        )
        args = [str(SCRIPT), "--scenario", "mixed-rw", "--config", ",".join(configs)]
        args += ["--tiering-path", str(mnt / "flashcache"), "--user", "bench"]
        r = subprocess.run(args, env=env, capture_output=True, text=True, cwd=ROOT)
        if check:
            assert r.returncode == 0, r.stderr
        return r

    run.state, run.mnt = state, mnt
    run.log = lambda: (state / "log").read_text().splitlines()
    return run


def test_blank_instance_store_is_formatted_mounted_and_checked(host):
    r = host("zipf80", "zipf80-tier", "v500-tier")
    assert host.log() == [
        "make -q -L vpb-tier /dev/nvme1n1",
        f"mount -o noatime /dev/nvme1n1 {host.mnt}",
        f"chown bench: {host.mnt}",
    ]
    assert f"{10 << 30} needed" in r.stdout


def test_second_run_leaves_the_mounted_disk_alone(host):
    host("zipf80-tier")
    host("zipf80-tier")
    log = host.log()
    assert sum(l.startswith("make") for l in log) == 1
    assert sum(l.startswith("mount") for l in log) == 1


def test_disk_this_script_formatted_is_mounted_not_formatted_again(host):
    (host.state / "fstype").write_text("xfs\n")
    (host.state / "label").write_text("vpb-tier\n")
    host("zipf80-tier")
    assert [l.split()[0] for l in host.log()] == ["mount", "chown"]


@pytest.mark.parametrize("fstype,label", [("ext4", ""), ("xfs", "data")])
def test_disk_with_another_filesystem_is_refused(host, fstype, label):
    (host.state / "fstype").write_text(fstype + "\n")
    (host.state / "label").write_text(label + "\n")
    r = host("zipf80-tier", check=False)
    assert r.returncode == 1 and "refusing to touch it" in r.stderr
    assert host.log() == []


def test_root_disk_is_refused_even_with_the_model(host):
    (host.state / "disks").write_text(f"/dev/nvme0n1 {MODEL}\n")
    r = host("zipf80-tier", check=False)
    assert r.returncode == 1 and "root filesystem" in r.stderr
    assert host.log() == []


def test_partitioned_or_mounted_disk_is_refused(host):
    (host.state / "parts").write_text("/dev/nvme1n1p1\n")
    r = host("zipf80-tier", check=False)
    assert "has partitions" in r.stderr and host.log() == []
    (host.state / "parts").unlink()
    (host.state / "elsewhere").write_text("/data\n")
    r = host("zipf80-tier", check=False)
    assert "mounted elsewhere" in r.stderr and host.log() == []


def test_ebs_only_host_has_no_instance_store(host):
    (host.state / "disks").write_text("/dev/nvme0n1 Amazon Elastic Block Store\n")
    r = host("zipf80-tier", check=False)
    assert "no instance-store NVMe" in r.stderr and host.log() == []


def test_too_little_space_fails(host):
    (host.state / "avail").write_text(f"{4 << 30}\n")
    r = host("zipf80-tier", check=False)
    assert r.returncode == 1 and "the configs need" in r.stderr


def test_in_memory_configs_touch_no_disk(host):
    r = host("zipf80", "unif80")
    assert "nothing to do" in r.stdout and host.log() == []
