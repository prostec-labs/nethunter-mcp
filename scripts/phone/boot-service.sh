#!/system/bin/sh
# Android side (root). Installed as /data/adb/service.d/nethunter-mcp.sh, which KernelSU runs at
# every boot. Mounts the Kali chroot the same way the NetHunter app does (bootkali_init), then
# starts the MCP server's supervisor inside it. Safe to rerun: does nothing if it is running.
# It does not use the NetHunter app's own scripts: those live in /data/data, which stays
# encrypted until the first unlock after boot.
LOG=/data/local/tmp/nethunter-mcp-boot.log
[ -f "$LOG" ] && [ "$(stat -c %s "$LOG")" -gt 1048576 ] && mv -f "$LOG" "$LOG.1"
exec >> "$LOG" 2>&1
say() { echo "$(date '+%Y-%m-%dT%H:%M:%S%z') boot-service: $*"; }
say begin
until [ "$(getprop sys.boot_completed)" = 1 ]; do sleep 2; done

BB=/system/xbin/busybox_nh
[ -x "$BB" ] || BB=/data/adb/modules/nethunter_userspace/system/xbin/busybox_nh
[ -x "$BB" ] || { say "busybox_nh not found"; exit 1; }
MNT="$(readlink -f /data/local/nhsystem/kalifs)"
[ -n "$MNT" ] && [ -x "$MNT/bin/bash" ] || { say "no Kali chroot at /data/local/nhsystem/kalifs"; exit 1; }
APP=/opt/nethunter-mcp
[ -x "$MNT$APP/scripts/phone/supervise.sh" ] || { say "server not deployed in the chroot"; exit 1; }

mounted() { $BB mountpoint -q "$MNT/$1"; }
$BB mount -o remount,suid /data
[ -e /dev/fd ] || ln -s /proc/self/fd /dev/fd
[ -e /dev/stdin ] || ln -s /proc/self/fd/0 /dev/stdin
[ -e /dev/stdout ] || ln -s /proc/self/fd/1 /dev/stdout
[ -e /dev/stderr ] || ln -s /proc/self/fd/2 /dev/stderr
[ -e /dev/net/tun ] || { mkdir -p /dev/net; mknod /dev/net/tun c 10 200; }
mounted dev || { mkdir -p "$MNT/dev"; $BB mount -o bind /dev "$MNT/dev"; }
mounted dev/pts || $BB mount -t devpts devpts "$MNT/dev/pts"
mounted dev/shm || { mkdir -p "$MNT/dev/shm"; $BB mount -o rw,nosuid,nodev,mode=1777 -t tmpfs tmpfs "$MNT/dev/shm"; }
mounted proc || { mkdir -p "$MNT/proc"; $BB mount -t proc proc "$MNT/proc"; }
mounted sys || { mkdir -p "$MNT/sys"; $BB mount -t sysfs sys "$MNT/sys"; }
mounted system || { mkdir -p "$MNT/system"; $BB mount -o bind /system "$MNT/system"; }
mounted dev/binderfs || { mkdir -p "$MNT/dev/binderfs"; $BB mount -r -o bind /dev/binderfs "$MNT/dev/binderfs"; }
# /sdcard only exists after the first unlock; the NetHunter app mounts it later if this fails.
mounted sdcard || { mkdir -p "$MNT/sdcard"; $BB mount -o bind /storage/emulated/0 "$MNT/sdcard" 2>/dev/null; }
[ -s "$MNT/etc/resolv.conf" ] || { echo "nameserver 1.1.1.1"; echo "nameserver 208.67.222.222"; } > "$MNT/etc/resolv.conf"
grep -q '^127.0.0.1' "$MNT/etc/hosts" 2>/dev/null || echo "127.0.0.1 localhost kali" >> "$MNT/etc/hosts"
for m in dev dev/pts proc sys; do mounted $m || { say "mount of $m failed"; exit 1; }; done
say "chroot mounted at $MNT"

# Keep the CPU awake so the server answers and jobs keep running with the screen off.
# Release with: echo nethunter-mcp > /sys/power/wake_unlock
echo nethunter-mcp > /sys/power/wake_lock 2>/dev/null

RUN="$MNT/var/lib/nethunter-mcp/run"
# launch <name> <command...>: start `supervise.sh <name> <command...>` in the chroot unless that
# supervisor is already running.
launch() {
  name="$1"; shift
  s="$(cat "$RUN/$name.supervisor.pid" 2>/dev/null)"
  # Pid files survive a reboot: only read the cmdline if that pid exists now.
  cmd=""
  [ -n "$s" ] && [ -r "/proc/$s/cmdline" ] && cmd="$(tr '\0' ' ' < "/proc/$s/cmdline")"
  case "$cmd" in
    *"supervise.sh $name "*) say "$name supervisor already running (pid $s)"; return 0 ;;
  esac
  $BB setsid $BB chroot "$MNT" /usr/bin/env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    HOME=/root LANG=C.UTF-8 /bin/bash $APP/scripts/phone/supervise.sh "$name" "$@" \
    > /dev/null 2>&1 < /dev/null &
  say "$name supervisor launched"
}
launch server $APP/scripts/phone/run-server.sh
# OpenSSH is opt-in: SSH_PORT=<port> in the chroot's /etc/nethunter-mcp.env.
if grep -q '^SSH_PORT=[0-9]' "$MNT/etc/nethunter-mcp.env" 2>/dev/null; then
  launch sshd $APP/scripts/phone/run-sshd.sh
fi
