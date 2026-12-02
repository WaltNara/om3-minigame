#!/bin/sh
# E147 playback service. The stock sd_reader owns all card I/O on the A53.
set -eu
case "${1-}" in
    start) "$0" run >/tmp/om3-m5-playback.log 2>&1 & exit 0 ;;
    run) ;;
    *) exit 0 ;;
esac
umask 077
path=/tmp/om3-m5p
sd=C:/OM3MOD/SR
relay=/usr/bin/sd_reader
bb=/bin/busybox
mkdir "$path" || exit 0
log="$path/EVENT"
printf 'OM3M5EVENT-1 @WORKER@\nSTART launcher\n' >"$log"
watcher=
cleanup() {
    [ -z "$watcher" ] || { kill "$watcher" 2>/dev/null || :; wait "$watcher" 2>/dev/null || :; }
    flush || :
    rm -f "$path/ENABLE" "$path/CODE" "$path/MODEL" "$path/EVENT" "$path/SNAPSHOT" \
        "$path/DMLSTRIP" "$path/DMLSTRIP.part" "$path/DML_SENT"
    rmdir "$path" 2>/dev/null || :
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
busy() { pidof isc_file >/dev/null 2>&1; }
deadline() {
    seconds=$1; shift
    "$@" & task=$!
    (
        sleep "$seconds" & timer=$!
        trap 'kill "$timer" 2>/dev/null || :; wait "$timer" 2>/dev/null || :; exit 0' TERM
        wait "$timer" && kill -KILL "$task" 2>/dev/null || :
    ) </dev/null >/dev/null 2>&1 & watchdog=$!
    status=0
    wait "$task" || status=$?
    kill "$watchdog" 2>/dev/null || :
    wait "$watchdog" 2>/dev/null || :
    return "$status"
}
transfer() {
    busy && return 1
    (ulimit -f 2048; deadline 10 "$relay" "$@")
}
flush() {
    busy && return 1
    mkdir "$path/LOCK" 2>/dev/null || return 1
    status=0
    "$bb" cp "$log" "$path/SNAPSHOT" || status=$?
    if [ "$status" -eq 0 ]; then
        transfer w "$path/SNAPSHOT" "$sd/M5EVENT.TXT" || status=$?
    fi
    if [ -f "$path/DMLSTRIP" ] && [ ! -f "$path/DML_SENT" ]; then
        if transfer w "$path/DMLSTRIP" "$sd/M5DMLSR.BIN"; then
            : >"$path/DML_SENT"
        fi
    fi
    rmdir "$path/LOCK" 2>/dev/null || :
    return "$status"
}
read_sd() { transfer r "$sd/$1" "$path/$2"; }
verify() {
    measured=$("$bb" sha256sum "$path/$1") || return 1
    [ "${measured%% *}" = "$2" ]
}
printf 'START waiting-for-card\n' >>"$log"
sleep 2
if ! read_sd M5ON.TXT ENABLE || [ ! -s "$path/ENABLE" ]; then
    printf 'STOP enable-missing-or-card-busy\n' >>"$log"
    exit 0
fi
printf 'START enabled\n' >>"$log"
if ! read_sd M5PLAY.BIN CODE || ! verify CODE '@WORKER@'; then
    printf 'STOP worker-read-or-hash\n' >>"$log"
    exit 1
fi
if ! read_sd M5MODEL.BIN MODEL || ! verify MODEL '@MODEL@'; then
    printf 'STOP model-read-or-hash\n' >>"$log"
    exit 1
fi
chmod 700 "$path/CODE"
printf 'START worker-launch\n' >>"$log"
(
    while :; do
        sleep 10
        flush || :
    done
) </dev/null >/dev/null 2>&1 & watcher=$!
export M5_EVENT_LOG="$log"
export M5_DML_CAPTURE="$path/DMLSTRIP"
status=0
(ulimit -f 2048; deadline 900 "$path/CODE" "$path/MODEL") || status=$?
printf 'STOP worker-exit %s\n' "$status" >>"$log"
exit "$status"
