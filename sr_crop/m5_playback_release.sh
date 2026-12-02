#!/bin/sh
# The stock sd_reader stages the service. The worker uses the shared mailbox.
set -eu
case "${1-}" in
    start) "$0" run </dev/null >/dev/null 2>&1 & exit 0 ;;
    run) ;;
    *) exit 0 ;;
esac
umask 077
path=/tmp/om3-m5p
sd=C:/OM3MOD/SR
relay=/usr/bin/sd_reader
bb=/bin/busybox
mkdir "$path" || exit 0
worker=
cleanup() {
    [ -z "$worker" ] || { kill "$worker" 2>/dev/null || :; wait "$worker" 2>/dev/null || :; }
    rm -f "$path/ENABLE" "$path/CODE" "$path/MODEL"
    rmdir "$path" 2>/dev/null || :
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

read_sd() (
    pidof isc_file >/dev/null 2>&1 && exit 1
    ulimit -f 2048 || exit 1
    "$relay" r "$sd/$1" "$path/$2" & transfer=$!
    (
        sleep 10 & timer=$!
        trap 'kill "$timer" 2>/dev/null || :; wait "$timer" 2>/dev/null || :; exit 0' TERM
        wait "$timer" && kill -KILL "$transfer" 2>/dev/null || :
    ) </dev/null >/dev/null 2>&1 & watchdog=$!
    status=0
    wait "$transfer" || status=$?
    kill "$watchdog" 2>/dev/null || :
    wait "$watchdog" 2>/dev/null || :
    exit "$status"
)
verify() {
    measured=$("$bb" sha256sum "$path/$1") || return 1
    [ "${measured%% *}" = "$2" ]
}

sleep 2
read_sd M5ON.TXT ENABLE && [ -s "$path/ENABLE" ] || exit 0
read_sd M5PLAY.BIN CODE && verify CODE '@WORKER@' || exit 1
read_sd M5MODEL.BIN MODEL && verify MODEL '@MODEL@' || exit 1
chmod 700 "$path/CODE"
"$path/CODE" "$path/MODEL" & worker=$!
status=0
wait "$worker" || status=$?
worker=
exit "$status"
