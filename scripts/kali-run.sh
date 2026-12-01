#!/usr/bin/env bash
# Run a local bash script as root inside the Kali chroot on the phone and show its output.
# Usage: scripts/kali-run.sh path/to/script.sh
# The chroot must be mounted (the boot service does that; scripts/restart.sh starts it).
set -euo pipefail
. "$(dirname "$0")/lib/phone-safe.sh"
script="${1:?usage: kali-run.sh <script>}"
[ -f "$script" ] || { echo "no such file: $script" >&2; exit 2; }
id="nhrun$$"
adb push -q "$script" "/data/local/tmp/$id.sh"
rc=0
adb shell su -c "'cp /data/local/tmp/$id.sh $KALIFS/tmp/$id.sh && rm -f /data/local/tmp/$id.sh && $BB chroot $KALIFS $KALI_ENV /bin/bash /tmp/$id.sh; rc=\$?; rm -f $KALIFS/tmp/$id.sh; exit \$rc'" 2>&1 | untrusted || rc=$?
exit "$rc"
