#!/bin/sh
# Installed as /etc/init.d/S99zzom3m5 in the experimental E147 filesystem.
set -eu
case "${1-}" in
    start) "$0" run >/tmp/om3-m5.log 2>&1 & exit 0 ;;
    run) ;;
    *) exit 0 ;;
esac

umask 077
dir=/tmp/om3-m5
sd=C:/OM3MOD/SR
bb=/bin/busybox
relay=/usr/bin/sd_reader
mkdir "$dir" || exit 0
trap 'rm -f "$dir"/REQ "$dir"/CODE "$dir"/MODEL "$dir"/IN "$dir"/OUT "$dir"/CHECK "$dir"/OK; rmdir "$dir"' EXIT
trap 'exit 1' HUP INT TERM

busy() { pidof isc_file >/dev/null 2>&1; }
deadline() {
    seconds=$1; shift
    "$@" &
    task=$!
    (
        trap 'pid=$!; if [ -n "$pid" ]; then kill "$pid" 2>/dev/null || :; wait "$pid" 2>/dev/null || :; fi; exit 0' TERM
        sleep "$seconds" &
        wait "$!" || exit 0
        kill -KILL "$task" 2>/dev/null || :
    ) </dev/null >/dev/null 2>&1 &
    timer=$!
    result=0
    wait "$task" || result=$?
    kill "$timer" 2>/dev/null || :
    wait "$timer" 2>/dev/null || :
    return "$result"
}
transfer() {
    busy && return 1
    # Limit each relay's tmpfs write and use the stock debugger's helper.
    (ulimit -f 32768; deadline 35 "$relay" "$@")
}
hash_is() {
    actual=$("$bb" sha256sum "$1") || return 1
    [ "${actual%% *}" = "$2" ]
}

sleep 6
transfer r "$sd/M5REQ.TXT" "$dir/REQ" || exit 0
[ -s "$dir/REQ" ] || exit 0
read -r command id extra <"$dir/REQ" || exit 0
[ "$command" = OM3M5-1 ] && [ -z "$extra" ] || exit 0
case "$id" in
    [0-9][0-9][0-9][0-9][0-9][0-9]) ;;
    *) exit 0 ;;
esac
output="$sd/M5$id.JPG"
receipt="$sd/M5$id.OK"
if transfer r "$output" "$dir/CHECK" && [ -s "$dir/CHECK" ]; then
    exit 0
fi
rm -f "$dir/CHECK"
transfer r "$sd/M5CROP.BIN" "$dir/CODE"
hash_is "$dir/CODE" '@WORKER@'
transfer r "$sd/M5MODEL.BIN" "$dir/MODEL"
hash_is "$dir/MODEL" '@MODEL@'
transfer r "$sd/M5IN.JPG" "$dir/IN"
[ -s "$dir/IN" ]
chmod 700 "$dir/CODE"
(ulimit -f 32768; deadline 900 "$dir/CODE" "$dir/IN" "$dir/OUT" "$dir/MODEL")
[ -s "$dir/OUT" ]
rm -f "$dir/IN" "$dir/CODE" "$dir/MODEL"
transfer w "$dir/OUT" "$output"
transfer r "$output" "$dir/CHECK"
cmp -s "$dir/OUT" "$dir/CHECK"
printf 'OM3M5-1 %s verified\n' "$id" >"$dir/OK"
transfer w "$dir/OK" "$receipt"
