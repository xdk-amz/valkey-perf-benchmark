#!/usr/bin/env bash
# Prepare a host's instance-store NVMe for the tiering configs of a scenario run, before scenario.py.
#
#   scripts/host_setup_tiering.sh --scenario mixed-rw --config zipf80,zipf80-tier [--tiering-path P] [--user U]
#
# The mount is the directory holding the configs' tiering path (or --tiering-path), /mnt/nvme for
# /mnt/nvme/flashcache, and the space needed is the largest tiering capacity among the configs.
#
# Already mounted there: left alone. Else the disk is the instance-store NVMe found by model
# ("Amazon EC2 NVMe Instance Storage"). A disk with no filesystem gets XFS labelled vpb-tier. A disk with that
# label is mounted as it is. Any other filesystem, partitions, an existing mount, or the root disk: refused,
# nothing is changed. The mount is noatime and owned by the run user, and its free space must cover the
# capacity. Configs with no tiering need nothing, and the script exits 0 without touching a disk.
set -euo pipefail

MODEL="Amazon EC2 NVMe Instance Storage"
LABEL=vpb-tier
SUDO=${SUDO-sudo}
HERE=$(cd "$(dirname "$0")/.." && pwd)

die() { echo "host_setup_tiering: $*" >&2; exit 1; }

scenario= configs= tpath= user=$(id -un)
while [ $# -gt 0 ]; do
    case $1 in
        --scenario) scenario=$2; shift 2 ;;
        --config) configs=$2; shift 2 ;;
        --tiering-path) tpath=$2; shift 2 ;;
        --user) user=$2; shift 2 ;;
        *) die "unknown argument $1" ;;
    esac
done
[ -n "$scenario" ] && [ -n "$configs" ] || die "usage: --scenario S --config A,B [--tiering-path P] [--user U]"

needs=$(cd "$HERE" && "${PYTHON:-python3}" -m scenarios.lib tiering-needs --scenario "$scenario" \
    --config "$configs" ${tpath:+--tiering-path "$tpath"})
if [ -z "$needs" ]; then
    echo "host_setup_tiering: no tiering config, nothing to do"
    exit 0
fi
read -r mnt need <<<"$needs"

if findmnt -n "$mnt" >/dev/null 2>&1; then
    echo "host_setup_tiering: $mnt already mounted from $(findmnt -n -o SOURCE "$mnt"), left alone"
else
    dev=$(lsblk -dnpo NAME,MODEL | awk -v m="$MODEL" '{n = $1; $1 = ""; sub(/^ +/, ""); sub(/ +$/, ""); if ($0 == m) { print n; exit }}')
    [ -n "$dev" ] || die "no instance-store NVMe (model $MODEL)"

    root_src=$(findmnt -n -o SOURCE /)
    root_disk=$(lsblk -no PKNAME "$root_src" 2>/dev/null | head -1)
    if [ "$dev" = "$root_src" ] || [ "$dev" = "/dev/$root_disk" ]; then
        die "$dev holds the root filesystem, refusing to touch it"
    fi
    [ "$(lsblk -nlpo NAME "$dev" | wc -l)" -le 1 ] || die "$dev has partitions, refusing to touch it"
    [ -z "$(lsblk -nlpo MOUNTPOINT "$dev" | tr -d '[:space:]')" ] || die "$dev is mounted elsewhere, refusing to touch it"

    fstype=$($SUDO blkid -o value -s TYPE "$dev" || true)
    label=$($SUDO blkid -o value -s LABEL "$dev" || true)
    if [ -z "$fstype" ]; then
        echo "host_setup_tiering: $dev has no filesystem, making XFS ($LABEL)"
        $SUDO mkfs.xfs -q -L "$LABEL" "$dev"
    elif [ "$fstype" = xfs ] && [ "$label" = "$LABEL" ]; then
        echo "host_setup_tiering: $dev already has XFS ($LABEL), left as it is"
    else
        die "$dev has a ${fstype} filesystem (label '${label}'), refusing to touch it"
    fi
    $SUDO mkdir -p "$mnt"
    $SUDO mount -o noatime "$dev" "$mnt"
    echo "host_setup_tiering: mounted $dev at $mnt (noatime)"
fi

$SUDO chown "$user:" "$mnt"
avail=$(df -B1 --output=avail "$mnt" | tail -1 | tr -d ' ')
[ "$avail" -ge "$need" ] || die "$mnt has $avail bytes free, the configs need $need"
echo "host_setup_tiering: $mnt ready, $avail bytes free, $need needed, owned by $user"
