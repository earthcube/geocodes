#!/usr/bin/env bash
#
# Port-forward the geocodes stack running in the nrp.ai (nautilus) cluster.
#
#   ./port-forward.sh               # start forwarders in the foreground (Ctrl-C stops them)
#   ./port-forward.sh --no-wait     # start them as background daemons and return immediately
#   ./port-forward.sh --stop        # stop the background forwarders started with --no-wait
#
# Background daemons write logs to ./.pf-<svc>.log and their PIDs to ./.pf.pid
# (all under this script's directory). They survive the shell exiting.
#
# Reach the stack through a local host-routing proxy (helm/nrp/proxy.py):
#   /etc/hosts        all *.localhost -> 127.0.0.1 (see below)
#   ./port-forward.sh  forwards each service to a distinct local upstream port
#   python3 proxy.py   listens on :4000 and dispatches by Host header
#   browser            http://geocodes.localhost:4000
#
# /etc/hosts entries needed (127.0.0.1):
#   qlever.localhost oss.localhost geocodes.localhost sparqlui.localhost
#   qlever-ui.localhost qlever-petrimaps.localhost
#
# The proxy's LISTEN_PORT must equal values global.port ("4000").

set -euo pipefail

NAMESPACE="${GEODES_NAMESPACE:-uiuc-mburnette}"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PIDFILE="$DIR/.pf.pid"

# (service, local:remote ports...) -- these are the UPSTREAM ports the host
# proxy.py dispatches to. Keep them distinct; do NOT use the proxy's LISTEN_PORT.
# Local ports (keep the left side unique; adjust if a port is taken):
PFS=(
  "geocodes-s3              17002:8333 17003:23646"     # oss.localhost + admin
  "geocodes-qlever-facetsearch 17001:7019"              # qlever.localhost/graphspace/facetsearch
  "geocodes-qlever-ui       17005:7000"                 # qlever-ui.localhost
  "geocodes-qlever-petrimaps 17007:9090"                # qlever-petrimaps.localhost
  "geocodes-sparqlgui       17006:80"                   # sparqlui.localhost
  "geocodes-client          17004:8080"                 # geocodes.localhost (client; /ec/api & /notebook share this host)
  "geocodes-api             17008:3000"                 # API upstream (if needed directly)
  "geocodes-dagster         17009:3000"                 # sched.localhost -> Dagster GUI
)

# Use the nautilus context explicitly if set, else run with the current context.
if ! kubectl config current-context 2>/dev/null | grep -q nautilus; then
  echo "Note: current kubectl context is not 'nautilus'; forwarding from: $(kubectl config current-context)"
fi

stop() {
  local p
  if [[ -f "$PIDFILE" ]]; then
    # macOS bash is 3.2 (no `mapfile`); read lines with a loop instead.
    while IFS= read -r p || [[ -n "$p" ]]; do
      pkill -P "$p" 2>/dev/null || true
      kill "$p" 2>/dev/null || true
    done < "$PIDFILE"
    rm -f "$PIDFILE"
  fi
  # Also catch any orphaned forwards that aren't in the pidfile.
  pkill -f "kubectl.*port-forward.*uiuc-mburnette" 2>/dev/null || true
  echo "Stopped background port-forwards."
  exit 0
}

if [[ "${1:-}" == "--stop" ]]; then
  stop
fi

run_foreground() {
  local pids=()
  trap 'for p in "${pids[@]:-}"; do kill "$p" 2>/dev/null || true; done' EXIT INT TERM
  for entry in "${PFS[@]}"; do
    local svc="${entry%% *}" ports="${entry#* }"
    # shellcheck disable=SC2086
    kubectl -n "$NAMESPACE" port-forward "svc/$svc" $ports >/dev/null 2>&1 &
    pids+=("$!")
  done
  echo "Forwarding upstream services (Ctrl-C to stop). Reach everything via the"
  echo "host proxy on http://geocodes.localhost:4000 (see proxy.py):"
  wait "${pids[@]}" 2>/dev/null || true
}

run_background() {
  : > "$PIDFILE"
  local svc ports log
  for entry in "${PFS[@]}"; do
    svc="${entry%% *}"
    ports="${entry#* }"
    log="$DIR/.pf-${svc}.log"
    # nohup detaches from the shell so the daemon survives this script exiting.
    # shellcheck disable=SC2086
    nohup kubectl -n "$NAMESPACE" port-forward "svc/$svc" $ports >"$log" 2>&1 &
    echo "$!" >> "$PIDFILE"
  done
  echo "Background port-forwards started (PIDs in $PIDFILE, logs in $DIR/.pf-*.log)."
  echo "Start the host proxy with: python3 $DIR/proxy.py --no-wait"
  echo "Then open: http://geocodes.localhost:4000"
  echo "Stop them later with: $0 --stop"
}

if [[ "${1:-}" == "--no-wait" ]]; then
  run_background
else
  run_foreground
fi