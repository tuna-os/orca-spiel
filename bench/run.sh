#!/bin/bash
# run.sh OUTFILE cmd... : runs cmd in an isolated session, output to OUTFILE, never hangs on inherited fds.
out=$1; shift
timeout -k 5 ${RUN_TIMEOUT:-120} /srv/scratch/bench/session.sh "$@" > "$out" 2>&1 < /dev/null
rc=$?
pkill -f "speech-provider|wireplumber|pipewire|dbus-daemon --config-file" 2>/dev/null
grep -v "dbus-daemon\[" "$out"
exit $rc
