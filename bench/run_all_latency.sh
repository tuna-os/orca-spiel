#!/bin/bash
# Runs the latency benchmark for each backend; results in /srv/scratch/bench/results/.
mkdir -p /srv/scratch/bench/results
N=${N:-30}
RUN_TIMEOUT=900 /srv/scratch/bench/run.sh /tmp/l1.out python3 -u /srv/scratch/bench/latency.py speechdispatcherfactory $N >/dev/null; sed -n '/^{/,/^}/p' /tmp/l1.out > /srv/scratch/bench/results/speechd.json
RUN_TIMEOUT=900 /srv/scratch/bench/run.sh /tmp/l2.out python3 -u /srv/scratch/bench/latency.py spiel $N >/dev/null; sed -n '/^{/,/^}/p' /tmp/l2.out > /srv/scratch/bench/results/spiel-series.json
PYTHONPATH=/root/orca-main-pkg RUN_TIMEOUT=900 /srv/scratch/bench/run.sh /tmp/l3.out python3 -u /srv/scratch/bench/latency.py spiel $N >/dev/null; sed -n '/^{/,/^}/p' /tmp/l3.out > /srv/scratch/bench/results/spiel-main.json
echo done
