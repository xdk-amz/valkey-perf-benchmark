"""scripts/install_host_setup_unit.sh --print: the boot unit that runs host_setup_tiering.sh on every start."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "install_host_setup_unit.sh"


def unit(*extra):
    args = [
        str(SCRIPT),
        "--scenario",
        "mixed-rw",
        "--config",
        "zipf80,zipf80-tier",
        "--print",
        *extra,
    ]
    return subprocess.run(args, capture_output=True, text=True, check=True).stdout


def test_unit_runs_the_setup_script_at_boot_as_a_oneshot():
    u = unit(
        "--user",
        "ec2-user",
        "--tiering-path",
        "/mnt/nvme/flashcache",
        "--python",
        "/opt/py",
    )
    assert "Type=oneshot" in u and "WantedBy=multi-user.target" in u
    assert "After=local-fs.target" in u
    exec_ = next(l for l in u.splitlines() if l.startswith("ExecStart="))
    assert exec_ == (
        f"ExecStart={ROOT}/scripts/host_setup_tiering.sh --scenario mixed-rw --config zipf80,zipf80-tier"
        " --user ec2-user --tiering-path /mnt/nvme/flashcache"
    )
    # root runs it, so no sudo, and the configs are read with the given python
    assert "Environment=SUDO=" in u and "Environment=PYTHON=/opt/py" in u


def test_without_a_tiering_path_the_configs_own_path_is_used():
    assert "--tiering-path" not in unit()


def test_missing_configs_is_refused():
    r = subprocess.run([str(SCRIPT), "--print"], capture_output=True, text=True)
    assert r.returncode == 1 and "usage" in r.stderr
