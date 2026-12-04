#!/bin/bash
# Starts a D-Bus session with PipeWire + a null sink, then runs "$@".
export XDG_RUNTIME_DIR=$(mktemp -d)
chmod 700 "$XDG_RUNTIME_DIR"
exec dbus-run-session -- bash -c '
pipewire >/tmp/pw.log 2>&1 &
sleep 0.5
wireplumber >/tmp/wp.log 2>&1 &
pipewire-pulse >/tmp/pwp.log 2>&1 &
for i in $(seq 50); do pactl info >/dev/null 2>&1 && break; sleep 0.1; done
pactl load-module module-null-sink sink_name=nullsink >/dev/null
pactl set-default-sink nullsink
"$@"
rc=$?
kill $(jobs -p) 2>/dev/null
exit $rc
' bash "$@"
