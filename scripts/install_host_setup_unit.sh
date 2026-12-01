#!/usr/bin/env bash
# Run scripts/host_setup_tiering.sh at every boot, so a host restart never needs anyone: instance store comes back
# blank after a stop and the setup step makes it ready again before any run.
#
#   scripts/install_host_setup_unit.sh --scenario mixed-rw --config zipf80,zipf80-tier [--tiering-path P] \
#       [--user U] [--python PY] [--print]
#
# Installs and enables vpb-tiering-setup.service (oneshot, after local filesystems, before the run user logs in),
# then runs it once now. --print writes the unit to stdout and changes nothing. The setup script is idempotent, so
# a boot with the disk already mounted leaves it alone.
set -euo pipefail

HERE=$(cd "$(dirname "$0")/.." && pwd)
UNIT=vpb-tiering-setup.service
scenario= configs= tpath= user=$(id -un) py=$(command -v python3) print=
while [ $# -gt 0 ]; do
    case $1 in
        --scenario) scenario=$2; shift 2 ;;
        --config) configs=$2; shift 2 ;;
        --tiering-path) tpath=$2; shift 2 ;;
        --user) user=$2; shift 2 ;;
        --python) py=$2; shift 2 ;;
        --print) print=1; shift ;;
        *) echo "install_host_setup_unit: unknown argument $1" >&2; exit 1 ;;
    esac
done
[ -n "$scenario" ] && [ -n "$configs" ] || { echo "usage: --scenario S --config A,B [--tiering-path P] [--user U]" >&2; exit 1; }

args="--scenario $scenario --config $configs --user $user${tpath:+ --tiering-path $tpath}"
unit="[Unit]
Description=Prepare the instance-store NVMe for VPB tiering runs
After=local-fs.target
Before=systemd-user-sessions.service

[Service]
Type=oneshot
RemainAfterExit=yes
Environment=SUDO=
Environment=PYTHON=$py
WorkingDirectory=$HERE
ExecStart=$HERE/scripts/host_setup_tiering.sh $args

[Install]
WantedBy=multi-user.target"

if [ -n "$print" ]; then
    echo "$unit"
    exit 0
fi
echo "$unit" | sudo tee /etc/systemd/system/$UNIT >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable $UNIT
sudo systemctl restart $UNIT
systemctl --no-pager --lines=5 status $UNIT | tail -5
